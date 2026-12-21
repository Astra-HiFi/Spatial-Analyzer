import json
from pathlib import Path

import pytest

from tests.rew_sweep_fixture import java_chain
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
        return run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=False,
            dry_run=True,
            client=None,
            manifest_path=path,
            notes_dir=tmp_path / "notes",
            kef_host=None,
            print_fn=lambda _: None,
        )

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


def test_cancel_pause_does_not_discard_sweep(tmp_path):
    from tests.test_guided_session import _run, _scripted_client

    path = tmp_path / "abend.json"
    client = _scripted_client([[], ["u1"], ["u1", "u2"]])
    _run(PROFILES["wohnzimmer"], client, path, tmp_path,
         ["", "", "q", "n", "", "", "q", ""], ask_pause=True)
    entries = json.loads(path.read_text("utf8"))["entries"]
    assert [(e["uuid"], e["discarded_attempts"]) for e in entries] == [("u1", 0), ("u2", 0)]


@pytest.mark.parametrize("block", [1, 4])
def test_stereo_keeps_sub_defaults_outside_manifest(tmp_path, block):
    from spatial_analyzer.guided_session import _block_settings, _KEF_SUB, _KEF_VOLUME

    cache = tmp_path / "kef.json"
    profile = PROFILES["wohnzimmer"]
    sub = dict(zip(_KEF_SUB, ["80", "90", "-3", "normal"]))
    cache.write_text(json.dumps({_KEF_VOLUME: "42", **sub}), encoding="utf8")
    stereo = _block_settings(profile, block, None, cache, lambda _: "", print)
    assert not sub.keys() & stereo.keys()
    again = _block_settings(profile, block, stereo, cache, lambda _: "", print)
    assert not sub.keys() & again.keys()
    restored = _block_settings(profile, 2, None, cache, lambda _: "", print)
    assert sub.items() <= restored.items()


def test_pause_and_reload_before_resume(tmp_path):
    from tests.test_guided_session import _run, _scripted_client

    path = tmp_path / "abend.json"
    messages = []
    client = _scripted_client([[], ["u1"], [], ["u1"], ["u1", "u2"]])
    profile = PROFILES["wohnzimmer"]
    first = _run(profile, client, path, tmp_path, ["", "", "q"], messages=messages)
    assert any("Save all" in m and "abend.mdat" in m for m in messages)
    result = _run(
        profile, client, path, tmp_path, ["", "", "", "q"], resume=first, messages=messages
    )
    assert any("1 abgeschlossene" in m for m in messages)
    assert [e.uuid for e in result.entries] == ["u1", "u2"]


@pytest.mark.parametrize("change", ["missing", "ir", "fr", "unit", "none"])
def test_drift_after_resume(tmp_path, change):
    missing = change == "missing"
    from tests.test_guided_session import _run, _scripted_client

    path = tmp_path / "aba.json"
    profile = PROFILES["wohnzimmer"]
    client = _scripted_client([[], ["u1"], ["u1", "u2"]])
    client.get_chain_settings = lambda: java_chain("L")
    first = _run(profile, client, path, tmp_path, ["", "", "", "", "q"], block=2, use_aba=True)
    ids = ["u2"] if missing else ["u1", "u2"]
    client = _scripted_client([ids, ids + ["u3"]])
    client.get_chain_settings = lambda: java_chain("L")
    if change == "ir":
        client._impulse_responses["u1"][0] += 0.01
    if change == "fr":
        client._freq_responses["u1"]["spl_db"][0] += 1
    if change == "unit":
        # Gleiche Frequenzen und Werte, daher auch gleiche A1-Prüfsumme.
        client._freq_responses["u1"]["unit"] = "dBFS"
    messages = []
    result = _run(
        profile,
        client,
        path,
        tmp_path,
        (["w"] if missing else []) + ["", "", "q"],
        resume=first,
        messages=messages,
        block=2,
        use_aba=True,
    )
    assert result.entries[-1].aba_state == "A2"
    findings = result.entries[-1].qc_findings
    assert any("aba_drift" in str(f) for f in findings)
    assert any("Drift nicht geprüft" in str(f) for f in findings) == (change != "none")
    assert any("Drift nicht geprüft" in m for m in messages) == (change != "none")


@pytest.mark.parametrize("name", list(PROFILES))
def test_every_step_has_description(name):
    from spatial_analyzer.guided_session import BLOCKS, build_notes_text, build_plan

    profile = PROFILES[name]
    for spec in BLOCKS.values() if name == "wohnzimmer" else [None]:
        for step in build_plan(profile, bool(spec and spec.use_aba), spec):
            text = build_notes_text(
                step.position_id,
                step.channel,
                step.aba_state,
                None,
                None,
                None,
                None,
                spec.number if spec else None,
                profile_name=name,
                header=["Messung: Test"],
                step_hint=profile.hint_for(step.position_id),
            )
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


