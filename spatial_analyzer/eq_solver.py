"""PEQ-Vorschlagslogik mit strikten "Do-No-Harm"-Sicherheitsregeln.

Siehe docs/SPECIFICATION.md Abschnitt 3.F und die Projekt-EQ-Regeln
(raum_akustik.md): im Modenbereich (20-200 Hz) ausschliesslich Cut-only-
Absenkungen, nur auf raeumlich konsistenten UND abklingbestaetigten
Raummoden (siehe bass_resonance.py/etc.py) - niemals auf wandernde
Kammfilter-Kerben oder unbestaetigte Einbrueche. Oberhalb 200 Hz begrenzte
Filterguete Q.

Jeder vorgeschlagene Filter wird vor der Aufnahme in die Ergebnisliste
gegen die Mehrpunkt-Vorschau (biquad_preview.py) geprueft
(validate_no_harm()). Das Ergebnis ist ein Drei-Stufen-Status
(SAFE/UNSAFE/INCONCLUSIVE, siehe NoHarmStatus): nur SAFE ist freigegeben;
bei UNSAFE/INCONCLUSIVE kennzeichnen pipeline.py und die Exporte die
Artefakte deutlich als NICHT FREIGEGEBEN.
"""

from __future__ import annotations

import dataclasses
import hashlib
from dataclasses import dataclass, field
from typing import Any
from enum import Enum

import numpy as np

from spatial_analyzer.biquad_preview import PeakingFilter, simulate_multi_position_preview
from spatial_analyzer.filter_digest import peaking_filters_digest
from spatial_analyzer.models import FieldMeaning

DEFAULT_MODE_BAND_HZ = (20.0, 200.0)
DEFAULT_MAX_MODE_CUT_DB = 9.0
DEFAULT_MAX_MODE_Q = 8.0
# Entscheidung A (Nutzer, 10.12.2026; #144, ISM-Blindtest Stufe 5/6): Der Bass wird
# zunaechst nur diagnostiziert. Modenband-Cuts werden nicht als EQ vorgeschlagen oder
# exportiert, bis eine Behandlungsmethode mit nachgewiesenem Nutzen vorliegt (eigene
# Vorab-Festlegung). Die Befunde stehen als Diagnose im Bericht (`describe_mode_findings`).
BASS_MODE_EQ_ENABLED = False
DEFAULT_MAX_BROADBAND_Q = 2.0
DEFAULT_MAX_BROADBAND_GAIN_DB = 6.0  # Absenkung (Cut) im Breitbandvorschlag
# Kontrollinstanz/SPEZIFIKATION.md 10.5: breitbandig nur auf 1/3-Okt.-geglaetteter Kurve und
# Anhebung hoechstens +3 dB (Fable B7: schmale Kerbe bei 3 kHz loeste +6 dB, Q 2 aus).
DEFAULT_MAX_BROADBAND_BOOST_DB = 3.0
# Externe Testdaten B3 (09.12.2026): Anhebungen nur bis 5 kHz. Darueber ist die
# Raum-Mehrpunktmessung von Mikrofon-Richtwirkung/-Kalibrierung und Luftdaempfung
# gepraegt, ein Boost kostet Hochton-Headroom. Absenkungen bleiben erlaubt.
DEFAULT_MAX_BOOST_FC_HZ = 5000.0
DEFAULT_MIN_FC_SPACING_OCT = 0.5
# Issue #157: Breitbandvorschlag nur aus dem Konsens aller Positionen (Vorzeichen ueberall gleich,
# kleinster Betrag), 1/3 Oktave geglaettet und davon nur der Anteil BROADBAND_CONSENSUS_SHRINK.
# Das ungeglaettete Mittel fuehrte zu Filtern auf Zufallsspitzen, die an den meisten Raumpunkten
# schadeten (Entwicklung explorativ; Abnahme mit frischen Daten vorab festgelegt).
BROADBAND_SMOOTHING_FRAC = 3
BROADBAND_CONSENSUS_SHRINK = 0.5
DEFAULT_SPATIAL_HARM_TOLERANCE_DB = 0.5
DEFAULT_TARGET_HARM_TOLERANCE_DB = 0.5  # Arbeitswert: max. Zunahme der RMS-Zielabweichung
MIN_POSITIONS_FOR_NO_HARM = 3  # Arbeitswert: darunter keine belastbare raeumliche Aussage
# Positionskriterium (#142, Kontrollinstanz SPEZIFIKATION 10.2 Betragspruefung und K3,
# Entscheidung Projektleiter 10.12.2026; ersetzt das frequenzlokale Streuungskriterium und
# das Wirkbereichs-Kriterium B2): JEDE Position darf sich je Ausgang (L, R, L+R) und Band in
# der vorhergesagten RMS-Zielabweichung (fraktional-oktavgeglaettet) um hoechstens diese
# Toleranz verschlechtern. 1,0 dB = K3-Grenze 1,5 dB minus 0,5 dB Reserve fuer den
# Vorhersagefehler. Kein Positionsanteil wird toleriert (K3: keine Position).
# Grund (ISM-Blindtest Stufe 4): die Streuung einer L+R-Summe in dB je Frequenz ist an
# Ausloeschungen schlecht konditioniert und blockierte 13/15 unschaedliche Faelle.
DEFAULT_POSITION_HARM_TOLERANCE_DB = 1.0
# (untere, obere Grenze in Hz, Glaettung 1/N Oktave). 30-150/150-500 Hz wie 10.2, darueber
# 1/6 Okt. wie K3 (10.4). 20-30 Hz als EIGENES Band, weil Modenfilter ab 20 Hz vorgeschlagen
# werden (ein breiteres Band 20-150 wuerde die Zunahme verduennen). Jeweils nur im von den
# Daten abgedeckten Teil.
# #179 (Entscheidung Projektleitung 18.12.2026, Variante P1 aus Kontrollinstanz/DNH_HF2_20261212):
# oberhalb 500 Hz Oktavbaender statt eines Bands 500-20000 Hz, weil ein lokaler Hochtonschaden in
# einem 5,3 Oktaven breiten Band verduennt wurde (P0 uebersah 47 % der lokalen Schaeden). Toleranz
# unveraendert 1,0 dB. Preis: mehr Blockaden unschaedlicher Filter (Fehlalarm ca. 45 % in DNH-HF2).
POSITION_CHECK_BANDS_HZ: tuple[tuple[float, float, int], ...] = (
    (20.0, 30.0, 12),
    (30.0, 150.0, 12),
    (150.0, 500.0, 12),
    (500.0, 707.0, 6),
    (707.0, 1414.0, 6),
    (1414.0, 2828.0, 6),
    (2828.0, 5657.0, 6),
    (5657.0, 11314.0, 6),
    (11314.0, 20000.0, 6),
)
POSITION_CHECK_POINTS_PER_OCTAVE = 48
# Ziel der L+R-Summe: zwei kohaerente gleich laute Kanaele (wie die L/R-Ziele bezogen).
LR_SUM_TARGET_OFFSET_DB = float(20.0 * np.log10(2.0))
REFERENCE_POSITION_ID = "sofa_mitte"
# Umfang der Pruefung: "left_right" = Vorschau ueber filters_l/filters_r ist gelaufen;
# "none" = keine (vollstaendige) Pruefung, z. B. keine Filter oder INCONCLUSIVE.
CHECKED_SCOPE_LEFT_RIGHT = "left_right"
CHECKED_SCOPE_NONE = "none"


