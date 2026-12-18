"""#136: Positionsanteil beschreibt Verteilung, ohne die EQ-Auswahl zu aendern."""
import json

import numpy as np
import pytest

from spatial_analyzer import pipeline
from spatial_analyzer.etc import classify_bass_dip
from spatial_analyzer.eq_solver import ModeConfirmation, propose_mode_cuts
from spatial_analyzer.models import RoomModel
from tests.test_pipeline import _write_synthetic_input


def test_height_mode_near_pressure_node():
    room = RoomModel(5.72, 3.72, 2.40)
    f = room.axial_mode_candidates()["height_1"]
    heights = np.array([0.6, 0.8] + [1.2] * 5)
    # Erste axiale Hoehenmode mit Druckknoten auf halber Raumhoehe.
    visible = np.abs(np.cos(np.pi * heights / room.height_m)) > 1e-10
    assert visible.sum() == 2
    assert classify_bass_dip(f, [f] * int(visible.sum()), [f], n_positions=7) == "spatially_inconsistent"


@pytest.mark.parametrize("count, label", [(6, "spatially_inconsistent"), (7, "mode_candidate")])
def test_same_cut_boundary(count, label):
    freq = np.linspace(20, 200, 181)
    result = classify_bass_dip(60, [60] * count, [60], n_positions=10)
    assert result == label
    conf = ModeConfirmation(60, result, True, 5)
    cuts = propose_mode_cuts(freq, np.full_like(freq, 75), np.full_like(freq, 65), [conf])
    assert bool(cuts) == (count == 7)


def test_pipeline_reports_distribution_and_preserves_channel_exclusions(tmp_path, monkeypatch):
    path = tmp_path / "input.json"
    _write_synthetic_input(path)
    data = json.loads(path.read_bytes())
    # L: nur eine Position mit deutlichem Peak. R: alle vier Positionen unveraendert.
    for i, pos in enumerate(data["positions"]):
        left = pos["l"]
        f = np.array(left["freq_hz"])
        left["spl_db"] = (70 + (18 if i == 0 else 0) / (1 + ((f - 60) / 3)**2)).tolist()
    path.write_text(json.dumps(data), encoding="utf8")
    seen = []
    original = pipeline.propose_consensus_broadband_correction

    def record(*args, **kwargs):
        seen.append(kwargs["excluded_freqs_hz"])
        return original(*args, **kwargs)

    monkeypatch.setattr(pipeline, "propose_consensus_broadband_correction", record)
    out = tmp_path / "out"
    pipeline.run_pipeline(path, out)
    diag = json.loads((out / "report.json").read_bytes())["diagnose_bass"]
    finding = diag["befunde_l"][0]
    assert finding["classification"] == "spatially_inconsistent"
    assert finding["freq_hz"] == pytest.approx(60, abs=2)
    assert seen == [[finding["freq_hz"]], []]
    assert "raeumlich uneinheitlich" in diag["hinweis"]
    html = (out / "report.html").read_text(encoding="utf8")
    assert "spatially_inconsistent" in html and "comb_filter_candidate" not in html
