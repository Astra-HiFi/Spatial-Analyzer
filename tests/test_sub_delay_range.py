"""Issue #181: Randpruefung des Sub-Delay-Suchbereichs (nur Bericht)."""
import numpy as np
import pytest

from spatial_analyzer import sub_optimizer as so


def _case(extra_sub_ms: float, n_pos: int = 4, seed: int = 1):
    rng = np.random.default_rng(seed)
    f = 50.0 * 2.0 ** (np.arange(0, int(np.log2(120 / 50) * 48) + 1) / 48)
    lr = np.array([
        (1.0 + 0.2 * rng.standard_normal(f.size)) * np.exp(1j * rng.uniform(-0.3, 0.3, f.size))
        for _ in range(n_pos)
    ])
    sub = lr * np.exp(-2j * np.pi * f * extra_sub_ms / 1000.0)
    target = np.mean(20 * np.log10(np.abs(2 * lr)), axis=0)
    return f, lr, sub, target


def test_vectorized_score_equals_optimize_grid():
    f, lr, sub, target = _case(3.0)
    res = so.optimize(f, lr, sub, target)
    w = so.ObjectiveWeights()
    for pi, p in enumerate(res.polarity_grid_deg):
        for gi, g in enumerate(res.gain_grid_db):
            v = so._scores_over_delays(f, lr, sub, target, float(g), float(p), res.delay_grid_ms, w)
            np.testing.assert_allclose(v, res.score_grid[pi, gi], rtol=0, atol=1e-9)


def test_in_range_optimum_gives_no_note():
    f, lr, sub, target = _case(-5.0)  # Sub 5 ms frueher -> Sub um 5 ms verzoegern, im Bereich
    res = so.optimize(f, lr, sub, target)
    assert res.best_delay_ms == pytest.approx(5.0)
    chk = so.check_delay_range(f, lr, sub, target, res)
    assert not chk.outside_better and not chk.at_upper_edge
    assert so.delay_range_notes(chk) == []


def test_sub_later_than_lr_reports_lr_delay():
    f, lr, sub, target = _case(30.0)  # Sub kommt 30 ms spaeter: nur L/R-Verzoegerung hilft
    res = so.optimize(f, lr, sub, target)
    chk = so.check_delay_range(f, lr, sub, target, res)
    assert chk.outside_better
    assert chk.outside_best_delay_ms == pytest.approx(-30.0)
    notes = so.delay_range_notes(chk)
    assert len(notes) == 1 and "L/R um 30.0 ms verzoegern" in notes[0]


def test_sub_needs_more_than_20ms_reports_sub_delay():
    f, lr, sub, target = _case(-60.0)
    res = so.optimize(f, lr, sub, target)
    chk = so.check_delay_range(f, lr, sub, target, res)
    assert chk.outside_better and chk.outside_best_delay_ms == pytest.approx(60.0)
    assert "Sub um 60.0 ms verzoegern" in so.delay_range_notes(chk)[0]


def test_check_does_not_change_result():
    f, lr, sub, target = _case(30.0)
    res = so.optimize(f, lr, sub, target)
    before = (res.best_gain_db, res.best_delay_ms, res.best_polarity_deg, res.best_score)
    so.check_delay_range(f, lr, sub, target, res)
    assert (res.best_gain_db, res.best_delay_ms, res.best_polarity_deg, res.best_score) == before


def test_upper_edge_note_without_better_outside():
    chk = so.DelayRangeCheck(True, 30.0, 0.0, 0.0, 1.0, 0.1)
    notes = so.delay_range_notes(chk)
    assert len(notes) == 1 and "oberen Rand" in notes[0]
