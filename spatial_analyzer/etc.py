"""Fruehe Reflexionen aus der ETC und raeumliche Konsistenz von Frequenzbefunden.

Die beiden Auswertungen sind getrennt. Der Positionsanteil allein kann
eine lokal sichtbare Raummode nicht von Interferenz unterscheiden (#136).

Der Reflexions-Schwellenwert (threshold_db) ist eine Modellannahme/
Platzhalter (siehe Spezifikation G.2 - Kalibrierung anhand realer
Wohnzimmer-Messdaten ist ein offener Punkt, nicht Teil dieses Moduls).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.signal import hilbert

SPATIALLY_INCONSISTENT = "spatially_inconsistent"
DEFAULT_REFLECTION_WINDOW_MS = (2.0, 15.0)
DEFAULT_REFLECTION_THRESHOLD_DB = -20.0  # Platzhalter, siehe Modul-Docstring
DEFAULT_FREQ_TOLERANCE_HZ = 2.0
DEFAULT_CONSISTENCY_THRESHOLD = 0.7  # Anteil der Positionen fuer "ortsfest"
# Externe Testdaten B1 (09.12.2026): mit 1-2 Positionen ist der Anteil trivial
# 100 % bzw. 50/100 % - keine raeumliche Aussage. Gleicher Arbeitswert wie
# eq_solver.MIN_POSITIONS_FOR_NO_HARM (Test haelt beide gleich).
MIN_POSITIONS_FOR_SPATIAL_CLASSIFICATION = 3
# Externe Testdaten B8 (09.12.2026, Great Hall): bei dichten Peaks trifft auch eine
# Zufallsfrequenz an den meisten Positionen einen Peak in +-Toleranz (dort im Median
# 87 %). Der Anteil muss deshalb zusaetzlich signifikant ueber dem Zufallsniveau liegen
# (einseitiger Binomialtest).
CHANCE_SIGNIFICANCE_ALPHA = 0.05


def compute_etc_db(ir_samples: np.ndarray, peak_index: int | None = None) -> np.ndarray:
    """Energy-Time-Curve in dB, auf den Peak der Hilbert-Envelope normiert.

    Verwendet die Betragshuellkurve des analytischen Signals (Hilbert-
    Transformierte), nicht den rohen IR-Betrag - Standardvorgehen fuer ETC.
    """
    ir_samples = np.asarray(ir_samples, dtype=np.float64)
    envelope = np.abs(np.asarray(hilbert(ir_samples)))
    if peak_index is None:
        peak_index = int(np.argmax(envelope))
    peak_value = envelope[peak_index]
    if peak_value <= 0:
        raise ValueError("Peak-Envelope-Wert ist <= 0, ETC nicht definiert")
    with np.errstate(divide="ignore"):
        etc_db = 20.0 * np.log10(np.maximum(envelope, 1e-12) / peak_value)
    return etc_db


@dataclass
class ReflectionCandidate:
    delay_ms: float
    level_db: float
    notch_spacing_hz: float


def detect_early_reflections(
    etc_db: np.ndarray,
    sample_interval_s: float,
    peak_index: int,
    window_ms: tuple[float, float] = DEFAULT_REFLECTION_WINDOW_MS,
    threshold_db: float = DEFAULT_REFLECTION_THRESHOLD_DB,
) -> list[ReflectionCandidate]:
    """Findet lokale ETC-Maxima im Fenster [window_ms] relativ zum
    Direktschall-Peak, die ueber threshold_db liegen (relativ zum Peak = 0 dB).
    """
    sample_interval_ms = sample_interval_s * 1000.0
    start_idx = peak_index + int(np.floor(window_ms[0] / sample_interval_ms))
    end_idx = peak_index + int(np.ceil(window_ms[1] / sample_interval_ms))
    start_idx = max(start_idx, 0)
    end_idx = min(end_idx, etc_db.size)
    if start_idx >= end_idx:
        return []

    segment = etc_db[start_idx:end_idx]
    candidates: list[ReflectionCandidate] = []
    for i in range(1, segment.size - 1):
        if segment[i] <= threshold_db:
            continue
        # Befund #52: links streng, rechts >= - ein Plateau zaehlt einmal (erste Stelle).
        if segment[i] > segment[i - 1] and segment[i] >= segment[i + 1]:
            sample_idx = start_idx + i
            delay_ms = (sample_idx - peak_index) * sample_interval_ms
            if delay_ms <= 0:
                continue
            notch_spacing_hz = 1000.0 / delay_ms
            candidates.append(
                ReflectionCandidate(
                    delay_ms=float(delay_ms),
                    level_db=float(segment[i]),
                    notch_spacing_hz=float(notch_spacing_hz),
                )
            )
    return candidates


def chance_presence(
    peaks_per_position: list[list[float]],
    band_hz: tuple[float, float],
    freq_tolerance_hz: float = DEFAULT_FREQ_TOLERANCE_HZ,
) -> float:
    """Zufallsniveau des Anteils: mittlerer Anteil des Bandes, den die
    +-Toleranz-Fenster um die Peaks einer Position abdecken. So wahrscheinlich
    hat eine beliebige Frequenz an einer Position 'einen Peak in der Naehe'."""
    lo, hi = band_hz
    if not peaks_per_position or hi <= lo:
        raise ValueError("peaks_per_position leer oder Band ungueltig")
    shares = []
    for freqs in peaks_per_position:
        covered, end = 0.0, lo
        for f in sorted(freqs):
            a, b = max(f - freq_tolerance_hz, end), min(f + freq_tolerance_hz, hi)
            if b > a:
                covered += b - a
                end = b
        shares.append(covered / (hi - lo))
    return float(np.mean(shares))


def _binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) fuer X ~ Bin(n, p)."""
    return float(sum(math.comb(n, i) * p**i * (1.0 - p) ** (n - i) for i in range(k, n + 1)))