@dataclass
class ModeConfirmation:
    """Ein per bass_resonance.py/etc.py bestaetigter Modenkandidat.

    `classification` stammt aus etc.classify_bass_dip() ("mode_candidate"
    oder "mode_candidate_unmodeled"); `decay_confirmed` aus
    bass_resonance.evaluate_decay_against_threshold().exceeds_perceptual_threshold.
    Nur wenn BEIDES zutrifft, wird ein Cut vorgeschlagen (siehe Modul-
    Docstring: "raeumlich konsistent UND abklingbestaetigt").
    """

    freq_hz: float
    classification: str
    decay_confirmed: bool | None
    q_factor: float | None = None


@dataclass
class EqProposal:
    filter: PeakingFilter
    reason: str
    meaning: FieldMeaning = FieldMeaning.MODEL  # der Filter ist ein Vorschlag, kein Messwert


def propose_mode_cuts(
    freq_hz: np.ndarray,
    averaged_spl_db: np.ndarray,
    target_spl_db: np.ndarray,
    confirmations: list[ModeConfirmation],
    band_hz: tuple[float, float] = DEFAULT_MODE_BAND_HZ,
    max_cut_db: float = DEFAULT_MAX_MODE_CUT_DB,
    max_q: float = DEFAULT_MAX_MODE_Q,
    default_q: float = 4.0,
) -> list[EqProposal]:
    """Cut-only PEQ-Vorschlaege fuer bestaetigte Raummoden im Modenbereich.

    Nur Confirmations mit classification in
    ("mode_candidate", "mode_candidate_unmodeled") UND decay_confirmed is
    True werden beruecksichtigt - alles andere (raeumlich uneinheitliche Befunde,
    unbestaetigte oder nicht abklingbestaetigte Einbrueche) wird bewusst
    uebersprungen, auch wenn an der Stelle ein messbarer Peak vorliegt.
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    averaged_spl_db = np.asarray(averaged_spl_db, dtype=np.float64)
    target_spl_db = np.asarray(target_spl_db, dtype=np.float64)

    proposals: list[EqProposal] = []
    for conf in confirmations:
        if not (band_hz[0] <= conf.freq_hz <= band_hz[1]):
            continue
        if conf.classification not in ("mode_candidate", "mode_candidate_unmodeled"):
            continue
        if conf.decay_confirmed is not True:
            continue

        idx = int(np.argmin(np.abs(freq_hz - conf.freq_hz)))
        excess_db = averaged_spl_db[idx] - target_spl_db[idx]
        if excess_db <= 0:
            continue  # bereits auf oder unter Zielkurve, kein Cut noetig

        gain_db = -min(excess_db, max_cut_db)
        q = min(conf.q_factor, max_q) if conf.q_factor else default_q
        proposals.append(
            EqProposal(
                filter=PeakingFilter(type="peq", fc=conf.freq_hz, gain_db=gain_db, q=q),
                reason=(
                    f"Raeumlich konsistente, abklingbestaetigte Mode bei {conf.freq_hz:.1f} Hz "
                    f"({excess_db:.1f} dB ueber Zielkurve) - Cut-only."
                ),
            )
        )
    return proposals


@dataclass
class ModeFinding:
    """Diagnose (kein Filtervorschlag): bestaetigungsfaehiger Bassbefund im Modenband."""

    freq_hz: float
    excess_db: float  # Energiemittel minus Zielkurve an freq_hz
    classification: str
    decay_confirmed: bool | None
    meets_cut_rules: bool  # wuerde die Regeln von propose_mode_cuts erfuellen (nur Information)
    meaning: FieldMeaning = FieldMeaning.MODEL
    # #155: raeumliche Abdeckung (UNTER_GRENZE / UEBER_GRENZE / NICHT_PRUEFBAR), nur Kennzeichnung.
    abdeckung: str | None = None


def describe_mode_findings(
    freq_hz: np.ndarray,
    averaged_spl_db: np.ndarray,
    target_spl_db: np.ndarray,
    confirmations: list[ModeConfirmation],
    band_hz: tuple[float, float] = DEFAULT_MODE_BAND_HZ,
) -> list[ModeFinding]:
    """Bassbefunde im Modenband als Diagnose, ohne Gain/Q (Entscheidung A).

    Enthaelt jeden Kandidaten im Band, auch unbestaetigte; `meets_cut_rules`
    sagt nur, ob die Regeln von `propose_mode_cuts` erfuellt waeren. Das ist
    keine Freigabe und kein Nutzennachweis.
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    averaged_spl_db = np.asarray(averaged_spl_db, dtype=np.float64)
    target_spl_db = np.asarray(target_spl_db, dtype=np.float64)
    findings: list[ModeFinding] = []
    for conf in confirmations:
        if not (band_hz[0] <= conf.freq_hz <= band_hz[1]):
            continue
        idx = int(np.argmin(np.abs(freq_hz - conf.freq_hz)))
        excess_db = float(averaged_spl_db[idx] - target_spl_db[idx])
        meets = (
            conf.classification in ("mode_candidate", "mode_candidate_unmodeled")
            and conf.decay_confirmed is True
            and excess_db > 0
        )
        findings.append(
            ModeFinding(
                freq_hz=conf.freq_hz,
                excess_db=excess_db,
                classification=conf.classification,
                decay_confirmed=conf.decay_confirmed,
                meets_cut_rules=meets,
            )
        )
    return findings


