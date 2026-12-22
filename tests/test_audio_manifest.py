"""Zuordnung bei der Wiederaufnahme, mit echten lokalen WAVs und CSV-Dateien."""

from hashlib import sha256
from uuid import uuid4

import numpy as np
import pytest
import soundfile as sf

from spatial_analyzer import guided_session as gs
from spatial_analyzer import session_audio as sa


@pytest.fixture
def auftrag(tmp_path):
    path = tmp_path / "B1_manifest.json"
    audio = sa.AudioBeobachtung(path, tmp_path / "signal.wav", 0)
    audio.ordner.mkdir(parents=True)
    m = gs.SessionManifest("wohnzimmer", False, "heute", run_id="test", block=1,
                           port_state="stopfen_ein", timing_qc=gs.determine_timing_qc(legacy=False).to_dict())
    wavs = []
    for i, ch in enumerate(("L", "R"), 1):
        name = f"P01_{ch}"
        wav = audio.ordner / (uuid4().hex + ".wav")
        sf.write(wav, np.full(480, i / 10), 48000, subtype="PCM_24")
        d = dict(datei=wav.name, gruppe=audio.gruppe, sha256=sha256(wav.read_bytes()).hexdigest(),
                 dauer_s=0.01, o1={"urteil": "sauber"}, messung=name, modus="beobachten")
        wavs.append(d)
        m.add(gs.SessionManifestEntry(name, "P01", ch, None, ch, "ok", [], None, None, "", "heute", audio=d))

    def antwort(_):
        ziel = audio.root / "Astra" / wavs[0]["auftrag"]
        rows = [";".join(sa.SPALTEN), wavs[1]["datei"] + ";sauber;;;;hoch;",
                wavs[0]["datei"] + ";stoerung;Clipping;0;0.005;hoch;"]
        (ziel / "A0_URTEILE_ASTRA.csv").write_text("\n".join(rows), encoding="utf-8")
        return ""

    audio.position("P01", wavs, antwort, lambda _: None)
    return path, audio, m, wavs


def offen(d):
    for k in ("astra", "widerspruch", "csv_sha256"):
        d.pop(k)


@pytest.mark.parametrize("fall", ["vertauscht", "leer", "fremd", "doppelt", "name", "auftrag",
                                  "csv", "hash", "original", "kopie", "status", "widerspruch",
                                  "teilantwort", "ohne_auftrag", "antworttext", "abgespalten", "skipped",
                                  "kopie_umbenannt", "fehlende_csv", "csv_format"])
