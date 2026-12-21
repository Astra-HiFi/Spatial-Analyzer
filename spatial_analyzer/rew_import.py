"""Konverter: guided-session-Manifest + REW-API -> Pipeline-Eingabe-JSON.

Schliesst die Luecke zwischen der geführten Messsitzung (`guided_session.py`,
schreibt `session_manifest.json` mit REW-UUID je Messung) und `pipeline.py`
(liest die dokumentierte JSON-Zwischenform, siehe dortiger Docstring).
Ein echter `.mdat`-Byte-Parser ist dafuer nicht noetig: die Daten kommen
ueber die schreibgeschuetzte REW-API (`rew_client.py`, Format am echten
REW V5.20.13 belegt). Bezug: docs/SPECIFICATION.md Abschnitt 3.A
(Datenimport & Validierung) und 3.B (Frequenzraster); der `.mdat`-
Byte-Parser (Abschnitt G.4, Issue #7) bleibt davon unberuehrt.

Festlegungen (Projektleiter, 28.11.2026):
- Benennung aus dem Code ist verbindlich (`P01_L`, `P01_R`, ...).
- `P01` (Sofamitte) wird zur Pipeline-Referenzposition `sofa_mitte`.
- Ein Saxx-Kanal (`SAXX`/`SUB`) wird optional als `sub` uebernommen.

Phase nur mit Timing-Nachweis: REW setzt t=0 je Messung auf den Peak, die
Phase enthaelt eine beliebige Restlaufzeit. Ohne `timing_qc.status == "OK"`
im Manifest (Paket B, `require_phase_evaluation`) ist der Laufzeitbezug
zwischen L, R und Sub undefiniert. Dann wird KEINE Phase ausgegeben; die
Pipeline meldet das Do-No-Harm-Gate INCONCLUSIVE und blockiert den Export.
Heute liefert `determine_timing_qc` immer INCONCLUSIVE.

Hinweis: das Profil `wohnzimmer` kennt derzeit nur L/R; `SAXX`/`SUB`
kommen erst vor, wenn die guided session um den Saxx-Kanal erweitert ist.

Strikt statt still: fehlende Kanaele, doppelte Messungen, Dry-Run- oder
Legacy-Manifeste und ein nur teilweise vorhandener Sub fuehren zu
`RewImportError`, nie zu stillschweigend ergaenzten oder verworfenen Daten.

Datenmenge: REW liefert ungeglaettete Frequenzgaenge linear (~65.000
Punkte). Der Konverter interpoliert sie mit derselben Funktion wie die
Pipeline (`interpolate_to_grid`, log-linear) auf das feste R160-Raster.
Da R160 ein festes Gitter (10^(n/160)) ist, trifft die spaetere Pipeline-
Interpolation exakt dieselben Gitterpunkte - das Ergebnis entspricht dem,
was die Pipeline aus den Rohdaten selbst berechnet haette. Die Phase wird
dafuer wie in der Pipeline VOR der Interpolation entpackt. Wo sie sich
zwischen R160-Punkten zu schnell dreht (Restlaufzeit), wird das Raster mit
Zwischenpunkten verdichtet (`_refine_for_phase`), damit das erneute
Entpacken in der Pipeline nichts veraendert.

Impulsantwort: nur fuer `sofa_mitte` L/R (nur dort nutzt die Pipeline sie,
Abklinganalyse) und auf ein Fenster um t=0 begrenzt
(`IR_WINDOW_BEFORE_S`/`IR_WINDOW_AFTER_S`, Arbeitswerte).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from spatial_analyzer import mic_calibration as mic

import numpy as np

from spatial_analyzer.atomic_io import atomic_write_text
from spatial_analyzer.axial_diagnosis import validate_geometry
from spatial_analyzer.grid import interpolate_to_grid, coarse_phase_energy_fraction, is_log_equidistant, r160_grid
from spatial_analyzer import __version__
from spatial_analyzer.models import require_finite_number
from spatial_analyzer.provenance import file_sha256, ir_fingerprint, measurement_provenance
from spatial_analyzer.rew_client import RewApiError

REFERENCE_SOURCE_POSITION = "P01"
REFERENCE_POSITION_ID = "sofa_mitte"
CHANNEL_MAP = {"L": "l", "R": "r", "SAXX": "sub", "SUB": "sub"}
# Rev. 49 (raum_akustik.md 16.5): Block 3 im Zustand B -> B_L/B_R als l/r, B_LR (nur P01)
# als lr; lr geht nicht in Mittelung/EQ, nur in die Summenpruefung (pipeline).
ABA_IMPORT_STATES = ("B",)
ABA_CHANNEL_MAP = {"L": "l", "R": "r", "LR": "lr"}
SUPPORTED_PROFILE = "wohnzimmer"
SUPPORTED_MANIFEST_VERSION = 2
# Arbeitswerte: Fenster der Referenz-IR um t=0 (Bass-Abklingen < 3 s).
IR_WINDOW_BEFORE_S = 0.5
IR_WINDOW_AFTER_S = 3.0
# Phase: hoechstens 90 Grad zwischen gelieferten Punkten (Abstand zu den
# 180 Grad, ab denen np.unwrap in der Pipeline eingreift).
MAX_PHASE_STEP_DEG = 90.0
MAX_REFINE_ROUNDS = 30


class RewImportError(ValueError):
    """Manifest oder REW-Daten erlauben keinen eindeutigen Import."""


def _ir_start_time_s(ir: dict[str, Any], name: str) -> float:
    """`start_time_s` streng pruefen (fehlt, bool, str, NaN/Inf -> RewImportError)."""
    try:
        return require_finite_number(ir.get("start_time_s"), "start_time_s")
    except ValueError as exc:
        raise RewImportError(f"{name}: Impulsantwort {exc}") from exc


class _RewClient(Protocol):
    def get_frequency_response(self, uuid: str) -> dict[str, Any]: ...

    def get_impulse_response(self, uuid: str) -> dict[str, Any]: ...

    def get_ir_windows(self, uuid: str) -> dict[str, Any]: ...

    def get_measurement_meta(self, uuid: str) -> dict[str, Any]: ...


def _uses_entry(entry: dict[str, Any], aba_state: str | None) -> bool:
    if entry.get("status", "completed") != "completed":
        return False
    return entry.get("aba_state") == aba_state


def _select_entries(
    manifest: dict[str, Any], aba_state: str | None = None
) -> dict[str, dict[str, dict[str, Any]]]:
    """Gibt {position_id: {kanal: eintrag}} der verwertbaren Messungen zurueck.

    `aba_state=None`: nur Positionsmessungen (ohne A-B-A-Zustand). `aba_state="B"`
    (Rev. 49): nur Messungen im Zustand B; Kanal LR (B_LR) nur an der
    Referenzposition und als `lr`."""
    if aba_state is not None and aba_state not in ABA_IMPORT_STATES:
        raise RewImportError(f"A-B-A-Zustand {aba_state!r} nicht importierbar (erlaubt: {', '.join(ABA_IMPORT_STATES)})")
    channel_map = CHANNEL_MAP if aba_state is None else ABA_CHANNEL_MAP
    if manifest.get("manifest_version") != SUPPORTED_MANIFEST_VERSION:
        raise RewImportError(
            f"manifest_version {manifest.get('manifest_version')!r} nicht unterstuetzt "
            f"(erwartet {SUPPORTED_MANIFEST_VERSION}; Legacy-Manifeste haben keine Timing-QC)"
        )
    if manifest.get("profile") != SUPPORTED_PROFILE:
        raise RewImportError(f"Profil {manifest.get('profile')!r} nicht unterstuetzt (nur {SUPPORTED_PROFILE!r})")
    if manifest.get("dry_run"):
        raise RewImportError("Dry-Run-Manifest enthaelt keine echten Messungen")

    selected: dict[str, dict[str, dict[str, Any]]] = {}
    seen_uuids: dict[Any, Any] = {}
    for entry in manifest.get("entries", []):
        if not _uses_entry(entry, aba_state):
            continue
        channel = channel_map.get(str(entry.get("channel", "")).upper())
        if channel is None:
            raise RewImportError(
                f"{entry.get('measurement_name')!r}: Kanal {entry.get('channel')!r} unbekannt "
                f"(erlaubt: {', '.join(channel_map)})"
            )
        if channel == "lr" and str(entry.get("position_id", "")) != REFERENCE_SOURCE_POSITION:
            raise RewImportError(
                f"{entry.get('measurement_name')!r}: L+R-Kontrollsweep nur an {REFERENCE_SOURCE_POSITION} vorgesehen"
            )
        if not entry.get("uuid"):
            raise RewImportError(f"{entry.get('measurement_name')!r}: abgeschlossen, aber ohne REW-UUID")
        if entry["uuid"] in seen_uuids:
            raise RewImportError(
                f"{entry.get('measurement_name')!r}: REW-UUID bereits fuer {seen_uuids[entry['uuid']]!r} verwendet "
                "- Zuordnung nicht eindeutig"
            )
        seen_uuids[entry["uuid"]] = entry.get("measurement_name")
        position = str(entry.get("position_id", ""))
        if not position:
            raise RewImportError(f"{entry.get('measurement_name')!r}: position_id fehlt")
        slot = selected.setdefault(position, {})
        if channel in slot:
            raise RewImportError(
                f"Position {position}: Kanal {channel} doppelt "
                f"({slot[channel].get('measurement_name')!r} und {entry.get('measurement_name')!r})"
            )
        slot[channel] = entry

    if not selected:
        if aba_state is not None:
            raise RewImportError(f"Manifest enthaelt keine abgeschlossenen Messungen im Zustand {aba_state}")
        if any(e.get("aba_state") is not None for e in manifest.get("entries", [])):
            raise RewImportError(
                "Manifest enthaelt nur A-B-A-Messungen (Vergleichsfolge) - keine Positionsmessungen"
            )
        raise RewImportError("Manifest enthaelt keine abgeschlossenen Messungen")
    if REFERENCE_SOURCE_POSITION not in selected:
        raise RewImportError(f"Referenzposition {REFERENCE_SOURCE_POSITION} (Sofamitte) fehlt")
    for position, channels in sorted(selected.items()):
        missing = [c for c in ("l", "r") if c not in channels]
        if missing:
            raise RewImportError(f"Position {position}: Kanal/Kanaele {', '.join(missing)} fehlen")
    with_sub = [p for p, ch in selected.items() if "sub" in ch]
    if with_sub and len(with_sub) != len(selected):
        without = sorted(set(selected) - set(with_sub))
        raise RewImportError(
            f"Sub nur an einem Teil der Positionen gemessen (fehlt an {', '.join(without)}); "
            "die Pipeline nutzt den Sub nur, wenn er ueberall vorliegt"
        )
    return selected


INTEGRITY_UNCHANGED = "UNVERAENDERT"
INTEGRITY_CHANGED = "VERAENDERT"
INTEGRITY_UNPROVEN = "NICHT_NACHWEISBAR"
INTEGRITY_LIMIT = (
    "belegt nur, dass das Manifest seit dem letzten Speichern durch die Session unveraendert ist; "
    "kein Schutz gegen absichtliche Aenderung, keine Aussage ueber den physischen Aufbau"
)


def manifest_integrity(manifest_path: str | Path | None, manifest: dict[str, Any]) -> dict[str, str]:
    """Vergleicht das Manifest mit seiner Begleitdatei (guided_session.write_integrity_sidecar).

    UNVERAENDERT: Begleitdatei gehoert zu dieser Session (run_id, Dateiname) und die
    Pruefsumme stimmt. VERAENDERT: Begleitdatei passt zur Session, Pruefsumme nicht.
    NICHT_NACHWEISBAR: Begleitdatei fehlt, unlesbar oder gehoert zu einer anderen Session."""
    from spatial_analyzer.guided_session import integrity_sidecar_path

    def result(status: str, reason: str) -> dict[str, str]:
        return {"status": status, "grund": reason, "grenze": INTEGRITY_LIMIT}

    if manifest_path is None:
        return result(INTEGRITY_UNPROVEN, "kein Manifestpfad (Pruefung nicht moeglich)")
    path = Path(manifest_path)
    try:
        side = json.loads(integrity_sidecar_path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return result(INTEGRITY_UNPROVEN, "Begleitdatei fehlt oder ist unlesbar")
    if not isinstance(side, dict):
        return result(INTEGRITY_UNPROVEN, "Begleitdatei ungueltig")
    run_id = manifest.get("run_id")
    if not run_id or side.get("run_id") != run_id or side.get("manifest_name") != path.name:
        return result(INTEGRITY_UNPROVEN, "Begleitdatei gehoert nicht zu dieser Session (run_id/Dateiname)")
    entries = manifest.get("entries")
    if side.get("sha256") != file_sha256(path) or side.get("n_entries") != (
        len(entries) if isinstance(entries, list) else None
    ):
        return result(INTEGRITY_CHANGED, "Manifest nach dem letzten Speichern durch die Session veraendert")
    return result(INTEGRITY_UNCHANGED, "Pruefsumme und Session stimmen ueberein")


def _state_differences(name: str, values: list[Any]) -> list[str]:
    """Gleichheit eines Zustandswerts ueber das Tripel: alle fehlend = nicht abrufbar
    (zulaessig, z. B. ASIO-Felder beim Java-Treiber); teilweise fehlend oder
    verschieden = Zustand nicht belegt."""
    present = [v is not None for v in values]
    if not any(present):
        return []
    if not all(present):
        return [f"{name}: nicht bei allen Messungen belegt"]
    if any(v != values[0] for v in values[1:]):
        return [f"{name}: verschieden"]
    return []


def _is_session_timestamp(value: Any) -> bool:
    """Zeitpunkt wie guided_session._now_iso (ISO 8601 mit Zeitzone +00:00)."""
    if not isinstance(value, str) or not value.endswith("+00:00"):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _role_error(entry: dict[str, Any], expected: str, block: int | None) -> str | None:
    """Nur eine belegte Planrolle ersetzt den Vergleich auf gleichen Ausgang."""
    from spatial_analyzer.guided_session import (
        BLOCKS, PROFILES, SessionStep, build_measurement_name, build_plan, java_role_error,
    )

    profile = PROFILES[SUPPORTED_PROFILE]
    position, state = entry.get("position_id", ""), entry.get("aba_state")
    if entry.get("channel") != expected or position not in profile.position_ids:
        return "Kanalnachweis widerspricht der Schrittrolle."
    if block is not None:
        spec = BLOCKS.get(block) if type(block) is int else None
        if not spec or SessionStep(position, expected, state) not in build_plan(profile, spec.use_aba, spec):
            return f"Kanalnachweis für diesen Schritt in Block {block} nicht möglich."
    name = build_measurement_name(profile, position, expected, state)
    if entry.get("measurement_name") != name:
        return f"Kanalnachweis widerspricht dem Messplan ({name})."
    return java_role_error(entry.get("rew_channel_before"), entry.get("rew_chain"), expected)


def lr_state_gate(
    manifest: dict[str, Any],
    selected: dict[str, dict[str, dict[str, Any]]],
    manifest_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Zustandsnachweis fuer die L+R-Pruefung (#147, Rev. 49): B_L, B_R und B_LR an P01
    muessen in einem belegten, gleichen Zustand entstanden sein. Nur die L+R-Pruefung
    haengt daran; L und R bleiben einzeln verwendbar. None = kein B_LR vorhanden."""
    from spatial_analyzer.guided_session import (
        _CHAIN_COMPARE_KEYS,
        KEF_EXPECTED_KEYS,
        NOT_AUTOMATICALLY_VERIFIED,
        chain_field_status,
    )

    ref = selected.get(REFERENCE_SOURCE_POSITION, {})
    if "lr" not in ref:
        return None
    named = [(n, ref.get(c)) for n, c in (("B_L", "l"), ("B_R", "r"), ("B_LR", "lr"))]
    reasons: list[str] = []
    if any(e is None for _, e in named):
        reasons.append("B_L, B_R oder B_LR fehlt an P01")
        named = [(n, e) for n, e in named if e is not None]
    triple: list[dict[str, Any]] = [e for _, e in named if isinstance(e, dict)]

    not_applicable: list[str] = []
    unverified: set[str] = set()
    raw_chains = [e.get("rew_chain") for e in triple]
    chains: list[dict[str, Any]] = [c for c in raw_chains if isinstance(c, dict)]
    if len(chains) != len(raw_chains):
        reasons.append("REW-Messkette nicht bei allen drei Messungen gespeichert")
    else:
        channel_errors = [
            f"{name}: {error}" for name, entry in named
            if entry is not None and (error := _role_error(entry, name.removeprefix("B_"), manifest.get("block")))
        ]
        reasons.extend(channel_errors)
        statuses = [chain_field_status(c) for c in chains]
        for (name, _), st in zip(named, statuses):
            # Erwartete Angabe fehlt: nie als Uebereinstimmung werten, auch nicht wenn sie ueberall fehlt.
            if st["fehlend"]:
                reasons.append(f"REW-Messkette {name}: erwartete Angaben fehlen ({', '.join(st['fehlend'])})")
            unverified.update(st["ungeprueft"])
        na_sets = [set(st["nicht_anwendbar"]) for st in statuses]
        not_applicable = sorted(set.intersection(*na_sets)) if na_sets else []
        for key in _CHAIN_COMPARE_KEYS:
            if key in not_applicable:
                continue
            if key == "java_output_channel" and not channel_errors and len(triple) == 3:
                continue
            reasons += _state_differences(f"REW {key}", [c.get(key) for c in chains])

    raw_kefs = [e.get("kef_snapshot") for e in triple]
    kefs: list[dict[str, Any]] = [k for k in raw_kefs if isinstance(k, dict)]
    if len(kefs) != len(raw_kefs):
        reasons.append("KEF-Zustand nicht bei allen drei Messungen gespeichert")
    else:
        if any(k.get("volume") is None for k in kefs):
            reasons.append("KEF-Lautstaerke nicht bei allen drei Messungen belegt")
        missing_kef = sorted(k for k in KEF_EXPECTED_KEYS if k != "volume" and any(s.get(k) is None for s in kefs))
        if missing_kef:
            reasons.append(f"KEF-Zustand nicht bei allen drei Messungen belegt ({', '.join(missing_kef)})")
        for key in sorted(set().union(*kefs)):
            reasons += _state_differences(f"KEF {key}", [k.get(key) for k in kefs])

    stamps = sorted(str(e.get("timestamp") or "") for e in triple)
    if not all(stamps):
        reasons.append("Zeitstempel fehlt")
    else:
        events = manifest.get("resume_events")
        if events is None:
            events = []
        if not isinstance(events, list):
            reasons.append("Fortsetzungsprotokoll (resume_events) ungueltig - Fortsetzungen nicht nachweisbar")
            events = []
        for event in events:
            # Nur Zeitpunkte im Format der Session (_now_iso) sind vergleichbar; alles andere
            # (Handbearbeitung, Altbestand vor #147) macht Fortsetzungen nicht nachweisbar.
            if not _is_session_timestamp(event):
                reasons.append(f"Fortsetzungsprotokoll enthaelt keinen gueltigen Zeitpunkt ({event!r})")
            elif stamps[0] < event <= stamps[-1]:
                reasons.append(f"Fortsetzung der Session zwischen B_L und B_LR ({event})")

    integrity = manifest_integrity(manifest_path, manifest)
    if integrity["status"] != INTEGRITY_UNCHANGED:
        reasons.append(f"Manifest-Integritaet {integrity['status']}: {integrity['grund']}")
    return {
        "zulaessig": not reasons,
        "gruende": reasons,
        "manifest_integritaet": integrity,
        # Transparenz (#147): nicht anwendbar != fehlend; ungeprueft = weder belegt noch uebereinstimmend.
        "nicht_anwendbar": not_applicable,
        "ungeprueft": sorted(f"REW {k}" for k in unverified) + list(NOT_AUTOMATICALLY_VERIFIED),
        "geltung": "positionsbezogen (P01); belegt keine physikalische Gleichheit des Geraeteverhaltens",
    }


