"""Lokaler Audiozweig ohne REW-Attrappe und ohne Mikrofon."""

import hashlib
import json
from uuid import uuid4

import numpy as np
import pytest
import soundfile as sf

from spatial_analyzer import guided_session as gs
from spatial_analyzer import session_audio as sa
from tests.test_o1 import FS, REFS, SW, Quelle, aufnahme

HEAD = ";".join(sa.SPALTEN) + "\n"


@pytest.mark.parametrize("rows", [
    "", "b.wav;sauber;;;;hoch;", "a.wav;sauber;;;;hoch;\na.wav;sauber;;;;hoch;",
    "a.wav;stoerung;Rascheln;nan;2;hoch;", "a.wav;stoerung;Brummen;0;8;hoch;",
    "a.wav;sauber;Klopfen;1;2;mittel;", "a.wav;nicht_beurteilbar;;;;;",
    "a.wav;stoerung;Sonstiges;1;1;hoch;", "a.wav;sauber;;;;hoch;;",
])
def test_csv_fremd_unvollstaendig_oder_widerspruechlich(rows):
    with pytest.raises(ValueError):
        sa.lese_urteile((HEAD + rows).encode(), {"a.wav": 7.5})


def test_csv_nicht_beurteilbar():
    raw = HEAD + "a.wav;nicht_beurteilbar;;;;;Überlauf"
    assert sa.lese_urteile(raw.encode(), {"a.wav": 1})["a.wav"]["bemerkung"] == "Überlauf"


class Reihe:
    name = "Audio-Test"

    def __init__(self, *daten):
        self.daten = iter(daten)

    def start(self, cb):
        Quelle(next(self.daten)).start(cb)

    def stop(self):
        pass


def nur_pcm(audio, fragen, melden):
    """Reiner Aufnahmetest ohne Sitzung. Die Startprüfung wird separat im Kern getestet."""
    audio.vorbereiten(fragen, melden, lambda: None, lambda ref: setattr(ref, "uuid", uuid4().hex))


def setup_audio(tmp_path, monkeypatch, *daten):
    signal = tmp_path / "signal.wav"
    sf.write(signal, SW, FS, subtype="FLOAT")
    quelle = Reihe(*daten)
    monkeypatch.setattr(sa.time, "sleep", lambda s: None)
    return sa.AudioBeobachtung(tmp_path / "m.json", signal, 2, quelle=lambda: quelle,
                               sweepbereich=(20, 20000))


class _RauschenAkzeptiert(AssertionError):
    """Nur die Fehlannahme der Referenzgruppe ist für K-D2 als xfail bekannt."""


@pytest.fixture
def pruefsweep_512k(tmp_path):
    # Portabler Gegenfall, kein Nachbau des REW-Exports aus K-D1.
    from scipy.signal import chirp

    signal = np.zeros(524288)
    aktiv = signal[4800:-2400]
    aktiv[:] = chirp(np.arange(len(aktiv)) / FS, 20, len(aktiv) / FS, 20000,
                     method="logarithmic", phi=-90)
    wav = tmp_path / "512k.wav"
    sf.write(wav, signal, FS, subtype="FLOAT")
    return wav


@pytest.mark.parametrize("mit_sweep", [
    pytest.param(True, id="kontrolle"),
    pytest.param(False, id="nur-rauschen", marks=pytest.mark.xfail(
        strict=True, raises=_RauschenAkzeptiert,
        reason="#147 K-D2: Seed 304 ohne Sweep genügt der Startkorrelation",
    )),
])
def test_referenzgruppe_seed_304(tmp_path, monkeypatch, pruefsweep_512k, mit_sweep):
    signal, rate = sf.read(pruefsweep_512k)
    assert rate == FS and signal.shape == (524288,)
    monkeypatch.setattr(sa, "sweep_liste", lambda: tmp_path / "fehlt.json")
    monkeypatch.setattr(sa.time, "sleep", lambda _: None)

    def pcm(seed, sweep=True):
        x = np.random.default_rng(seed).normal(0, 1e-4, len(signal) + 4 * FS).astype(np.float32)
        if sweep:
            x[2 * FS:2 * FS + len(signal)] += 0.2 * signal
        return x

    erste = pcm(304, mit_sweep)
    quelle = Reihe(pcm(42, False)[:10 * FS], erste, pcm(31), pcm(32))
    audio = sa.AudioBeobachtung(tmp_path / "m.json", pruefsweep_512k, 2, quelle=lambda: quelle,
                                sweepbereich=(20, 20000))
    try:
        nur_pcm(audio, lambda _: "ja", print)
    except ValueError as exc:
        if mit_sweep or not str(exc).startswith("P01_L_1: Sweep nicht sicher"):
            raise
    wav, rate = sa.lies_wav24(audio.ordner / "P01_L_1.wav")
    assert rate == FS
    np.testing.assert_allclose(wav, erste, atol=2**-23, rtol=0)
    meta = json.loads((audio.ordner / "referenzen.json").read_bytes())
    if not mit_sweep and meta["gueltig"] is True:
        raise _RauschenAkzeptiert("Erste Referenz enthält nur Rauschen")
    assert meta["gueltig"] is mit_sweep
    assert (audio.live is not None) is mit_sweep