def classify_bass_dip(
    freq_hz: float,
    position_freqs_hz: list[float],
    theoretical_mode_candidates_hz: list[float],
    freq_tolerance_hz: float = DEFAULT_FREQ_TOLERANCE_HZ,
    consistency_threshold: float = DEFAULT_CONSISTENCY_THRESHOLD,
    *,
    n_positions: int,
    chance_presence_fraction: float | None = None,
) -> str:
    """Klassifiziert einen bei einer Referenzposition gefundenen Einbruch
    (freq_hz) anhand echter raeumlicher Konsistenz ueber alle Positionen.

    `position_freqs_hz`: die (ggf. leicht unterschiedliche) Einbruchsfrequenz
    je Position, nur fuer Positionen, an denen ueberhaupt ein Einbruch in der
    Naehe gefunden wurde (Liste kann kuerzer als 11 sein), hoechstens ein
    Eintrag je Position.
    `n_positions`: Zahl ALLER ausgewerteten Positionen, auch der ohne Peak.
    Sie ist der Nenner des Anteils (Befund #49: ein Peak an nur einer
    Position darf nicht als ortsfest gelten).
    `chance_presence_fraction`: Zufallsniveau (siehe `chance_presence`). Ist es
    angegeben, muss der Anteil zusaetzlich signifikant darueber liegen
    (einseitig, CHANCE_SIGNIFICANCE_ALPHA); sonst "unclassified" - die Daten
    trennen dann nicht zwischen Mode und Zufall (Befund B8).
    `theoretical_mode_candidates_hz`: Modellwerte aus RoomModel (siehe
    models.py) - nur zur Einordnung, nicht als Beweis.

    Unter der Konsistenzschwelle: "spatially_inconsistent" ohne Ursachenurteil.
    Sonst "mode_candidate", "mode_candidate_unmodeled" oder "unclassified".
    Dies ist eine Modellklassifikation, kein gesicherter physikalischer
    Nachweis (siehe docs/SPECIFICATION.md Abschnitt 2, "Physikalische
    Ehrlichkeit").
    """
    if n_positions < 1 or len(position_freqs_hz) > n_positions:
        raise ValueError(
            f"n_positions={n_positions} passt nicht zu {len(position_freqs_hz)} Positions-Frequenzen"
        )
    if not position_freqs_hz or n_positions < MIN_POSITIONS_FOR_SPATIAL_CLASSIFICATION:
        return "unclassified"

    close_enough = [abs(f - freq_hz) <= freq_tolerance_hz for f in position_freqs_hz]
    presence_fraction = sum(close_enough) / n_positions

    near_theoretical_mode = any(
        abs(freq_hz - cand) <= freq_tolerance_hz for cand in theoretical_mode_candidates_hz
    )

    if presence_fraction >= consistency_threshold:
        if chance_presence_fraction is not None:
            p0 = min(max(float(chance_presence_fraction), 0.0), 1.0)
            if _binomial_tail(sum(close_enough), n_positions, p0) > CHANCE_SIGNIFICANCE_ALPHA:
                return "unclassified"
        return "mode_candidate" if near_theoretical_mode else "mode_candidate_unmodeled"
    return SPATIALLY_INCONSISTENT
