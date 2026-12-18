"""#92: Nur eine Diagnose, kein Auswahlverfahren fuer den Fit."""
import json

import numpy as np
import pytest

from spatial_analyzer import bass_resonance as br, pipeline
from tests.test_pipeline import _write_synthetic_input


@pytest.mark.parametrize("times,status,expected", [
    ((100, 100, 91), "UNAUFFAELLIG", .09),
    ((90, 100, 100), "ERHOEHT", .10),
    ((100, 100, 76), "ERHOEHT", .24),
    ((75, 100, 100), "WARNUNG", .25),
    ((np.nan, 1, 2), "NICHT_BEURTEILBAR", None),
    ((1, 0, 2), "NICHT_BEURTEILBAR", None),
    ((1, 2, np.inf), "NICHT_BEURTEILBAR", None),
])
def test_windows_and_thresholds(monkeypatch, times, status, expected):
    calls = []

    def estimate(samples, dt, freq, *, fit_range_db):
        calls.append(fit_range_db)
        return times[len(calls)-1]

    monkeypatch.setattr(br, "narrowband_decay_time", estimate)
    fit = br.fit_start_sensitivity(np.zeros(50), .001, 60)
    assert calls == [(-5, -25), (-10, -30), (-15, -35)]
    assert (fit.status, fit.sensitivity) == (status, expected)


def test_direct_impulse_changes_sensitivity():
    # 80 Hz, T60 = 0.8 s. Gleiche Mode, zusaetzlicher Impuls am Einsatz.
    t = np.arange(12000) / 4000
    samples = np.zeros_like(t)
    samples[40:] = np.exp(-np.log(1000) * t[:-40] / .8) * np.cos(2 * np.pi * 80 * t[:-40])
    clean = br.fit_start_sensitivity(samples, 1/4000, 80)
    assert clean.status == "UNAUFFAELLIG"
    assert (clean.t5_s, clean.t10_s, clean.t15_s) == pytest.approx((.8, .8, .8), abs=.02)
    samples[40] += 500
    assert br.fit_start_sensitivity(samples, 1/4000, 80).status == "WARNUNG"


def test_reference_channels_and_missing_fits(tmp_path):
    path = tmp_path / "in.json"
    _write_synthetic_input(path)
    data = json.loads(path.read_bytes())
    ref = data["positions"].pop(0)
    data["positions"].append(ref)
    path.write_text(json.dumps(data))
    out = tmp_path / "out"
    pipeline.run_pipeline(path, out)
    diag = json.loads((out / "report.json").read_bytes())["diagnose_bass"]
    assert diag["abklingen_referenz"] == "sofa_mitte"
    assert diag["befunde_l"][0]["fit_start"]["t5_s"] == pytest.approx(1, abs=.05)
    assert diag["befunde_r"][0]["fit_start"] is None
    html = (out / "report.html").read_text(encoding="utf8")
    assert "Abklingen ab H\u00fcllkurvenmaximum" in html and "keine Referenz-IR" in html
    ref["r"]["impulse_response"] = {"samples": [0.0]*4000, "sample_interval_s": .00025}
    path.write_text(json.dumps(data))
    pipeline.run_pipeline(path, out)
    diag = json.loads((out / "report.json").read_bytes())["diagnose_bass"]
    fit = diag["befunde_r"][0]["fit_start"]
    assert fit["status"] == "NICHT_BEURTEILBAR"
    assert all(fit[key] is None for key in ("t5_s", "t10_s", "t15_s", "sensitivity"))
    assert "nicht beurteilbar (Fit fehlt)" in (out / "report.html").read_text(encoding="utf8")


def test_warning_cannot_change_eq_or_gate(tmp_path, monkeypatch):
    path = tmp_path / "in.json"
    _write_synthetic_input(path, {"import_status": "GUELTIG"})
    monkeypatch.setattr(pipeline, "BASS_MODE_EQ_ENABLED", True)
    base = pipeline.run_pipeline(path, tmp_path / "base")
    assert base.eq_proposals_l
    warning = br.FitStartSensitivity(1, 1, .5, .5, "WARNUNG")
    monkeypatch.setattr(pipeline, "fit_start_sensitivity", lambda *args: warning)
    current = pipeline.run_pipeline(path, tmp_path / "warn")
    assert current.eq_proposals_l == base.eq_proposals_l
    assert current.eq_proposals_r == base.eq_proposals_r
    assert current.mode_confirmations_l == base.mode_confirmations_l
    assert current.do_no_harm.status == base.do_no_harm.status
    assert current.do_no_harm.reason == base.do_no_harm.reason
    assert "50.00% (Warnung)" in (tmp_path / "warn/report.html").read_text(encoding="utf8")
