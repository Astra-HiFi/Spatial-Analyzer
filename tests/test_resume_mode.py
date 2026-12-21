"""Fortsetzen darf weder den Betriebsmodus wechseln noch vor der Prüfung auf REW zugreifen."""
import hashlib
import json
from unittest.mock import Mock

import pytest

from spatial_analyzer import guided_session as gs
from spatial_analyzer import rew_client


def _stand(ordner):
    return {p.relative_to(ordner): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in ordner.rglob("*") if p.is_file()}


def _sitzung(ordner, modus, legacy):
    pfad = ordner / "B1_manifest.json"
    if legacy:
        daten = {"profile": "wohnzimmer", "entries": []}
        if modus is not None:
            daten["dry_run"] = modus
        pfad.write_text(json.dumps(daten), encoding="utf-8")
    else:
        gs.SessionManifest(profile="wohnzimmer", dry_run=modus, run_id="probe", created_at="T0", block=1,
                           timing_qc=gs.determine_timing_qc(legacy=False).to_dict(),
                           port_state="stopfen_ein", signal_path="USB", setup_notes="Erhalten").write(pfad)
    assert gs.load_manifest(pfad).dry_run is modus
    (ordner / "notes").mkdir()
    (ordner / "notes" / "P01_L.txt").write_text("Erhalten", encoding="utf-8")
    return pfad


@pytest.mark.parametrize("option", ["--resume", "--resume-latest"])
@pytest.mark.parametrize("legacy,gespeichert,gewollt", [
    (False, False, True), (False, True, False),
    (True, False, True), (True, True, False), (True, None, False), (True, None, True),
])
def test_cli_sperrt_vor_rew_und_schreiben(tmp_path, monkeypatch, capsys, option, legacy, gespeichert, gewollt):
    pfad = _sitzung(tmp_path, gespeichert, legacy)
    vorher = _stand(tmp_path)
    verboten = Mock(side_effect=AssertionError("Zugriff vor Modusprüfung"))
    monkeypatch.setattr(gs, "find_rew_base_url", verboten)
    monkeypatch.setattr(rew_client, "pruefe_einzelinstanz", verboten)
    monkeypatch.setattr(gs, "ReadOnlyRewClient", verboten)
    monkeypatch.setattr(gs.SessionManifest, "write", verboten)
    monkeypatch.setattr(gs, "prompt_operating_state", verboten)
    args = [option, str(pfad if option == "--resume" else tmp_path), "--notes-dir", str(tmp_path / "notes")]
    if gewollt:
        args.append("--dry-run")
    elif option == "--resume":
        args.extend(["--base-url", "http://127.0.0.1:4735"])
    with pytest.raises(SystemExit) as fehler:
        gs.main(args)
    assert fehler.value.code == 2
    assert "Trockenlauf" in capsys.readouterr().err
    verboten.assert_not_called()
    assert _stand(tmp_path) == vorher


@pytest.mark.parametrize("legacy,gespeichert,gewollt", [
    (False, False, True), (False, True, False), (True, False, True),
    (True, True, False), (True, None, True), (True, None, False),
])
def test_direktaufruf_sperrt_vor_aenderung(tmp_path, legacy, gespeichert, gewollt):
    pfad = _sitzung(tmp_path, gespeichert, legacy)
    manifest = gs.load_manifest(pfad)
    vorher = _stand(tmp_path)
    zustand = json.dumps(manifest.to_dict())
    client = Mock()
    with pytest.raises(ValueError, match="Trockenlauf"):
        gs.run_guided_session(gs.PROFILES["wohnzimmer"], use_aba=False, client=client,
                              manifest_path=pfad, notes_dir=tmp_path / "notes", kef_host=None,
                              dry_run=gewollt, resume_manifest=manifest)
    assert not client.mock_calls
    assert json.dumps(manifest.to_dict()) == zustand
    assert _stand(tmp_path) == vorher


@pytest.mark.parametrize("option", ["--resume", "--resume-latest"])
def test_trockenlauf_bleibt_trocken(tmp_path, option):
    pfad = _sitzung(tmp_path, True, False)
    assert gs.main([option, str(pfad if option == "--resume" else tmp_path), "--dry-run",
                    "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus",
                    "--notes-dir", str(tmp_path / "neu")]) == 0
    m = gs.load_manifest(pfad)
    assert m.dry_run is True and m.block == 1 and m.setup_notes == "Erhalten"
    assert len(m.entries) == 14 and all(e.uuid is None for e in m.entries)
    assert not m.resume_events
