"""G2. Echte b156-Antworten aus den Belegen, Dateiinhalte aus dem synthetischen MDAT-Test."""

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from spatial_analyzer import rew_client as rc
from spatial_analyzer import rew_konventionen as rk
from spatial_analyzer import rew_sicherung as rs
from spatial_analyzer.rew_schnittstelle import BEFEHLSLISTEN
from spatial_analyzer.rew_workspace import RewStepError, RewWorkspace, http_transport
from tests.test_mdat_bytes import _file

BELEGE = Path(__file__).parents[1] / "docs" / "belege"
LIVE = json.loads((BELEGE / "rew_rohdaten_b156_20261219.json").read_bytes())
DATEI = LIVE["sicherung_mdat"]
UID = DATEI["doppelladen"]["nach_load_1"]["1"][1]
BASE = "http://127.0.0.1:4735"


@pytest.fixture
def http_setup(monkeypatch, tmp_path):
    # b156 ist laut LIVE["schnittstelle"] identisch zu diesem Mitschnitt.
    referenz = json.loads((BELEGE / "rew_schnittstelle_b154_voll_20261219.json").read_bytes())
    monkeypatch.setattr(rs, "ordner", lambda: tmp_path)
    zustand = SimpleNamespace(liste={}, posts=[], ref=referenz, antwort=DATEI["save"])
    daten = {UID: {"ir": rs.ir_digest(np.array([0, .1, 1, -.3, .05], np.float32) * np.float32(100)),
                   "rate": 48000, "start": -.001}}
    zustand.daten = daten
    zustand.meta = {"uuid": UID, "title": "P01_L", "notes": "Sofa"}
    zustand.datei = {"uuid2": UID}
    zustand.ir = None
    zustand.fr = {"startFreq": 20.0, "freqStep": 0.5, "magnitude": _b64([80, 81, 82]),
                  "phase": _b64([0, 1, 2]), "smoothing": "None", "unit": "dB SPL"}
    # LIVE.rms_average.ohne_ir.fr, angepasst an Titel, Index und UUID dieser Sitzung.
    zustand.fehler = (rk.OHNE_IR_STATUS, f"P01_L at index 1 uuid {UID} {rk.OHNE_IR_ENDE}")

    def request(method, url, **kw):
        pfad = url.removeprefix(BASE)
        code = 200
        if method == "POST":
            assert pfad == "/measurements/command"
            body = kw["json"]
            zustand.posts.append(body["command"])
            if body["command"] == "Save all":
                Path(body["parameters"][0]).write_bytes(_file(zustand.datei))
            else:
                assert body["command"] == "Load"
                zustand.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
            code, text = zustand.antwort
            data = json.loads(text)
        elif method == "DELETE" and pfad == f"/measurements/{UID}":
            zustand.posts.append("DELETE")
            zustand.liste.clear()
            data = {}
        elif pfad == f"/measurements/{UID}":
            data = zustand.meta
        elif pfad in (f"/measurements/{UID}{rk.IR_ROH}", f"/measurements/{UID}/ir-windows"):
            if zustand.ir is None:
                code, message = zustand.fehler
                data = {"message": message}
            else:
                data = zustand.ir if "impulse-response" in pfad else {}
        elif pfad == f"/measurements/{UID}{rk.FR_LINEAR}":
            data = zustand.fr
        elif pfad == "/version":
            data = {"message": LIVE["rew_version"]}
        elif pfad == "/doc.json":
            data = referenz["doc_json"]
        elif pfad in BEFEHLSLISTEN:
            data = referenz["befehlslisten"][pfad]
        elif pfad == "/measurements":
            data = zustand.liste
        elif pfad in ("/application/errors", "/application/warnings"):
            data = []
        else:
            raise rc.RewApiError("Ausfall der ungenutzten Voreinstellung")
        return SimpleNamespace(status_code=code, content=b"json", text=json.dumps(data), json=lambda: data)

    t = http_transport(BASE)
    t.session = SimpleNamespace(request=request)
    ws = RewWorkspace(t, max_warten_s=0)
    zustand.ws = ws
    return zustand


@pytest.fixture
def setup(http_setup, monkeypatch):
    monkeypatch.setattr(http_setup.ws, "_fingerabdruecke", lambda: http_setup.daten if http_setup.liste else {})
    return http_setup