def timing_ok(manifest: dict[str, Any]) -> bool:
    timing = manifest.get("timing_qc")
    return isinstance(timing, dict) and timing.get("status") == "OK"


def _resample_channel(fr: dict[str, Any], name: str, with_phase: bool) -> dict[str, Any]:
    freq = np.asarray(fr["freq_hz"], dtype=np.float64)
    spl = np.asarray(fr["spl_db"], dtype=np.float64)
    if fr.get("smoothing") not in (None, "None"):
        raise RewImportError(f"{name}: Frequenzgang ist geglaettet ({fr.get('smoothing')!r})")
    # Rohendpunkte mitliefern: so ergibt sich in der Pipeline derselbe
    # gemeinsame Bereich (common_start/end) wie aus den Rohdaten.
    grid = np.unique(np.concatenate([[freq[0]], r160_grid(float(freq[0]), float(freq[-1])), [freq[-1]]]))
    phase = None
    source_coarse = 0.0
    native_fr: dict[str, Any] | None = None
    if with_phase and fr.get("phase_deg") is not None:
        raw_phase = np.asarray(fr["phase_deg"], dtype=np.float64)
        if not np.all(np.isfinite(raw_phase)):
            raise RewImportError(f"{name}: Phase enthaelt NaN/Inf")
        unwrapped = np.rad2deg(np.unwrap(np.deg2rad(raw_phase)))
        grid, phase = _refine_for_phase(freq, unwrapped, grid, name)
        # #175: Energieanteil grober Rohphasenschritte - entscheidet, ob die R160-
        # Umrasterung vor der komplexen L+R-Summe verlaesslich ist (dichte Quelle,
        # z. B. lineares REW-Standardraster 0,37 Hz) oder nicht (grobes log-Raster).
        source_coarse = coarse_phase_energy_fraction(spl, raw_phase)
        # Natives Raster nur bei log-Raster mitliefern: dort ist die Summe an den
        # REW-Punkten exakt; lineare Raster (REW ohne ppo, ~60.000 Punkte) werden
        # nicht nativ genutzt (HF-lastige Mittel) und sind dicht genug fuer R160.
        if is_log_equidistant(freq):
            native_fr = {"freq_hz": freq.tolist(), "spl_db": spl.tolist(), "phase_deg": raw_phase.tolist()}
    channel: dict[str, Any] = {
        "freq_hz": grid.tolist(),
        "spl_db": interpolate_to_grid(freq, spl, grid).tolist(),
    }
    if phase is not None:
        channel["phase_deg"] = phase.tolist()
        channel["source_coarse_phase_fraction"] = source_coarse
    if native_fr is not None:
        channel["native_fr"] = native_fr
    return channel


