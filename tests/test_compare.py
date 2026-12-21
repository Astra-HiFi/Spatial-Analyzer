import json

import numpy as np
import pytest

from spatial_analyzer.compare import _compute_curve_delta, run_compare
from spatial_analyzer.pipeline import run_pipeline


def test_delta_excludes_unmeasured_neighboring_grid_points():
    lo = np.nextafter(100.0, np.inf)
    hi = np.nextafter(1000.0, -np.inf)
    before = {"freq_hz": np.array([lo, 1500.0]), "averaged_spl_db": np.array([70.0, 70.0])}
    after = {"freq_hz": np.array([80.0, hi]), "averaged_spl_db": np.array([72.0, 72.0])}
    delta = _compute_curve_delta(before, after, align_band_hz=None)
    assert lo <= delta.freq_hz[0] < delta.freq_hz[-1] <= hi
    np.testing.assert_allclose(delta.delta_db, 2.0)


def _synthetic_position(position_id, peak_db=8.0, peak_freq=60.0):
    freq = np.linspace(20.0, 2000.0, 400)
    spl = np.full_like(freq, 70.0)
    spl += peak_db / (1.0 + ((freq - peak_freq) / 3.0) ** 2)
    phase = np.zeros_like(freq)
    entry = {"freq_hz": freq.tolist(), "spl_db": spl.tolist(), "phase_deg": phase.tolist()}
    return {"id": position_id, "l": dict(entry), "r": dict(entry)}


def _write_run(path, peak_db=8.0, overall_level_shift_db=0.0):
    positions = [_synthetic_position("sofa_mitte", peak_db=peak_db)]
    positions += [_synthetic_position(f"wander_{i}", peak_db=peak_db) for i in range(3)]
    if overall_level_shift_db:
        for p in positions:
            for ch in ("l", "r"):
                p[ch]["spl_db"] = [s + overall_level_shift_db for s in p[ch]["spl_db"]]
    data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
    path.write_text(json.dumps(data), encoding="utf-8")


class TestRunCompare:
    def test_produces_expected_output_files(self, tmp_path):
        before_in = tmp_path / "before.json"
        after_in = tmp_path / "after.json"
        _write_run(before_in, peak_db=8.0)
        _write_run(after_in, peak_db=2.0)  # Mode-Cut "wirkt"

        before_out = tmp_path / "before_out"
        after_out = tmp_path / "after_out"
        run_pipeline(before_in, before_out)
        run_pipeline(after_in, after_out)

        compare_out = tmp_path / "compare_out"
        report = run_compare(before_out, after_out, compare_out)

        for name in ("compare_report.json", "compare_report.html", "compare_delta_l.csv", "compare_delta_r.csv"):
            assert (compare_out / name).exists(), f"{name} fehlt"
        assert report.delta_l is not None
        assert report.delta_r is not None

    def test_mode_reduction_shows_up_as_negative_delta_in_mode_band(self, tmp_path):
        before_in = tmp_path / "before.json"
        after_in = tmp_path / "after.json"
        _write_run(before_in, peak_db=8.0)
        _write_run(after_in, peak_db=0.0)  # Peak komplett "weg"

        before_out = tmp_path / "before_out"
        after_out = tmp_path / "after_out"
        run_pipeline(before_in, before_out)
        run_pipeline(after_in, after_out)

        report = run_compare(before_out, after_out, tmp_path / "compare_out")

        # Eng um die Peak-Frequenz (60 Hz) herum, nicht ueber das ganze
        # Modenband gemittelt - der Lorentz-Peak ist schmal (Breite ~3 Hz).
        band_mask = (report.delta_l.freq_hz >= 55.0) & (report.delta_l.freq_hz <= 65.0)
        assert np.nanmean(report.delta_l.delta_db[band_mask]) < -3.0

    def test_identical_runs_yield_near_zero_delta_outside_reference_band_tolerance(self, tmp_path):
        before_in = tmp_path / "before.json"
        after_in = tmp_path / "after.json"
        _write_run(before_in, peak_db=8.0)
        _write_run(after_in, peak_db=8.0)

        before_out = tmp_path / "before_out"
        after_out = tmp_path / "after_out"
        run_pipeline(before_in, before_out)
        run_pipeline(after_in, after_out)

        report = run_compare(before_out, after_out, tmp_path / "compare_out")
        assert abs(np.nanmean(report.delta_l.delta_db)) < 0.5

    def test_alignment_shift_absorbs_overall_level_difference(self, tmp_path):
        before_in = tmp_path / "before.json"
        after_in = tmp_path / "after.json"
        _write_run(before_in, peak_db=8.0, overall_level_shift_db=0.0)
        _write_run(after_in, peak_db=8.0, overall_level_shift_db=6.0)  # nur lauter aufgenommen

        before_out = tmp_path / "before_out"
        after_out = tmp_path / "after_out"
        run_pipeline(before_in, before_out)
        run_pipeline(after_in, after_out)

        report = run_compare(before_out, after_out, tmp_path / "compare_out")
        # Nach Angleichung sollte die reine Pegeldifferenz (6 dB) nicht mehr
        # als generelles Delta durchschlagen - die Kurven sind ja identisch
        # geformt, nur insgesamt lauter.
        assert abs(report.delta_l.alignment_shift_db + 6.0) < 0.5
        assert abs(np.nanmean(report.delta_l.delta_db)) < 0.5

    def test_missing_report_json_raises(self, tmp_path):
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        before_in = tmp_path / "before.json"
        _write_run(before_in)
        before_out = tmp_path / "before_out"
        run_pipeline(before_in, before_out)

        with pytest.raises(FileNotFoundError):
            run_compare(before_out, empty_dir, tmp_path / "compare_out")

    def test_missing_frequency_table_notes_and_skips_channel(self, tmp_path):
        before_in = tmp_path / "before.json"
        after_in = tmp_path / "after.json"
        _write_run(before_in)
        _write_run(after_in)
        before_out = tmp_path / "before_out"
        after_out = tmp_path / "after_out"
        run_pipeline(before_in, before_out)
        run_pipeline(after_in, after_out)
        (after_out / "frequency_table_l.csv").unlink()

        report = run_compare(before_out, after_out, tmp_path / "compare_out")

        assert report.delta_l is None
        assert report.delta_r is not None
        assert any("frequency_table_l.csv" in n for n in report.notes)