def propose_broadband_correction(
    freq_hz: np.ndarray,
    averaged_spl_db: np.ndarray,
    target_spl_db: np.ndarray,
    band_hz: tuple[float, float] = (200.0, 20000.0),
    max_q: float = DEFAULT_MAX_BROADBAND_Q,
    max_boost_db: float = DEFAULT_MAX_BROADBAND_BOOST_DB,
    max_cut_db: float = DEFAULT_MAX_BROADBAND_GAIN_DB,
    max_boost_fc_hz: float = DEFAULT_MAX_BOOST_FC_HZ,
    min_fc_spacing_oct: float = DEFAULT_MIN_FC_SPACING_OCT,
    max_filters: int = 6,
    deviation_threshold_db: float = 1.0,
    excluded_freqs_hz: list[float] | None = None,
) -> list[EqProposal]:
    """Breitbandige Korrektur oberhalb des Modenbereichs: greedy Auswahl der
    groessten Abweichungen zur Zielkurve, mit begrenzter Guete (max_q) und
    begrenztem Gain, Mindestabstand zwischen Filtern (Oktaven) und
    Ausschluss raeumlich uneinheitlicher Befunde (`excluded_freqs_hz`, z. B.
    aus etc.classify_bass_dip()=="spatially_inconsistent" - Boosts werden
    dort NICHT vorgeschlagen, siehe Projekt-EQ-Regeln).
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    averaged_spl_db = np.asarray(averaged_spl_db, dtype=np.float64)
    target_spl_db = np.asarray(target_spl_db, dtype=np.float64)
    excluded_freqs_hz = excluded_freqs_hz or []

    band_mask = (freq_hz >= band_hz[0]) & (freq_hz <= band_hz[1])
    deviation = np.full_like(averaged_spl_db, np.nan)
    deviation[band_mask] = averaged_spl_db[band_mask] - target_spl_db[band_mask]

    chosen_fc_log: list[float] = []
    proposals: list[EqProposal] = []

    working = deviation.copy()
    # Uebersprungene Kandidaten (zu nah, ausgeschlossene Frequenz, Boost ueber max_boost_fc_hz)
    # verbrauchen kein Filterbudget; die Schleife endet, wenn nichts mehr uebrig ist.
    while len(proposals) < max_filters:
        with np.errstate(invalid="ignore"):
            idx = np.nanargmax(np.abs(working)) if np.any(~np.isnan(working)) else None
        if idx is None:
            break
        dev = working[idx]
        if np.isnan(dev) or abs(dev) < deviation_threshold_db:
            break
        fc = float(freq_hz[idx])

        too_close = any(abs(np.log2(fc / f)) < min_fc_spacing_oct for f in chosen_fc_log)
        is_excluded = any(abs(fc - ex) < 1.0 for ex in excluded_freqs_hz)
        boost_too_high = dev < 0 and fc > max_boost_fc_hz
        if too_close or is_excluded or boost_too_high:
            working[idx] = np.nan
            continue

        # dev > 0: zu laut -> Absenkung (begrenzt durch max_cut_db); dev < 0: zu leise -> Anhebung
        # (begrenzt durch max_boost_db). Vorher waren beide Grenzen vertauscht (wirkungslos, solange gleich).
        gain_db = float(np.clip(-dev, -max_cut_db, max_boost_db))
        proposals.append(
            EqProposal(
                filter=PeakingFilter(type="peq", fc=fc, gain_db=gain_db, q=max_q),
                reason=f"Groesste Abweichung zur Zielkurve bei {fc:.0f} Hz ({dev:+.1f} dB).",
            )
        )
        chosen_fc_log.append(fc)
        # Umliegenden Bereich um fc aus der weiteren Suche ausschliessen,
        # damit nicht mehrere Filter auf denselben breiten Buckel gesetzt
        # werden.
        exclude_mask = np.abs(np.log2(np.maximum(freq_hz, 1e-9) / fc)) < min_fc_spacing_oct
        working[exclude_mask] = np.nan

    return proposals


def smooth_power_db(freq_hz: np.ndarray, values_db: np.ndarray, fraction: int) -> np.ndarray:
    """Leistungsglaettung ueber +-1/(2*fraction) Oktave je Frequenzpunkt (letzte Achse).

    Nicht-positive Frequenzen bleiben ungeglaettet. Laufzeit O(n log n) ueber kumulierte Summen.
    NaN (fehlender Wert) macht nur die Fenster ungueltig, die ihn enthalten (#252, Befund Astra
    18.12.: vorher kontaminierte ein NaN die kumulierte Summe und damit alle spaeteren Fenster).
    -Inf zaehlt als Leistung 0, +Inf ist kein Pegel -> ValueError.
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    values_db = np.asarray(values_db, dtype=np.float64)
    if np.any(np.isposinf(values_db)):
        raise ValueError("values_db enthaelt +Inf; kein gueltiger Pegel")
    order = np.argsort(freq_hz)
    f = freq_hz[order]
    p = 10.0 ** (values_db[..., order] / 10.0)
    missing = np.isnan(p)
    p = np.where(missing, 0.0, p)
    zero = np.zeros(p.shape[:-1] + (1,))
    csum = np.concatenate([zero, np.cumsum(p, axis=-1)], axis=-1)
    cmiss = np.concatenate([zero, np.cumsum(missing, axis=-1)], axis=-1)
    half = 2.0 ** (1.0 / (2 * fraction))
    lo = np.searchsorted(f, f / half, side="left")
    hi = np.searchsorted(f, f * half, side="right")
    hi = np.maximum(hi, lo + 1)
    mean = (np.take(csum, hi, axis=-1) - np.take(csum, lo, axis=-1)) / (hi - lo)
    has_missing = (np.take(cmiss, hi, axis=-1) - np.take(cmiss, lo, axis=-1)) > 0
    # Rundungsreste der Differenz kumulierter Summen duerfen nicht negativ werden.
    mean = np.where(has_missing, np.nan, np.maximum(mean, 0.0))
    with np.errstate(divide="ignore"):
        out_sorted = np.where(f > 0, 10.0 * np.log10(mean), values_db[..., order])
    out = np.empty_like(out_sorted)
    out[..., order] = out_sorted
    return out


