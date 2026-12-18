"""Freigabe am tatsaechlichen KEF- und REW-Export pruefen."""
import json

import numpy as np
import pytest

from tests.release_fixture import valid_provenance

from spatial_analyzer.exporters import BLOCKED_PROFILE_KEY
from spatial_analyzer.pipeline import run_pipeline
from tests.test_pipeline import _write_synthetic_input


def _input(tmp_path, peak=6):
    path = tmp_path / "in.json"
    _write_synthetic_input(path, provenance={"import_status": "GUELTIG"})
    data = json.loads(path.read_text(encoding="utf-8"))
    for pos in data["positions"]:
        for ch in ("l", "r"):
            entry = pos[ch]
            f = np.asarray(entry["freq_hz"])
            entry["spl_db"] = (entry["spl_db"] + peak * np.exp(-0.5 * (np.log2(f / 700) / 0.55)**2)).tolist()
    return data


def _check(tmp_path, data, released):
    path = tmp_path / "in.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "out"
    report = run_pipeline(path, out)
    assert report.do_no_harm.is_released is released
    profile = json.loads((out / "kefplayer_profile.json").read_text(encoding="utf-8"))
    assert (BLOCKED_PROFILE_KEY not in profile) is released
    for ch in "LR":
        lines = (out / f"rew_eq_{ch}.txt").read_text(encoding="utf-8").splitlines()
        filters = [ln for ln in lines if ln.startswith("Filter")]
        assert filters and all((": ON " if released else ": OFF ") in ln for ln in filters)
    if not released:
        assert not any(n.startswith("Do-No-Harm-Check bestanden (SAFE)") for n in report.notes)
    return report


@pytest.mark.parametrize("offset,status", [
    (6.02, "BESTANDEN"), (16.02, "NICHT_BESTANDEN"),
    (16.02, "OFFEN"), (16.02, "UEBERSPRUNGEN"),
])
def test_sum_verdict(tmp_path, offset, status):
    data = _input(tmp_path)
    ref = data["positions"][0]
    ref["lr"] = dict(ref["l"], spl_db=[v + offset for v in ref["l"]["spl_db"]])
    data["provenance"] = valid_provenance(data["positions"])
    data["lr_check_gate"] = {"zulaessig": status != "UEBERSPRUNGEN"}
    if status != "OFFEN":
        data["lr_check_t_e0_db"] = 1.0
    report = _check(tmp_path, data, status != "NICHT_BESTANDEN")
    assert report.lr_sum_check["status"] == status
    if status == "NICHT_BESTANDEN":
        assert report.do_no_harm.status.value == "INCONCLUSIVE"
        assert status in report.do_no_harm.reason


@pytest.mark.parametrize("missing,no_phase", [(None, False), ("r", False), ("r", True), ("l", True)])
@pytest.mark.parametrize("attenuation", [0, 20])
def test_positions(tmp_path, missing, no_phase, attenuation):
    data = _input(tmp_path, peak=12)
    last = data["positions"][-1]
    last["l"]["spl_db"] = [v - attenuation for v in last["l"]["spl_db"]]
    if missing:
        del last[missing]
        if no_phase:
            del last["l" if missing == "r" else "r"]["phase_deg"]
    data["provenance"] = valid_provenance(data["positions"])
    report = _check(tmp_path, data, missing is None)
    summary = report.measurement_summary
    ids = {p["id"] for p in data["positions"]}
    for ch in ("l", "r"):
        assert set(summary["positions_eq_" + ch]) == (ids - {last["id"]} if ch == missing else ids)
    assert set(summary["positions_gate"]) == (ids - {last["id"]} if missing else ids)
    if missing:
        assert any(last["id"] in note for note in report.notes)


@pytest.mark.parametrize("delay", [0.16, 0.20])
@pytest.mark.parametrize("step", [0.25, 5.0])
def test_sub_phase_sampling(tmp_path, monkeypatch, delay, step):
    from spatial_analyzer import pipeline

    monkeypatch.setattr(pipeline, "SAXX_PHASE_PROPOSAL_ENABLED", True)
    data = _input(tmp_path)
    f = np.arange(20, 2000.01, step)
    for pos in data["positions"]:
        pos["sub"] = {"freq_hz": f.tolist(), "spl_db": [65.0] * len(f),
                      "phase_deg": ((-360 * f * delay + 180) % 360 - 180).tolist()}
    data["provenance"] = valid_provenance(data["positions"])
    report = _check(tmp_path, data, True)
    reliable = step < 1
    assert report.sub_optimizer_result is not None
    assert (tmp_path / "out" / "filter_export_saxx.json").exists() is reliable
    assert report.sub_phase_reliable is reliable
    html = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    assert ("Sub-Kandidat nicht belastbar" in html) is not reliable


@pytest.mark.parametrize("filename", ["report.json", "filter_export_kef.json", "rew_eq_L.txt",
                                      "rew_eq_R.txt", "kefplayer_profile.json"])
def test_publish_failure(tmp_path, monkeypatch, filename):
    import os
    from spatial_analyzer.cli import main

    data = _input(tmp_path)
    _check(tmp_path, data, True)
    out = tmp_path / "out"
    path = tmp_path / "in.json"
    data["provenance"]["trial"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    replace = os.replace

    def fail(src, dst):
        if str(dst) == str(out / filename):
            raise PermissionError(filename)
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        run_pipeline(path, out)
    target = tmp_path / "apo.txt"
    assert main(["apo-export", str(out / "filter_export_kef.json"), str(target)]) == 1
    assert not target.exists()


def test_run_hashes(tmp_path, capsys):
    from spatial_analyzer.cli import main

    _check(tmp_path, _input(tmp_path), True)
    out = tmp_path / "out"
    target = tmp_path / "apo.txt"
    args = ["apo-export", str(out / "filter_export_kef.json"), str(target)]
    assert main(args) == 0
    assert ": ON " in target.read_text(encoding="utf-8")
    target.unlink()
    path = tmp_path / "in.json"
    path.write_text('{"positions":[]}', encoding="utf-8")
    assert main(["analyze", str(path), str(out)]) == 1
    digest = json.loads((out / "run_files.json").read_text())["input_sha256"]
    assert digest in capsys.readouterr().out
    (out / "report.html").write_bytes(b"changed")
    assert main(args + ["--allow-unreleased"]) == 1
    assert not target.exists()

@pytest.mark.parametrize("case", ["timing", "phase", "row", "missing", "duplicate", "s4a", "bare"])
def test_release_provenance(tmp_path, case):
    data = _input(tmp_path)
    prov = data["provenance"]
    if case in ("timing", "s4a"):
        prov["timing_qc"]["status"] = "INCONCLUSIVE"
    if case in ("phase", "s4a"):
        prov["phase_imported"] = False
    if case in ("row", "s4a"):
        prov["measurements"][0]["import_status"] = "EINGESCHRAENKT"
    if case == "missing":
        prov["measurements"].pop()
    if case == "duplicate":
        prov["measurements"][-1] = prov["measurements"][0]
    if case == "bare":
        data["provenance"] = {"import_status": "GUELTIG"}
    assert _check(tmp_path, data, False).do_no_harm.status.value == "INCONCLUSIVE"


def test_direct_validation(tmp_path):
    data = _input(tmp_path)
    data["positions"][0]["l"]["phase_deg"][3] = float("nan")
    with pytest.raises(ValueError, match="phase_deg"):
        _check(tmp_path, data, False)
    assert not (tmp_path / "out").exists()