def test_custom_alignment_band_and_disabled_alignment(tmp_path):
    from spatial_analyzer.compare import _compute_curve_delta

    freq = np.linspace(15.0, 300.0, 300)
    before = {"freq_hz": freq, "averaged_spl_db": np.full_like(freq, 70.0)}
    after = {"freq_hz": freq, "averaged_spl_db": np.full_like(freq, 76.0)}
    aligned = _compute_curve_delta(before, after, align_band_hz=(20.0, 200.0))
    assert aligned.alignment_shift_db == pytest.approx(-6.0, abs=0.1)
    unaligned = _compute_curve_delta(before, after, align_band_hz=None)
    assert unaligned.alignment_shift_db == 0.0
    assert np.nanmean(unaligned.delta_db) == pytest.approx(6.0, abs=0.1)


def test_run_compare_records_custom_alignment_band(tmp_path):
    before_in = tmp_path / "before.json"
    after_in = tmp_path / "after.json"
    _write_run(before_in, peak_db=8.0)
    _write_run(after_in, peak_db=8.0, overall_level_shift_db=4.0)
    before_out = tmp_path / "before_out"
    after_out = tmp_path / "after_out"
    run_pipeline(before_in, before_out)
    run_pipeline(after_in, after_out)

    report = run_compare(before_out, after_out, tmp_path / "compare_out", align_band_hz=(20.0, 200.0))
    assert report.align_band_hz == (20.0, 200.0)
    data = json.loads((tmp_path / "compare_out" / "compare_report.json").read_text(encoding="utf-8"))
    assert data["align_band_hz"] == [20.0, 200.0]


def _mode(freq, kind):
    return {"freq_hz": freq, "classification": kind, "decay_confirmed": kind == "mode"}