def test_confirm_block_settings(tmp_path):
    from spatial_analyzer.guided_session import _block_settings, _KEF_VOLUME, _KEF_SUB

    cache = tmp_path / "kef.json"
    messages = []
    profile = PROFILES["wohnzimmer"]
    answers = iter(["", "", "42"] + [""] * 12)
    first = _block_settings(profile, 2, None, cache, lambda _: next(answers), messages.append)
    assert first[_KEF_VOLUME] == "42" and any("Pflichtangabe" in m for m in messages)
    assert all(first[key] == "nicht angegeben" for key in _KEF_SUB)
    questions = []
    second = _block_settings(
        profile, 1, None, cache, lambda q: questions.append(q) or "", messages.append
    )
    assert second[_KEF_VOLUME] == "42" and any("[42]" in q for q in questions)
    assert not any(k in second for k in _KEF_SUB)
    assert "Sub-Out aus" in second["KEF Betriebsart"]


def test_lpf_conflict_and_a1():
    from spatial_analyzer.guided_session import OperatingState, build_notes_text, _saxx_lpf

    lines = ["Saxx Lowpass: 80 Hz LR (Bypass)", "Mute Off"]
    assert _saxx_lpf(lines) == "aus"
    text = build_notes_text(
        "P01",
        "L",
        "A1",
        None,
        None,
        None,
        None,
        2,
        operating_state=OperatingState("offen", "aktiv", "aus"),
        device_file_lines=lines,
        windows={"addFDW": False, "addMTW": False},
        orientation=0,
        rew_version="5.40 Beta 156",
    )
    assert "Grundeinstellung" in text and "Saxx bei dieser Messung: stumm" in text
    assert "WARNUNG: Saxx-LPF" in text and "addFDW" in text
    assert "0° laut Eingabe" in text and "REW-Version: 5.40 Beta 156" in text
    assert "KEF Lautstaerke: nicht angegeben" in text


@pytest.mark.parametrize("path", ["APO", "KEFplayer"])
def test_session2b_dolby_and_enhancements(tmp_path, path):
    messages = []
    run_guided_session(
        PROFILES["session2b"],
        use_aba=False,
        dry_run=True,
        client=None,
        manifest_path=tmp_path / "m.json",
        notes_dir=tmp_path / "notes",
        kef_host=None,
        port_state="offen",
        signal_path=path,
        print_fn=messages.append,
    )
    assert any("Dolby" in m and "raeumlicher Sound AUS" in m for m in messages)
    assert any(
        ("APO aktiv lassen" if path == "APO" else "Audioverbesserungen AUS") in m for m in messages
    )


def test_pause_during_triplet_warns(tmp_path):
    from tests.test_guided_session import _run, _scripted_client

    ids = ["u1", "u2", "u3"]
    client = _scripted_client([ids[:n] for n in range(4)])
    # A1_L, A1_R und B_L jeweils vor/nach dem Sweep, dann Pause vor B_R.
    chains = iter(java_chain(ch) for ch in ("L", "L", "R", "R", "L", "L", "R"))
    client.get_chain_settings = lambda: next(chains)
    messages = []
    _run(
        PROFILES["wohnzimmer"],
        client,
        tmp_path / "m.json",
        tmp_path,
        ["", ""] * 3 + ["q", ""],
        messages=messages,
        block=3,
        use_aba=True,
        ask_pause=True,
        port_state="offen",
    )
    assert any("L+R-Summenprüfung" in m and "gesperrt" in m for m in messages)


def test_lpf_default_needs_confirmation():
    from spatial_analyzer.guided_session import prompt_operating_state

    prompts = []
    value = prompt_operating_state(
        lambda question: prompts.append(question) or "",
        door_state="offen",
        dynamic_eq="aus",
        lpf_default=lambda: "aktiv",
    )
    assert value.saxx_lpf == "aktiv" and len(prompts) == 1 and "[aktiv]" in prompts[0]


def test_lpf_conflict_pauses_before_sweep(tmp_path):
    from tests.test_guided_session import _run, _scripted_client
    from spatial_analyzer.guided_session import OperatingState

    capture = {
        "device": "saxx",
        "lines": ["Saxx Lowpass: 80 Hz LR (Bypass)"],
        "reason": "Sessionbeginn",
        "read_at": "2026-12-20",
        "file": "test.datdsp",
    }
    messages = []
    result = _run(
        PROFILES["wohnzimmer"],
        _scripted_client([[]]),
        tmp_path / "m.json",
        tmp_path,
        [""],
        device_dir=tmp_path,
        initial_captures={"saxx": capture},
        messages=messages,
        operating_state=OperatingState("offen", "aktiv", "aus"),
    )
    assert not result.entries
    assert any("Widerspruch Saxx-LPF" in m for m in messages)
