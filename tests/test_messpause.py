import json
from pathlib import Path

import pytest

from spatial_analyzer import atomic_io
from spatial_analyzer.guided_session import PROFILES, run_guided_session, integrity_sidecar_path


@pytest.mark.parametrize("side", [False, True])
@pytest.mark.parametrize("permanent", [False, True])
def test_locked_session_file(tmp_path, monkeypatch, side, permanent):
    path = tmp_path / "session.json"
    target = integrity_sidecar_path(path) if side else path
    original = Path.replace
    attempts = []

    def replace(self, dest):
        if dest == target and path.exists():
            data = json.loads(path.read_text("utf8"))
            if len(data["entries"]) >= (2 if side else 1) and (permanent or not attempts):
                attempts.append(dest)
                raise PermissionError("WinError 32")
        return original(self, dest)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr("time.sleep", lambda _: None)

    def run():
        return run_guided_session(PROFILES["wohnzimmer"], use_aba=False, dry_run=True,
                                  client=None, manifest_path=path, notes_dir=tmp_path / "notes",
                                  kef_host=None, print_fn=lambda _: None)

    if permanent:
        with pytest.raises(PermissionError) as err:
            run()
        saved = json.loads(path.read_text("utf8"))["entries"]
        assert len(saved) == (2 if side else 1)
        assert len(attempts) > 1
        assert str(target) in str(err.value)
        assert saved[-1]["measurement_name"] in str(err.value)
        assert "Save all" in str(err.value) and "--resume" in str(err.value)
    else:
        result = run()
        assert attempts and len(result.entries) == 14
        assert json.loads(integrity_sidecar_path(path).read_text("utf8"))["n_entries"] == 14


def test_text_retry_only_permission_error(tmp_path, monkeypatch):
    old = tmp_path / "n.txt"
    old.write_text("old")
    calls = []
    original = atomic_io.os.replace

    def replace(src, dest):
        calls.append(dest)
        if len(calls) == 1:
            raise PermissionError("locked")
        return original(src, dest)

    monkeypatch.setattr(atomic_io.os, "replace", replace)
    atomic_io.atomic_write_text(old, "new")
    assert old.read_text() == "new" and len(calls) == 2

    def full(src, dest):
        calls.append(dest)
        raise OSError("full")

    monkeypatch.setattr(atomic_io.os, "replace", full)
    with pytest.raises(OSError, match="full"):
        atomic_io.atomic_write_text(old, "lost")
    assert len(calls) == 3 and old.read_text() == "new"


def test_pause_and_reload_before_resume(tmp_path):
    from tests.test_guided_session import _run, _scripted_client
    path = tmp_path / "abend.json"
    messages = []
    client = _scripted_client([[], ["u1"], [], ["u1"], ["u1", "u2"]])
    profile = PROFILES["wohnzimmer"]
    first = _run(profile, client, path, tmp_path, ["", "", "q"], messages=messages)
    assert any("Save all" in m and "abend.mdat" in m for m in messages)
    result = _run(profile, client, path, tmp_path, ["", "", "", "q"], resume=first, messages=messages)
    assert any("1 abgeschlossene" in m for m in messages)
    assert [e.uuid for e in result.entries] == ["u1", "u2"]


@pytest.mark.parametrize("missing", [True, False])
def test_drift_after_resume(tmp_path, missing):
    from tests.test_guided_session import _run, _scripted_client
    path = tmp_path / "aba.json"
    profile = PROFILES["wohnzimmer"]
    client = _scripted_client([[], ["u1"], ["u1", "u2"]])
    first = _run(profile, client, path, tmp_path, ["", "", "", "", "q"], block=2, use_aba=True)
    ids = ["u2"] if missing else ["u1", "u2"]
    client = _scripted_client([ids, ids + ["u3"]])
    messages = []
    result = _run(profile, client, path, tmp_path, (["w"] if missing else []) + ["", "", "q"],
                  resume=first, messages=messages, block=2, use_aba=True)
    assert result.entries[-1].aba_state == "A2"
    findings = result.entries[-1].qc_findings
    assert any("aba_drift" in str(f) for f in findings)
    assert any("Drift nicht geprüft" in str(f) for f in findings) == missing
    assert any("Drift nicht geprüft" in m for m in messages) == missing


@pytest.mark.parametrize("name", list(PROFILES))
def test_every_step_has_description(name):
    from spatial_analyzer.guided_session import BLOCKS, build_notes_text, build_plan
    profile = PROFILES[name]
    for spec in BLOCKS.values() if name == "wohnzimmer" else [None]:
        for step in build_plan(profile, bool(spec and spec.use_aba), spec):
            text = build_notes_text(step.position_id, step.channel, step.aba_state, None, None, None, None,
                                    spec.number if spec else None, profile_name=name, header=["Messung: Test"],
                                    step_hint=profile.hint_for(step.position_id))
            line = text.splitlines()[1]
            assert line.startswith("Gemessen wird: ") and step.position_id in line
            if step.aba_state:
                state = "aktiv" if step.aba_state == "B" else "stumm"
                assert f"Saxx {state}" in line and f"Saxx bei dieser Messung: {state}" in text
            if step.channel == "LR":
                assert "gleichzeitig" in line and "Kontrollsweep" in line
            elif step.channel in ("L", "R"):
                assert ("links" if step.channel == "L" else "rechts") in line
            if spec and spec.number in (1, 4):
                assert "ohne Hochpass" in line and "Saxx aus" in line
            assert "\nREW-Version:" in text and "IR-Fenster:" in text