@pytest.mark.parametrize("pfad", ["/doc.json", *BEFEHLSLISTEN])
def test_stiller_wechsel_verhindert_start(setup, pfad):
    if pfad == "/doc.json":
        del setup.ref["doc_json"]["paths"]["/measurements/command"]
    else:
        setup.ref["befehlslisten"][pfad] = []
    with pytest.raises(RewStepError, match="Schnittstelle"):
        with setup.ws:
            pytest.fail("Start trotz Aenderung")
    assert not setup.posts


def test_leerstand_ohne_save_und_instanzwechsel(setup):
    with pytest.raises(RewStepError, match="Instanz"), setup.ws as ws:
        assert json.loads(ws.sichern().read_bytes())["messungen"] == {}
        ws._t.base = "http://127.0.0.1:4736"
        try:
            with pytest.raises(RewStepError, match="Instanz"):
                ws.sichern()
        finally:
            ws._t.base = BASE
            # Die Sperre gilt weiter, auch wenn die URL wieder passt.
            with pytest.raises(RewStepError, match="Instanz"):
                ws.sichern()
    assert not setup.posts


def test_sicherung_und_laden_nur_leer_mit_gepruefter_datei(setup):
    with setup.ws as ws:
        setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
        ws.registriere_nutzermessungen([UID], "Messfenster")
        beleg = ws.sichern()
        sha = json.loads(beleg.read_bytes())["sha256"]
        with pytest.raises(RewStepError, match="leere"):
            ws.wiederherstellen(beleg, sha)
        setup.liste.clear()
        with pytest.raises(RewStepError, match="veraendert"):
            ws.wiederherstellen(beleg, "0" * 64)
        with pytest.raises(RewStepError, match="Eigentum"):
            ws.wiederherstellen(beleg, sha, eigene_fortsetzen=True)
        assert setup.posts == ["Save all"]
        setup.antwort = DATEI["load"]
        ws.wiederherstellen(beleg, sha)
        assert UID in ws.anwender and not ws.eigene
    assert setup.posts == ["Save all", "Load"]


@pytest.mark.parametrize("aenderung", ["ir", "rate", "start", "uuid"])
def test_mdat_inhalt_gegen_api_geprueft(setup, tmp_path, aenderung):
    pfad = tmp_path / "test.mdat"
    pfad.write_bytes(_file({"uuid2": UID}))
    assert rs.pruefe_datei(pfad, setup.daten)
    if aenderung == "uuid":
        setup.daten["andere"] = setup.daten.pop(UID)
    else:
        setup.daten[UID][aenderung] = 42
    with pytest.raises(rc.RewApiError):
        rs.pruefe_datei(pfad, setup.daten)


def test_falscher_save_status_sperrt_eigentliches_schreiben(setup):
    setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
    setup.antwort = [202, DATEI["save"][1]]
    with pytest.raises(RewStepError, match="Status"):
        with setup.ws as ws:
            ws.import_ir("Sonde", np.ones(32), 48000)
    assert setup.posts == ["Save all"]


def test_keine_dateifreigabe_durch_allgemeinen_schreibweg(setup, tmp_path):
    with setup.ws as ws:
        with pytest.raises(RewStepError):
            ws._schreibe(rc._Level.S2, "POST", "/measurements/command",
                          {"command": "Load", "parameters": [str(tmp_path / "sicherung.mdat")]})
    assert not setup.posts

def test_fremde_messung_verhindert_sicherung_und_folgezugriff(setup):
    with pytest.raises(RewStepError, match="ausserhalb"):
        with setup.ws as ws:
            setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
            ws.import_ir("Sonde", np.ones(32), 48000)
    assert setup.posts == [] and setup.liste["1"]["uuid"] == UID


def test_fremde_aenderung_gleicher_uuid_stoppt(setup):
    setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
    with pytest.raises(RewStepError, match="Anwendermessung"):
        with setup.ws as ws:
            setup.daten = {UID: {**setup.daten[UID], "ir": "andere IR"}}
            ws.sichern()
    assert not setup.posts


