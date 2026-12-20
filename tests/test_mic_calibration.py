"""#279 – b156-Eingang mit gezielten Variationen, keine Live-Aussage über Varianten."""

import json
from pathlib import Path

import pytest

from spatial_analyzer import mic_calibration as mic
from spatial_analyzer.rew_client import CHAIN_SETTINGS_PATHS
from spatial_analyzer.compare import run_compare
from spatial_analyzer.pipeline import run_pipeline
from spatial_analyzer.rew_import import RewImportError, build_pipeline_input
from tests.test_rew_import import FakeRewClient, _manifest, _lr_entries


def recorded_chain():
    path = Path(__file__).parents[1] / "docs/belege/rew_messkampagne_b156_20261220.json"
    answers = json.loads(path.read_text(encoding="utf-8-sig"))["antworten"]
    return {key: answers[url] for key, url in CHAIN_SETTINGS_PATHS.items() if url in answers}


def with_file(chain, path):
    path.write_text("test")
    chain["input_cal"]["calDataAllInputs"]["calFilePath"] = str(path)


def test_no_implicit_confirmation(tmp_path):
    chain = recorded_chain()
    with pytest.raises(ValueError, match="nicht bestätigt"):
        mic.confirm(chain, None, tmp_path, lambda _: "", print, 90)
    assert not list(tmp_path.iterdir())
    record = mic.confirm(chain, None, tmp_path, lambda _: "OHNE", print, 90)
    assert mic.confirm(chain, None, tmp_path, pytest.fail, pytest.fail) == record
    mic.check_measurement(record, chain, {"micCalPath": "No cal file"})
    for value in (None, "", "other.txt"):
        with pytest.raises(ValueError, match="micCalPath"):
            mic.check_measurement(record, chain, {"micCalPath": value})
    with_file(chain, tmp_path / "new.txt")
    with pytest.raises(ValueError, match="gewechselt"):
        mic.confirm(chain, None, tmp_path, pytest.fail, print)
    with pytest.raises(ValueError, match="im Lauf"):
        mic.confirm(chain, record, tmp_path, pytest.fail, print)


@pytest.mark.parametrize("degree", [0, 90])
def test_orientation_and_persistence(tmp_path, degree):
    chain = recorded_chain()
    path = tmp_path / f"7029991_{degree}deg.txt"
    with_file(chain, path)
    with pytest.raises(ValueError, match="passt nicht"):
        mic.confirm(chain, None, tmp_path, pytest.fail, print, 90 - degree)
    record = mic.confirm(chain, None, tmp_path, lambda _: "JA", print, degree)
    assert mic.confirm(chain, record, tmp_path, pytest.fail, pytest.fail) == record
    mic.check_measurement(record, chain, {"micCalPath": str(path)})
    path.write_text("changed")
    with pytest.raises(ValueError, match="Dateiinhalt"):
        mic.check_measurement(record, chain, {"micCalPath": str(path)})
    path.unlink()
    with pytest.raises(ValueError, match="Datenträger"):
        mic.confirm(chain, record, tmp_path, pytest.fail, print)


def test_unknown_name_and_change(tmp_path):
    chain = recorded_chain()
    with_file(chain, tmp_path / "neutral.txt")
    answers = iter(["90", "JA"])
    rec = mic.confirm(chain, None, tmp_path, lambda _: next(answers), print)
    assert rec["orientation_deg"] == 90
    messages = []
    updated = mic.confirm(chain, None, tmp_path, lambda _: "JA", messages.append, 0)
    assert any("von 90° auf 0°" in m for m in messages)
    assert updated["orientation_deg"] == 0
    assert mic.confirm(chain, None, tmp_path, pytest.fail, pytest.fail) == updated


def test_incomplete_input_never_uses_global_default(tmp_path):
    chain = recorded_chain()
    chain["input_cal"]["separateCalFileForEachInput"] = True
    with pytest.raises(ValueError, match="gewählten"):
        mic.confirm(chain, None, tmp_path, pytest.fail, print)


def test_other_input_cannot_reuse_confirmation(tmp_path):
    chain = recorded_chain()
    rec = mic.confirm(chain, None, tmp_path, lambda _: "OHNE", print, 90)
    chain["java_input_channel"] = {"channel": 1}
    with pytest.raises(ValueError, match="Messkette"):
        mic.check_measurement(rec, chain, {"micCalPath": "No cal file"})


def imported(tmp_path, degree, path=None):
    chain = recorded_chain()
    client = FakeRewClient()
    if path:
        with_file(chain, path)
    client.mic_cal_path = str(path) if path else "No cal file"
    rec = mic.confirm(chain, None, tmp_path, lambda _: "JA" if path else "OHNE", print, degree)
    entries = _lr_entries()
    for e in entries:
        e.update(rew_chain=chain, rew_provenance={"mic_orientation_deg": degree})
    return _manifest(entries, mic_calibration=rec), client


def test_uncalibrated_report_and_export(tmp_path):
    manifest, client = imported(tmp_path, 90)
    data = build_pipeline_input(manifest, client)
    prov = data["provenance"]
    assert prov["import_status"] == "EINGESCHRAENKT"
    assert all(
        row["import_status"] == "EINGESCHRAENKT"
        and any(mic.UNCALIBRATED in r for r in row["import_gruende"])
        for row in prov["measurements"]
    )
    source = tmp_path / "input.json"
    source.write_text(json.dumps(data), encoding="utf8")
    out = tmp_path / "out"
    run_pipeline(source, out)
    for name in ("report.json", "report.html"):
        assert mic.UNCALIBRATED in (out / name).read_text(encoding="utf8")
    assert (out / "NICHT_FREIGEGEBEN.txt").exists()
    report = json.loads((out / "report.json").read_text(encoding="utf8"))
    assert report["empfehlungen"]["freigabe_status"] == "INCONCLUSIVE"
    compare = run_compare(out, out, tmp_path / "comparison")
    assert any(mic.UNCALIBRATED in n for n in compare.notes)
    for export in out.glob("filter_export_*.json"):
        assert json.loads(export.read_text(encoding="utf8"))["approval"]["status"] == "BLOCKED"