def _refine_for_phase(
    freq: np.ndarray, unwrapped: np.ndarray, grid: np.ndarray, name: str
) -> tuple[np.ndarray, np.ndarray]:
    """Verdichtet das R160-Raster dort, wo sich die (entpackte) Phase
    zwischen Nachbarpunkten um >= MAX_PHASE_STEP_DEG dreht.

    Hintergrund: echte REW-Phasen enthalten eine Restlaufzeit (am echten REW
    bis ~200.000 Grad ueber 20 Hz-22 kHz). Die Pipeline entpackt jede
    gelieferte Phase erneut; bei Spruengen >= 180 Grad zwischen Punkten
    wuerde sie die Phase verfaelschen. Eingefuegt werden geometrische
    Mittelpunkte (Werte aus den Rohdaten, gleiche Interpolation wie die
    Pipeline). Alle R160-Gitterpunkte bleiben erhalten, die Pipeline trifft
    sie daher exakt."""
    phase = interpolate_to_grid(freq, unwrapped, grid)
    for _ in range(MAX_REFINE_ROUNDS):
        steps = np.abs(np.diff(phase))
        too_wide = np.nonzero(steps >= MAX_PHASE_STEP_DEG)[0]
        if too_wide.size == 0:
            return grid, phase
        mids = np.sqrt(grid[too_wide] * grid[too_wide + 1])
        grid = np.sort(np.concatenate([grid, mids]))
        phase = interpolate_to_grid(freq, unwrapped, grid)
    raise RewImportError(
        f"{name}: Phase laesst sich nicht eindeutig verdichten (Schritt >= {MAX_PHASE_STEP_DEG} Grad)"
    )