def test_widerspruch_stoppt_beim_laden(auftrag, fall):
    path, audio, m, (l, r) = auftrag
    ziel = audio.root / "Astra" / l["auftrag"]
    if fall == "vertauscht":
        m.entries[0].audio, m.entries[1].audio = r, l
    elif fall == "leer":
        r["astra"] = {}
    elif fall == "fremd":
        l["astra"] = r["astra"]
    elif fall == "doppelt":
        r.update(l, messung="P01_R")
    elif fall == "name":
        m.entries[0].measurement_name = l["messung"] = "P01_R"
    elif fall == "auftrag":
        r["auftrag"] = uuid4().hex
    elif fall == "csv":
        (ziel / "A0_URTEILE_ASTRA.csv").write_bytes(b"fremd")
    elif fall == "hash":
        l["csv_sha256"] = "0" * 64
    elif fall == "original":
        (audio.ordner / l["datei"]).write_bytes(b"fremd")
    elif fall == "kopie":
        (ziel / l["datei"]).write_bytes(b"fremd")
    elif fall == "status":
        l["astra"] = {"urteil": "ausstehend"}
    elif fall == "widerspruch":
        l["widerspruch"] = False
    elif fall == "teilantwort":
        offen(l)
    elif fall == "ohne_auftrag":
        l.pop("auftrag")
    elif fall == "antworttext":
        r["astra"]["bemerkung"] = "nachträglich geändert"
    elif fall == "abgespalten":
        m.entries[1].position_id = "P02"
        m.entries[1].measurement_name = r["messung"] = "P02_R"
    elif fall == "skipped":
        m.entries[1].status = "skipped"
    elif fall == "kopie_umbenannt":
        for folder in (audio.ordner, ziel):
            (folder / r["datei"]).write_bytes((folder / l["datei"]).read_bytes())
        r["sha256"] = l["sha256"]
    elif fall == "fehlende_csv":
        (ziel / "A0_URTEILE_ASTRA.csv").unlink()
    elif fall == "csv_format":
        (ziel / "A0_URTEILE_ASTRA.csv").write_bytes(b'"unvollstaendig')
    m.write(path)
    before = path.read_bytes()
    with pytest.raises(gs.ManifestReadError, match="(?i)audio|WAV|Astra"):
        gs.load_manifest(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize("status", ["beantwortet", "offen", "ausstehend", "vor_auftrag"])
def test_passende_antwort_oder_offener_auftrag_bleibt_erhalten(auftrag, status):
    path, _, m, wavs = auftrag
    if status != "beantwortet":
        for d in wavs:
            offen(d)
            if status == "ausstehend":
                d["astra"] = {"urteil": "ausstehend"}
            if status == "vor_auftrag":
                d.pop("auftrag")
                d.pop("wartezeit_s")
    m.write(path)
    assert [e.audio for e in gs.load_manifest(path).entries] == wavs


def test_altmanifest_ohne_audio(tmp_path):
    path = tmp_path / "alt.json"
    path.write_text('{"profile":"wohnzimmer","entries":[{"measurement_name":"P01_L","position_id":"P01"}]}')
    assert gs.load_manifest(path).entries[0].audio is None


def test_kein_wechsel_in_trockenlauf_nach_antwort(auftrag):
    path, _, m, wavs = auftrag
    m.write(path)
    vorher = path.read_bytes()
    with pytest.raises(ValueError, match="Trockenlauf"):
        gs.run_guided_session(gs.PROFILES["wohnzimmer"], use_aba=False, client=object(),
                              manifest_path=path, notes_dir=path.parent, kef_host=None, dry_run=True,
                              block=1, resume_manifest=gs.load_manifest(path))
    assert path.read_bytes() == vorher
    assert [e.audio for e in gs.load_manifest(path).entries] == wavs


@pytest.mark.parametrize("fenster", [True, False])
@pytest.mark.parametrize("option", ["--resume", "--resume-latest"])
def test_ohne_audio_offenen_auftrag_vor_portsuche_stoppen(auftrag, monkeypatch, capsys, fenster, option):
    from spatial_analyzer import session_gui

    path, _, m, wavs = auftrag
    for d in wavs:
        offen(d)
        d["astra"] = {"urteil": "ausstehend"}
    m.write(path)
    vorher = path.read_bytes()

    def gesperrt(*args, **kwargs):
        pytest.fail("Offener Auftrag ohne Audio vor Portsuche und Fensterstart klären")

    monkeypatch.setattr(gs, "find_rew_base_url", gesperrt)
    monkeypatch.setattr(session_gui, "run_window", gesperrt)
    args = [option, str(path if option == "--resume" else path.parent)]
    if fenster:
        args.append("--gui")
    with pytest.raises(SystemExit) as exc:
        gs.main(args)
    assert exc.value.code == 2
    assert "Offenen Astra-Auftrag" in capsys.readouterr().err
    assert path.read_bytes() == vorher
    assert [e.audio for e in gs.load_manifest(path).entries] == wavs


@pytest.mark.parametrize("mit_audio", [True, False])
def test_offener_auftrag_sperrt_naechsten_versuch(auftrag, mit_audio):
    path, audio, m, wavs = auftrag
    for d in wavs:
        offen(d)
    m.write(path)
    fragen = []

    def antwort(text):
        fragen.append(text)
        return "s" if "CSV" in text else "q"

    audio.vorbereiten = lambda *args, **kwargs: pytest.fail("Noch keine neue Referenz aufnehmen")
    ausgabe = []
    gs.run_guided_session(gs.PROFILES["wohnzimmer"], use_aba=False, client=object(),
                          manifest_path=path, notes_dir=path.parent, kef_host=None, dry_run=False,
                          block=1, resume_manifest=gs.load_manifest(path), input_fn=antwort,
                          print_fn=ausgabe.append, audio=audio if mit_audio else None)
    assert len(fragen) == int(mit_audio)
    assert any("Astra" in line and "Pause" in line for line in ausgabe)
    nachher = gs.load_manifest(path)
    assert len(nachher.entries) == 2
    if mit_audio:
        assert all(e.audio["astra"] == {"urteil": "ausstehend"} for e in nachher.entries)