def test_audio_uebernimmt_nur_bestaetigten_versuch(tmp_path, monkeypatch):
    ruhe = np.random.default_rng(42).normal(0, 0.001, 10 * FS)
    audio = setup_audio(tmp_path, monkeypatch, ruhe, *REFS, aufnahme(21), aufnahme(20))
    # Die bisherige kurze Aufnahme prüft hier nur die Zuordnung der Versuche.
    monkeypatch.setattr(sa, "WOHNZIMMER_SWEEP_SAMPLES", len(SW))
    liste = tmp_path / "sweep_dateien.json"
    monkeypatch.setattr(sa, "sweep_liste", lambda: liste)
    liste.write_text(json.dumps([{"bereich_hz": [20, 20000], "samples": len(SW),
                                  "sha256": hashlib.sha256(audio.sweep.read_bytes()).hexdigest()}]), encoding="utf-8")
    nur_pcm(audio, lambda _: "ja", print)
    _, erst = audio.aufnehmen(lambda: gs.UserAction.REPEAT, print)
    aktion, d = audio.aufnehmen(lambda: gs.UserAction.CONFIRM, print)
    assert aktion == gs.UserAction.CONFIRM and d["o1"]["urteil"] == "sauber"
    assert d["sweepbereich_hz"] == [20, 20000]
    d["messung"] = "P01_L"

    def antwort(_):
        ziel = audio.root / "Astra" / d["auftrag"]
        assert [p.name for p in ziel.iterdir()] == [d["datei"]]
        assert erst["datei"] != d["datei"]
        (ziel / "A0_URTEILE_ASTRA.csv").write_text(
            HEAD + d["datei"] + ";stoerung;Aussetzer;1;2;hoch;", encoding="utf-8")
        return ""

    audio.position("P01", [d], antwort, print)
    assert d["widerspruch"] and d["astra"]["art"] == "Aussetzer" and d["wartezeit_s"] >= 0


@pytest.mark.parametrize("kurz", [True, False])
def test_referenzen_mit_zu_wenig_ruhe_oder_fehlendem_sweep(tmp_path, monkeypatch, kurz):
    ruhe = np.full(10 * FS - int(kurz), 0.001)
    audio = setup_audio(tmp_path, monkeypatch, ruhe, REFS[0], np.zeros(8 * FS))
    with pytest.raises(ValueError, match="10 s Ruhe" if kurz else "P01_L_2"):
        nur_pcm(audio, lambda _: "ja", print)
    assert audio.live is None