def consensus_deviation_db(
    freq_hz: np.ndarray,
    per_position_db: np.ndarray,
    target_spl_db: np.ndarray,
    smoothing_fraction: int = BROADBAND_SMOOTHING_FRAC,
) -> np.ndarray:
    """Abweichung zur Zielkurve, die ALLE Positionen teilen (Issue #157).

    Je Frequenz: haben alle (geglaetteten, pegelangeglichenen) Positionen dasselbe Vorzeichen,
    gilt die betragskleinste Abweichung, sonst 0. Fehlt an einer Frequenz der geglaettete Wert
    einer Position, ist der Konsens dort NaN (keine Aussage), nicht 0 (#252).
    """
    dev = smooth_power_db(freq_hz, per_position_db, smoothing_fraction) - np.asarray(target_spl_db, dtype=np.float64)
    pos = np.all(dev > 0, axis=0)
    neg = np.all(dev < 0, axis=0)
    cons = np.where(pos, np.min(dev, axis=0), np.where(neg, np.max(dev, axis=0), 0.0))
    return np.where(np.any(np.isnan(dev), axis=0), np.nan, cons)


def propose_consensus_broadband_correction(
    freq_hz: np.ndarray,
    per_position_db: np.ndarray,
    target_spl_db: np.ndarray,
    shrink: float = BROADBAND_CONSENSUS_SHRINK,
    **kwargs: Any,
) -> list[EqProposal]:
    """Breitbandvorschlag aus dem Positionskonsens (Issue #157).

    `per_position_db`: (n_pos, n_freq), pegelangeglichen (z. B. averaging.align_spl). Korrigiert wird
    nur `shrink` x Konsensabweichung; sonst wie `propose_broadband_correction` (Grenzen, Abstand,
    Frequenzausschluss ueber kwargs).
    """
    target = np.asarray(target_spl_db, dtype=np.float64)
    cons = consensus_deviation_db(freq_hz, per_position_db, target)
    proposals = propose_broadband_correction(freq_hz, target + shrink * cons, target, **kwargs)
    return [
        dataclasses.replace(p, reason=p.reason.replace("Groesste Abweichung", "Groesste gemeinsame Abweichung aller Positionen (Konsens, anteilig)"))
        for p in proposals
    ]


