"""Bindung der exportierten Prüfsweep-Datei an den Plan, ohne Anschluss an REW."""
import hashlib
import json

import numpy as np
import pytest
import soundfile as sf

from spatial_analyzer import session_audio as sa
from tests.test_session_audio import Reihe, nur_pcm, setup_audio
from tests.test_o1 import FS, REFS, aufnahme


def _eintrag(sha, bereich=(20, 20000), samples=524288):
    return {"bereich_hz": list(bereich), "samples": samples, "sha256": sha}


@pytest.mark.parametrize("fall", [
    "verifiziert", "bass", "fehlt", "defekt", "leer", "anderer_hash", "anderer_bereich",
    "andere_laenge", "kurze_datei", "ohne_block", "doppelter_bereich", "doppelter_hash",
    "falscher_typ", "doppelte_felder", "falsches_format",
])
def test_dateiliste(tmp_path, fall):
    pfad = tmp_path / "sweep_dateien.json"
    digest = "a" * 64
    bereich = (15, 2000) if fall == "bass" else (20, 20000)
    eintrag = _eintrag(digest, bereich)
    daten = {
        "leer": [],
        "anderer_hash": [_eintrag("b" * 64)],
        "anderer_bereich": [_eintrag(digest, (15, 2000))],
        "andere_laenge": [_eintrag(digest, samples=262144)],
        "doppelter_bereich": [eintrag, _eintrag("b" * 64)],
        "doppelter_hash": [eintrag, _eintrag(digest, (15, 2000))],
        "falscher_typ": [_eintrag(digest, samples=524288.0)],
        "falsches_format": {"dateien": [eintrag]},
    }.get(fall, [eintrag])
    text = json.dumps(daten)
    if fall == "defekt":
        text = "["
    if fall == "doppelte_felder":
        text = text.replace('{"bereich_hz"', '{"samples": 1, "bereich_hz"')
    if fall != "fehlt":
        pfad.write_text(text, encoding="utf-8")
    soll = None if fall == "ohne_block" else bereich
    samples = 262144 if fall == "kurze_datei" else 524288
    assert sa.sweep_belegt(pfad, soll, samples, digest) is (fall in {"verifiziert", "bass"})


def test_ohne_beleg_bleibt_wav_bei_astra(tmp_path, monkeypatch):
    monkeypatch.setattr(sa, "sweep_liste", lambda: tmp_path / "fehlt.json")
    ruhe = np.random.default_rng(4).normal(0, 0.001, 10 * FS)
    audio = setup_audio(tmp_path, monkeypatch, ruhe, *REFS, aufnahme(11))
    meldungen = []
    nur_pcm(audio, lambda _: "ja", meldungen.append)
    _, d = audio.aufnehmen(lambda: "ok", meldungen.append)
    assert d["o1"]["urteil"] == "nicht_beurteilbar" and d["sweepbereich_hz"] is None
    assert any("O1 ohne Stimme" in s for s in meldungen)
    d["messung"] = "P01_L"
    audio.position("P01", [d], lambda _: "s", meldungen.append)
    assert (audio.root / "Astra" / d["auftrag"] / d["datei"]).is_file()