def test_no_mixing_or_inferred_confirmation(tmp_path):
    manifest, client = imported(tmp_path, 90)
    last = manifest["entries"][-1]
    last["rew_provenance"]["mic_orientation_deg"] = 0
    with pytest.raises(RewImportError, match="Ausrichtung|ausrichtung"):
        build_pipeline_input(manifest, client)
    last["rew_provenance"]["mic_orientation_deg"] = 90
    meta = client.get_measurement_meta
    client.get_measurement_meta = lambda uid: (
        {**meta(uid), "micCalPath": "other.txt"} if uid == last["uuid"] else meta(uid)
    )
    with pytest.raises(RewImportError, match="micCalPath"):
        build_pipeline_input(manifest, client)
    manifest["mic_calibration"]["confirmed"] = 1
    with pytest.raises(RewImportError, match="nicht bestätigt"):
        build_pipeline_input(manifest, client)


def test_compare_calibration(tmp_path):
    outputs = []
    for i, degree in enumerate((0, 90)):
        manifest, client = imported(tmp_path, degree, tmp_path / "neutral.txt")
        data = build_pipeline_input(manifest, client)
        assert not any("Metadaten micCalPath" in w for w in data["provenance"]["metadata_warnings"])
        source = tmp_path / f"input{i}.json"
        source.write_text(json.dumps(data), encoding="utf8")
        outputs.append(tmp_path / f"out{i}")
        run_pipeline(source, outputs[-1])
    assert not any(
        "Mikrofon" in m for m in run_compare(outputs[0], outputs[0], tmp_path / "same").notes
    )
    run_compare(*outputs, tmp_path / "different")
    assert "Höhen" in (tmp_path / "different/compare_report.html").read_text(encoding="utf8")


def test_session_saves_confirmation_before_first_sweep(tmp_path):
    from spatial_analyzer.guided_session import PROFILES, load_manifest
    from tests.test_guided_session import _run, _scripted_client

    client = _scripted_client([[]])
    chain = recorded_chain()
    client.get_chain_settings = lambda: chain
    path = tmp_path / "m.json"
    cache = tmp_path / "cache"
    _run(PROFILES["wohnzimmer"], client, path, tmp_path, ["90", "OHNE", "q"], mic_cache=cache)
    saved = load_manifest(path)
    assert saved.mic_calibration["mode"] == "uncalibrated"
    assert not saved.entries
    with_file(chain, tmp_path / "mic.txt")
    messages = []
    _run(
        PROFILES["wohnzimmer"],
        client,
        path,
        tmp_path,
        [],
        resume=saved,
        messages=messages,
        mic_cache=cache,
    )
    assert any("Pause vor dem Sweep" in m and "im Lauf" in m for m in messages)
    assert not load_manifest(path).entries


def test_session_records_confirmed_angle_on_measurement(tmp_path):
    from spatial_analyzer.guided_session import PROFILES, load_manifest
    from tests.test_guided_session import _run, _QcClient

    chain = recorded_chain()
    client = _QcClient(meta={"sampleRate": 48000.0, "micCalPath": "No cal file"})
    client.get_chain_settings = lambda: chain
    path = tmp_path / "m.json"
    messages = []
    _run(
        PROFILES["wohnzimmer"],
        client,
        path,
        tmp_path,
        ["90", "OHNE", "", "", "q"],
        messages=messages,
        mic_cache=tmp_path / "cache",
    )
    saved = load_manifest(path)
    assert saved.entries and saved.entries[0].rew_provenance["mic_orientation_deg"] == 90
    assert any(mic.UNCALIBRATED in m for m in messages)


def test_legacy_mixed_angles(tmp_path):
    client = FakeRewClient()
    entries = _lr_entries()
    meta = client.get_measurement_meta
    client.get_measurement_meta = lambda uid: (
        {**meta(uid), "micCalPath": "7029991_0deg.txt"} if uid == entries[-1]["uuid"] else meta(uid)
    )
    with pytest.raises(RewImportError, match="0° und 90°"):
        build_pipeline_input(_manifest(entries), client)


def test_foreign_serial_stops_before_sweep(tmp_path):
    chain = recorded_chain()
    with_file(chain, tmp_path / "7029991_90deg.txt")
    mic.confirm(chain, None, tmp_path, lambda _: "JA", print, 90)
    other = tmp_path / "7031234_90deg.txt"
    with_file(chain, other)
    with pytest.raises(ValueError, match="Seriennummer geändert"):
        mic.confirm(chain, None, tmp_path, pytest.fail, print)
    other.write_text("SERNO: 7029991")
    with pytest.raises(ValueError, match="widerspricht"):
        mic.confirm(chain, None, tmp_path, pytest.fail, print, reset=True)


def test_compare_distinguishes_missing_and_changed_file(tmp_path):
    manifest, _ = imported(tmp_path, 0, tmp_path / "one.txt")
    rec = manifest["mic_calibration"]

    def key(record):
        return mic.comparison_key({"provenance": {"input_provenance": {"mic_calibration": record}}})

    assert key(rec) is not None
    assert key(rec) != key({**rec, "file": "two.txt"})
    assert key(rec) != key({**rec, "sha256": "f" * 64})
    assert key(None) is None and key({**rec, "orientation_deg": False}) is None
