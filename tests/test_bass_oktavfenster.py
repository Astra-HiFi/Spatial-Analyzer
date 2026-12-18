"""Das Vergleichsfenster der Prominenz wird in Oktaven angegeben."""

import numpy as np
import pytest

from spatial_analyzer.bass_resonance import find_peak_candidates


@pytest.mark.parametrize("peak, aussen, erwartet", [(4., 10., True), (2., -10., False), (3., 0., True)])
def test_ferne_pegel_aendern_den_kandidaten_nicht(peak, aussen, erwartet):
    freq = np.array([20., 40., 60., 90., 100., 110., 150., 300., 800.])
    spl = np.array([aussen, aussen, 0., 0., peak, 0., 0., aussen, aussen])
    treffer = [p for p in find_peak_candidates(freq, spl) if p.freq_hz == 100]
    assert bool(treffer) is erwartet
    if treffer:
        assert treffer[0].prominence_db == pytest.approx(peak)


@pytest.mark.parametrize("mitte", [40., 63., 100., 125.])
def test_beide_oktavgrenzen_inklusive(mitte):
    freq = mitte * np.array([.49, .5, .8, 1., 1.25, 2., 2.01])
    spl = np.array([50., 4., 0., 10., 0., 8., 50.])
    peak = next(p for p in find_peak_candidates(freq, spl) if p.freq_hz == mitte)
    assert peak.prominence_db == pytest.approx(7.)  # 10 - (4 + 0 + 0 + 8) / 4


def test_halbe_oktave_aendert_die_nachbarschaft():
    freq = np.array([60., 80., 100., 120., 160.])
    spl = np.array([4., 0., 10., 0., 8.])
    assert find_peak_candidates(freq, spl, octave_window=0.5)[0].prominence_db == pytest.approx(10.)
    assert find_peak_candidates(freq, spl, octave_window=1.0)[0].prominence_db == pytest.approx(7.)