def _require_plain_windows(windows: dict[str, Any], name: str) -> None:
    """REW berechnet den Frequenzgang aus der gefensterten IR. Mit FDW/MTW
    waere er bereits frequenzabhaengig gefenstert (doppelt zu `fdw.py`).
    Allow-List: nur das belegte `false` ist zulaessig, alles andere sperrt."""
    for key, label in (("add_fdw", "FDW"), ("add_mtw", "MTW")):
        if windows.get(key) is not False:
            raise RewImportError(
                f"{name}: REW-Fensterung {label} ist nicht als inaktiv belegt "
                f"({key}={windows.get(key)!r}) - in REW deaktivieren"
            )


def _windowed_ir(ir: dict[str, Any], name: str, warnings: list[str] | None = None) -> dict[str, Any]:
    samples = np.asarray(ir["samples"], dtype=np.float64)
    dt = float(ir["sample_interval_s"])
    t0 = int(round(-_ir_start_time_s(ir, name) / dt))
    if not 0 <= t0 < samples.size:
        raise RewImportError(f"{name}: t=0 liegt ausserhalb der Impulsantwort")
    start = max(t0 - int(round(IR_WINDOW_BEFORE_S / dt)), 0)
    end = min(t0 + int(round(IR_WINDOW_AFTER_S / dt)), samples.size)
    # t=0 und Peak muessen zusammenpassen: liegt der Peak ausserhalb des
    # Importfensters, stimmt der Zeitbezug nicht (Timing-Referenz/Offset pruefen).
    peak = int(np.argmax(np.abs(samples)))
    if not start <= peak < end:
        raise RewImportError(
            f"{name}: Peak der Impulsantwort ({(peak - t0) * dt:+.3f} s) liegt ausserhalb des "
            f"Importfensters ({-IR_WINDOW_BEFORE_S:g} bis +{IR_WINDOW_AFTER_S:g} s um t=0) - Zeitbezug pruefen"
        )
    tail_s = (end - t0) * dt
    if warnings is not None and end - t0 < int(round(IR_WINDOW_AFTER_S / dt)):
        # Kein stilles Kuerzen: die Abklinganalyse hat dann weniger Nachlauf als geplant.
        warnings.append(f"{name}: Impulsantwort nach t=0 nur {tail_s:.2f} s statt {IR_WINDOW_AFTER_S:g} s")
    return {"samples": samples[start:end].tolist(), "sample_interval_s": dt}


# Fensterangaben, die fuer alle Messungen eines Imports gleich sein muessen: REW
# berechnet den Frequenzgang aus der so gefensterten IR (refTimems ist je Messung
# verschieden und gehoert nicht dazu).
_WINDOW_SIGNATURE_KEYS = ("leftWindowType", "leftWindowWidthms", "rightWindowType", "rightWindowWidthms")


def _window_signature(windows: dict[str, Any]) -> tuple[Any, ...] | None:
    raw = windows.get("raw")
    if not isinstance(raw, dict) or not all(k in raw for k in _WINDOW_SIGNATURE_KEYS):
        return None
    return tuple(raw[k] for k in _WINDOW_SIGNATURE_KEYS)


