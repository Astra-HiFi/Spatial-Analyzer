"""End-to-End-Pipeline: von einer JSON-Eingabedatei bis zu Report + Exporten.

Eingabeformat (siehe `docs/SPECIFICATION.md` Abschnitt 4, G.4): da der
echte REW-`.mdat`-Byte-Parser in dieser Recherchephase nicht verifiziert ist
(siehe mdat.py), arbeitet die CLI/Pipeline auf einer dokumentierten JSON-
Zwischenform, nicht auf echten Binaer-`.mdat`-Dateien:

{
  "room_dimensions_m": [laenge, breite, hoehe],
  "axial_geometry": {...} (optional, Quellpositionen und Maßspannen, #103),
  "positions": [
    {
      "id": "sofa_mitte",
      "notes": "..." (optional, REW-Notes-Text fuer die ganze Position),
      "l": {"freq_hz": [...], "spl_db": [...], "phase_deg": [...] (optional),
            "impulse_response": {"samples": [...], "sample_interval_s": ...} (optional),
            "notes": "..." (optional, REW-Notes-Text fuer diesen Kanal)},
      "r": {...gleiche Struktur...},
      "sub": {...optional, gleiche Struktur wie l/r...},
      "lr": {"freq_hz": [...], "spl_db": [...]} (optional, nur an "sofa_mitte"
            ausgewertet: reale L+R-Summenmessung als dritte Konsistenz-
            Pruefebene gegen die phasenrichtige komplexe Summe aus l und r,
            Band 20-80 Hz; an anderen Positionen Warnung und ignoriert; ohne
            `lr` bleibt das Verhalten unveraendert)
    },
    ...
  ]
}

Mindestens eine Position mit `id` gleich "sofa_mitte" sollte vorhanden sein
(Haupthoerplatz); andernfalls wird die erste Position als Referenz fuer die
Abklinganalyse verwendet und das wird in den Berichts-Hinweisen vermerkt.

Das optionale `notes`-Feld (pro Position und/oder pro Kanal `l`/`r`/`sub`)
ist der vom Nutzer in REW hinterlegte Klartext, typischerweise die DSP-
Einstellungen von Geraeten, die REW nicht automatisch auslesen kann (siehe
docs/REW_NOTES_TEMPLATE.md). Es landet unveraendert in `Report.measurement_
notes` bzw. im Berichtsabschnitt "Mess- & DSP-Notizen" - strikt getrennt
von `Report.notes` (den intern von der Pipeline erzeugten System-/Warn-
hinweisen). Fehlt `notes`, bleibt die jeweilige Position/der Kanal im
Berichtsabschnitt unerwaehnt; bestehende Eingabedateien ohne dieses Feld
funktionieren unveraendert weiter.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from spatial_analyzer import mic_calibration as mic

import numpy as np

from spatial_analyzer import spatial_coverage
from spatial_analyzer.atomic_io import atomic_write_text, sha256_of
from spatial_analyzer.axial_diagnosis import diagnose_axial
from spatial_analyzer.averaging import align_spl, average_variant_b, energetic_mean_db, spread_metrics
from spatial_analyzer.bass_resonance import (
    evaluate_decay_against_threshold,
    find_peak_candidates,
    fit_start_sensitivity,
    validated_decay_time,
)
from spatial_analyzer.complex_response import to_complex
from spatial_analyzer.etc import SPATIALLY_INCONSISTENT, chance_presence, classify_bass_dip
from spatial_analyzer.eq_solver import (
    BASS_MODE_EQ_ENABLED,
    ModeConfirmation,
    NoHarmStatus,
    describe_mode_findings,
    inconclusive_result,
    propose_consensus_broadband_correction,
    propose_mode_cuts,
    validate_no_harm,
)
from spatial_analyzer.exporters import export_kefplayer_json, export_rew_generic_eq_txt
from spatial_analyzer.grid import (
    coarse_phase_energy_fraction, interpolate_to_grid, is_log_equidistant, r160_grid,
    valid_coarse_phase_fraction,
)
from spatial_analyzer.lr_sum import compare_predicted_vs_measured, predict_complex_sum
from spatial_analyzer.models import RoomModel
from spatial_analyzer.provenance import analyzer_build_info, file_sha256
from spatial_analyzer.reporting import MeasurementNote, Report, write_frequency_table_csv
from spatial_analyzer.filter_export import FilterExportError, build_filter_export, write_filter_export
from spatial_analyzer.sub_optimizer import check_delay_range, delay_range_notes
from spatial_analyzer.sub_optimizer import optimize as optimize_sub
from spatial_analyzer.sub_optimizer import optimize_phase_only
from spatial_analyzer.target_curve import TargetCurveConfig, absolute_target_db
from spatial_analyzer.validator import valid_t_e0 as _valid_t_e0

MODE_BAND_HZ = (20.0, 200.0)
# Saxx-Phasenvorschlag (optimize_phase_only) ausgesetzt (12.12.2026, Nutzerentscheidung): Das Modell
# "konstante Phasendrehung" ist durch Wohnzimmer-Messungen widerlegt - der Saxx-Regler wirkt
# verzoegerungsaehnlich (Nennphase bei ~125 Hz; Doku-Repo Bassdiagnose 05.12., Phasenmodell 07.12.).
# Aus: kein Vorschlag, kein filter_export_saxx.json. sub_optimizer.py bleibt unveraendert.
SAXX_PHASE_PROPOSAL_ENABLED = False
SAXX_PHASE_SUSPENDED_NOTE = (
    "Saxx-Phasenvorschlag ausgesetzt: Das Modell (konstante Phasendrehung) ist durch Messungen widerlegt, "
    "der Saxx-Phasenregler wirkt verzoegerungsaehnlich. Kein Saxx-Export."
)
REFERENCE_BAND_HZ = (400.0, 2000.0)
# Issue #160: nur dieser Importstatus erlaubt eine Geraetefreigabe.
IMPORT_STATUS_VALID = "GUELTIG"
# Issue #171 (Vorab-Festlegung 18.12.2026): reine Einheiten-/Kalibrierpruefung des absoluten
# Mittelbandpegels (400 Hz - 2 kHz). Raummessungen am Hoerplatz liegen weit innerhalb dieses
# Bereichs; Werte ausserhalb entstehen bei fehlender Mikrofon-/SPL-Kalibrierung, dBFS-Daten oder
# als Ganzzahl eingelesenen WAV-Dateien. Nur Hinweis, sperrt nichts. Relative Auswertungen bleiben
# nur bei gemeinsamem konstantem Versatz beider Kanaele unveraendert: Die Zielkurve beider Kanaele
# nutzt den L-Referenzpegel, ein einseitiger Versatz veraendert den EQ (Gegenprobe Astra, PR #227).
PLAUSIBLE_REFERENCE_LEVEL_DB_SPL = (20.0, 130.0)


@dataclass
class ChannelData:
    position_ids: list[str]
    freq_hz: np.ndarray  # gemeinsames R160-Raster
    spl_db: np.ndarray  # (n_positions, n_freqs)
    # Phasenvertrag (siehe `_unwrap_phase_deg`): falls nicht None, sind die
    # Werte KONTINUIERLICH entpackt (nicht auf [-180, 180] Grad zurueck-
    # gefaltet). Fuer `complex_response.to_complex()` unschaedlich
    # (exp(1j*phase_rad) ist periodisch); ein direkter Vergleich/eine
    # direkte Anzeige von `phase_deg`-Werten muss das beruecksichtigen.
    phase_deg: np.ndarray | None  # (n_positions, n_freqs) oder None


@dataclass
class JointLRData:
    """Gemeinsames L/R-Datenpaket fuer die L+R-Summenanalyse (aktuell:
    Do-No-Harm-Mehrpunktvorschau, siehe `_build_joint_lr_data`).

    Im Unterschied zu zwei unabhaengig per `_interpolate_channel_to_common_
    grid()` aufgebauten `ChannelData`-Objekten (die je Kanal ihr eigenes
    Frequenzraster UND ihre eigene, kanalspezifische Positionsliste haben
    koennen) gilt hier zwingend: `freq_hz` ist fuer L und R IDENTISCH, und
    `position_ids` beschreibt fuer beide Kanaele dieselbe Position in
    derselben Zeile (l_spl_db[i]/l_phase_deg[i] und r_spl_db[i]/
    r_phase_deg[i] gehoeren zur selben Position `position_ids[i]`)."""

    position_ids: list[str]
    freq_hz: np.ndarray
    l_spl_db: np.ndarray
    l_phase_deg: np.ndarray
    r_spl_db: np.ndarray
    r_phase_deg: np.ndarray
    # #175: True, wenn L und R auf dem gemeinsamen nativen REW-Raster liegen
    # (komplexe Summe exakt an den Messpunkten); False = R160-Umrasterung.
    native_grid: bool = False
    fallback_reason: str = ""
    # #175: True, wenn die Summe verlaesslich ist - natives Raster ODER R160 aus
    # dichter Quelle (Energieanteil grober Rohphasenschritte <= MAX_COARSE_PHASE_FRACTION).
    resampling_reliable: bool = True


def _unwrap_phase_deg(phase_deg: Any) -> np.ndarray:
    """Phasenvertrag dieses Moduls: JEDE Phase (Grad) wird VOR einer
    Interpolation auf ein Zielraster per `np.unwrap` entpackt.

    Hintergrund: `interpolate_to_grid()` interpoliert linear im log10(f)-
    Raum - ohne Entpacken wuerde ein echter Sprung wie +179 Grad ->
    (tatsaechlich weiter gedreht) +181 Grad, der als -179 Grad abgelegt ist,
    als rechnerischer Sprung von ~358 Grad interpretiert und faelschlich zu
    einem Interpolationswert nahe 0 Grad fuehren, statt nahe ±180 Grad.

    Das Ergebnis ist danach KONTINUIERLICH (nicht mehr auf [-180, 180] Grad
    zurueckgefaltet) - das ist beabsichtigt und fuer
    `complex_response.to_complex()` unschaedlich, da exp(1j*phase_rad)
    periodisch ist."""
    phase_deg = np.asarray(phase_deg, dtype=np.float64)
    return np.rad2deg(np.unwrap(np.deg2rad(phase_deg)))


def _build_id_index_map(position_ids: list[str]) -> dict[str, int]:
    """Baut eine eindeutige id->Zeilenindex-Abbildung.

    Haertung (Runde A, P0-Datenintegritaet): `position_ids.index(pid)`
    liefert bei doppelten IDs immer nur den ERSTEN Treffer und wuerde einen
    doppelten Messpunkt stillschweigend ignorieren, statt den Fehler
    sichtbar zu machen - insbesondere, wenn `run_pipeline()` ohne
    vorherige `validate_input()`-Pruefung aufgerufen wird. Diese Funktion
    baut die Zuordnung daher explizit auf und bricht fail-closed mit einer
    klaren `ValueError` ab, statt eine doppelte ID stillschweigend zu
    ueberschreiben."""
    index_map: dict[str, int] = {}
    for i, pid in enumerate(position_ids):
        if pid in index_map:
            raise ValueError(
                f"doppelte Positions-ID {pid!r} (Zeilen {index_map[pid]} und {i}) - "
                "IDs muessen je Kanal eindeutig sein (siehe validator.py)"
            )
        index_map[pid] = i
    return index_map


def _interpolate_channel_to_common_grid(
    positions: list[dict[str, Any]], channel_key: str
) -> ChannelData:
    position_ids = [p["id"] for p in positions if channel_key in p]
    raw = [p[channel_key] for p in positions if channel_key in p]
    if not raw:
        raise ValueError(f"Keine Positionen mit Kanal '{channel_key}' gefunden")

    starts = [min(entry["freq_hz"]) for entry in raw]
    ends = [max(entry["freq_hz"]) for entry in raw]
    common_start = max(starts)
    common_end = min(ends)
    target_grid = r160_grid(common_start, common_end)

    spl_matrix = np.empty((len(raw), target_grid.size), dtype=np.float64)
    has_phase = all("phase_deg" in entry for entry in raw)
    phase_matrix = np.empty((len(raw), target_grid.size), dtype=np.float64) if has_phase else None

    for i, entry in enumerate(raw):
        freq = np.asarray(entry["freq_hz"], dtype=np.float64)
        spl = np.asarray(entry["spl_db"], dtype=np.float64)
        spl_matrix[i, :] = interpolate_to_grid(freq, spl, target_grid)
        if phase_matrix is not None:
            phase_unwrapped = _unwrap_phase_deg(entry["phase_deg"])
            phase_matrix[i, :] = interpolate_to_grid(freq, phase_unwrapped, target_grid)

    return ChannelData(
        position_ids=position_ids, freq_hz=target_grid, spl_db=spl_matrix, phase_deg=phase_matrix
    )


# #175: Rohphasenschritte ueber 45 Grad zwischen Nachbarpunkten gelten als grob
# (siehe grid.coarse_phase_energy_fraction). Über 1 % oder unbekannt sperrt SAFE bei Umrasterung (#228).
# Auch bei 0 % koennen ganze Phasenumlaeufe zwischen Stuetzstellen fehlen.
# Der Anteil liefert keinen Freigabenachweis.
MAX_COARSE_PHASE_FRACTION = 0.01
# Ohne Importangabe wird das gelieferte Raster nur bewertet, wenn es dicht ist
# (medianer Punktabstand < 1 Hz, z. B. FFT-Daten); sonst (z. B. alte JSONs mit
# bereits auf R160 verfeinerter Phase) ist die Quelle unbekannt -> unzuverlaessig.
MAX_MEDIAN_STEP_HZ_WITHOUT_SOURCE_INFO = 1.0


def _source_coarse_fraction(entry: dict[str, Any]) -> float:
    """Energieanteil grober Rohphasenschritte eines Eintrags (inf = unbekannt)."""
    if "source_coarse_phase_fraction" in entry:
        frac = entry["source_coarse_phase_fraction"]
        # Nur bei fehlender Angabe darf das gelieferte Raster als Ersatz dienen.
        return float(frac) if valid_coarse_phase_fraction(frac) else float("inf")
    try:
        freq = np.asarray(entry["freq_hz"], dtype=np.float64)
        if freq.size < 2 or not float(np.median(np.diff(freq))) < MAX_MEDIAN_STEP_HZ_WITHOUT_SOURCE_INFO:
            return float("inf")
        return coarse_phase_energy_fraction(
            np.asarray(entry["spl_db"], dtype=np.float64), np.asarray(entry["phase_deg"], dtype=np.float64)
        )
    except (KeyError, TypeError, ValueError):
        return float("inf")


def _common_native_grid(
    entries: list[dict[str, Any]],
) -> tuple[tuple[np.ndarray, np.ndarray, np.ndarray] | None, str]:
    """#175: Liefert ((freq, spl[k], phase[k]), "") aus `native_fr`, wenn ALLE
    Eintraege ein gueltiges natives Raster tragen und dieses fuer alle
    identisch ist; sonst (None, Grund) - dann R160-Umrasterung wie bisher.

    Hintergrund: Betrag und entpackte Phase linear in log f umzurastern ist
    bei Laufzeiten/Reflexionskaemmen oberhalb ~1 kHz still falsch (rohes
    `np.unwrap` mehrdeutig, Kammstruktur zwischen den Punkten verfehlt). An
    den nativen Punkten ist `to_complex` dagegen exakt - die gewickelte
    Rohphase genuegt, exp(1j*phase) ist periodisch.

    Nur log-aequidistante Raster werden akzeptiert: ein lineares REW-Raster
    (`freqStep`) wuerde die ungewichteten Mittel in `validate_no_harm`
    (Kriterien 1 und 3) systematisch HF-lastig machen. Die Endpunkte muessen
    zum umgerasterten Eintrag passen (gleiche Messung)."""
    natives: list[dict[str, Any]] = [nf for e in entries if isinstance(nf := e.get("native_fr"), dict)]
    if not natives or len(natives) != len(entries):
        return None, "natives REW-Raster fehlt"
    try:
        freq = np.asarray(natives[0]["freq_hz"], dtype=np.float64)
        spl = np.array([np.asarray(nf["spl_db"], dtype=np.float64) for nf in natives])
        phase = np.array([np.asarray(nf["phase_deg"], dtype=np.float64) for nf in natives])
        same = all(np.array_equal(np.asarray(nf["freq_hz"], dtype=np.float64), freq) for nf in natives)
        ends_ok = all(
            np.isclose(float(min(e["freq_hz"])), freq[0], rtol=1e-9)
            and np.isclose(float(max(e["freq_hz"])), freq[-1], rtol=1e-9)
            for e in entries
        )
    except (KeyError, TypeError, ValueError, IndexError):
        return None, "natives REW-Raster ungueltig"
    if not same:
        return None, "native REW-Raster der Kanaele/Positionen verschieden"
    if (
        freq.ndim != 1
        or freq.size < 2
        or spl.shape != (len(natives), freq.size)
        or phase.shape != spl.shape
        or not (np.all(np.isfinite(freq)) and np.all(np.isfinite(spl)) and np.all(np.isfinite(phase)))
        or freq[0] <= 0
        or np.any(np.diff(freq) <= 0)
    ):
        return None, "natives REW-Raster ungueltig"
    if not ends_ok:
        return None, "natives REW-Raster passt nicht zum Frequenzgang des Eintrags"
    if not is_log_equidistant(freq):
        return None, "natives REW-Raster nicht logarithmisch (z. B. linear)"
    return (freq, spl, phase), ""


def _build_joint_lr_data(positions: list[dict[str, Any]]) -> JointLRData:
    """Baut fuer die gemeinsame L/R-Summenanalyse (Do-No-Harm-
    Mehrpunktvorschau) ein EINZIGES gemeinsames R160-Frequenzraster und
    eine EINZIGE, fuer beide Kanaele identisch sortierte Positionsliste.

    Haertungshintergrund (Runde A, P0-Datenintegritaet): L und R werden
    fuer Mittelung/EQ-Vorschlaege bewusst UNABHAENGIG je Kanal interpoliert
    (`_interpolate_channel_to_common_grid`) - je nachdem, welche Positionen
    den jeweiligen Kanal ueberhaupt haben, koennen `ChannelData.freq_hz`
    und `ChannelData.position_ids` fuer L und R in Laenge, Reihenfolge und
    Frequenzbereich voneinander abweichen. Eine elementweise Kombination
    (z. B. `l_complex[i] + r_complex[i]`) ueber zwei solche unabhaengigen
    `ChannelData`-Objekte waere dann STILLSCHWEIGEND falsch: Zeile i in L
    muss nicht Zeile i in R entsprechen, und Frequenz j in L muss nicht
    Frequenz j in R entsprechen. Diese Funktion erzwingt stattdessen:

    1) nur Positionen mit vollstaendigem L+R-Paar (Schnittmenge der IDs),
    2) dieselbe (nach ID sortierte) Reihenfolge fuer beide Kanaele
       (`l_ids == r_ids` ist dadurch strukturell garantiert, nicht nur
       gepruefte Annahme),
    3) ein gemeinsames R160-Raster als Schnittmenge der je Kanal gueltigen
       Frequenzbereiche, auf das BEIDE Kanaele interpoliert werden.

    Loest eine `ValueError` aus (statt ein leeres/unvollstaendiges
    Ergebnis stillschweigend zurueckzugeben), wenn kein vollstaendiges
    L+R-Paar existiert, doppelte IDs unter den Paaren auftreten, nicht an
    allen Paaren eine Phase vorliegt, oder kein gemeinsamer Frequenzbereich
    existiert (`r160_grid()`) - der Aufrufer (`run_pipeline`) faengt dies
    ab und vermerkt den Grund als Hinweis statt die Pipeline abzubrechen."""
    paired = [
        p for p in positions
        if isinstance(p.get("l"), dict) and isinstance(p.get("r"), dict)
    ]
    if not paired:
        raise ValueError("keine Position mit vollstaendigem L+R-Paar gefunden")

    ids = [p["id"] for p in paired]
    if len(set(ids)) != len(ids):
        raise ValueError(
            "doppelte Positions-ID unter den vollstaendigen L+R-Paaren - "
            "gemeinsame L/R-Analyse abgebrochen (siehe validator.py)"
        )

    # Dieselbe, nach ID sortierte Reihenfolge fuer L und R statt zwei
    # unabhaengig aufgebauter Listen - garantiert l_ids == r_ids strukturell.
    paired_sorted = sorted(paired, key=lambda p: p["id"])
    sorted_ids = [p["id"] for p in paired_sorted]

    if not all("phase_deg" in p["l"] and "phase_deg" in p["r"] for p in paired_sorted):
        raise ValueError("nicht an allen vollstaendigen L+R-Positionspaaren ist eine Phase vorhanden")

    l_entries = [p["l"] for p in paired_sorted]
    r_entries = [p["r"] for p in paired_sorted]

    native, fallback_reason = _common_native_grid(l_entries + r_entries)
    if native is not None:
        n_freq, n_spl, n_phase = native
        n = len(paired_sorted)
        return JointLRData(
            position_ids=sorted_ids,
            freq_hz=n_freq,
            l_spl_db=n_spl[:n],
            l_phase_deg=n_phase[:n],
            r_spl_db=n_spl[n:],
            r_phase_deg=n_phase[n:],
            native_grid=True,
        )

    starts = [min(e["freq_hz"]) for e in l_entries] + [min(e["freq_hz"]) for e in r_entries]
    ends = [max(e["freq_hz"]) for e in l_entries] + [max(e["freq_hz"]) for e in r_entries]
    common_start = max(starts)
    common_end = min(ends)
    target_grid = r160_grid(common_start, common_end)

    n = len(paired_sorted)
    l_spl = np.empty((n, target_grid.size), dtype=np.float64)
    l_phase = np.empty((n, target_grid.size), dtype=np.float64)
    r_spl = np.empty((n, target_grid.size), dtype=np.float64)
    r_phase = np.empty((n, target_grid.size), dtype=np.float64)

    for i, entry in enumerate(l_entries):
        freq = np.asarray(entry["freq_hz"], dtype=np.float64)
        l_spl[i, :] = interpolate_to_grid(freq, np.asarray(entry["spl_db"], dtype=np.float64), target_grid)
        l_phase[i, :] = interpolate_to_grid(freq, _unwrap_phase_deg(entry["phase_deg"]), target_grid)
    for i, entry in enumerate(r_entries):
        freq = np.asarray(entry["freq_hz"], dtype=np.float64)
        r_spl[i, :] = interpolate_to_grid(freq, np.asarray(entry["spl_db"], dtype=np.float64), target_grid)
        r_phase[i, :] = interpolate_to_grid(freq, _unwrap_phase_deg(entry["phase_deg"]), target_grid)

    return JointLRData(
        position_ids=sorted_ids,
        freq_hz=target_grid,
        l_spl_db=l_spl,
        l_phase_deg=l_phase,
        r_spl_db=r_spl,
        r_phase_deg=r_phase,
        fallback_reason=fallback_reason,
        resampling_reliable=all(
            _source_coarse_fraction(e) <= MAX_COARSE_PHASE_FRACTION for e in l_entries + r_entries
        ),
    )


def _confirm_mode_candidates(
    reference_freq_hz: np.ndarray,
    averaged_spl_db: np.ndarray,
    position_spl_db: np.ndarray,
    room: RoomModel | None,
    reference_ir: dict[str, Any] | None,
) -> list[ModeConfirmation]:
    candidates = find_peak_candidates(reference_freq_hz, averaged_spl_db, band_hz=MODE_BAND_HZ)
    if not candidates:
        return []

    per_position_candidates = [
        find_peak_candidates(reference_freq_hz, position_spl_db[i, :], band_hz=MODE_BAND_HZ)
        for i in range(position_spl_db.shape[0])
    ]
    per_position_freqs = [[c.freq_hz for c in cands] for cands in per_position_candidates]
    chance = chance_presence(per_position_freqs, MODE_BAND_HZ)  # Befund B8

    theoretical = list(room.axial_mode_candidates(max_order=2).values()) if room else []

    confirmations: list[ModeConfirmation] = []
    for cand in candidates:
        # Befund #49 (09.12.2026): je Position hoechstens EIN Eintrag (der naechste
        # Peak), Nenner = Zahl aller Positionen. Vorher wurde die flache Liste aller
        # Peaks uebergeben: ein Peak an nur einer Position konnte 100 % ergeben, und
        # mehrere Moden an allen Positionen verduennten sich gegenseitig.
        nearest_per_position = [
            min(freqs, key=lambda f: abs(f - cand.freq_hz)) for freqs in per_position_freqs if freqs
        ]
        classification = classify_bass_dip(
            cand.freq_hz, nearest_per_position, theoretical, n_positions=len(per_position_freqs),
            chance_presence_fraction=chance,
        )

        decay_confirmed: bool | None = None
        if reference_ir is not None:
            ir_samples = np.asarray(reference_ir["samples"], dtype=np.float64)
            dt = float(reference_ir["sample_interval_s"])
            try:
                decay_s = validated_decay_time(ir_samples, dt, cand.freq_hz)
                decay_eval = evaluate_decay_against_threshold(decay_s, cand.freq_hz)
                decay_confirmed = decay_eval.exceeds_perceptual_threshold
            except ValueError:
                decay_confirmed = None

        confirmations.append(
            ModeConfirmation(
                freq_hz=cand.freq_hz,
                classification=classification,
                decay_confirmed=decay_confirmed,
                q_factor=cand.q_factor,
            )
        )
    return confirmations


def _collect_measurement_notes(positions: list[dict[str, Any]]) -> list[MeasurementNote]:
    """Liest das optionale `notes`-Feld pro Position und pro Kanal
    (`l`/`r`/`sub`) aus der Eingabe-JSON ein - der vom Nutzer in REW
    hinterlegte Klartext (z. B. DSP-Einstellungen, siehe
    docs/REW_NOTES_TEMPLATE.md). Strikt getrennt von den intern von der
    Pipeline erzeugten System-/Warnhinweisen (siehe `notes`-Liste in
    `run_pipeline`).

    Abwaertskompatibel: fehlt `notes` (Position oder Kanal), wird dafuer
    kein Eintrag erzeugt - bestehende Eingabedateien ohne dieses Feld
    funktionieren unveraendert weiter.
    """
    collected: list[MeasurementNote] = []
    for position in positions:
        position_id = str(position.get("id", "?"))

        position_note = position.get("notes")
        if isinstance(position_note, str) and position_note.strip():
            collected.append(
                MeasurementNote(position_id=position_id, channel=None, text=position_note.strip())
            )

        for channel_key in ("l", "r", "sub", "lr"):
            channel = position.get(channel_key)
            if not isinstance(channel, dict):
                continue
            channel_note = channel.get("notes")
            if isinstance(channel_note, str) and channel_note.strip():
                collected.append(
                    MeasurementNote(
                        position_id=position_id, channel=channel_key, text=channel_note.strip()
                    )
                )
    return collected


# Rev. 49 (raum_akustik.md 16.5): Kontrollband der Summenpruefung B_LR gegen B_L + B_R.
LR_CHECK_BAND_HZ = (30.0, 150.0)


def _absolute_level_notes(levels_db: dict[str, float]) -> list[str]:
    """Issue #171: Hinweis, wenn der absolute Mittelbandpegel ausserhalb des plausiblen
    Bereichs liegt (z. B. 285 dB bei unkalibrierter WAV). Sperrt nichts."""
    lo, hi = PLAUSIBLE_REFERENCE_LEVEL_DB_SPL
    implausible = {
        ch: lvl for ch, lvl in levels_db.items() if not (np.isfinite(lvl) and lo <= lvl <= hi)
    }
    if not implausible:
        return []
    values = ", ".join(f"{ch} {lvl:.1f} dB" for ch, lvl in implausible.items())
    text = (
        f"Absolutpegel unplausibel ({values}; erwartet {lo:g}-{hi:g} dB SPL im Band "
        f"{REFERENCE_BAND_HZ[0]:g}-{REFERENCE_BAND_HZ[1]:g} Hz): Messkette vermutlich unkalibriert "
        "oder falsche Einheit (dBFS, Rohwerte). Absolute Pegelangaben im Bericht nicht verwenden. "
    )
    finite = [v for v in levels_db.values() if np.isfinite(v)]
    diff = f" (L-R {levels_db['L'] - levels_db['R']:+.1f} dB)" if len(finite) == 2 and set(levels_db) == {"L", "R"} else ""
    if len(implausible) < len(levels_db):
        text += (
            f"Nur {', '.join(implausible)} betroffen{diff}: Kanalabgleich pruefen. Die Zielkurve beider "
            "Kanaele nutzt den L-Referenzpegel, ein einseitiger Versatz veraendert die EQ-Vorschlaege."
        )
    else:
        text += (
            f"Relative Auswertungen bleiben nur bei gemeinsamem konstantem Versatz beider Kanaele "
            f"unveraendert{diff}; bei ungleichem Versatz Kanalabgleich pruefen."
        )
    return [text]


def _lr_verdict(max_abs_diff_db: float, t_e0_db: Any) -> tuple[str, str]:
    """Urteil nach Rev. 49: max |B_LR - (B_L+B_R)| im Band <= T_E0. Ohne gueltiges T_E0
    kein Urteil (auch, wenn der Validator umgangen wurde)."""
    if t_e0_db is None:
        return "OFFEN", "T_E0 (Wiederholstreuung) nicht angegeben - kein Urteil"
    if not _valid_t_e0(t_e0_db):
        return "OFFEN", f"T_E0 ungueltig ({t_e0_db!r}) - kein Urteil"
    if np.isfinite(max_abs_diff_db) and max_abs_diff_db <= t_e0_db:
        return "BESTANDEN", f"max. |Differenz| {max_abs_diff_db:.2f} dB <= T_E0 {t_e0_db:.2f} dB"
    return (
        "NICHT_BESTANDEN",
        f"max. |Differenz| {max_abs_diff_db:.2f} dB > T_E0 {t_e0_db:.2f} dB - L+R NICHT BEWERTBAR",
    )


def _lr_sum_consistency(
    positions: list[dict[str, Any]], t_e0_db: float | None = None, gate: Any = None
) -> dict[str, Any] | None:
    """Dritte Pruefebene: reale L+R-Summenmessung an `sofa_mitte` gegen die
    phasenrichtige komplexe Summe aus L und R (lr_sum.py). Verglichen wird der
    Betrag (dB) der Vorhersage mit dem Betrag von B_LR; die Phase von B_LR geht
    nicht ein. Das genuegt fuer K3 (bewertet Betraege); eine reine Gesamtlaufzeit
    von B_LR waere fuer die Wiedergabe ohne Belang. Volle Abdeckung des Bands
    30-150 Hz und kein NaN im Band sind Pflicht, sonst ValueError (UEBERSPRUNGEN).
    Gibt None zurueck,
    wenn keine `lr`-Messung an sofa_mitte vorliegt (abwaertskompatibel);
    wirft `ValueError`, wenn sie vorliegt, aber nicht auswertbar ist (z. B.
    keine Phase an L/R, kein gemeinsamer Frequenzbereich, Band ausserhalb).
    L, R und lr werden auf EIN gemeinsames R160-Raster (Schnittmenge der
    Frequenzbereiche) interpoliert; Phase vorher entpackt."""
    ref = next((p for p in positions if p.get("id") == "sofa_mitte"), None)
    if ref is None or not isinstance(ref.get("lr"), dict):
        return None
    l_entry, r_entry, lr_entry = ref.get("l"), ref.get("r"), ref["lr"]
    if not (isinstance(l_entry, dict) and isinstance(r_entry, dict)):
        raise ValueError("sofa_mitte hat lr, aber keine vollstaendigen L/R-Daten")
    if "phase_deg" not in l_entry or "phase_deg" not in r_entry:
        raise ValueError("fuer die komplexe Vorhersage fehlt die Phase an sofa_mitte L oder R")

    entries = (l_entry, r_entry, lr_entry)
    grid = r160_grid(
        max(min(e["freq_hz"]) for e in entries), min(max(e["freq_hz"]) for e in entries)
    )

    def on_grid(entry: dict[str, Any], key: str, unwrap: bool = False) -> np.ndarray:
        values = _unwrap_phase_deg(entry[key]) if unwrap else np.asarray(entry[key], dtype=np.float64)
        return interpolate_to_grid(np.asarray(entry["freq_hz"], dtype=np.float64), values, grid)

    predicted = predict_complex_sum(
        on_grid(l_entry, "spl_db"), on_grid(l_entry, "phase_deg", True),
        on_grid(r_entry, "spl_db"), on_grid(r_entry, "phase_deg", True),
    )
    if grid[0] > LR_CHECK_BAND_HZ[0] * 1.001 or grid[-1] < LR_CHECK_BAND_HZ[1] * 0.999:
        raise ValueError(
            f"gemeinsamer Frequenzbereich {grid[0]:.1f}-{grid[-1]:.1f} Hz deckt das Pruefband "
            f"{LR_CHECK_BAND_HZ[0]:.0f}-{LR_CHECK_BAND_HZ[1]:.0f} Hz nicht ab"
        )
    cmp = compare_predicted_vs_measured(grid, predicted, on_grid(lr_entry, "spl_db"), band_hz=LR_CHECK_BAND_HZ)
    band_mask = (grid >= cmp.band_hz[0]) & (grid <= cmp.band_hz[1])
    band_diff = cmp.diff_db[band_mask]
    if not np.all(np.isfinite(band_diff)):
        raise ValueError("Luecke (NaN/Inf) in Vorhersage oder B_LR im Pruefband")
    max_abs = float(np.max(np.abs(band_diff)))
    if not isinstance(gate, dict):
        status, reason = "OFFEN", "kein Zustandsnachweis (Eingabe nicht aus import-rew --aba-zustand B) - kein Urteil"
    else:
        status, reason = _lr_verdict(max_abs, t_e0_db)
    return {
        "status": status,
        "grund": reason,
        "band_hz": list(cmp.band_hz),
        "n_points": int(np.count_nonzero(band_mask)),
        "rmse_db": cmp.rmse_db,
        "max_abs_diff_db": max_abs,
        "t_e0_db": t_e0_db,
        "zustandsnachweis": gate if isinstance(gate, dict) else None,
        "meaning": "Summenpruefung Rev. 49: Vorhersage (L+R komplex) minus Messung B_LR",
    }


def _finite_mean_or_none(values: Any) -> float | None:
    """Mittelwert der endlichen Werte; `None`, wenn es keine gibt (z. B. nur
    eine Messposition: Streuung undefiniert). Verhindert `NaN` in report.json,
    das kein gueltiges JSON ist."""
    arr = np.asarray(values, dtype=float)
    finite = arr[np.isfinite(arr)]
    return float(finite.mean()) if finite.size else None


def run_pipeline(input_path: str | Path, output_dir: str | Path) -> Report:
    data = json.loads(Path(input_path).read_text(encoding="utf-8"))
    from spatial_analyzer.validator import validate_input

    errors = [str(issue) for issue in validate_input(data) if issue.severity == "error"]
    if errors:
        raise ValueError("Ungueltige Eingabedatei: " + "; ".join(errors))
    positions = data["positions"]

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    room = None
    room_dims = data.get("room_dimensions_m")
    if room_dims:
        room = RoomModel(length_m=room_dims[0], width_m=room_dims[1], height_m=room_dims[2])

    notes: list[str] = []
    source = data.get("provenance")
    calibration = source.get("mic_calibration") if isinstance(source, dict) else None
    if calibration is not None:
        mic.validate(calibration)
        notes.append(f"Mikrofonausrichtung {calibration['orientation_deg']}°")
        if calibration["mode"] == "uncalibrated":
            notes.append(mic.LIMITS)
    if room is None:
        # Befund #36: ohne Raummasse keine Zuordnung zu berechneten Raummoden.
        notes.append(
            "Eingeschraenkte Analyse: keine Raummasse angegeben - Resonanzen werden nicht "
            "berechneten Raummoden zugeordnet."
        )
    measurement_notes = _collect_measurement_notes(positions)

    l_data = _interpolate_channel_to_common_grid(positions, "l")
    r_data = _interpolate_channel_to_common_grid(positions, "r")

    averaged_l = average_variant_b(l_data.spl_db, l_data.freq_hz, align_band_hz=REFERENCE_BAND_HZ)
    averaged_r = average_variant_b(r_data.spl_db, r_data.freq_hz, align_band_hz=REFERENCE_BAND_HZ)
    spread_l = spread_metrics(l_data.spl_db)
    spread_r = spread_metrics(r_data.spl_db)

    ref_band_mask_l = (l_data.freq_hz >= REFERENCE_BAND_HZ[0]) & (l_data.freq_hz <= REFERENCE_BAND_HZ[1])
    reference_level_db = float(energetic_mean_db(averaged_l[np.newaxis, ref_band_mask_l], axis=1)[0])
    ref_band_mask_r = (r_data.freq_hz >= REFERENCE_BAND_HZ[0]) & (r_data.freq_hz <= REFERENCE_BAND_HZ[1])
    reference_level_r_db = float(energetic_mean_db(averaged_r[np.newaxis, ref_band_mask_r], axis=1)[0])
    absolute_level_notes = _absolute_level_notes({"L": reference_level_db, "R": reference_level_r_db})
    notes.extend(absolute_level_notes)
    target_config = TargetCurveConfig()
    target_l = absolute_target_db(l_data.freq_hz, reference_level_db, target_config)
    target_r = absolute_target_db(r_data.freq_hz, reference_level_db, target_config)

    reference_position = next(
        (p for p in positions if p.get("id") == "sofa_mitte"), positions[0]
    )
    if reference_position.get("id") != "sofa_mitte":
        notes.append(
            f"Keine Position mit id='sofa_mitte' gefunden - '{reference_position.get('id')}' "
            "als Referenz fuer die Abklinganalyse verwendet."
        )
    reference_ir_l = reference_position.get("l", {}).get("impulse_response")
    reference_ir_r = reference_position.get("r", {}).get("impulse_response")
    missing_ir_channels = [
        channel.upper()
        for channel, reference_ir in (("l", reference_ir_l), ("r", reference_ir_r))
        if reference_ir is None
    ]
    if missing_ir_channels:
        notes.append(
            "Keine Referenz-Impulsantwort vorhanden fuer Kanal/Kanaele "
            f"{', '.join(missing_ir_channels)}; Abklinganalyse fuer diese Kanaele uebersprungen."
        )
    confirmations_l = _confirm_mode_candidates(
        l_data.freq_hz, averaged_l, l_data.spl_db, room, reference_ir_l
    )
    confirmations_r = _confirm_mode_candidates(
        r_data.freq_hz, averaged_r, r_data.spl_db, room, reference_ir_r
    )
    inconsistent_freqs_l = [c.freq_hz for c in confirmations_l if c.classification == SPATIALLY_INCONSISTENT]
    inconsistent_freqs_r = [c.freq_hz for c in confirmations_r if c.classification == SPATIALLY_INCONSISTENT]

    # Entscheidung A (10.12.2026, #144): Modenband nur als Diagnose; Cuts nur, wenn
    # BASS_MODE_EQ_ENABLED (Standard aus). Breitbandkorrektur und Gate unveraendert.
    bass_findings_l = describe_mode_findings(l_data.freq_hz, averaged_l, target_l, confirmations_l)
    bass_findings_r = describe_mode_findings(r_data.freq_hz, averaged_r, target_r, confirmations_r)
    # #155: nur Kennzeichnung, Befunde bleiben unveraendert.
    coverage_l = spatial_coverage.coverage(l_data.position_ids, positions)
    coverage_r = spatial_coverage.coverage(r_data.position_ids, positions)
    bass_findings_l = [
        dataclasses.replace(f, abdeckung=spatial_coverage.finding_status(f.freq_hz, coverage_l)) for f in bass_findings_l
    ]
    bass_findings_r = [
        dataclasses.replace(f, abdeckung=spatial_coverage.finding_status(f.freq_hz, coverage_r)) for f in bass_findings_r
    ]
    n_unter = sum(f.abdeckung == spatial_coverage.STATUS_UNTER for f in bass_findings_l + bass_findings_r)
    if n_unter:
        notes.append(
            f"Raeumliche Abdeckung (#155): {n_unter} Bassbefund(e) unter der Grenzfrequenz der "
            "Positionsausdehnung - raumweite Aussage dort nicht belegt."
        )
    elif coverage_l["status"] == spatial_coverage.STATUS_NICHT_PRUEFBAR:
        notes.append("Raeumliche Abdeckung (#155) nicht pruefbar: keine Koordinaten (position_m) angegeben.")
    if BASS_MODE_EQ_ENABLED:
        eq_proposals_l = propose_mode_cuts(l_data.freq_hz, averaged_l, target_l, confirmations_l)
        eq_proposals_r = propose_mode_cuts(r_data.freq_hz, averaged_r, target_r, confirmations_r)
    else:
        eq_proposals_l, eq_proposals_r = [], []
        notes.append(
            "Bass-EQ ausgesetzt (Entscheidung A, #144): Modenband-Befunde stehen als Diagnose "
            "unter diagnose_bass, nicht als Filtervorschlag."
        )
    # Issue #157: Breitbandvorschlag aus dem Konsens aller (pegelangeglichenen) Positionen statt
    # aus dem ungeglaetteten Mittel.
    eq_proposals_l += propose_consensus_broadband_correction(
        l_data.freq_hz, align_spl(l_data.spl_db, l_data.freq_hz, REFERENCE_BAND_HZ), target_l,
        excluded_freqs_hz=inconsistent_freqs_l,
    )
    eq_proposals_r += propose_consensus_broadband_correction(
        r_data.freq_hz, align_spl(r_data.spl_db, r_data.freq_hz, REFERENCE_BAND_HZ), target_r,
        excluded_freqs_hz=inconsistent_freqs_r,
    )

    filters_l = [p.filter for p in eq_proposals_l]
    filters_r = [p.filter for p in eq_proposals_r]

    # Haertung (Runde A, P0-Datenintegritaet): die Do-No-Harm-Mehrpunkt-
    # vorschau braucht L und R auf EINEM gemeinsamen Frequenzraster und in
    # identischer Positionsreihenfolge (siehe `_build_joint_lr_data`) - die
    # vormals hier verwendeten `l_data`/`r_data` sind je Kanal unabhaengig
    # aufgebaut und duerfen dafuer NICHT direkt kombiniert werden.
    positions_gate: list[str] = []
    try:
        joint_lr = _build_joint_lr_data(positions)
    except ValueError as exc:
        do_no_harm = inconclusive_result(str(exc))
        notes.append(f"Do-No-Harm-Check uebersprungen: {exc} - Exporte UNGEPRUEFT / NICHT FREIGEGEBEN.")
    else:
        positions_gate = joint_lr.position_ids
        if not joint_lr.resampling_reliable:
            notes.append(
                "Do-No-Harm: L+R-Summe aus auf R160 umgerasterten Kanaelen mit zu grobem oder "
                "unbekanntem Quellraster (Energieanteil der Rohphasenschritte > 45 Grad "
                f"unbekannt oder ueber {MAX_COARSE_PHASE_FRACTION:.0%}; "
                f"{joint_lr.fallback_reason or 'natives REW-Raster nicht verwendbar'}) - "
                "oberhalb ~1 kHz rechnerisch ungesichert (#175)."
            )
        l_complex = to_complex(joint_lr.l_spl_db, joint_lr.l_phase_deg)
        r_complex = to_complex(joint_lr.r_spl_db, joint_lr.r_phase_deg)
        do_no_harm = validate_no_harm(
            joint_lr.freq_hz, joint_lr.position_ids, l_complex, r_complex, filters_l, filters_r,
            target_db=absolute_target_db(joint_lr.freq_hz, reference_level_db, target_config),
        )
        if do_no_harm.status is NoHarmStatus.SAFE and not joint_lr.resampling_reliable:
            # Befund G1 (Freigabepruefung 17.12.2026, Entscheidung Projektleiter 18.12.2026):
            # Eine SAFE-Vorhersage aus einer L+R-Summe mit unzuverlaessiger oder unbekannter
            # Phasenabtastung ist kein Freigabenachweis (fail-closed). Diagnose bleibt erhalten.
            notes.append(
                f"Do-No-Harm-Vorhersage SAFE, aber NICHT FREIGEGEBEN: {do_no_harm.reason}; "
                "Phasenabtastung der L+R-Summe unzuverlaessig oder unbekannt (siehe Rasterhinweis, G1)."
            )
            do_no_harm = inconclusive_result(
                "Do-No-Harm-Vorhersage SAFE, aber Phasenabtastung der L+R-Summe unzuverlaessig "
                "oder unbekannt (#175); Freigabe nur mit belegter Quellaufloesung",
                do_no_harm.n_positions,
            )
        elif do_no_harm.status is NoHarmStatus.SAFE:
            notes.append(f"Do-No-Harm-Check bestanden (SAFE): {do_no_harm.reason}.")
        elif do_no_harm.status is NoHarmStatus.UNSAFE:
            notes.append(
                f"Do-No-Harm-Check: UNSAFE - {do_no_harm.reason} - Exporte sind als "
                "NICHT FREIGEGEBEN gekennzeichnet, vor Anwendung pruefen."
            )
        else:
            notes.append(
                f"Do-No-Harm-Check INCONCLUSIVE - {do_no_harm.reason} - Exporte sind als "
                "UNGEPRUEFT / NICHT FREIGEGEBEN gekennzeichnet."
            )

    lr_sum_check = None
    gate = data.get("lr_check_gate")
    try:
        if isinstance(gate, dict) and gate.get("zulaessig") is not True:
            # #147: Zustand von B_L/B_R/B_LR nicht belegt -> nur L+R gesperrt, L/R bleiben nutzbar.
            raise ValueError("Zustandsnachweis fehlt: " + "; ".join(map(str, gate.get("gruende") or ["unbekannt"])))
        lr_sum_check = _lr_sum_consistency(positions, data.get("lr_check_t_e0_db"), gate)
    except ValueError as exc:
        notes.append(f"L+R-Summen-Konsistenzpruefung uebersprungen: {exc}.")
        # Rev. 49: fehlt der Nachweis (z. B. Phase ohne Timing-Freigabe), ist L+R nicht bewertbar.
        lr_sum_check = {
            "status": "UEBERSPRUNGEN",
            "grund": f"{exc} - L+R NICHT BEWERTBAR",
            "zustandsnachweis": gate if isinstance(gate, dict) else None,
        }

    # #229: Verwendete Positionen je Kanal mit den geprueften Paaren abgleichen.
    unmatched = sorted({pos["id"] for pos in positions} - set(positions_gate))
    position_reason = ""
    if unmatched:
        position_reason = "Positionen ohne geprueftes L/R-Paar: " + ", ".join(unmatched)
        notes.append(position_reason)

    # Freigabebindung an den Importnachweis (Issue #160): Eine Freigabe zur Anwendung am
    # Geraet setzt einen gueltigen Import voraus (provenance.import_status == "GUELTIG").
    # Eingeschraenkte Importe und Eingaben ohne Nachweis bleiben fuer Diagnose und Bericht
    # nutzbar, werden aber nicht freigegeben (fail-closed). Grenze: Der Status ist eine
    # Angabe der Eingabedatei, kein kryptographischer Nachweis.
    if do_no_harm.status is NoHarmStatus.SAFE:
        provenance_in = data.get("provenance")
        import_status = provenance_in.get("import_status") if isinstance(provenance_in, dict) else None
        reasons = [position_reason] if position_reason else []
        if lr_sum_check and lr_sum_check["status"] == "NICHT_BESTANDEN":
            reasons.append("L+R-Summenpruefung NICHT_BESTANDEN (#230)")
        if import_status != IMPORT_STATUS_VALID:
            reasons.append(
                f"kein gueltiger Importnachweis (import_status "
                f"{import_status or 'fehlt'}); Freigabe nur bei {IMPORT_STATUS_VALID}",
            )
        # #122: Nur eine vollstaendige, widerspruchsfreie Herkunftsangabe
        # kann die Vorhersage zur Anwendung freigeben, auch bei native_fr.
        prov = provenance_in if isinstance(provenance_in, dict) else {}
        timing = prov.get("timing_qc")
        if not isinstance(timing, dict) or timing.get("status") != "OK":
            reasons.append("timing_qc.status nicht OK")
        if prov.get("phase_imported") is not True:
            reasons.append("phase_imported nicht belegt")
        expected = {(pos["id"], ch) for pos in positions for ch in ("l", "r", "sub", "lr") if ch in pos}
        rows = prov.get("measurements")
        if not isinstance(rows, list) or len(rows) != len(expected) or any(
            not isinstance(row, dict) or row.get("import_status") != IMPORT_STATUS_VALID
            or not isinstance(row.get("position_id"), str) or not isinstance(row.get("channel"), str)
            for row in rows
        ) or {(row["position_id"], row["channel"]) for row in rows} != expected:
            reasons.append("Importnachweis je Messung fehlt oder widerspricht den Eingangsdaten")
        if reasons:
            do_no_harm = inconclusive_result(
                "Do-No-Harm-Pruefung SAFE, aber " + "; ".join(reasons), do_no_harm.n_positions,
            )
            # Issue #164: die SAFE-Notiz des Gates darf nicht ohne Sperrvermerk stehen bleiben.
            notes[:] = [n for n in notes if not n.startswith("Do-No-Harm-Check bestanden (SAFE)")]
            notes.append(f"Do-No-Harm-Vorhersage SAFE, aber NICHT FREIGEGEBEN: {do_no_harm.reason}.")

    sub_phase_reliable = None
    sub_result = None
    sub_result_saxx = None
    has_sub_everywhere = all(p.get("sub") for p in positions)
    if has_sub_everywhere and l_data.phase_deg is not None and r_data.phase_deg is not None:
        try:
            sub_data = _interpolate_channel_to_common_grid(positions, "sub")
        except ValueError as exc:
            notes.append(f"Subwoofer-Optimierung uebersprungen: {exc}")
            sub_data = None

        if sub_data is not None and sub_data.phase_deg is not None:
            # Die Sub-Messungen haben i.A. ein anderes Frequenzraster als
            # L/R (siehe grid.py) - L+R wird deshalb pro Position auf das
            # Sub-Raster interpoliert, nicht umgekehrt, da der Uebergangs-
            # bereich (50-120 Hz, siehe sub_optimizer.py) massgeblich ist.
            #
            # Haertung (Runde A, P0-Datenintegritaet): explizite, eindeutige
            # id->Zeilenindex-Abbildungen statt `position_ids.index(pid)` -
            # ein `.index()`-Aufruf liefert bei doppelten IDs immer nur den
            # ERSTEN Treffer und wuerde das stillschweigend falsch machen.
            h_lr_rows = []
            h_sub_rows = []
            usable = True
            try:
                l_index_map = _build_id_index_map(l_data.position_ids)
                r_index_map = _build_id_index_map(r_data.position_ids)
                sub_index_map = _build_id_index_map(sub_data.position_ids)
            except ValueError as exc:
                notes.append(f"Subwoofer-Optimierung uebersprungen: {exc}.")
                l_index_map, r_index_map, sub_index_map = {}, {}, {}
                usable = False

            for pid in sub_data.position_ids if usable else []:
                if pid not in l_index_map or pid not in r_index_map:
                    notes.append(
                        f"Position '{pid}' hat Sub-, aber keine vollstaendigen L/R-Daten - "
                        "Subwoofer-Optimierung uebersprungen."
                    )
                    usable = False
                    break
                li = l_index_map[pid]
                ri = r_index_map[pid]
                l_spl_i = interpolate_to_grid(l_data.freq_hz, l_data.spl_db[li, :], sub_data.freq_hz)
                l_phase_i = interpolate_to_grid(l_data.freq_hz, l_data.phase_deg[li, :], sub_data.freq_hz)
                r_spl_i = interpolate_to_grid(r_data.freq_hz, r_data.spl_db[ri, :], sub_data.freq_hz)
                r_phase_i = interpolate_to_grid(r_data.freq_hz, r_data.phase_deg[ri, :], sub_data.freq_hz)
                h_lr_rows.append(to_complex(l_spl_i, l_phase_i) + to_complex(r_spl_i, r_phase_i))
                si = sub_index_map[pid]
                h_sub_rows.append(to_complex(sub_data.spl_db[si, :], sub_data.phase_deg[si, :]))

            if usable:
                h_lr = np.vstack(h_lr_rows)
                h_sub = np.vstack(h_sub_rows)
                target_sum = absolute_target_db(sub_data.freq_hz, reference_level_db, target_config)
                try:
                    sub_result = optimize_sub(sub_data.freq_hz, h_lr, h_sub, target_sum)
                except ValueError as exc:
                    notes.append(f"Subwoofer-Optimierung uebersprungen: {exc}")
                if sub_result is not None:
                    notes.extend(delay_range_notes(
                        check_delay_range(sub_data.freq_hz, h_lr, h_sub, target_sum, sub_result)))
                # #231: Der Sub-Pfad interpoliert alle drei Quellen, auch bei nativem L/R-Gate.
                sub_phase_reliable = all(
                    _source_coarse_fraction(pos[ch]) <= MAX_COARSE_PHASE_FRACTION
                    for pos in positions for ch in ("l", "r", "sub")
                )
                if not sub_phase_reliable:
                    notes.append(
                        "Sub-Kandidat nicht belastbar: Anteil grober Phasenschritte bei L/R/Sub "
                        "ueber 1 % oder unbekannt. Kein Sub-Export. Ganze Umdrehungen (360 Grad) "
                        "bleiben am groben Raster unsichtbar und brauchen einen unabhaengigen Zeitbezug."
                    )
                if not SAXX_PHASE_PROPOSAL_ENABLED:
                    notes.append(SAXX_PHASE_SUSPENDED_NOTE)
                elif sub_phase_reliable:
                    try:
                        sub_result_saxx = optimize_phase_only(sub_data.freq_hz, h_lr, h_sub, target_sum)
                    except ValueError as exc:
                        notes.append(f"Saxx-Phasenoptimierung uebersprungen: {exc}")
                if sub_result_saxx is not None:
                    notes.append(
                        "Saxx-Vorschlag ohne Delay (Phase in 45-Grad-Stufen): "
                        f"Phase {sub_result_saxx.best_polarity_deg:.0f} Grad, "
                        f"Sub-Pegel {sub_result_saxx.best_gain_db:+.1f} dB relativ. Modell: konstante "
                        "Phasendrehung; Vorzeichen der Saxx-Phase nicht hardwarevalidiert "
                        "(45/315, 90/270, 135/225 Grad ggf. vertauscht)."
                    )
    else:
        notes.append("Keine vollstaendigen Sub-Messungen fuer alle Positionen - Optimierung uebersprungen.")

    filter_exports = _build_filter_exports(
        Path(input_path), do_no_harm, eq_proposals_l, eq_proposals_r, sub_result_saxx, notes,
        suppressed_bass=any(f.meets_cut_rules for f in bass_findings_l + bass_findings_r),
    )

    # #92: nur Diagnose. Referenz-IR pro Kanal einmal einlesen.
    decay_fits = {}
    for ch, ir, findings in (("l", reference_ir_l, bass_findings_l), ("r", reference_ir_r, bass_findings_r)):
        if ir is not None and findings:
            samples = np.asarray(ir["samples"], dtype=np.float64)
            dt = float(ir["sample_interval_s"])
            decay_fits[ch] = {f.freq_hz: fit_start_sensitivity(samples, dt, f.freq_hz) for f in findings}

    report = Report(
        generated_at=datetime.now(timezone.utc).isoformat(),
        room_dimensions_m=tuple(room_dims) if room_dims else None,
        measurement_summary={
            # #171: Mittelbandpegel je Kanal und Plausibilitaetshinweis direkt bei den Messwerten.
            "absolutpegel_mittelband_db": {"L": reference_level_db, "R": reference_level_r_db},
            "absolutpegel_hinweis": absolute_level_notes[0] if absolute_level_notes else None,
            "l_reference_level_db_400_2000hz": reference_level_db,
            "l_averaged_spl_db_at_1khz": float(
                np.interp(1000.0, l_data.freq_hz, averaged_l)
            ),
            "positions_eq_l": l_data.position_ids,
            "positions_eq_r": r_data.position_ids,
            "positions_gate": positions_gate,
            "n_positions_l": len(l_data.position_ids),
            "n_positions_r": len(r_data.position_ids),
            "l_spread_db_mean": _finite_mean_or_none(spread_l.std_db),
            "r_spread_db_mean": _finite_mean_or_none(spread_r.std_db),
        },
        mode_confirmations=confirmations_l,
        mode_confirmations_l=confirmations_l,
        mode_confirmations_r=confirmations_r,
        bass_eq_suspended=not BASS_MODE_EQ_ENABLED,
        decay_reference_id=reference_position["id"],
        decay_fits=decay_fits,
        axial_diagnosis=diagnose_axial(positions, room, data.get("axial_geometry"), MODE_BAND_HZ),
        bass_findings_l=bass_findings_l,
        bass_findings_r=bass_findings_r,
        spatial_coverage={"l": coverage_l, "r": coverage_r, "hinweis": spatial_coverage.HINWEIS},
        sub_optimizer_result=sub_result,
        sub_phase_reliable=sub_phase_reliable,
        eq_proposals_l=eq_proposals_l,
        eq_proposals_r=eq_proposals_r,
        measurement_notes=measurement_notes,
        notes=notes,
        do_no_harm=do_no_harm,
        lr_sum_check=lr_sum_check,
        provenance={
            **analyzer_build_info(),
            "input_file": Path(input_path).name,
            "input_sha256": file_sha256(input_path),
            "input_provenance": data.get("provenance"),
        },
    )

    # Issue #162: Vor dem ersten Schreibvorgang die freigabetragenden Exporte des Vorlaufs
    # entfernen. Bricht dieser Lauf danach ab, liegt nie ein neuer Bericht neben einer alten,
    # wirksam ladbaren Freigabe (Mischzustand); vorher liegen nur unveraenderte Vorlauf-Dateien.
    for filename in (*_FILTER_EXPORT_FILES, "kefplayer_profile.json", "rew_eq_L.txt", "rew_eq_R.txt", RUN_FILES_NAME):
        (output_dir / filename).unlink(missing_ok=True)
        _pending(output_dir, filename).unlink(missing_ok=True)
    report.write_json(output_dir / "report.json")
    report.write_html(output_dir / "report.html")
    write_frequency_table_csv(
        output_dir / "frequency_table_l.csv",
        l_data.freq_hz,
        {"averaged_spl_db": averaged_l, "target_db": target_l, "spread_std_db": spread_l.std_db},
    )
    write_frequency_table_csv(
        output_dir / "frequency_table_r.csv",
        r_data.freq_hz,
        {"averaged_spl_db": averaged_r, "target_db": target_r, "spread_std_db": spread_r.std_db},
    )
    # Nur SAFE ist freigegeben; UNSAFE/INCONCLUSIVE werden in Profilname,
    # REW-Kommentar und Begleitdatei deutlich als NICHT FREIGEGEBEN markiert.
    if do_no_harm.is_released:
        profile_name, rew_header = "spatial_analyzer", None
    else:
        label = (
            "UNSAFE - NICHT FREIGEGEBEN"
            if do_no_harm.status is NoHarmStatus.UNSAFE
            else "UNGEPRUEFT - NICHT FREIGEGEBEN"
        )
        profile_name = f"spatial_analyzer [{label}]"
        rew_header = f"{label}\nDo-No-Harm-Status: {do_no_harm.status.value}\n{do_no_harm.reason}"
        atomic_write_text(
            output_dir / "NICHT_FREIGEGEBEN.txt",
            f"{label}\n\nDo-No-Harm-Status: {do_no_harm.status.value}\nGrund: {do_no_harm.reason}\n\n"
            "Die Exportdateien kefplayer_profile.json, rew_eq_L.txt und rew_eq_R.txt in diesem "
            "Ordner duerfen nicht ungeprueft angewendet werden. Das Profil traegt ein Sperrfeld "
            "(KEFplayer laedt es nicht), die REW-Filterzeilen stehen auf OFF.\n",
        )
    # Issue #158: nicht freigegeben = nicht wirksam ladbar (Sperrfeld im Profil,
    # REW-Filterzeilen OFF), nicht nur beschriftet. Freigegebene Dateien unveraendert.
    # Issue #162: zweiphasig. Die Verbraucherdateien entstehen zuerst unter
    # "<name>.pending" (kein Verbraucher laedt sie), dann wird run_files.json mit den
    # Hashes der Endfassungen geschrieben, und erst danach werden die Dateien
    # veroeffentlicht - das KEFplayer-Profil als LETZTE. Ein Abbruch vor der
    # Veroeffentlichung laesst den KEFplayer geschlossen (es gibt kein Profil).
    blocked = None if do_no_harm.is_released else rew_header
    if do_no_harm.is_released:
        # Ein Warnhinweis aus einem frueheren, nicht freigegebenen Lauf darf nicht
        # neben den Dateien dieses Laufs liegen bleiben.
        (output_dir / "NICHT_FREIGEGEBEN.txt").unlink(missing_ok=True)
    publish: list[str] = []
    for filename, doc in filter_exports.items():
        write_filter_export(_pending(output_dir, filename), doc, overwrite=True)
        publish.append(filename)
    export_rew_generic_eq_txt(
        _pending(output_dir, "rew_eq_L.txt"), filters_l, header_comment=rew_header, enabled=blocked is None
    )
    export_rew_generic_eq_txt(
        _pending(output_dir, "rew_eq_R.txt"), filters_r, header_comment=rew_header, enabled=blocked is None
    )
    export_kefplayer_json(
        _pending(output_dir, "kefplayer_profile.json"), filters_l, filters_r, name=profile_name,
        blocked_reason=blocked,
    )
    publish += ["rew_eq_L.txt", "rew_eq_R.txt", "kefplayer_profile.json"]  # Profil zuletzt

    # Befund #35: Liste der Dateien DIESES Laufs (mit SHA-256), vor der Veroeffentlichung
    # atomar geschrieben (Hashes der Endfassungen). Fehlt sie oder passt ein Hash nicht,
    # stammen die Dateien nicht aus einem vollstaendigen gemeinsamen Lauf.
    hashes = {
        name: sha256_of(output_dir / name)
        for name in _RUN_OUTPUT_FILES
        if name not in publish and (output_dir / name).exists()
    }
    hashes.update({name: sha256_of(_pending(output_dir, name)) for name in publish})
    atomic_write_text(
        output_dir / RUN_FILES_NAME,
        json.dumps(
            {"input_sha256": (report.provenance or {}).get("input_sha256"), "files": dict(sorted(hashes.items()))},
            indent=2,
            ensure_ascii=False,
        ),
    )
    for name in publish:
        os.replace(_pending(output_dir, name), output_dir / name)

    return report


RUN_FILES_NAME = "run_files.json"
_RUN_OUTPUT_FILES = (
    "report.json", "report.html", "frequency_table_l.csv", "frequency_table_r.csv",
    "NICHT_FREIGEGEBEN.txt", "kefplayer_profile.json", "rew_eq_L.txt", "rew_eq_R.txt",
)


_FILTER_EXPORT_FILES = ("filter_export_kef.json", "filter_export_saxx.json")


def _pending(output_dir: Path, name: str) -> Path:
    """Zwischenname vor der Veroeffentlichung (Issue #162); kein Verbraucher liest ihn."""
    return output_dir / f"{name}.pending"


def _build_filter_exports(
    input_path: Path,
    do_no_harm: Any,
    eq_proposals_l: list,
    eq_proposals_r: list,
    sub_result_saxx: Any,
    notes: list[str],
    suppressed_bass: bool = False,
) -> dict[str, dict[str, Any]]:
    """filter_export.json (Vertrag 1.1) fuer KEF und - falls Sub-Daten - Saxx.

    Freigabe entscheidet allein build_filter_export (KEF nur bei SAFE usw.,
    Saxx immer BLOCKED). Der Saxx-Export enthaelt nur die Phase aus
    optimize_phase_only(); Subwoofer-PEQs berechnet der Kern (noch) nicht.
    Ein Vertragsfehler bricht die Analyse nicht ab, sondern wird als Hinweis
    gemeldet (fail-closed: dann wird keine Exportdatei geschrieben und eine
    gleichnamige Datei aus einem frueheren Lauf entfernt, siehe run_pipeline).
    """
    input_sha256 = hashlib.sha256(input_path.read_bytes()).hexdigest()
    run_id = f"run-{input_sha256[:12]}"
    # F2: measurement_set_id = Digest der tatsaechlich geprueften Messdaten (bindet
    # die KEF-Freigabe an diese Messung); ohne vollstaendige Pruefung Datei-Hash.
    measurement_set_id = getattr(do_no_harm, "checked_data_sha256", None) or input_sha256
    exports: dict[str, dict[str, Any]] = {}
    is_empty = not (eq_proposals_l or eq_proposals_r)
    if is_empty and suppressed_bass:
        # Entscheidung A: Ein leerer Export muss laut Vertrag "intentional_flat" tragen.
        # Bei unterdrueckten Bassbefunden waere das irrefuehrend -> keine KEF-Datei.
        notes.append(
            "filter_export_kef.json nicht geschrieben: keine Filter, Bassbefunde nur als Diagnose "
            "(Bass-EQ ausgesetzt, nicht 'absichtlich flach')."
        )
    else:
        try:
            exports["filter_export_kef.json"] = build_filter_export(
                run_id=run_id,
                target_device="kef_ls50_wireless",
                no_harm=do_no_harm,
                measurement_set_id=measurement_set_id,
                eq_proposals_l=eq_proposals_l,
                eq_proposals_r=eq_proposals_r,
                intentional_flat=is_empty,
            )
        except FilterExportError as exc:
            notes.append(f"filter_export_kef.json nicht geschrieben: {exc}")
    if sub_result_saxx is not None:
        try:
            exports["filter_export_saxx.json"] = build_filter_export(
                run_id=run_id,
                target_device="saxx_ds120",
                no_harm=do_no_harm,
                measurement_set_id=measurement_set_id,
                crossovers={"hpf": None, "lpf": None, "phase_deg": int(round(sub_result_saxx.best_polarity_deg))},
            )
        except FilterExportError as exc:
            notes.append(f"filter_export_saxx.json nicht geschrieben: {exc}")
    return exports
