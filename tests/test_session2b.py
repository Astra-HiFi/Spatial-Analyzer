"""Rev. 49, #147: Nachmessung mit EQ getrennt vom Entwurf."""
import json

import pytest

from spatial_analyzer import guided_session as gs
from spatial_analyzer.rew_import import RewImportError, _select_entries
from tests.test_guided_session import _run, _scripted_client


def cli_args(path):
    return ["--profile", "session2b", "--dry-run", "--door-state", "5cm_keil",
            "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", str(path),
            "--notes-dir", str(path.parent / "notes")]


@pytest.mark.parametrize("route", ["KEFplayer", "APO"])
def test_cli_and_manifest(tmp_path, capsys, route):
    path = tmp_path / "S2b_manifest.json"
    assert gs.main([*cli_args(path), "--signal-path", route, "--notes", "EQ-Testprofil"]) == 0
    out = capsys.readouterr().out
    assert "L+R-Kontrollsweep" in out and "NICHT separat absenken" in out
    assert "L, R und L+R gemeinsam neu messen" in out
    assert "P08 und P09" in out and "Schutzgrenze" in out and "G4" in out
    assert "mit 'EXCL:'" not in out
    assert ("REW-Sweep-Datei" if route == "KEFplayer" else "ohne EXCL:") in out
    m = gs.load_manifest(path)
    assert m.port_state == "offen" and m.signal_path == route and m.block is None and not m.use_aba
    expected = ["S2_EQ_L_P01", "S2_EQ_R_P01", "S2_EQ_LR_P01"]
    expected.extend(f"S2_EQ_{ch}_P0{i}" for i in range(2, 8) for ch in ("L", "R"))
    assert [e.measurement_name for e in m.entries] == expected
    assert all(e.aba_state is None and "EQ-Testprofil" in e.notes_text for e in m.entries)
    assert f"Messweg: {route}" in m.entries[2].notes_text and "Kanal: LR" in m.entries[2].notes_text
    with pytest.raises(RewImportError, match="session2b"):
        _select_entries(m.to_dict())
    with pytest.raises(SystemExit):
        gs.main(["--resume", str(path)])
    with pytest.raises(SystemExit):
        gs.main(["--resume", str(path), "--dry-run", "--signal-path", "APO" if route == "KEFplayer" else "KEFplayer"])
    data = json.loads(path.read_bytes())
    data["entries"][2].update(position_id="P02", measurement_name="S2_EQ_LR_P02")
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(gs.ManifestReadError):
        gs.load_manifest(path)


@pytest.mark.parametrize("extra", [[], ["--signal-path", "Bluetooth"], ["--signal-path", "APO", "--aba"],
                                   ["--signal-path", "APO", "--block", "3"],
                                   ["--signal-path", "APO", "--port-state", "stopfen_ein"]])
def test_reject_incompatible_session(tmp_path, extra):
    path = tmp_path / "m.json"
    with pytest.raises(SystemExit):
        gs.main([*cli_args(path), *extra])
    assert not path.exists()


def test_block3_und_teil_b_nennen_dieselbe_neuversuchsregel():
    hinweis = gs.aba_channel_hint(gs.SessionStep("P01", "LR", "B"))
    assert hinweis is not None and gs._TRIPEL_NEUVERSUCH in hinweis


def test_resume_starts_with_lr(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, 'prompt_keep_or_discard', lambda *args: 'keep')
    path = tmp_path / "m.json"
    p = gs.PROFILES["session2b"]
    opts = dict(signal_path="KEFplayer", port_state="offen")
    _run(p, _scripted_client([[], ["u1"], ["u1", "u2"]]), path, tmp_path, ["", "", "q"], **opts)
    m = gs.load_manifest(path)
    assert [e.channel for e in m.entries] == ["L", "R"]
    # REW ist leer. Bewusst ohne die beiden fehlenden Messungen fortfahren (#280).
    _run(p, _scripted_client([[], ["u3"]]), path, tmp_path, ["w", "", "q"], resume=m, **opts)
    assert any("2 fehlender" in warning for warning in m.resume_warnings)
    saved = gs.load_manifest(path)
    assert [e.channel for e in saved.entries] == ["L", "R", "LR"]
    assert saved.resume_events and saved.entries[-1].measurement_name == "S2_EQ_LR_P01"


def test_missing_expected_kef_rejects_sweep(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(gs, "read_kef_snapshot", lambda *args: calls.append(args))
    answers = iter(["", "q"])
    messages = []
    m = gs.run_guided_session(
        gs.PROFILES["session2b"], use_aba=False, client=_scripted_client([[], ["u1"]]),
        manifest_path=tmp_path / "m.json", notes_dir=tmp_path / "n", kef_host="fake",
        port_state="offen", signal_path="KEFplayer", dry_run=False,
        input_fn=lambda _: next(answers), print_fn=messages.append,
    )
    assert len(calls) >= 2 and not m.entries
    assert any("nicht uebernommen" in msg for msg in messages)
