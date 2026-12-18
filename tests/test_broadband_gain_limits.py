"""Spezifikation 10.5: Breitband-Anhebung hoechstens +3 dB, Absenkung bis 6 dB; Grenzen nicht vertauscht."""
import numpy as np

from spatial_analyzer import eq_solver as es


def _curve(fc: float, dev_db: float):
    f = 20.0 * 2.0 ** (np.arange(0, int(np.log2(20000 / 20) * 48) + 1) / 48)
    avg = 80.0 + dev_db * np.exp(-0.5 * (np.log2(f / fc) / 0.3) ** 2)
    return f, avg, np.full(f.size, 80.0)


def test_dip_boost_is_capped_at_3db():
    f, avg, t = _curve(1000.0, -8.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1)
    assert p.filter.gain_db == 3.0


def test_peak_cut_goes_to_6db():
    f, avg, t = _curve(1000.0, +8.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1)
    assert p.filter.gain_db == -6.0


def test_small_deviations_are_not_clipped():
    f, avg, t = _curve(1000.0, -2.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1)
    assert abs(p.filter.gain_db - 2.0) < 1e-3
    f, avg, t = _curve(1000.0, +4.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1)
    assert abs(p.filter.gain_db + 4.0) < 1e-3


def test_explicit_limits_act_on_the_named_direction():
    f, avg, t = _curve(1000.0, +8.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1, max_cut_db=2.0, max_boost_db=5.0)
    assert p.filter.gain_db == -2.0
    f, avg, t = _curve(1000.0, -8.0)
    (p,) = es.propose_broadband_correction(f, avg, t, max_filters=1, max_cut_db=2.0, max_boost_db=5.0)
    assert p.filter.gain_db == 5.0


def test_consensus_path_respects_boost_limit():
    f, avg, t = _curve(1000.0, -10.0)
    per_pos = np.vstack([avg, avg + 0.1, avg - 0.1])
    props = es.propose_consensus_broadband_correction(f, per_pos, t)
    assert props and all(p.filter.gain_db <= 3.0 for p in props)