def test_notes_bei_sicherungsfehler_ohne_put(monkeypatch):
    from spatial_analyzer.rew_notes_writer import RewNotesWriter
    from tests.test_rew_notes_writer import _new, _Reader, _Session

    session = _Session()
    reader = _Reader()
    reader._session = session
    writer = RewNotesWriter(reader=reader)
    _new(writer, UID)

    def fehler(ids):
        raise rc.RewApiError("keine Sicherung")

    monkeypatch.setattr(writer, "_sichere", fehler)
    result = writer.write_title_and_notes(UID, "test", "test")
    assert not result.ok and "keine Sicherung" in result.message and not session.calls


def _b64(values):
    return base64.b64encode(np.asarray(values, dtype=">f4").tobytes()).decode()


@pytest.mark.parametrize("log", [False, True])
def test_ohne_ir_sichern_und_phase_pruefen(http_setup, log):
    http_setup.liste = {"1": http_setup.meta}
    http_setup.datei.update(with_ir=False, log=log)
    if log:
        del http_setup.fr["freqStep"]
        http_setup.fr["ppo"] = 96
        http_setup.fr.pop("phase")
    with pytest.raises(RewStepError, match="Anwendermessung"), http_setup.ws as ws:
        assert ws.sichern().is_file()
        http_setup.fr["phase"] = _b64([0, 1, 3])
        ws.sichern()
    assert http_setup.posts == ["Save all"]


@pytest.mark.parametrize("name", ["RMS-Mittelwert 1", "fr"])
@pytest.mark.parametrize("endpoint", ["impulse-response?normalised=false", "ir-windows"])
def test_ohne_ir_http_mitschnitt_b156(monkeypatch, name, endpoint):
    antwort = LIVE["rms_average"]["ohne_ir"][name]
    # Der Fenstermitschnitt des RMS-Mittels endet nach dem schließenden
    # Anführungszeichen. Nur den mit der vollständigen IR-Antwort identischen
    # Teil verwenden, keine abgeschnittene Antwort als gültiges JSON behandeln.
    assert antwort["ir_kurz"].startswith(antwort["fenster"])
    message = json.loads(antwort["ir_kurz"])["message"]
    uid = message.split(" uuid ")[1].split()[0]
    status = antwort["fenster_status" if endpoint == "ir-windows" else "ir_status"]
    transport = http_transport(BASE)
    path = f"/measurements/{uid}/{endpoint}"

    def request(method, url, **kwargs):
        assert method == "GET"
        if url == BASE + "/version":
            return SimpleNamespace(status_code=200, json=lambda: {"message": LIVE["rew_version"]})
        assert url == BASE + path
        return SimpleNamespace(status_code=status, json=lambda: json.loads(antwort["ir_kurz"]))

    monkeypatch.setattr(transport.session, "request", request)
    with pytest.raises(rc.RewOhneIR) as error:
        transport("GET", path)
    assert str(error.value) == f"HTTP 400: {message}"


@pytest.mark.parametrize("code,message", [(400, "other error"), (500, None),
                                          (400, f"uuid {UID} does not have an impulse response"),
                                          (400, f"x uuid {UID} does not have an impulse response"),
                                          (400, "x at index 1 uuid other does not have an impulse response")])
def test_kein_ir_ersatz_bei_anderem_fehler(http_setup, code, message):
    http_setup.liste = {"1": http_setup.meta}
    http_setup.fehler = (code, message or http_setup.fehler[1])
    with pytest.raises(rc.RewApiError, match="HTTP"):
        with http_setup.ws:
            pytest.fail("Fehler ignoriert")


@pytest.mark.parametrize("falsch", [{"spl": (80, 81, 83)}, {"step": 1.0}, {"with_ir": True}])
def test_ohne_ir_falsche_datei_sperrt(http_setup, falsch):
    http_setup.liste = {"1": http_setup.meta}
    http_setup.datei.update(with_ir=False, log=False)
    http_setup.datei.update(falsch)
    with pytest.raises(RewStepError, match="Sicherung"), http_setup.ws as ws:
        ws.sichern()


