"""#277 – Kandidat für O1, noch nicht im Live-Weg (docs/SPECIFICATION.md Abschnitt 3.I).

Erst nach unabhängigem A0-a mit neuem Material einbinden. Die eingefrorene
Fassung und der Entscheidungsweg der Messung bleiben unverändert.
"""

from __future__ import annotations

import numpy as np

from .o1_pruefung import CLIP_MIN_SAMPLES, FS, Ereignis


def pruefe_clipping(x: np.ndarray) -> list[Ereignis]:
    """Suche gleichpolige Plateaus, keine über den Sweep verstreuten Maxima.

    Für normierte PCM-Samples gilt am gerundeten Sinusscheitel näherungsweise
    ein quadratischer Abfall. Bei mindestens drei gleichen Samples ist der
    Abstand vom Scheitel zum ersten Nachbarn außerhalb des Plateaus höchstens
    doppelt so groß wie zum entferntesten Sample darin. Der Abfall kann dort
    also noch vier Rundungsstufen betragen. Nur abruptere Kanten auf beiden
    Seiten zählen. Unvollständige Randplateaus reichen nicht als Beleg.
    """
    if len(x) < CLIP_MIN_SAMPLES + 2:
        return []
    samples = np.asarray(x, dtype=np.float64)
    peak = np.max(np.abs(samples))
    if not np.isfinite(peak) or peak == 0:
        return []

    # Erst vollständige Läufe je Vorzeichen bestimmen. +m und -m dürfen
    # selbst dann nicht verschmelzen, wenn sie direkt aufeinander folgen.
    runs = []
    for value in (peak, -peak):
        edges = np.flatnonzero(np.diff(samples == value)) + 1
        if samples[0] == value:
            edges = edges[1:]
        starts, stops = edges[:len(edges) // 2 * 2].reshape(-1, 2).T
        spans = stops - starts >= CLIP_MIN_SAMPLES
        if np.any(spans):
            runs.append((starts[spans], stops[spans], np.sign(value)))
    if not runs:
        return []

    # Auf dem 16-Bit-Raster konservativ rechnen, sonst mit der feineren
    # Stufe für 24 Bit / Float. Nachträgliche Skalierung kann das Raster
    # verdecken. Ein Plateau ist kein Nachweis für den Ort der Übersteuerung.
    scaled = samples * 2**15
    step = 2.0**-15 if np.array_equal(scaled, np.rint(scaled)) else 2.0**-23
    first, last, count = len(samples), 0, 0
    for starts, stops, sign in runs:
        flank = np.maximum(sign * samples[starts - 1], sign * samples[stops])
        abrupt = peak - flank > 4 * step
        if np.any(abrupt):
            first = min(first, int(starts[abrupt][0]))
            last = max(last, int(stops[abrupt][-1]) - 1)
            count += int(np.sum(stops[abrupt] - starts[abrupt]))
    if not count:
        return []
    return [Ereignis("Clipping", first / FS, last / FS, float(count))]