def test_offene_position_pause_und_fortsetzung(tmp_path, monkeypatch):
    audio = setup_audio(tmp_path, monkeypatch)
    audio.ordner.mkdir(parents=True)
    name = uuid4().hex + ".wav"
    pfad = audio.ordner / name
    sf.write(pfad, REFS[0], FS, subtype="PCM_24")
    d = dict(datei=name, gruppe=audio.gruppe, sha256=hashlib.sha256(pfad.read_bytes()).hexdigest(),
             dauer_s=len(REFS[0])/FS, o1={"urteil": "sauber"}, messung="P01_L", modus="beobachten")
    m = gs.SessionManifest("wohnzimmer", False, "heute", run_id="lauf",
                           timing_qc=gs.determine_timing_qc(legacy=False).to_dict())
    m.add(gs.SessionManifestEntry("P01_L", "P01", "L", None, "id", "ok", [], None, None, "", "heute", audio=d))
    path = tmp_path / "m.json"

    def fortsetzen(manifest, antwort):
        gs.run_guided_session(gs.PROFILES["wohnzimmer"], use_aba=False, client=object(),
                              manifest_path=path, notes_dir=tmp_path, kef_host=None, dry_run=False,
                              resume_manifest=manifest, input_fn=antwort, audio=audio)
        return gs.load_manifest(path)

    pause = fortsetzen(m, lambda _: "q")
    offen = pause.entries[0].audio
    assert "astra" not in offen
    fehlt = fortsetzen(pause, lambda _: "s" if "CSV" in _ else "q")
    assert fehlt.entries[0].audio["astra"]["urteil"] == "ausstehend"
    ziel = audio.root / "Astra" / offen["auftrag"]
    (ziel / "A0_URTEILE_ASTRA.csv").write_text(HEAD + name + ";sauber;;;;hoch;", encoding="utf-8")
    # Nach der Antwort bei der Vorbereitung für die nächste Reihe pausieren.
    audio = setup_audio(tmp_path, monkeypatch)
    antworten = iter(["", "q"])
    fertig = fortsetzen(fehlt, lambda _: next(antworten))
    assert fertig.entries[0].audio["astra"]["urteil"] == "sauber"
    assert fertig.entries[0].audio["wartezeit_s"] >= offen["wartezeit_s"]
    assert fertig.entries[0].status == "completed"
    fertig.entries[0].audio["datei"] = "../fremd.wav"
    fertig.write(path)
    with pytest.raises(gs.ManifestReadError):
        gs.load_manifest(path)


def test_audio_nie_im_dry_run():
    with pytest.raises(SystemExit):
        gs.main(["--dry-run", "--audio-sweep", "s.wav", "--audio-geraet", "1"])


@pytest.mark.parametrize("block,bereich", [
    (1, (20, 20000)), (2, (15, 2000)), (3, (15, 2000)), (4, (20, 20000)), (None, None),
])
def test_audio_bereich_aus_plan_auch_beim_fortsetzen(tmp_path, monkeypatch, block, bereich):
    # Nur CLI-Verdrahtung, kein API-Aufruf und keine Geräte.
    monkeypatch.setattr(gs, "find_rew_base_url", lambda **kw: gs.DEFAULT_BASE_URL)
    monkeypatch.setattr(gs, "ReadOnlyRewClient", lambda **kw: object())
    path = tmp_path / "block.json"
    protokoll = []

    def session(profile, **kwargs):
        protokoll.append(kwargs["audio"].sollbereich)
        assert kwargs["audio"].sweepbereich is None
        m = gs.SessionManifest(profile.name, False, "Test", run_id="test", block=block,
                               port_state=kwargs["port_state"], use_aba=kwargs["use_aba"],
                               timing_qc=gs.determine_timing_qc(legacy=False).to_dict())
        m.write(path)
        return m

    monkeypatch.setattr(gs, "run_guided_session", session)
    args = ["--no-rew-write", "--no-device-files", "--audio-geraet", "1", "--audio-sweep", "s.wav",
            "--door-state", "zu", "--saxx-lpf", "aus", "--dynamic-eq", "aus"]
    plan = ["--block", str(block)] if block else []
    assert gs.main([*args, *plan, "--manifest", str(path)]) == 0
    assert gs.main([*args, "--resume", str(path)]) == 0
    assert protokoll == [bereich, bereich]


def test_ohne_bestaetigten_schutz_keine_aufnahme(tmp_path, monkeypatch):
    audio = setup_audio(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="nicht bestätigt"):
        nur_pcm(audio, lambda _: "", print)
    assert not list(audio.ordner.glob("*.wav"))


def test_fremde_oder_geaenderte_wav_kein_urteil(tmp_path, monkeypatch):
    audio = setup_audio(tmp_path, monkeypatch)
    audio.ordner.mkdir(parents=True)
    name = uuid4().hex + ".wav"
    d = dict(datei=name, gruppe=audio.gruppe, sha256="1" * 64, dauer_s=7.5,
             o1={"urteil": "sauber"}, messung="P01_L", modus="beobachten")
    (audio.ordner / name).write_bytes(b"veraendert")
    with pytest.raises(ValueError, match="Originalaufnahme"):
        audio.position("P01", [d], lambda _: "", print)
    assert "astra" not in d