class NoHarmStatus(str, Enum):
    """Drei-Stufen-Freigabestatus der Do-No-Harm-Pruefung.

    - SAFE: geprueft und innerhalb der Toleranzen.
    - UNSAFE: Schaden erkannt (globale Zunahme der raeumlichen Streuung,
      Verschlechterung der Zielabweichung des Positionsmittels oder einer
      einzelnen Position, siehe validate_no_harm).
    - INCONCLUSIVE: nicht belastbar pruefbar (z. B. keine Phase, weniger
      als `MIN_POSITIONS_FOR_NO_HARM` Positionen, nicht-endliche Werte).
      Wie UNSAFE ist das NICHT freigegeben - ein fehlendes Urteil ist
      kein "sicher".
    """

    SAFE = "SAFE"
    UNSAFE = "UNSAFE"
    INCONCLUSIVE = "INCONCLUSIVE"

    @property
    def is_released(self) -> bool:
        return self is NoHarmStatus.SAFE


@dataclass(frozen=True)
class NoHarmResult:
    """Ergebnis der Do-No-Harm-Pruefung.

    `checked_scope` und `checked_filters_sha256` sind KEIN Konstruktorargument
    (init=False): sie werden nur in validate_no_harm() gesetzt und belegen, dass
    die Vorschau tatsaechlich ueber die Filter lief. Ein selbst gebautes Ergebnis
    traegt scope "none" und sha None. Grenze: In-Prozess-Python kann eine gezielte
    Faelschung (z. B. object.__setattr__) nicht verhindern; die Bindung unterscheidet
    fuer normale Aufrufer eine durchgefuehrte von einer behaupteten Pruefung.
    """

    status: NoHarmStatus
    reason: str
    n_positions: int
    spread_before_db: float | None = None  # NaN-frei oder None
    spread_after_db: float | None = None
    max_local_spread_increase_db: float | None = None
    max_local_spread_increase_hz: float | None = None
    target_dev_before_db: float | None = None
    target_dev_after_db: float | None = None
    max_position_dev_increase_db: float | None = None
    max_position_dev_increase_id: str | None = None
    # Ausgang ("L", "R", "L+R") und Band ("20-150 Hz", ...) der groessten Positionszunahme.
    max_position_dev_increase_output: str | None = None
    max_position_dev_increase_band: str | None = None
    checked_scope: str = field(default=CHECKED_SCOPE_NONE, init=False)
    checked_filters_sha256: str | None = field(default=None, init=False)  # Digest der geprueften L/R-Filter
    # True nur, wenn validate_no_harm() mit den Standard-Toleranzen und
    # min_positions >= MIN_POSITIONS_FOR_NO_HARM lief (Schritt-3-Befund F1:
    # eine gelockerte Pruefung darf keine Freigabe begruenden).
    checked_default_tolerances: bool = field(default=False, init=False)
    # Zielkurvenkriterium ist tatsaechlich gelaufen (target_db uebergeben).
    checked_target_curve: bool = field(default=False, init=False)
    # Digest der geprueften Messdaten (freq, Positionen, L/R komplex, Ziel) -
    # bindet den Nachweis an die Messung (Schritt-3-Befund F2).
    checked_data_sha256: str | None = field(default=None, init=False)

    @property
    def is_released(self) -> bool:
        return self.status.is_released