@pytest.mark.parametrize("abweichung", [None, "ir", "titel", "ohne_quelle", "bindung"])
def test_aufraeumen_nach_save_fehler_nur_mit_eigentum(http_setup, abweichung):
    http_setup.antwort = [202, DATEI["save"][1]]
    with pytest.raises(RewStepError, match="Sicherung"), http_setup.ws as ws:
        http_setup.meta["title"] = ws.praefix + "Sonde"
        http_setup.liste = {"1": http_setup.meta}
        http_setup.ir = {"data": _b64([0, rk.IR_FAKTOR]), "unit": rk.IR_EINHEIT, "startTime": 0,
                    "sampleRate": 48000, "sampleInterval": 1 / 48000}
        ws.eigene[UID] = http_setup.meta["title"]
        ws._quellen[UID] = (bytes.fromhex(rs.ir_digest(np.array([0, 100]))), 48000)
        with pytest.raises(RewStepError, match="Status"):
            ws.sichern()
        with pytest.raises(RewStepError, match="Sicherung"):
            ws.loesche(UID)
        if abweichung == "ir":
            http_setup.ir["data"] = _b64([1, 100])
        elif abweichung == "titel":
            http_setup.meta["title"] = "Fremd"
        elif abweichung == "ohne_quelle":
            ws._quellen.clear()
        elif abweichung == "bindung":
            ws._t.base = "http://127.0.0.1:4736"
    assert http_setup.posts == (["Save all"] if abweichung else ["Save all", "DELETE"])
    assert bool(http_setup.liste) == bool(abweichung)


# --- Opus 19.12.2026: F1 (live b156) und B3-B5 aus dem G2-Review

def test_f1_linearer_fr_ab_null_hz_nur_fuer_fingerabdruck():
    # Live b156: importierter linearer Frequenzgang kommt mit startFreq 0.0 und freqStep zurueck.
    roh = {"startFreq": 0.0, "freqStep": 10.0, "magnitude": _b64([75, 76]), "phase": _b64([0, -1]),
           "smoothing": "None", "unit": "SPL"}
    with pytest.raises(rc.RewApiError, match="startFreq"):
        rc.decode_frequency_response(roh)
    assert rc.decode_frequency_response(roh, null_hz_linear=True)["freq_hz"].tolist() == [0.0, 10.0]
    log = {**roh, "ppo": 48}
    del log["freqStep"]
    with pytest.raises(rc.RewApiError, match="startFreq"):
        rc.decode_frequency_response(log, null_hz_linear=True)
    assert rs.fr_fingerabdruck(roh, {"title": "User FR lin"})["raster"]


def test_f1_start_mit_fr_import_ab_null_hz(http_setup):
    http_setup.liste = {"1": http_setup.meta}
    http_setup.fr["startFreq"] = 0.0
    with http_setup.ws as ws:
        assert UID in ws.anwender and "ir" not in ws._originale[UID]


def test_b3_schnittstellenstand_aus_profilversion(http_setup, monkeypatch):
    from spatial_analyzer import rew_schnittstelle

    assert rew_schnittstelle.stand_fuer_version(LIVE["rew_version"])["version"] == LIVE["rew_version"]
    with pytest.raises(ValueError):
        rew_schnittstelle.stand_fuer_version("5.40 Beta 999 API 0.9.9")

    def keiner(version):
        raise ValueError(f"0 Schnittstellenstaende fuer {version!r}")

    monkeypatch.setattr(rew_schnittstelle, "stand_fuer_version", keiner)
    with pytest.raises(RewStepError, match="Schnittstellenstaende"):
        with http_setup.ws:
            pytest.fail("Start ohne Schnittstellenstand")


def test_b4_ablage_konfigurierbar(monkeypatch, tmp_path):
    monkeypatch.delenv("SPATIAL_SICHERUNGEN", raising=False)
    assert rs.ordner() == Path.home() / "Desktop" / "HiFi-Projekt" / "Spatial-Sicherungen"
    monkeypatch.setenv("SPATIAL_SICHERUNGEN", str(tmp_path))
    assert rs.ordner() == tmp_path
    monkeypatch.setenv("SPATIAL_SICHERUNGEN", "relativ")
    with pytest.raises(rc.RewApiError, match="absolut"):
        rs.ordner()


