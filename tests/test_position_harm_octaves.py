"""#179: Ein lokaler Hochtonschaden in einer Oktave wird nicht mehr im Band 500-20000 Hz verduennt."""
import numpy as np

from spatial_analyzer import eq_solver as es

P0_BANDS = ((20.0, 30.0, 12), (30.0, 150.0, 12), (150.0, 500.0, 12), (500.0, 20000.0, 6))


def _case(bump_db: float):
    f = 20.0 * 2.0 ** (np.arange(0, int(np.log2(20000 / 20) * 96) + 1) / 96)
    rng = np.random.default_rng(3)
    before = np.vstack([80.0 + 0.3 * rng.standard_normal(f.size) for _ in range(4)])
    bump = bump_db * np.exp(-0.5 * (np.log2(f / 7000.0) / 0.25) ** 2)  # ca. 1/2 Oktave breit bei 7 kHz
    after = before + bump
    target = np.full(f.size, 80.0)
    return f, target, [("L+R", before, after, 0.0)], ["P1", "P2", "P3", "P4"]


def test_local_hf_harm_exceeds_tolerance_in_octave_band():
    f, t, out, ids = _case(3.0)
    inc, _pos, _name, band, _grid = es._position_harm(f, t, out, ids)
    assert band == "5657-11314 Hz"
    assert inc > es.DEFAULT_POSITION_HARM_TOLERANCE_DB


def test_same_harm_was_diluted_in_old_single_band(monkeypatch):
    f, t, out, ids = _case(3.0)
    monkeypatch.setattr(es, "POSITION_CHECK_BANDS_HZ", P0_BANDS)
    inc, *_ = es._position_harm(f, t, out, ids)
    assert inc < es.DEFAULT_POSITION_HARM_TOLERANCE_DB


def test_no_change_gives_no_increase():
    f, t, out, ids = _case(0.0)
    inc, *_ = es._position_harm(f, t, out, ids)
    assert abs(inc) < 1e-9


def test_bands_are_contiguous_and_cover_20_to_20000():
    b = es.POSITION_CHECK_BANDS_HZ
    assert b[0][0] == 20.0 and b[-1][1] == 20000.0
    assert all(b[i][1] == b[i + 1][0] for i in range(len(b) - 1))
    assert es.DEFAULT_POSITION_HARM_TOLERANCE_DB == 1.0  # Toleranz bewusst unveraendert