def _comparison_input(folder, left, right, positions=("a", "b")):
    folder.mkdir()
    summary = {}
    for ch in ("l", "r"):
        summary[f"positions_eq_{ch}"] = list(positions)
        summary[f"{ch}_spread_db_mean"] = 1.5
        (folder / f"frequency_table_{ch}.csv").write_text(
            "freq_hz,averaged_spl_db\n20,61\n400,65\n2000,67\n", encoding="utf-8"
        )
    report = {"messwerte": summary, "modellannahmen": {
        "mode_confirmations": left, "mode_confirmations_l": left, "mode_confirmations_r": right,
    }}
    (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
    return report


def test_channel_modes_and_nearest_pair_in_both_directions(tmp_path):
    a, b, out = (tmp_path / name for name in ("a", "b", "out"))
    _comparison_input(a, [_mode(46, "mode")], [_mode(44, "unclear"), _mode(46.5, "mode")])
    _comparison_input(b, [_mode(43.5, "unclear"), _mode(46.1, "mode")], [_mode(46.4, "mode")], ("b", "a"))
    result = run_compare(a, b, out)
    assert result.mode_comparisons[0].classification_after == "mode"
    assert result.mode_comparisons[1].classification_before is None
    assert result.mode_comparisons_r[0].classification_after is None
    assert result.mode_comparisons_r[1].classification_after == "mode"
    data = json.loads((out / "compare_report.json").read_text(encoding="utf8"))["modellannahmen"]
    assert data["mode_comparisons"] == data["mode_comparisons_l"]
    assert data["mode_comparisons_r"][1]["freq_after_hz"] == 46.4
    html = (out / "compare_report.html").read_text(encoding="utf8")
    assert "46.4 Hz" in html and "46.1 Hz" in html
    assert result.delta_r is not None and not any("Messpositionen" in n for n in result.notes)


def test_nearest_pair_does_not_depend_on_input_order_or_widen_tolerance():
    from spatial_analyzer.compare import _match_mode_comparisons

    before = [_mode(47, "first"), _mode(45, "second"), _mode(70, "third")]
    after = [_mode(46, "mode"), _mode(73, "mode"), _mode(50.01, "mode")]
    for left, right in ((before, after), (before[::-1], after[::-1])):
        rows = _match_mode_comparisons(left, right)
        assert {m.freq_hz for m in rows if m.classification_after and m.classification_before} == {45, 70}


@pytest.mark.parametrize("channel", ["l", "r"])
def test_mismatched_positions_suppress_only_affected_channel_and_old_csv(tmp_path, channel):
    a, b, out = (tmp_path / name for name in ("a", "b", "out"))
    for folder in (a, b):
        data = _comparison_input(folder, [_mode(42, "mode")], [_mode(61, "mode")])
    run_compare(a, b, out)
    data["messwerte"]["positions_eq_" + channel] = ["a", "c"]
    (b / "report.json").write_text(json.dumps(data), encoding="utf8")
    report = run_compare(a, b, out)
    assert getattr(report, "delta_" + channel) is None
    assert not (out / f"compare_delta_{channel}.csv").exists()
    assert getattr(report, f"spread_before_{channel}_db") is None
    assert getattr(report, f"spread_after_{channel}_db") is None
    assert any("Messpositionen" in n and channel.upper() in n for n in report.notes)
    model = report.to_dict()["modellannahmen"]
    other = "l" if channel == "r" else "r"
    assert not model["mode_comparisons_" + channel] and model["mode_comparisons_" + other]
    assert getattr(report, "delta_" + other) is not None
    if channel == "l":
        assert not model["mode_comparisons"]


def test_legacy_report_never_invents_right_channel_changes(tmp_path):
    a, b, out = (tmp_path / name for name in ("a", "b", "out"))
    old = _comparison_input(a, [_mode(50, "mode")], [])
    old["messwerte"] = {}
    old["modellannahmen"] = {"mode_confirmations": [_mode(50, "mode")]}
    (a / "report.json").write_text(json.dumps(old), encoding="utf8")
    _comparison_input(b, [_mode(51, "mode")], [_mode(71, "mode")])
    report = run_compare(a, b, out)
    assert any("nicht geprüft" in n and "Messpositionen" in n for n in report.notes)
    assert any("Moden" in n and "R" in n for n in report.notes)
    assert report.mode_comparisons[0].classification_after == "mode"
    assert not report.mode_comparisons_r
    assert report.delta_l is not None


def test_pipeline_position_change_blocks_both_channels(tmp_path):
    path = tmp_path / "input.json"
    _write_run(path)
    run_pipeline(path, tmp_path / "before")
    data = json.loads(path.read_text(encoding="utf8"))
    data["positions"][1]["id"] = "different"
    path.write_text(json.dumps(data), encoding="utf8")
    run_pipeline(path, tmp_path / "after")
    result = run_compare(tmp_path / "before", tmp_path / "after", tmp_path / "out")
    assert result.delta_l is result.delta_r is None
    assert sum("different" in note for note in result.notes) == 2
    assert not list((tmp_path / "out").glob("compare_delta_*.csv"))


def test_invalid_position_lists_are_not_equal_by_accident(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _comparison_input(a, [], [], ("a", "b", "a"))
    _comparison_input(b, [], [], ("b", "a"))
    result = run_compare(a, b, tmp_path / "out")
    assert result.delta_l is result.delta_r is None
    assert any("ungültige Messpositionen" in n for n in result.notes)