def inconclusive_result(reason: str, n_positions: int = 0) -> NoHarmResult:
    return NoHarmResult(NoHarmStatus.INCONCLUSIVE, reason, n_positions)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x))))


def _band_grid(freq_sorted: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Log. Gitter (POSITION_CHECK_POINTS_PER_OCTAVE je Oktave) im Band, beschraenkt auf den Datenbereich."""
    lo_eff, hi_eff = max(lo, float(freq_sorted[0])), min(hi, float(freq_sorted[-1]))
    if hi_eff < lo_eff:
        return np.empty(0)
    n = int(np.floor(np.log2(hi_eff / lo_eff) * POSITION_CHECK_POINTS_PER_OCTAVE))
    grid = lo_eff * 2.0 ** (np.arange(n + 1) / POSITION_CHECK_POINTS_PER_OCTAVE)
    if grid[-1] < hi_eff * (1 - 1e-12):
        grid = np.append(grid, hi_eff)  # Review PR #143: Band bis zum letzten Datenpunkt abdecken
    return grid


def _smoothed_db(freq_sorted: np.ndarray, power: np.ndarray, grid: np.ndarray, fraction: int) -> np.ndarray:
    """Fraktional-oktavgeglaetteter Pegel (Leistungsmittel im Fenster +-1/(2N) Okt.) je Zeile, auf `grid`.

    Gitterpunkte ohne Datenpunkt im Fenster werden NaN (der Aufrufer verwirft sie)."""
    half = 2.0 ** (1.0 / (2 * fraction))
    lo_idx = np.searchsorted(freq_sorted, grid / half, side="left")
    hi_idx = np.searchsorted(freq_sorted, grid * half, side="right")
    csum = np.concatenate([np.zeros((power.shape[0], 1)), np.cumsum(power, axis=1)], axis=1)
    count = hi_idx - lo_idx
    with np.errstate(divide="ignore", invalid="ignore"):
        mean = (csum[:, hi_idx] - csum[:, lo_idx]) / np.where(count > 0, count, 1)
        out = 10.0 * np.log10(mean)
    out[:, count == 0] = np.nan
    return out


def _position_harm(
    freq_hz: np.ndarray,
    target_db: np.ndarray,
    outputs: list[tuple[str, np.ndarray, np.ndarray, float]],
    position_ids: list[str],
) -> tuple[float, str, str, str, np.ndarray] | None:
    """Groesste vorhergesagte Zunahme der RMS-Zielabweichung ueber Positionen, Ausgaenge und Baender.

    `outputs`: (Name, vorher dB, nachher dB, Zieloffset dB), je (n_positions, n_freqs).
    Rueckgabe: (Zunahme dB, Position, Ausgang, Band, bewertete Gitterfrequenzen in Hz)
    oder None, wenn kein Band bewertbar ist."""
    f = np.asarray(freq_hz, dtype=np.float64)
    order = np.argsort(f)
    f_sorted = f[order]
    log_f = np.log(f_sorted)
    t_sorted = np.asarray(target_db, dtype=np.float64)[order]
    best: tuple[float, str, str, str] | None = None
    covered: list[np.ndarray] = []
    for lo, hi, fraction in POSITION_CHECK_BANDS_HZ:
        grid = _band_grid(f_sorted, lo, hi)
        if grid.size == 0:
            continue
        t_grid = np.interp(np.log(grid), log_f, t_sorted)
        for name, before_db, after_db, offset in outputs:
            sb = _smoothed_db(f_sorted, 10.0 ** (before_db[:, order] / 10.0), grid, fraction)
            sa = _smoothed_db(f_sorted, 10.0 ** (after_db[:, order] / 10.0), grid, fraction)
            ok = np.all(np.isfinite(sb), axis=0) & np.all(np.isfinite(sa), axis=0)
            if not np.any(ok):
                continue
            covered.append(grid[ok])
            tt = t_grid[ok] + offset
            inc = (np.sqrt(np.mean(np.square(sa[:, ok] - tt), axis=1))
                   - np.sqrt(np.mean(np.square(sb[:, ok] - tt), axis=1)))
            i = int(np.argmax(inc))
            if best is None or inc[i] > best[0]:
                best = (float(inc[i]), str(position_ids[i]), name, f"{lo:g}-{hi:g} Hz")
    if best is None:
        return None
    return (*best, np.unique(np.concatenate(covered)))


def validate_no_harm(
    freq_hz: np.ndarray,
    position_ids: list[str],
    l_complex: np.ndarray,
    r_complex: np.ndarray,
    filters_l: list[PeakingFilter],
    filters_r: list[PeakingFilter],
    fs: float = 48000.0,
    tolerance_db: float = DEFAULT_SPATIAL_HARM_TOLERANCE_DB,
    target_db: np.ndarray | None = None,
    target_tolerance_db: float = DEFAULT_TARGET_HARM_TOLERANCE_DB,
    min_positions: int = MIN_POSITIONS_FOR_NO_HARM,
    position_tolerance_db: float = DEFAULT_POSITION_HARM_TOLERANCE_DB,
) -> NoHarmResult:
    """Prueft, ob die vorgeschlagenen Filter die raeumliche Streuung (Std.
    ueber alle Positionen) der L+R-Summe oder die Zielkurvenabweichung
    verschlechtern, und liefert ein explizites Drei-Stufen-Urteil
    (`NoHarmStatus`) statt eines blossen `bool`.

    Kriterien (alle Toleranzen sind Arbeitswerte, keine physikalischen
    Grenzen):
    1. Globale Streuung: Mittel der Std. ueber alle Frequenzen
       (nachher - vorher > `tolerance_db` -> UNSAFE).
    2. (entfallen, #142) Die groesste Zunahme der Std. an EINER Frequenz wird
       nur noch berichtet (`max_local_spread_increase_*`), nicht mehr bewertet:
       an Ausloeschungen der L+R-Summe ist sie schlecht konditioniert (ISM-
       Blindtest Stufe 4: Fehlalarm 13/15 ohne Schutzgewinn). Schmalbandigen
       Schaden erfasst Kriterium 4 je Position.
    3. Zielkurve (nur wenn `target_db` auf dem Raster von `freq_hz`
       uebergeben wird): RMS-Abweichung des positionsgemittelten L- bzw.
       R-Pegels zur Zielkurve; Zunahme > `target_tolerance_db` -> UNSAFE.
    4. Je Position (nur mit `target_db`; #142, Kontrollinstanz 10.2 und K3):
       vorhergesagte RMS-Abweichung zur Zielkurve je Position, Ausgang (L, R,
       L+R mit Ziel + 6,02 dB) und Band (POSITION_CHECK_BANDS_HZ, fraktional-
       oktavgeglaettet). UNSAFE, wenn sie an IRGENDEINER Position um mehr als
       `position_tolerance_db` steigt. INCONCLUSIVE, wenn kein Band bewertbar
       ist oder ein Filter ausserhalb des bewerteten Bereichs liegt.

    INCONCLUSIVE (statt eines stillen NaN-Vergleichs): weniger als
    `min_positions` Positionen (Std. mit ddof=1 ist bei N=1 NaN, bei N=2
    keine belastbare raeumliche Aussage), nicht-endliche Eingaben oder
    nicht-endliche Zwischenwerte. Ohne Filter gibt es nichts zu
    verschlechtern: SAFE.
    """
    n_positions = int(np.asarray(l_complex).shape[0]) if np.ndim(l_complex) == 2 else 0
    if not filters_l and not filters_r:
        return NoHarmResult(
            NoHarmStatus.SAFE, "keine Filter vorgeschlagen - nichts zu verschlechtern", n_positions
        )
    if n_positions < min_positions:
        return inconclusive_result(
            f"nur {n_positions} Position(en) - fuer eine belastbare raeumliche Aussage "
            f"sind mindestens {min_positions} noetig",
            n_positions,
        )

    preview = simulate_multi_position_preview(
        freq_hz, position_ids, l_complex, r_complex, filters_l, filters_r, fs
    )
    std_before = np.std(preview.lr_before_db, axis=0, ddof=1)
    std_after = np.std(preview.lr_after_db, axis=0, ddof=1)
    if not (np.all(np.isfinite(std_before)) and np.all(np.isfinite(std_after))):
        return inconclusive_result("nicht-endliche Streuungswerte in der Vorschau", n_positions)

    spread_before = float(np.mean(std_before))
    spread_after = float(np.mean(std_after))
    delta = std_after - std_before
    worst = int(np.argmax(delta))
    max_local = float(delta[worst])
    max_local_hz = float(np.asarray(freq_hz, dtype=np.float64)[worst])

    dev_before = dev_after = None
    pos_harm: tuple[float, str, str, str, np.ndarray] | None = None
    if target_db is not None:
        target = np.asarray(target_db, dtype=np.float64)
        if target.shape != np.asarray(freq_hz).shape or not np.all(np.isfinite(target)):
            return inconclusive_result("target_db passt nicht zu freq_hz oder ist nicht endlich", n_positions)
        dev_before = max(
            _rms(np.mean(preview.l_before_db, axis=0) - target),
            _rms(np.mean(preview.r_before_db, axis=0) - target),
        )
        dev_after = max(
            _rms(np.mean(preview.l_after_db, axis=0) - target),
            _rms(np.mean(preview.r_after_db, axis=0) - target),
        )
        pos_harm = _position_harm(
            freq_hz, target,
            [("L", preview.l_before_db, preview.l_after_db, 0.0),
             ("R", preview.r_before_db, preview.r_after_db, 0.0),
             ("L+R", preview.lr_before_db, preview.lr_after_db, LR_SUM_TARGET_OFFSET_DB)],
            [str(p) for p in position_ids],
        )
        if pos_harm is None:
            return inconclusive_result("Positionspruefung: kein Pruefband von den Daten abgedeckt", n_positions)
        # Review PR #143: je Filter muss ein bewerteter Gitterpunkt innerhalb eines halben
        # 1/12-Oktav-Fensters liegen (auch bei Datenluecken, nicht nur zwischen Min und Max).
        covered_hz = pos_harm[4]
        max_gap_oct = 1.0 / 24.0
        outside = [flt.fc for flt in [*filters_l, *filters_r]
                   if flt.fc <= 0 or np.min(np.abs(np.log2(covered_hz / flt.fc))) > max_gap_oct + 1e-9]
        if outside:
            return inconclusive_result(
                f"Positionspruefung deckt {covered_hz[0]:.1f}-{covered_hz[-1]:.1f} Hz (mit Luecken) ab, "
                "Filter bei " + ", ".join(f"{fc:.1f}" for fc in outside) + " Hz ungeprueft",
                n_positions,
            )

    problems = []
    if spread_after - spread_before > tolerance_db:
        problems.append(
            f"mittlere raeumliche Streuung steigt {spread_before:.2f} dB -> {spread_after:.2f} dB"
        )
    if dev_before is not None and dev_after is not None and dev_after - dev_before > target_tolerance_db:
        problems.append(
            f"Zielkurvenabweichung steigt {dev_before:.2f} dB -> {dev_after:.2f} dB"
        )
    if pos_harm is not None and pos_harm[0] > position_tolerance_db:
        problems.append(
            f"Position {pos_harm[1]}: vorhergesagte Zielabweichung ({pos_harm[2]}, {pos_harm[3]}) "
            f"steigt um {pos_harm[0]:+.2f} dB (Grenze {position_tolerance_db:g} dB)"
        )

    if problems:
        status, reason = NoHarmStatus.UNSAFE, "; ".join(problems)
    else:
        status = NoHarmStatus.SAFE
        reason = f"raeumliche Streuung {spread_before:.2f} dB -> {spread_after:.2f} dB, innerhalb der Toleranzen"
    result = NoHarmResult(
        status, reason, n_positions, spread_before, spread_after, max_local, max_local_hz,
        dev_before, dev_after,
        None if pos_harm is None else pos_harm[0],
        None if pos_harm is None else pos_harm[1],
        None if pos_harm is None else pos_harm[2],
        None if pos_harm is None else pos_harm[3],
    )
    # Frozen dataclass und init=False: Bindung nur hier, direkt nach dem Erzeugen (siehe Klassen-Docstring).
    object.__setattr__(result, "checked_scope", CHECKED_SCOPE_LEFT_RIGHT)
    object.__setattr__(result, "checked_filters_sha256", peaking_filters_digest(filters_l, filters_r))
    object.__setattr__(
        result,
        "checked_default_tolerances",
        tolerance_db == DEFAULT_SPATIAL_HARM_TOLERANCE_DB
        and target_tolerance_db == DEFAULT_TARGET_HARM_TOLERANCE_DB
        and position_tolerance_db == DEFAULT_POSITION_HARM_TOLERANCE_DB
        and min_positions >= MIN_POSITIONS_FOR_NO_HARM,
    )
    object.__setattr__(result, "checked_target_curve", target_db is not None)
    object.__setattr__(
        result, "checked_data_sha256",
        measurement_data_digest(freq_hz, position_ids, l_complex, r_complex, target_db),
    )
    return result


def measurement_data_digest(
    freq_hz: np.ndarray,
    position_ids: list[str],
    l_complex: np.ndarray,
    r_complex: np.ndarray,
    target_db: np.ndarray | None,
) -> str:
    """SHA-256 ueber die Daten einer Do-No-Harm-Pruefung (deterministisch;
    -0.0 wird zu 0.0 normiert, Formen und Positions-IDs gehen mit ein)."""
    h = hashlib.sha256(b"spatial_analyzer.no_harm_data.v1\0")

    def _arr(x: np.ndarray | None, dtype: type) -> None:
        if x is None:
            h.update(b"none\0")
            return
        a = np.ascontiguousarray(np.asarray(x, dtype=dtype) + 0.0)  # -0.0 -> 0.0
        h.update(repr(a.shape).encode() + b"\0" + a.tobytes())

    _arr(freq_hz, np.float64)
    h.update(len(position_ids).to_bytes(8, "big"))
    for pid in position_ids:  # laengenpraefixiert: keine Kollision durch Trennzeichen in IDs
        b = str(pid).encode("utf-8")
        h.update(len(b).to_bytes(8, "big") + b)
    _arr(l_complex, np.complex128)
    _arr(r_complex, np.complex128)
    _arr(target_db, np.float64)
    return h.hexdigest()
