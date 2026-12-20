"""#103: Sichtbarkeit axialer Modellkandidaten (docs/SPECIFICATION.md, Abschnitt 3.D).

Nur Bericht, keine Filterentscheidung.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

import numpy as np

from spatial_analyzer.bass_resonance import find_peak_candidates, validated_decay_time
from spatial_analyzer.etc import DEFAULT_FREQ_TOLERANCE_HZ
from spatial_analyzer.models import RoomModel, require_finite_number

# Raumakustik-Doku: x = Breite, y = Länge, z = Höhe. RoomModel nennt die Länge zuerst.
XYZ = ("width", "length", "height")
CHANNELS = ("l", "r", "sub")
LOW_COUPLING = 0.12
SCOPE = (
    "Axiale Modellkandidaten der Ordnung 1 und 2. Tangentiale/oblique Moden nicht bewertet. "
    "Ein Peak innerhalb ±2 Hz ist kein Modennachweis. Geringe Quellkopplung ist nur ein "
    "Hinweis (Schwelle 0,12 aus dem Listening Room). Bandkonsistenz und Trennschärfe "
    "nach #103 Kriterien 3 und 4 sind nicht bewertet."
)


def validate_geometry(geometry: Any, dimensions: Any) -> None:
    """Fehlende Angaben bleiben offen. Widersprüchliche Angaben sind Eingabefehler."""
    if not isinstance(geometry, dict) or geometry.keys() - {"source_positions_m", "dimension_ranges_m"}:
        raise ValueError("Objekt mit source_positions_m und/oder dimension_ranges_m erwartet")
    spans = geometry.get("dimension_ranges_m", {})
    sources = geometry.get("source_positions_m", {})
    if not isinstance(spans, dict) or spans.keys() - set(XYZ):
        raise ValueError("dimension_ranges_m erwartet length, width oder height")
    if not isinstance(sources, dict) or sources.keys() - set(CHANNELS):
        raise ValueError("source_positions_m erwartet l, r oder sub")
    limits = {}
    if dimensions is not None:
        if not isinstance(dimensions, list) or len(dimensions) != 3:
            raise ValueError("room_dimensions_m ungültig")
        for axis, value in zip(("length", "width", "height"), dimensions):
            limits[axis] = require_finite_number(value, axis)
    for axis, span in spans.items():
        if not isinstance(span, list) or len(span) != 2:
            raise ValueError(f"{axis}: [Minimum, Maximum] in Metern erwartet")
        lo, hi = (require_finite_number(v, axis) for v in span)
        if not 0 < lo <= hi or (axis in limits and not lo <= limits[axis] <= hi):
            raise ValueError(f"{axis}: ungültige Spanne oder Nennmaß außerhalb der Spanne")
        limits[axis] = lo
    for channel, coords in sources.items():
        if not isinstance(coords, list) or len(coords) != 3:
            raise ValueError(f"{channel}: [x, y, z] in Metern erwartet")
        for axis, value in zip(XYZ, coords):
            distance = require_finite_number(value, f"{channel}.{axis}")
            if distance < 0 or (axis in limits and distance > limits[axis]):
                raise ValueError(f"{channel}: Quelle außerhalb des Raums ({axis})")


def minimum_coupling(distance: float, order: int, span: list[float]) -> float:
    """Minimum von |cos(π n x / D)| über alle D im geschlossenen Intervall."""
    lo, hi = span
    a, b = order * (distance / hi), order * (distance / lo)
    # Alle inneren Minima sind Druckknoten bei k + 1/2, sonst zählt ein Rand.
    if math.ceil(a - 0.5) + 0.5 <= b:
        return 0.0
    return min(abs(math.cos(math.pi * a)), abs(math.cos(math.pi * b)))


def _decay(ir: tuple[np.ndarray, float] | None, frequency: float) -> tuple[float | None, str | None]:
    if ir is None:
        return None, "keine IR"
    try:
        samples, dt = ir
        t = validated_decay_time(samples, dt, frequency)
    except ValueError:
        return None, "Abklingzeit nicht auswertbar"
    if not math.isfinite(t):
        return None, "Abklingzeit nicht belastbar"
    return float(t), None


def diagnose_axial(
    positions: list[dict[str, Any]], room: RoomModel | None, geometry: dict[str, Any] | None,
    band: tuple[float, float],
) -> dict[str, Any]:
    """Auch bei flachem Positionsmittel alle gemessenen Einzelquellen auswerten."""
    rows: list[dict[str, Any]] = []
    result: dict[str, Any] = {"hinweis": SCOPE, "geometrie": geometry, "faelle": rows, "bilanz": {}}
    if room is None:
        result["hinweis"] += " Nicht beurteilbar: Raumnennmaße fehlen."
        return result
    spans = (geometry or {}).get("dimension_ranges_m", {})
    sources = (geometry or {}).get("source_positions_m", {})
    modes = {key: f for key, f in room.axial_mode_candidates(max_order=2).items()
             if band[0] <= f <= band[1]}
    if not modes:
        result["hinweis"] += " Keine axialen Modellkandidaten im untersuchten Band."
        return result
    for position in positions:
        for channel in CHANNELS:
            if channel not in position:
                continue
            data = position[channel]
            raw = data.get("impulse_response")
            ir = None if raw is None else (np.asarray(raw["samples"], dtype=float), float(raw["sample_interval_s"]))
            freq = np.asarray(data["freq_hz"], dtype=float)
            # Ein nur stellenweise vorhandener Sub durchläuft die gemeinsame
            # Rasterprüfung der Pipeline nicht zwingend.
            usable = bool(np.all(freq > 0) and np.all(np.diff(freq) > 0))
            peaks = find_peak_candidates(freq, np.asarray(data["spl_db"], dtype=float), band_hz=band) if usable else []
            bins = freq[(freq >= band[0]) & (freq <= band[1])] if usable else np.array([])
            for mode, f in modes.items():
                axis, order = mode.split("_")
                coupling = None
                if channel in sources and axis in spans:
                    distance = sources[channel][XYZ.index(axis)]
                    coupling = minimum_coupling(distance, int(order), spans[axis])
                peak = min((p.freq_hz for p in peaks if abs(p.freq_hz - f) <= DEFAULT_FREQ_TOLERANCE_HZ),
                           key=lambda value: abs(value - f), default=None)
                reasons = []
                decay, issue = _decay(ir, f)
                if peak is not None:
                    status = "Peak beobachtet"
                else:
                    if not np.any(np.abs(bins[1:-1] - f) <= DEFAULT_FREQ_TOLERANCE_HZ):
                        reasons.append("kein auswertbarer Frequenzpunkt")
                    if coupling is None:
                        reasons.append("Quellposition/Geometrie fehlt")
                    if issue:
                        reasons.append(issue)
                    status = "nicht beurteilbar" if reasons else "nicht beobachtet, Ursache offen"
                    if coupling is not None and coupling <= LOW_COUPLING:
                        if not reasons:
                            status = "Hinweis"
                        reasons.append("Quellkopplung gering")
                rows.append({
                    "position": position["id"], "quelle": channel, "mode": mode, "modell_hz": f,
                    "peak_hz": peak, "quellkopplung_min": coupling, "abklingzeit_s": decay,
                    "abklingproblem": issue, "status": status, "gruende": reasons,
                })
    result["bilanz"] = dict(Counter(row["status"] for row in rows))
    return result