def test_b5_nur_bei_aenderung_sichern_und_start_plus_letzte_behalten(setup, monkeypatch):
    monkeypatch.setattr(rs, "pruefe_datei", lambda pfad, daten: hashlib.sha256(pfad.read_bytes()).hexdigest())
    with setup.ws as ws:
        setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
        ws.registriere_nutzermessungen([UID], "Messfenster")
        start = ws._sichern()
        assert ws._sichern() == start and setup.posts == ["Save all"]
        setup.daten = {UID: {**setup.daten[UID], "ir": "zweite"}}
        mitte = ws._sichern()
        setup.daten = {UID: {**setup.daten[UID], "ir": "dritte"}}
        fest = ws.sichern()  # ausdruecklich angefordert (Live-Befund F2): bleibt
        setup.daten = {UID: {**setup.daten[UID], "ir": "vierte"}}
        ws._sichern()
        setup.daten = {UID: {**setup.daten[UID], "ir": "fuenfte"}}
        letzte = ws._sichern()
        assert setup.posts == ["Save all"] * 5
        assert start.is_file() and fest.is_file() and letzte.is_file()
        assert not mitte.parent.exists()
        assert len(list(start.parent.parent.iterdir())) == 3
        setup.liste.clear()


# --- Astra-Gegenpruefung 19.12.2026 (R1/R2, B4-Hinweis)

@pytest.mark.parametrize("eingriff", ["verschoben", "ersetzt", "json"])
def test_r1_veraenderter_beleg_wird_nicht_wiederverwendet(setup, monkeypatch, eingriff):
    monkeypatch.setattr(rs, "pruefe_datei", lambda pfad, daten: hashlib.sha256(pfad.read_bytes()).hexdigest())
    with setup.ws as ws:
        setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
        ws.registriere_nutzermessungen([UID], "Messfenster")
        erste = ws.sichern()
        mdat = erste.with_suffix(".mdat")
        if eingriff == "verschoben":
            mdat.rename(erste.parent.parent / "woanders.mdat")
        elif eingriff == "ersetzt":
            mdat.write_bytes(b"andere Datei")
        else:
            erste.write_text("{}", encoding="utf8")
        zweite = ws._sichern()
        assert zweite != erste and zweite.with_suffix(".mdat").is_file()
        assert setup.posts == ["Save all", "Save all"]
        assert any(e.get("schritt") == "sicherung_beleg_veraendert" or "sicherung_beleg_veraendert" in str(e)
                   for e in ws.protokoll)
        setup.liste.clear()


def test_r2_ersetzte_datei_wird_beim_ausduennen_nicht_geloescht(setup, monkeypatch):
    monkeypatch.setattr(rs, "pruefe_datei", lambda pfad, daten: hashlib.sha256(pfad.read_bytes()).hexdigest())
    with setup.ws as ws:
        start = ws._sichern()  # leer
        setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
        ws.registriere_nutzermessungen([UID], "Messfenster")
        mitte = ws._sichern()
        mitte.with_suffix(".mdat").write_bytes(b"Ersatzdatei des Nutzers")
        setup.liste.clear()
        letzte = ws._sichern()  # wieder leer -> mitte waere zu entfernen
        assert start.is_file() and letzte.is_file()
        assert mitte.with_suffix(".mdat").read_bytes() == b"Ersatzdatei des Nutzers" and mitte.is_file()
        assert "sicherung_nicht_entfernt" in str(ws.protokoll)


def test_r2_fremde_datei_im_ordner_bleibt(setup, monkeypatch):
    monkeypatch.setattr(rs, "pruefe_datei", lambda pfad, daten: hashlib.sha256(pfad.read_bytes()).hexdigest())
    with setup.ws as ws:
        ws._sichern()
        setup.liste = {"1": {"uuid": UID, "title": "OPUS-S1"}}
        ws.registriere_nutzermessungen([UID], "Messfenster")
        mitte = ws._sichern()
        (mitte.parent / "notiz.txt").write_text("vom Nutzer", encoding="utf8")
        setup.liste.clear()
        ws._sichern()
        assert (mitte.parent / "notiz.txt").is_file() and mitte.with_suffix(".mdat").is_file()


def test_b4_pfad_mit_punkt_punkt_abgelehnt(monkeypatch, tmp_path):
    monkeypatch.setenv("SPATIAL_SICHERUNGEN", str(tmp_path / ".." / "x"))
    with pytest.raises(rc.RewApiError, match=r"\.\."):
        rs.ordner()
