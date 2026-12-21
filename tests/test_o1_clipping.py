"""#277 – Kontrollfälle mit bekannter Wahrheit, unabhängig vom A0-Material."""
import numpy as np
import pytest

from spatial_analyzer.o1_clipping import pruefe_clipping
from spatial_analyzer.o1_pruefung import FS


def _sweep(bits, db):
    t = np.arange(5 * FS) / FS
    k = np.log(1000) / 5
    x = np.sin(2 * np.pi * 20 * np.expm1(k * t) / k) * 10 ** (db / 20)
    scale = 2 ** (bits - 1)
    return np.rint(x * scale) / scale


@pytest.mark.parametrize("bits", (16, 24))
@pytest.mark.parametrize("db", (-1, -6, -12, -20, -30, -40, -50))
def test_quantized_clean_sweep(bits, db):
    x = _sweep(bits, db)
    assert not pruefe_clipping(x)
    clipped = np.clip(x, -0.8 * x.max(), 0.8 * x.max())
    assert pruefe_clipping(clipped)[0].art == "Clipping"


@pytest.mark.parametrize("samples", (
    [], [0] * 20, [1, 0, 1, 0, 1], [1, -1, 1, -1], [0, 1, 1, 0, -1, -1, 0],
    [0.25, 0.5, 0.5, 0.5 - 1e-7, 0.25],
))
def test_no_plateau(samples):
    assert not pruefe_clipping(np.array(samples, dtype=float))


@pytest.mark.parametrize("sign", (-1, 1))
def test_real_plateau_bounds_ignore_isolated_ties(sign):
    x = sign * np.array([1.0, 0, 0.6, 1, 1, 1, 0.7, 0, 1])
    event, = pruefe_clipping(x)
    assert (event.start_s, event.ende_s) == (3 / FS, 5 / FS)


def test_three_identical_samples_at_clean_low_frequency_peak_are_not_enough():
    x = _sweep(16, -50)
    assert np.any((x[1:-1] == x.max()) & (x[:-2] == x.max()) & (x[2:] == x.max()))
    assert not pruefe_clipping(x)


@pytest.mark.parametrize("peak", [1.0, -1.0])
def test_boundary_runs_cannot_create_or_hide_a_complete_plateau(peak):
    x = np.array([peak] * 4 + [0, peak, peak, peak, 0] + [peak] * 4)
    event, = pruefe_clipping(x)
    assert event.staerke_db == 3 and event.start_s == 5 / FS and event.ende_s == 7 / FS


def test_candidate_in_existing_detector(monkeypatch):
    from spatial_analyzer import o1_pruefung as o1

    # Der reguläre Live-Weg bleibt beim eingefrorenen Stand.
    monkeypatch.setattr(o1, "pruefe_clipping", pruefe_clipping)
    sweep = _sweep(16, -20)
    for x, expected in [(sweep, False), (np.clip(sweep, -0.08, 0.08), True)]:
        detector = o1.O1Pruefer(sweep)
        detector.einspeisen(np.r_[np.zeros(FS), x, np.zeros(2 * FS)])
        assert any(e.art == "Clipping" for e in detector.fertig().ereignisse) is expected