def _measurement_meta(client: _RewClient, uuid: str) -> dict[str, Any] | None:
    """REW-Metadaten fuer Herkunftsangaben und `_check_metadata`. Ist der
    Abruf nicht moeglich, kommt None zurueck; `_check_metadata` sperrt dann."""
    try:
        meta = client.get_measurement_meta(uuid)
    except (RewApiError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return meta if isinstance(meta, dict) else None


# Metadaten-Befunde (guided_session.check_rew_metadata), die den Import
# sperren: ohne Mikrofonkalibrierung ist der Frequenzgang um den Mikrofon-
# Frequenzgang verfaelscht; ohne gueltige Samplerate ist nichts vergleichbar.
# Alle anderen Befunde (z. B. 44,1 kHz statt 48 kHz, Kalibrierdatei nicht als
# 90-Grad-Datei erkennbar) sind Hinweise.
BLOCKING_METADATA_FINDINGS = {
    ("micCalPath", "fehlend"),
    ("micCalPath", "ungueltig"),
    ("sampleRate", "fehlend"),
    ("sampleRate", "ungueltig"),
}


def _check_metadata(
    meta: dict[str, Any] | None, name: str, sample_rates: dict[float, str], warnings: list[str],
    *, confirmed_mic: bool = False,
) -> None:
    """Prueft Kalibrierung und Samplerate einer Messung beim Import erneut
    (gegen den aktuellen REW-Stand, nicht nur das Manifest). Sperrt bei
    fehlender Kalibrierung, fehlender Samplerate und bei unterschiedlichen
    Sampleraten zwischen den Messungen. Ist die Metadaten-Abfrage selbst nicht
    moeglich, sperrt der Import ebenfalls (fail-closed, seit 09.12.2026): Sonst
    wuerde ein kurzer API-Fehler die Kalibrierpruefung stillschweigend umgehen."""
    from spatial_analyzer.guided_session import check_frequency_coverage, check_rew_metadata

    if meta is None:
        raise RewImportError(
            f"{name}: REW-Metadaten nicht abrufbar - Kalibrierung und Samplerate nicht pruefbar; "
            "REW pruefen und Import wiederholen"
        )
    for finding in check_rew_metadata(meta, confirmed_mic=confirmed_mic):
        if (finding.field, finding.problem) in BLOCKING_METADATA_FINDINGS:
            raise RewImportError(f"{name}: {finding.message}")
        warnings.append(f"{name}: Metadaten {finding.field}: {finding.message}")
    for finding in check_frequency_coverage(meta):
        warnings.append(f"{name}: {finding.field}: {finding.message}")
    rate = float(meta["sampleRate"])
    if not np.isfinite(rate) or rate <= 0:
        raise RewImportError(f"{name}: sampleRate {rate!r} ist keine gueltige Samplerate")
    sample_rates.setdefault(rate, name)
    if len(sample_rates) > 1:
        listed = ", ".join(f"{r:g} Hz ({n})" for r, n in sorted(sample_rates.items()))
        raise RewImportError(f"Messungen mit unterschiedlicher Samplerate: {listed}")


# #153 (Fehlerinjektion Durchlauf 1, 11.12.2026): Pruefungen fuer JEDE importierte
# Messung, nicht nur fuer das L+R-Tripel. Schwellen aus bestehenden Projektregeln.
# Relative Abweichung IR-Abtastrate gegen sampleRate, ab der die Daten nicht zu den Angaben passen.
SAMPLE_RATE_REL_TOL = 1e-3


def normalize_mic_serial(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"[\s-]", "", str(value))
    if not re.fullmatch(r"\d{7}", digits):
        raise RewImportError(f"Mikrofon-Seriennummer {value!r} ungueltig (erwartet 7 Ziffern, z. B. 702-9991)")
    return digits


def _check_calibration_identity(
    meta: dict[str, Any], name: str, expected: str | None, warnings: list[str]
) -> dict[str, Any]:
    """R4 (#153): Kalibrierdatei muss nachweislich zum verwendeten Mikrofon gehoeren.
    BESTAETIGT nur ueber die Seriennummer im Dateiinhalt. Widerspruch (Inhalt oder Name)
    sperrt. Nur der Dateiname passt, Inhalt nicht lesbar: NICHT_VERIFIZIERBAR (Hinweis).
    Ohne erwartete Seriennummer: NICHT_GEPRUEFT (Hinweis einmal je Import)."""
    path = meta.get("micCalPath")
    content_serial, digest = mic.serial_and_hash(path)
    name_serial = mic.serial_from_name(path)
    info: dict[str, Any] = {"cal_serial_inhalt": content_serial, "cal_serial_name": name_serial, "cal_sha256": digest}
    if expected is None:
        info["cal_identitaet"] = "NICHT_GEPRUEFT"
        return info
    for label, found in (("Dateiinhalt", content_serial), ("Dateiname", name_serial)):
        if found is not None and found != expected:
            raise RewImportError(
                f"{name}: Kalibrierdatei gehoert nicht zum erwarteten Mikrofon ({label}: Seriennummer {found}, "
                f"erwartet {expected}) - richtige Kalibrierdatei in REW laden"
            )
    if content_serial == expected:
        info["cal_identitaet"] = "BESTAETIGT"
    elif name_serial == expected:
        info["cal_identitaet"] = "NICHT_VERIFIZIERBAR"
        warnings.append(
            f"{name}: Kalibrierdatei nur per Dateiname dem Mikrofon {expected} zugeordnet "
            "(Inhalt nicht lesbar oder ohne SERNO) - Identitaet nicht verifizierbar"
        )
    else:
        raise RewImportError(
            f"{name}: Seriennummer der Kalibrierdatei weder aus Inhalt noch aus Namen lesbar - "
            f"Zuordnung zum Mikrofon {expected} nicht moeglich"
        )
    return info


def _check_assignment(meta: dict[str, Any], entry: dict[str, Any], name: str, warnings: list[str]) -> str:
    """Herkunft (#153): Gehoert die REW-Messung hinter der UUID zu diesem Manifest-Eintrag?
    Die Session setzt den REW-Namen auf den Messungsnamen (`rew_write == "ok"`). Ein
    Pruefsummen-Nachweis des Manifests belegt das nicht."""
    returned = meta.get("uuid")
    missing = returned is None or (isinstance(returned, str) and not returned.strip())
    if not missing and returned != entry["uuid"]:
        raise RewImportError(f"{name}: UUID der REW-Metadaten widerspricht der angefragten Messung")

    title = meta.get("title")
    if isinstance(title, str) and title and title != name and entry.get("rew_write") == "ok":
        raise RewImportError(
            f"{name}: REW-Messung hinter der UUID heisst {title!r} - Zuordnung zum Manifest widerspruechlich"
        )
    if missing:
        warnings.append(f"{name}: UUID der REW-Metadaten fehlt - Zuordnung nicht verifizierbar")
    if not isinstance(title, str) or title != name:
        warnings.append(f"{name}: Zuordnung REW-Messung/Manifest nicht verifizierbar (REW-Name {title!r})")
    elif not missing:
        return "BESTAETIGT"
    return "NICHT_VERIFIZIERBAR"


def _check_identity(meta: dict[str, Any], ir: dict[str, Any], entry: dict[str, Any], name: str,
                    warnings: list[str]) -> str:
    """Sicherheitsregel 13.12.2026: REW-UUIDs sind nur sitzungsgebundene Zugriffsschluessel.
    Jeder Import (neue Sitzung) prueft deshalb, ob hinter der UUID noch dieselben Messdaten
    liegen wie bei der Aufnahme (`rew_provenance.identitaet` im Manifest).

    BESTAETIGT: IR-Fingerabdruck (und Datum, falls erfasst) gleich. Abweichung sperrt.
    NICHT_REVALIDIERBAR: Manifest ohne Identitaetsblock (vor 13.12.2026) - Hinweis.
    """
    prov = entry.get("rew_provenance")
    ident = prov.get("identitaet") if isinstance(prov, dict) else None
    if not isinstance(ident, dict) or not isinstance(ident.get("ir_sha256"), str):
        warnings.append(
            f"{name}: Identitaet nicht revalidierbar (Manifest ohne Daten-Fingerabdruck) - "
            "die UUID ist nur ein Sitzungsschluessel, Zuordnung nur ueber den REW-Namen"
        )
        return "NICHT_REVALIDIERBAR"
    if ir_fingerprint(ir) != ident["ir_sha256"]:
        raise RewImportError(
            f"{name}: hinter der UUID liegen andere IR-Daten als bei der Aufnahme "
            "(neue REW-Sitzung, neu geladene oder geaenderte Messung) - Zuordnung erneut belegen"
        )
    if ident.get("date") is not None and meta.get("date") != ident["date"]:
        raise RewImportError(f"{name}: Messdatum weicht von der Aufnahme ab - Zuordnung erneut belegen")
    return "BESTAETIGT"


def _check_ir_quality(ir: dict[str, Any], meta: dict[str, Any], name: str, warnings: list[str]) -> None:
    """R5 (Sperre): IR-Abtastrate passt zu sampleRate. R6 (Hinweis): Pre-Trigger-SNR wie
    in der Session-QC und REW-`signalToNoisedB` gegen dieselbe Schwelle."""
    from spatial_analyzer.guided_session import PRETRIGGER_GUARD_S, QcThresholds, check_pretrigger_noise

    dt = float(ir["sample_interval_s"])
    rate = float(meta["sampleRate"])
    if not (np.isfinite(dt) and dt > 0) or abs(1.0 / dt - rate) > SAMPLE_RATE_REL_TOL * rate:
        raise RewImportError(
            f"{name}: Abtastrate der Impulsantwort ({1.0 / dt if dt > 0 else float('nan'):g} Hz) passt nicht zu "
            f"sampleRate {rate:g} Hz - Messung veraltet oder falsch zugeordnet"
        )
    thresholds = QcThresholds()
    samples = np.asarray(ir["samples"], dtype=np.float64)
    t0 = int(round(-_ir_start_time_s(ir, name) / dt))
    finding = check_pretrigger_noise(samples, thresholds, pretrigger_end=t0 - int(round(PRETRIGGER_GUARD_S / dt)))
    if finding.severity != "ok":
        # Peak gegen RMS des gesamten Vorlaufs: breitbandiges Rauschen und schmalbandige
        # Stoerer (Brummen) fliessen gemeinsam ein und werden NICHT getrennt bewertet.
        warnings.append(f"{name}: Pre-Trigger-SNR (nicht nach schmal-/breitbandig getrennt) {finding.message}")
    snr = meta.get("signalToNoisedB")
    if isinstance(snr, (int, float)) and not isinstance(snr, bool) and snr < thresholds.min_pretrigger_snr_db:
        warnings.append(
            f"{name}: REW signalToNoisedB {snr:g} dB unter {thresholds.min_pretrigger_snr_db:g} dB "
            "(Schwelle der Session-QC; Definition von REW nicht belegt)"
        )


def _check_data_coverage(fr: dict[str, Any], name: str, warnings: list[str]) -> None:
    """R7: Abdeckung aus den gelieferten Daten, nicht nur aus den Metadaten."""
    from spatial_analyzer.guided_session import REQUIRED_COVERAGE_HZ

    freq = np.asarray(fr["freq_hz"], dtype=np.float64)
    low, high = REQUIRED_COVERAGE_HZ
    if freq.size == 0 or not np.all(np.isfinite(freq)) or freq[0] > low or freq[-1] < high:
        span = f"{freq[0]:g}-{freq[-1]:g} Hz" if freq.size else "leer"
        warnings.append(f"{name}: Frequenzgang deckt {low:g} Hz-{high:g} Hz nicht ab (Daten: {span})")


def _state_warnings(used: list[tuple[str, dict[str, Any]]], block: int | None) -> list[str]:
    """R1/R2: Zustand je Messung belegt und zwischen den Messungen gleich (#147-Logik
    fuer alle Messungen: fehlend ist nie Uebereinstimmung)."""
    from spatial_analyzer.guided_session import _CHAIN_COMPARE_KEYS, KEF_EXPECTED_KEYS, chain_field_status

    warnings: list[str] = []
    chains: list[tuple[str, dict[str, Any]]] = []
    kefs: list[tuple[str, dict[str, Any]]] = []
    roles_proven = True
    for name, entry in used:
        channel = entry.get("channel")
        if isinstance(channel, str) and channel.upper() in ("L", "R", "LR"):
            error = _role_error(entry, channel.upper(), block)
            if error:
                roles_proven = False
                warnings.append(f"{name}: {error}")
        else:
            # Separate Subwoofer-Einträge haben keine belegte Java-Rolle.
            roles_proven = False
        chain = entry.get("rew_chain")
        status = chain_field_status(chain if isinstance(chain, dict) else None)
        if status["fehlend"]:
            warnings.append(f"{name}: Zustand nicht belegt (REW-Messkette: {', '.join(status['fehlend'])})")
        if isinstance(chain, dict):
            chains.append((name, chain))
        kef = entry.get("kef_snapshot")
        missing = [k for k in KEF_EXPECTED_KEYS if not isinstance(kef, dict) or kef.get(k) is None]
        if missing:
            warnings.append(f"{name}: Zustand nicht belegt (KEF: {', '.join(missing)})")
        if isinstance(kef, dict):
            kefs.append((name, kef))

    def differing(label: str, rows: list[tuple[str, dict[str, Any]]], keys: tuple[str, ...]) -> None:
        for key in keys:
            values = {json.dumps(r.get(key), sort_keys=True, default=str) for _, r in rows if r.get(key) is not None}
            if len(values) > 1:
                warnings.append(f"Zustand zwischen den Messungen verschieden: {label} {key}")

    compared = tuple(k for k in _CHAIN_COMPARE_KEYS if k != "java_output_channel" or not roles_proven)
    differing("REW", chains, compared)
    differing("KEF", kefs, tuple(sorted({k for _, r in kefs for k in r})))
    return warnings


def build_pipeline_input(
    manifest: dict[str, Any],
    client: _RewClient,
    room_dimensions_m: tuple[float, float, float] | None = None,
    aba_state: str | None = None,
    manifest_path: str | Path | None = None,
    expected_mic_serial: str | None = None,
) -> dict[str, Any]:
    """Baut das Pipeline-Eingabe-Dict (Format siehe `pipeline.py`).

    `aba_state="B"`: Block 3 nach Rev. 49 (siehe `_select_entries`).
    `expected_mic_serial`: Seriennummer des verwendeten Mikrofons (7 Ziffern); ohne
    Angabe wird die Kalibrierdatei nicht dem Mikrofon zugeordnet (Hinweis, #153)."""
    expected_mic_serial = normalize_mic_serial(expected_mic_serial)
    calibration = manifest.get("mic_calibration")
    if "mic_calibration" in manifest:
        try:
            mic.validate(calibration)
        except ValueError as exc:
            raise RewImportError(str(exc)) from exc
    without_cal = calibration is not None and calibration["mode"] == "uncalibrated"
    if without_cal and expected_mic_serial is not None:
        raise RewImportError("Seriennummer erwartet, aber Messreihe ohne Mikrofonkalibrierung")
    selected = _select_entries(manifest, aba_state)
    with_phase = timing_ok(manifest)
    positions: list[dict[str, Any]] = []
    known_angles: set[int] = set()
    provenance_rows: list[dict[str, Any]] = []
    metadata_warnings: list[str] = []
    if expected_mic_serial is None and not without_cal:
        metadata_warnings.append(
            "Kalibrierdatei nicht gegen die Mikrofon-Seriennummer geprueft (--mic-seriennummer fehlt)"
        )
    used_entries: list[tuple[str, dict[str, Any]]] = []
    sample_rates: dict[float, str] = {}
    window_signatures: dict[tuple[Any, ...], str] = {}
    # Referenzposition zuerst, dann P02.. in fester Reihenfolge.
    order = [REFERENCE_SOURCE_POSITION] + sorted(p for p in selected if p != REFERENCE_SOURCE_POSITION)
    for source_id in order:
        is_reference = source_id == REFERENCE_SOURCE_POSITION
        position: dict[str, Any] = {"id": REFERENCE_POSITION_ID if is_reference else source_id}
        for channel, entry in sorted(selected[source_id].items()):
            name = str(entry.get("measurement_name") or f"{source_id}_{channel}")
            n_before = len(metadata_warnings)
            meta = _measurement_meta(client, entry["uuid"])
            if calibration is not None:
                try:
                    recorded = entry.get("rew_provenance")
                    angle = recorded.get("mic_orientation_deg") if isinstance(recorded, dict) else None
                    if type(angle) is not int or angle != calibration["orientation_deg"]:
                        raise ValueError("Mikrofonausrichtung fehlt oder wechselt innerhalb der Reihe")
                    mic.check_measurement(calibration, entry.get("rew_chain"), meta)
                except ValueError as exc:
                    raise RewImportError(f"{name}: {exc}") from exc
            _check_metadata(meta, name, sample_rates, metadata_warnings, confirmed_mic=calibration is not None)
            assert meta is not None  # _check_metadata sperrt sonst
            if calibration is None:
                angle = mic.file_orientation(meta["micCalPath"])
                if angle is not None:
                    known_angles.add(angle)
                if len(known_angles) > 1:
                    raise RewImportError("Kalibrierdateien für 0° und 90° in derselben Messreihe")
            if without_cal:
                metadata_warnings.append(f"{name}: {mic.LIMITS}")
                cal_info = {"cal_identitaet": "OHNE_KALIBRIERUNG"}
            else:
                cal_info = _check_calibration_identity(meta, name, expected_mic_serial, metadata_warnings)
            assignment = _check_assignment(meta, entry, name, metadata_warnings)
            used_entries.append((name, entry))
            try:
                windows = client.get_ir_windows(entry["uuid"])
                _require_plain_windows(windows, name)
                signature = _window_signature(windows)
                if signature is None:
                    raise RewImportError(
                        f"{name}: REW-IR-Fensterung unvollstaendig (erwartet "
                        f"{', '.join(_WINDOW_SIGNATURE_KEYS)}) - Vergleichbarkeit der "
                        "Frequenzgaenge nicht nachweisbar"
                    )
                window_signatures.setdefault(signature, name)
                if len(window_signatures) > 1:
                    listed = "; ".join(
                        f"{n}: " + ", ".join(f"{k}={v}" for k, v in zip(_WINDOW_SIGNATURE_KEYS, s))
                        for s, n in window_signatures.items()
                    )
                    raise RewImportError(
                        "Messungen mit unterschiedlicher REW-IR-Fensterung (Frequenzgaenge nicht vergleichbar): "
                        + listed
                    )
                fr = client.get_frequency_response(entry["uuid"])
                # Der gemeinsame Decoder verarbeitet auch Gruppenlaufzeiten in s.
                # SPL ist hier erforderlich. Die Kalibrierung wird separat geprüft.
                if fr.get("unit") != "SPL":
                    raise RewImportError(f"{name}: Frequenzgang meldet Einheit {fr.get('unit')!r}, erwartet SPL")
                _check_data_coverage(fr, name, metadata_warnings)
                data = _resample_channel(fr, name, with_phase)
                ir_normalised = None
                # #153: IR jeder Messung pruefen (Abtastrate gegen Angaben, Rauschabstand).
                ir = client.get_impulse_response(entry["uuid"])
                identity = _check_identity(meta, ir, entry, name, metadata_warnings)
                _check_ir_quality(ir, meta, name, metadata_warnings)
                if is_reference and channel in ("l", "r"):
                    data["impulse_response"] = _windowed_ir(ir, name, metadata_warnings)
                    # REW normiert ohne ausdrueckliche Angabe auf Peak 1,0 (belegt 09.12.2026).
                    ir_normalised = ir.get("normalised")
            except RewImportError:
                raise
            except (KeyError, TypeError, ValueError, IndexError, ArithmeticError) as exc:
                raise RewImportError(f"{name}: REW-Daten nicht verwertbar ({exc})") from exc
            notes = entry.get("notes_text")
            if notes:
                data["notes"] = str(notes)
            position[channel] = data
            provenance_rows.append(
                {
                    "position_id": position["id"],
                    "channel": channel,
                    "uuid": entry["uuid"],
                    "measurement_name": name,
                    **measurement_provenance(meta, windows.get("raw")),
                    **cal_info,
                    "zuordnung": assignment,
                    "identitaet": identity,
                    "_n_warn": (n_before, len(metadata_warnings)),
                    **({"ir_normalised": ir_normalised} if ir_normalised is not None else {}),
                }
            )
        positions.append(position)

    state_warnings = _state_warnings(used_entries, manifest.get("block"))
    metadata_warnings += state_warnings
    integrity = manifest_integrity(manifest_path, manifest)
    global_reasons: list[str] = []
    if integrity["status"] != INTEGRITY_UNCHANGED:
        global_reasons.append(f"Manifest-Integritaet {integrity['status']}: {integrity['grund']}")
    if expected_mic_serial is None and not without_cal:
        global_reasons.append("Kalibrierdatei nicht gegen die Mikrofon-Seriennummer geprueft")
    global_reasons += [w for w in state_warnings if w.startswith("Zustand zwischen")]
    metadata_warnings += [r for r in global_reasons if r.startswith("Manifest-Integritaet")]
    # Statusfortpflanzung (#153): jede Messung traegt ihren eigenen Status; Gruende des
    # ganzen Imports gelten fuer alle Messungen. Der Gesamtstatus ist der schlechteste.
    for row in provenance_rows:
        lo, hi = row.pop("_n_warn")
        own = metadata_warnings[lo:hi] + [w for w in state_warnings if w.startswith(f"{row['measurement_name']}:")]
        reasons = own + global_reasons
        row["import_status"] = "EINGESCHRAENKT" if reasons else "GUELTIG"
        row["import_gruende"] = reasons
    import_status = "EINGESCHRAENKT" if any(r["import_status"] != "GUELTIG" for r in provenance_rows) else "GUELTIG"

    result: dict[str, Any] = {
        "positions": positions,
        "provenance": {
            # Nur die Paketversion, kein Git-Commit/Python: derselbe REW-Stand
            # ergibt beim erneuten Import dieselben Bytes (run_id stabil).
            # Commit und Python stehen in report.json (pipeline.py).
            "tool": "spatial_analyzer import-rew",
            "analyzer_version": __version__,
            "manifest_run_id": manifest.get("run_id"),
            "aba_state": aba_state,
            "timing_qc": manifest.get("timing_qc"),
            "rew_versions": manifest.get("rew_versions"),
            "rew_settings": manifest.get("rew_settings"),
            "phase_imported": with_phase,
            "measurements": provenance_rows,
            "metadata_warnings": metadata_warnings,
            "manifest_integritaet": integrity,
            "import_status": import_status,
            "mic_serial_expected": expected_mic_serial,
            **({"mic_calibration": calibration} if calibration else {}),
        },
    }
    if room_dimensions_m is not None:
        result["room_dimensions_m"] = [float(v) for v in room_dimensions_m]
    gate = lr_state_gate(manifest, selected, manifest_path)
    if gate is not None:
        result["lr_check_gate"] = gate
    return result


def import_warnings(manifest: dict[str, Any], aba_state: str | None = None) -> list[str]:
    """Hinweise, die der Import nicht in die Pipeline-JSON uebernimmt:
    fehlende Timing-Freigabe (Phase verworfen) und QC-/Metadaten-Warnungen
    der verwendeten Messungen aus der guided session."""
    warnings: list[str] = []
    if not timing_ok(manifest):
        timing = manifest.get("timing_qc") or {}
        reason = timing.get("reason", "kein Timing-QC im Manifest") if isinstance(timing, dict) else "ungueltig"
        warnings.append(
            f"Phase nicht uebernommen (Timing-QC nicht OK: {reason}) - Do-No-Harm-Gate wird INCONCLUSIVE, "
            "Exporte bleiben gesperrt"
        )
    for entry in manifest.get("entries", []):
        if not _uses_entry(entry, aba_state):
            continue
        name = entry.get("measurement_name")
        for finding in entry.get("qc_findings") or []:
            if isinstance(finding, dict) and finding.get("severity") != "ok":
                warnings.append(f"{name}: QC {finding.get('check')}: {finding.get('message')}")
        for finding in entry.get("metadata_findings") or []:
            if isinstance(finding, dict):
                warnings.append(f"{name}: Metadaten {finding.get('field', '')}: {finding.get('message', finding)}")
    return warnings


def apply_coordinates(result: dict[str, Any], coordinates: dict[str, Any]) -> None:
    """Uebertraegt Koordinaten (#155). Unbekannte IDs oder ungueltige Werte sperren den Import."""
    from spatial_analyzer.spatial_coverage import valid_position_m

    if not isinstance(coordinates, dict):
        raise RewImportError("Koordinaten: Wurzel muss ein Objekt {Positions-ID: [x, y, z]} sein")
    alias = {REFERENCE_SOURCE_POSITION: REFERENCE_POSITION_ID}
    by_id = {p["id"]: p for p in result["positions"]}
    for key, value in coordinates.items():
        pid = alias.get(key, key)
        if pid not in by_id:
            raise RewImportError(f"Koordinaten: Position {key!r} ist nicht im Import enthalten")
        if not valid_position_m(value):
            raise RewImportError(f"Koordinaten: {key!r} ist nicht [x, y, z] mit endlichen Zahlen in m")
        by_id[pid]["position_m"] = [float(v) for v in value]
    missing = sorted(pid for pid, p in by_id.items() if "position_m" not in p)
    result["provenance"]["koordinaten_fehlen"] = missing


def import_from_manifest(
    manifest_path: str | Path,
    output_path: str | Path,
    client: _RewClient,
    room_dimensions_m: tuple[float, float, float] | None = None,
    aba_state: str | None = None,
    t_e0_db: float | None = None,
    expected_mic_serial: str | None = None,
    coordinates: dict[str, Any] | None = None,
    axial_geometry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Liest das Manifest, holt die Messungen aus REW und schreibt das JSON.

    `coordinates`: Positions-ID -> [x, y, z] in m (#155, raeumliche Abdeckung). Die
    Referenzposition darf als 'sofa_mitte' oder unter ihrer Manifest-ID angegeben werden.

    `axial_geometry`: separate Quellkoordinaten und Maßspannen für #103, nur Diagnose.
    `t_e0_db`: Wiederholstreuung fuer das Urteil der L+R-Summenpruefung (Rev. 49)."""
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RewImportError(f"Manifest nicht lesbar: {exc}") from exc
    if not isinstance(manifest, dict):
        raise RewImportError("Manifest-Wurzel ist kein Objekt")
    if axial_geometry is not None:
        try:
            validate_geometry(axial_geometry, list(room_dimensions_m) if room_dimensions_m else None)
        except ValueError as exc:
            raise RewImportError(f"axial_geometry: {exc}") from exc
    result = build_pipeline_input(manifest, client, room_dimensions_m, aba_state, manifest_path, expected_mic_serial)
    if axial_geometry is not None:
        result["axial_geometry"] = axial_geometry
    result["provenance"]["manifest_sha256"] = file_sha256(manifest_path)
    if coordinates is not None:
        apply_coordinates(result, coordinates)
    if t_e0_db is not None:
        result["lr_check_t_e0_db"] = float(t_e0_db)
    atomic_write_text(output_path, json.dumps(result))
    return result