@pytest.mark.parametrize("tausch", [False, True])
def test_aktuelle_datei_vor_jeder_vorbereitung(tmp_path, monkeypatch, tausch):
    pfad = tmp_path / "sweep_dateien.json"
    monkeypatch.setattr(sa, "sweep_liste", lambda: pfad)
    monkeypatch.setattr(sa.time, "sleep", lambda _: None)
    n = 524288
    t = np.arange(n) / FS
    k = np.log(1000) / (n / FS)
    sw = np.sin(2 * np.pi * 20 * np.expm1(k * t) / k)
    wav = tmp_path / "test.wav"
    sf.write(wav, sw, FS, subtype="FLOAT")
    sha = hashlib.sha256(wav.read_bytes()).hexdigest()
    pfad.write_text(json.dumps([_eintrag(sha)]), encoding="utf-8")
    ruhe = np.random.default_rng(147).normal(0, 0.001, 10 * FS)
    x = np.pad(0.2 * sw, (2 * FS, 2 * FS))
    x += np.random.default_rng(12).normal(0, 0.0004, len(x))
    quelle = Reihe(ruhe, x, x, x, x)
    audio = sa.AudioBeobachtung(tmp_path / "m.json", wav, 0, quelle=lambda: quelle, sweepbereich=(20, 20000))
    if tausch:
        sf.write(wav, 0.9 * sw, FS, subtype="FLOAT")
    nur_pcm(audio, lambda _: "ja", print)
    meldungen = []
    _, d = audio.aufnehmen(lambda: "ok", meldungen.append)
    assert not any(s.startswith("O1 (Beobachtung)") for s in meldungen)
    meta = json.loads((audio.ordner / "referenzen.json").read_bytes())
    assert meta["sha256"] == hashlib.sha256(wav.read_bytes()).hexdigest()
    assert meta["sweepbereich_hz"] == d["sweepbereich_hz"] == (None if tausch else [20, 20000])
    assert meta["sweep_datei_belegt"] is not tausch
    assert d["o1"]["urteil"] == ("nicht_beurteilbar" if tausch else "sauber")


@pytest.mark.parametrize("fall", ["passend", "beide_falsch", "vorher", "nachher", "nicht_lesbar"])
def test_o1_erst_nach_beiden_rew_abrufen(tmp_path, fall):
    from spatial_analyzer import guided_session as gs
    from tests.test_guided_session import _run, _scripted_client, java_chain

    client = _scripted_client([[], ["u1"]])
    meldungen = []
    abrufe = []

    def kette():
        abrufe.append(len(meldungen))
        n = len(abrufe)
        daten = java_chain("L" if n < 3 or fall in ("vorher", "nachher", "nicht_lesbar") else "R")
        daten["sweep"].update(length="512k", startFrequency=20, endFrequency=20000)
        if fall == "beide_falsch":
            daten["sweep"].update(startFrequency=15, endFrequency=2000)
        if (fall, n) in {("vorher", 1), ("nachher", 2)}:
            daten["sweep"]["length"] = "256k"
        if fall == "nicht_lesbar":
            daten["nicht_abrufbar"] = ["sweep"]
        return daten

    class Audio:
        def vorbereiten(self, *_):
            pass

        def aufnehmen(self, aktion, melden):
            return aktion(), {"sweepbereich_hz": [20, 20000], "o1": {
                "urteil": "sauber", "ereignisse": [], "bemerkung": ""}}

        def position(self, *_):
            pass

    client.get_chain_settings = kette
    m = _run(gs.PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path,
             ["", "", "q"] if fall in ("passend", "beide_falsch") else ["", "q"],
             block=1, messages=meldungen, audio=Audio())
    assert len(abrufe) >= 2
    erwartet = "sauber" if fall == "passend" else "nicht_beurteilbar"
    if fall in ("passend", "beide_falsch"):
        assert m.entries[0].audio["o1"]["urteil"] == erwartet
        assert m.entries[0].audio["sweepbereich_hz"] == ([20, 20000] if fall == "passend" else None)
    ergebnis = [s for s in meldungen if s.startswith("O1 (Beobachtung)")]
    assert len(ergebnis) == 1 and meldungen.index(ergebnis[0]) >= abrufe[1]
    assert erwartet in ergebnis[0]


@pytest.mark.parametrize("block,vorhanden", [(1, False), (None, True), (2, True)])
def test_ohne_passende_kette_hoechstens_clipping(block, vorhanden):
    kette = {"sweep": {"length": "512k", "startFrequency": 20, "endFrequency": 20000}}
    d = {"sweepbereich_hz": [20, 20000], "o1": {
        "urteil": "stoerung", "ereignisse": [{"art": "Brummen"}, {"art": "Clipping"}], "bemerkung": ""}}
    meldungen = []
    sa.o1_abschliessen(d, block, kette if vorhanden else None, kette, meldungen.append)
    assert d["sweepbereich_hz"] is None
    assert d["o1"]["urteil"] == "nicht_beurteilbar"
    assert d["o1"]["ereignisse"] == [{"art": "Clipping"}]
    assert "Clipping" in meldungen[0] and "Brummen" not in meldungen[0]
