import base64
import json
from pathlib import Path

import numpy as np
import pytest

from spatial_analyzer.rew_client import RewOhneIR
from spatial_analyzer.rew_workspace import RewStepError, RewWorkspace
from spatial_analyzer.tool_profile import REW_PROFIL, ToolProfileError, load_profile

BELEG = Path(__file__).parents[1] / "docs/belege/rew_rohdaten_b156_20261219.json"
RMS = json.loads(BELEG.read_bytes())["rms_average"]


class FakeRew:
    def __init__(self, version="5.40 Beta 154 API 0.9.9"):
        self.version = version
        self.messungen = {"1": {"uuid": "fremd-1", "title": "Nutzer"}}
        self.settings = {
            "/eq/match-target-settings": {"startFrequency": 20},
            "/eq/configurable-equaliser": {"filters": 10},
            "/eq/default-equaliser": {"model": "Generic"},
            "/eq/default-target-settings": {"shape": "Driver"},
            "/eq/default-target-level": 75,
        }
        self.ir = {}
        self.fr = {}
        self.result = {}
        self.warnings, self.errors = [], []
        self.n = 1
        self.verfaelsche = False
        self.aufrufe = []

    def __call__(self, method, path, body):
        self.aufrufe.append((method, path))
        if path == "/version":
            return {"message": self.version}
        if path == "/application/warnings":
            return list(self.warnings)
        if path == "/application/errors":
            return list(self.errors)
        if path == "/measurements" and method == "GET":
            return dict(self.messungen)
        if method == "PUT" and path.startswith("/measurements/"):
            uuid = path.rsplit("/", 1)[1]
            for m in self.messungen.values():
                if m["uuid"] == uuid:
                    m["title"] = body["title"]
            return None
        if path == "/measurements/process-result":
            return self.result
        if method == "GET" and path.startswith("/measurements/") and path.count("/") == 2:
            uuid = path.rsplit("/", 1)[1]
            return next(m for m in self.messungen.values() if m["uuid"] == uuid)
        if path == "/import/impulse-response-data":
            self.n += 1
            self.messungen[str(self.n)] = {"uuid": f"u{self.n}", "title": body["identifier"]}
            self.ir[f"u{self.n}"] = {"data": body["data"], "sampleRate": body["sampleRate"],
                                   "sampleInterval": 1 / body["sampleRate"], "startTime": body["startTime"]}
            return None
        if method == "GET" and path.startswith("/measurements/") and path.split("/")[2] in self.fr:
            uid = path.split("/")[2]
            if path.endswith(("/impulse-response?normalised=false", "/ir-windows")):
                # b156 rms_average.ohne_ir, beide Endpunkte nach dem HTTP-Transport.
                index, meta = next((i, m) for i, m in self.messungen.items() if m["uuid"] == uid)
                raise RewOhneIR(
                    f"HTTP 400: {meta['title']} at index {index} uuid {uid} does not have an impulse response"
                )
            if path.endswith("/frequency-response?smoothing=None"):
                return self.fr[uid]
        if method == "GET" and path.endswith("/impulse-response?normalised=false"):
            # BELEG: ir_rueckweg, Einheit "percent", Werte float32(h) * 100.
            ir = self.ir[path.split("/")[2]]
            h = np.frombuffer(base64.b64decode(ir["data"]), ">f4")
            return {**ir, "unit": "percent",
                    "data": base64.b64encode((h * np.float32(100)).astype(">f4").tobytes()).decode()}
        if method == "DELETE":
            uuid = path.rsplit("/", 1)[1]
            self.messungen = {k: v for k, v in self.messungen.items() if v["uuid"] != uuid}
            return None
        if method == "POST" and path == "/measurements/process-measurements":
            assert body["processName"] == "RMS average"
            self.n += 1
            # b156 rms_average: Prozess und Raster aus dem Mitschnitt. Die Pegel
            # dienen nur der Identitätsprüfung, keine Simulation der Mittelung.
            uid = f"u{self.n}"
            start, step, count = RMS["vergleich"]["mittel_raster"]
            self.fr[uid] = {"startFreq": start, "freqStep": step, "smoothing": "None", "unit": "SPL",
                            "magnitude": base64.b64encode(np.ones(count, ">f4").tobytes()).decode()}
            entry = {**RMS["results"]["4"], "UUID": uid}
            self.messungen[str(self.n)] = {"uuid": uid, "title": entry["New measurement"]}
            self.result = {**RMS["process_result"], "results": {str(self.n): entry}}
            return json.loads(RMS["post"][1])
        if method == "POST" and path.endswith("/command") and "/measurements/" in path:
            if body["command"] == "Smooth" and getattr(self, "fehler_beim_glaetten", False):
                self.errors.append({"title": "x", "message": "kaputt"})
            return None
        if method == "POST":
            wert = body
            if self.verfaelsche and isinstance(body, dict):
                wert = {**body, "extra": 1, **{k: "falsch" for k in list(body)[:1]}}
            if path.endswith("/ir-windows") and isinstance(wert, dict) and "rightWindowWidthms" in wert:
                # Wie das echte REW (live b156, 19.12.2026): rechte Breite hoechstens bis zum
                # letzten Sample, (n - 1) / fs - refTime (docs/belege/rew_rohdaten_b156_20261219.json).
                ir = self.ir.get(path.split("/")[2])
                if ir is not None:
                    n = len(base64.b64decode(ir["data"])) // 4
                    # REW_KONVENTIONEN, Fenster: Bezug auf ein ganzes Sample runden.
                    fs = ir["sampleRate"]
                    if "refTimems" in wert:
                        sample = round(wert["refTimems"] * fs / 1000)
                        wert = {**wert, "refTimems": sample * 1000 / fs}
                    grenze = (n - 1) / fs * 1000 - wert.get("refTimems", 0.0)
                    wert = {**wert, "rightWindowWidthms": min(wert["rightWindowWidthms"], grenze)}
            self.settings[path] = wert
            return None
        if method == "GET":
            return self.settings.get(path)
        raise AssertionError((method, path))


H = np.r_[np.zeros(10), 1.0, 0.5, np.zeros(100)]


@pytest.mark.parametrize("endpoint", ["impulse-response?normalised=false", "ir-windows"])
def test_rms_ohne_ir_wie_b156(endpoint):
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        uid = ws.prozess(["fremd-1", u], "RMS average")
        with pytest.raises(RewOhneIR) as error:
            rew("GET", f"/measurements/{uid}/{endpoint}", None)
        # Nach dem Umbenennen müssen Titel, aktueller Index und UUID zusammenpassen.
        title = rew.messungen["3"]["title"]
        assert str(error.value) == f"HTTP 400: {title} at index 3 uuid {uid} does not have an impulse response"
        assert rew.result["results"]["3"] == {"New measurement": "RMS-Mittelwert 1", "UUID": uid}


def test_fenster_rundet_referenz_vor_begrenzung():
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil()) as ws:
        uid = ws.import_ir("Sonde", H, 48000)
        path = f"/measurements/{uid}/ir-windows"
        fenster = rew("GET", path, None)
        rew("POST", path, {**fenster, "refTimems": 10.8 / 48, "rightWindowWidthms": 100})
        gelesen = rew("GET", path, None)
        assert gelesen["refTimems"] == pytest.approx(11 / 48)
        assert gelesen["rightWindowWidthms"] == pytest.approx((len(H) - 1 - 11) / 48)


def _testprofil():
    """Nur die Attrappe beherrscht nachweislich diese zusaetzlichen UUID-Zugriffe."""
    profil = load_profile(REW_PROFIL)
    profil.funktionen["ir_fenster_setzen"]["kennungen"].extend([
        "path:POST /measurements/{uuid}/ir-windows", "path:GET /measurements/{uuid}/ir-windows",
        "path:GET /measurements/{uuid}/impulse-response?normalised=false",
    ])
    for eintrag in profil.funktionen.values():
        for k in list(eintrag.get("kennungen", [])):
            if k in ("mcmd:Smooth", "mcmd:Minimum phase version", "eq:Match target"):
                eintrag["kennungen"].append("uuid:" + k)
    return profil


def test_import_eigene_messung_und_aufraeumen():
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        assert u in ws.eigene
        assert rew.settings["/measurements/u2/ir-windows"]["leftWindowType"] == "Rectangular"
    assert set(rew.messungen) == {"1"}  # eigene geloescht, fremde unberuehrt


def test_globale_einstellung_wird_wiederhergestellt():
    rew = FakeRew()
    with RewWorkspace(rew, warte_s=0) as ws:
        ws.setze("/eq/match-target-settings", {"startFrequency": 41}, "eq_einstellungen")
        assert rew.settings["/eq/match-target-settings"] == {"startFrequency": 41}
    assert rew.settings["/eq/match-target-settings"] == {"startFrequency": 20}
    assert any(p["schritt"] == "wiederhergestellt" and p["ok"] for p in ws.protokoll)


def test_ruecklesen_weicht_ab():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Ruecklesen"):
        with RewWorkspace(rew, warte_s=0) as ws:
            rew.verfaelsche = True
            ws.setze("/eq/match-target-settings", {"startFrequency": 41}, "eq_einstellungen")


def test_neuer_rew_fehler_macht_schritt_ungueltig():
    rew = FakeRew()
    ws = RewWorkspace(rew, profil=_testprofil(), warte_s=0)
    # Der Transport laesst auch mit Testprofil keine erfundenen Befehle durch.
    rew.fehler_beim_glaetten = True
    with pytest.raises(RewStepError, match="REW meldet Fehler"):
        with ws:
            u = ws.import_ir("Sonde", H, 48000)
            ws.messungsbefehl(u, "Smooth", {"smoothing": "1/6"})


def test_unbelegte_funktion_abgelehnt():
    with RewWorkspace(FakeRew(), warte_s=0) as ws:
        with pytest.raises(ToolProfileError, match="unbelegt"):
            ws.setze("/roomsim/room-size", {"length": 3.72}, "roomsim_einstellen")


def test_fremde_messung_nicht_anfassen():
    with RewWorkspace(FakeRew(), warte_s=0) as ws:
        with pytest.raises(RewStepError, match="nicht von dieser Arbeitsumgebung"):
            ws.messungsbefehl("fremd-1", "Smooth", {"smoothing": "1/6"})
        with pytest.raises(RewStepError, match="nicht von dieser Arbeitsumgebung"):
            ws.setze("/measurements/1/target-level", -8.0, "messung_zielwerte")
        with pytest.raises(RewStepError):
            ws.loesche("fremd-1")


def test_andere_rew_version_sperrt_alles():
    with RewWorkspace(FakeRew(version="5.40 Beta 155 API 0.9.9"), warte_s=0) as ws:
        with pytest.raises(ToolProfileError, match="Version"):
            ws.import_ir("Sonde", H, 48000)


def test_befehl_ohne_profileintrag_abgelehnt():
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        with pytest.raises(ToolProfileError, match="keinen Profileintrag"):
            ws.messungsbefehl(u, "Generate waterfall")


def test_fremde_messung_als_eingang_fuer_rms_mittel_erlaubt():
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        m = ws.prozess(["fremd-1", u], "RMS average")
        assert m in ws.eigene
        assert any(p["schritt"] == "fremde_eingabe" for p in ws.protokoll)
    assert set(rew.messungen) == {"1"}  # Nutzermessung bleibt, eigene weg


def test_fremde_messung_nicht_als_eingang_wenn_profil_es_nicht_belegt():
    rew = FakeRew()
    ws = RewWorkspace(rew, warte_s=0)
    ws.profil.funktionen["rms_average"]["eingang_unveraendert"] = False
    with ws:
        with pytest.raises(RewStepError, match="nicht von dieser Arbeitsumgebung"):
            ws.prozess(["fremd-1"], "RMS average")


def test_eigene_messungen_tragen_kennung_auch_abgeleitete():
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0, lauf="T1") as ws:
        u = ws.import_ir("Sonde", H, 48000)
        m = ws.prozess([u], "RMS average")
        titel = {x["uuid"]: x["title"] for x in rew.messungen.values()}
        assert titel[u] == "[SPATIAL T1] Sonde"
        assert titel[m] == "[SPATIAL T1] RMS-Mittelwert 1"
        assert titel["fremd-1"] == "Nutzer"


def test_reste_frueherer_laeufe_werden_gemeldet_und_nicht_angefasst():
    rew = FakeRew()
    rew.messungen["5"] = {"uuid": "alt", "title": "[SPATIAL 20261201-1200] Rest"}
    with RewWorkspace(rew, warte_s=0) as ws:
        assert "alt" in ws.reste and "alt" not in ws.anwender
        with pytest.raises(RewStepError):
            ws.loesche("alt")
    assert "5" in rew.messungen


def test_veraenderte_anwendermessung_wird_erkannt():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Anwendermessungen"):
        with RewWorkspace(rew, warte_s=0):
            rew.messungen["1"]["title"] = "von aussen geaendert"


def test_kopie_gesperrt_solange_unbelegt():
    with RewWorkspace(FakeRew(), warte_s=0) as ws:
        with pytest.raises(ToolProfileError, match="unbelegt"):
            ws.kopie("fremd-1")


def test_unerklaerte_aenderung_globaler_voreinstellung_wird_gemeldet_nicht_zurueckgesetzt():
    rew = FakeRew()
    rew.settings["/eq/default-room-curve-settings"] = {"addRoomCurve": False}
    with pytest.raises(RewStepError, match="globale Voreinstellungen"):
        with RewWorkspace(rew, warte_s=0):
            rew.settings["/eq/default-room-curve-settings"] = {"addRoomCurve": True}  # z. B. durch .mdat-Laden
    assert rew.settings["/eq/default-room-curve-settings"] == {"addRoomCurve": True}


def test_eigene_gesicherte_aenderung_ist_keine_fremde():
    rew = FakeRew()
    with RewWorkspace(rew, warte_s=0) as ws:
        ws.setze("/eq/match-target-settings", {"startFrequency": 30}, "eq_einstellungen")
    assert rew.settings["/eq/match-target-settings"] == {"startFrequency": 20}


@pytest.mark.parametrize("pfad,methode", [
    ("/measure/level", "POST"), ("/eq/default-target-level", "PUT"),
    ("/eq/default-target-level", "DELETE"),
])
def test_freigabe_passt_nicht_zum_zugriff(pfad, methode):
    rew = FakeRew()
    with RewWorkspace(rew) as ws:
        with pytest.raises(ToolProfileError):
            ws.setze(pfad, 1, "eq_einstellungen", methode)
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_eq_unvollstaendig_kein_schreiben():
    rew = FakeRew()
    del rew.settings["/eq/configurable-equaliser"]
    with pytest.raises(RewStepError, match="EQ-Sicherung"):
        with RewWorkspace(rew) as ws:
            ws.setze("/eq/default-target-level", 10, "eq_einstellungen")
    assert all(m == "GET" for m, _ in rew.aufrufe)


@pytest.mark.parametrize("beim_aufraeumen", [False, True])
def test_eq_gekoppelte_werte(beim_aufraeumen):
    rew = FakeRew()
    vorher = rew.settings.copy()

    def transport(m, p, v):
        result = rew(m, p, v)
        if m == "POST" and p == "/eq/match-target-settings":
            if (v == vorher[p]) == beim_aufraeumen:
                rew.settings["/eq/default-target-level"] = 13
        return result

    def lauf():
        with RewWorkspace(transport) as ws:
            ws.setze("/eq/match-target-settings", {"startFrequency": 41}, "eq_einstellungen")

    if beim_aufraeumen:
        with pytest.raises(RewStepError, match="EQ-Endvergleich"):
            lauf()
    else:
        lauf()
        assert rew.settings == vorher


def test_fremde_messung_waehrend_import():
    rew = FakeRew()

    def transport(m, p, v):
        if p == "/import/impulse-response-data":
            rew.messungen["2"] = {"uuid": "fremd-2", "title": "Nutzer"}
            return None
        return rew(m, p, v)

    with pytest.raises(RewStepError, match="Eigentum"):
        with RewWorkspace(transport, profil=_testprofil()) as ws:
            ws.import_ir("Sonde", H, 48000)
    assert rew.messungen["2"]["title"] == "Nutzer"
    assert all(m not in ("PUT", "DELETE") for m, _ in rew.aufrufe)


@pytest.mark.parametrize("abweichung", ["alt", "falsch", "mehrere", "ohne_id", "fremder_prozess"])
def test_ableitung_ohne_eindeutige_zuordnung(abweichung):
    rew = FakeRew()

    def transport(m, p, v):
        antwort = rew(m, p, v)
        if p == "/measurements/process-measurements":
            if abweichung == "ohne_id":
                return {}
            if abweichung == "alt":
                rew.result["processName"] = "RMS average ID 16"
            elif abweichung == "fremder_prozess":
                rew.result["processName"] = RMS["process_result"]["processName"].replace("RMS average", "Anderer Prozess")
            elif abweichung == "mehrere":
                rew.result["results"]["3"] = {}
            else:
                rew.result["results"] = {"1": {}}
        return antwort

    with pytest.raises(RewStepError):
        with RewWorkspace(transport, max_warten_s=0.01) as ws:
            ws.prozess(["fremd-1"], "RMS average")
    assert all(m not in ("PUT", "DELETE") for m, _ in rew.aufrufe)


def test_rew_fehler_vor_schritt_verhindert_schreiben():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="vor setze"):
        with RewWorkspace(rew) as ws:
            rew.errors.append({"message": "Fehler zwischen Schritten"})
            ws.setze("/eq/default-target-level", 10, "eq_einstellungen")
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_meldungen_beim_aufraeumen_stoppen_ruecksetzen_nicht():
    rew = FakeRew()
    vorher = rew.settings.copy()

    def transport(m, p, v):
        if m == "POST" and p == "/eq/default-target-level" and v == 75:
            rew.errors.append({"message": "Fehler beim Aufraeumen"})
        return rew(m, p, v)

    with pytest.raises(RewStepError, match="Fehler beim Aufraeumen"):
        with RewWorkspace(transport) as ws:
            rew.warnings.append({"message": "Hinweis"})
            ws.setze("/eq/match-target-settings", {"startFrequency": 41}, "eq_einstellungen")
    assert rew.settings == vorher
    assert any(e.get("art") == "warnung" and "vor setze" in e["bei"] for e in ws.protokoll)
    assert ws.protokoll[-1]["fehler"]


@pytest.mark.parametrize("antwort", [None, {}, ["kaputt"]])
def test_meldungsliste_fehlt_am_ende(antwort):
    rew = FakeRew()
    kaputt = False

    def transport(m, p, v):
        if kaputt and p == "/application/errors":
            return antwort
        return rew(m, p, v)

    with pytest.raises(RewStepError, match="Meldungsliste"):
        with RewWorkspace(transport) as ws:
            kaputt = True
    assert ws.protokoll[-1]["fehler"]


@pytest.mark.parametrize("version", ["Beta 155", None])
def test_versionswechsel_am_ende(version):
    rew = FakeRew()
    with pytest.raises(RewStepError, match="REW-Version"):
        with RewWorkspace(rew) as ws:
            rew.version = version
    assert ws.protokoll[-1]["fehler"]


def test_urspruenglicher_fehler_und_abschlussfehler():
    rew = FakeRew()
    with pytest.raises(ValueError, match="ursache") as exc:
        with RewWorkspace(rew, max_warten_s=0) as ws:
            ws.setze("/eq/default-equaliser", {"model": "anderes"}, "eq_einstellungen")
            rew.verfaelsche = True
            raise ValueError("ursache")
    assert "wiederherstellen" in exc.value.__notes__[0]
    assert not ws.protokoll[-1]["voreinstellungen_unveraendert"]
    assert ws.protokoll[-1]["fehler"]


def test_abschluss_ohne_messungsliste():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Messungsliste"):
        with RewWorkspace(rew) as ws:
            rew.messungen = None
    assert ws.protokoll[-1]["schritt"] == "ende"
    assert not ws.protokoll[-1]["anwender_unveraendert"]


def test_referenzlauf_erfordert_leere_sitzung():
    rew = FakeRew()
    with RewWorkspace(rew) as ws:
        with pytest.raises(RewStepError, match="leere REW-Sitzung"):
            ws.pruefe_leeren_start()
    assert all(m == "GET" for m, _ in rew.aufrufe)
    rew.messungen.clear()
    with RewWorkspace(rew) as ws:
        ws.pruefe_leeren_start()


def test_minimalphase_erkennt_abgeleiteten_lauftitel():
    rew = FakeRew()

    def transport(m, p, v):
        if p == "/measurements/u2/command":
            rew.messungen["3"] = {"uuid": "u3", "title": rew.messungen["2"]["title"] + "-MP"}
        return rew(m, p, v)

    with RewWorkspace(transport, profil=_testprofil()) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        parameter = dict.fromkeys(("append lf tail", "append hf tail", "include cal", "replicate data"), False)
        assert ws.messungsbefehl(u, "Minimum phase version", parameter, erzeugt_messung=True) == "u3"
    assert set(rew.messungen) == {"1"}


@pytest.mark.parametrize("fehlend", [None, "GET", "POST", "IR"])
def test_import_ohne_uuid_beleg_kein_upload(fehlend):
    rew = FakeRew()
    profil = load_profile(REW_PROFIL) if fehlend is None else _testprofil()
    if fehlend:
        pfad = (RewWorkspace.IR_ABRUF if fehlend == "IR"
                else f"path:{fehlend} /measurements/{{uuid}}/ir-windows")
        profil.funktionen["ir_fenster_setzen"]["kennungen"].remove(pfad)
    with RewWorkspace(rew, profil=profil) as ws:
        with pytest.raises(ToolProfileError, match="unbelegt"):
            ws.import_ir("Sonde", H, 48000)
    assert all(m == "GET" for m, _ in rew.aufrufe)


def _schreiben(ws, u, art):
    if art == "command":
        ws.messungsbefehl(u, "Smooth", {"smoothing": "1/6"})
    elif art == "eq/command":
        ws.eq_befehl(u, "Match target")
    else:
        ws.setze(f"/measurements/{u}/ir-windows", {"addFDW": False}, "ir_fenster_setzen")


@pytest.mark.parametrize("art", ["command", "eq/command", "ir-windows"])
def test_indexwechsel_unmittelbar_vor_post(art):
    rew = FakeRew()
    ziele = []
    aktiv = False

    def transport(m, p, v):
        if aktiv and m == "POST":
            rew.messungen["1"], rew.messungen["2"] = rew.messungen["2"], rew.messungen["1"]
            key = p.split("/")[2]
            ziele.append(rew.messungen[key]["uuid"] if key.isdigit() else key)
        return rew(m, p, v)

    with RewWorkspace(transport, profil=_testprofil()) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        fremd = rew.messungen["1"]
        fremd["title"] = ws.eigene[u]
        aktiv = True
        rew.aufrufe.clear()
        _schreiben(ws, u, art)
        assert ziele == [u]
        if art == "ir-windows":
            assert ("GET", f"/measurements/{u}/ir-windows") in rew.aufrufe
        fremd["title"] = "Nutzer"
    assert list(rew.messungen.values()) == [fremd]


@pytest.mark.parametrize("art", ["command", "eq/command", "ir-windows"])
@pytest.mark.parametrize("fall", ["doppelt", "fehlt", "numerisch", "inhalt", "zeit", "profil", "ohne_hash"])
def test_unsicheres_ziel_bleibt_unberuehrt(art, fall):
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil()) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        original = dict(rew.messungen["2"])
        ir = dict(rew.ir[u])
        profil = ws.profil
        ziel = u
        if fall == "doppelt":
            rew.messungen["3"] = dict(original)
        elif fall == "fehlt":
            rew.messungen.pop("2")
        elif fall == "numerisch":
            ziel = "1"
            rew.messungen["2"]["uuid"] = ziel
            ws.eigene[ziel] = ws.eigene[u]
            ws._quellen[ziel] = ws._quellen[u]
        elif fall == "inhalt":
            rew.ir[u]["data"] = base64.b64encode((-H).astype(">f4").tobytes()).decode()
        elif fall == "zeit":
            rew.ir[u]["startTime"] = 0.01
        elif fall == "profil":
            ws.profil = load_profile(REW_PROFIL)
            # Nur der Schreibbeleg fehlt. Ein gesperrter IR-Abruf wuerde den Fehler verdecken.
            ws.profil.funktionen["ir_fenster_setzen"]["kennungen"].append(RewWorkspace.IR_ABRUF)
        elif fall == "ohne_hash":
            quelle = ws._quellen.pop(u)
        rew.aufrufe.clear()
        with pytest.raises(ToolProfileError if fall == "profil" else RewStepError):
            _schreiben(ws, ziel, art)
        assert all(m == "GET" for m, _ in rew.aufrufe)
        rew.messungen.pop("3", None)
        rew.messungen["2"] = original
        rew.ir[u] = ir
        ws.profil = profil
        ws.eigene.pop("1", None)
        ws._quellen.pop("1", None)
        if fall == "ohne_hash":
            ws._quellen[u] = quelle


def test_geaenderte_ir_auch_beim_aufraeumen_nicht_loeschen():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Zeitbasis"):
        with RewWorkspace(rew, profil=_testprofil()) as ws:
            u = ws.import_ir("Sonde", H, 48000)
            rew.ir[u]["startTime"] = 1
    assert all(m != "DELETE" for m, _ in rew.aufrufe)


@pytest.mark.parametrize("fehler", ["falsche_ir", "rew_fehler", "falsche_uuid", "numerisch"])
def test_import_ohne_identitaet_keine_folgeschritte(fehler):
    rew = FakeRew()

    def transport(m, p, v):
        antwort = rew(m, p, v)
        if p == "/import/impulse-response-data" and fehler == "numerisch":
            rew.messungen["2"]["uuid"] = "99"
        if p == "/measurements/u2" and fehler == "falsche_uuid":
            return {**antwort, "uuid": "fremd-1"}
        if p.endswith("/impulse-response?normalised=false"):
            if fehler == "falsche_ir":
                return {**antwort, "data": base64.b64encode((-H).astype(">f4").tobytes()).decode()}
            if fehler == "rew_fehler":
                rew.errors.append({"message": "IR-Abruf fehlgeschlagen"})
        return antwort

    # Die Messung liegt schon in REW: nie loeschen, am Ende als unzugeordnet melden (Befund Astra 19.12.).
    with pytest.raises(RewStepError, match="ohne eindeutige Zuordnung"):
        with RewWorkspace(transport, profil=_testprofil()) as ws:
            with pytest.raises(RewStepError):
                ws.import_ir("Sonde", H, 48000)
            assert not ws.eigene
    assert [(m, p) for m, p in rew.aufrufe if m != "GET"] == [("POST", "/import/impulse-response-data")]


# Befund 19.12. (extern): import_ir pruefte Eingaben nicht; bei fs=0 lag die IR schon in REW,
# bevor pk / fs abbrach. Ungueltige Eingaben duerfen REW gar nicht erst erreichen.
@pytest.mark.parametrize("h, fs", [
    (np.array([]), 48000),
    (np.zeros((2, 4)), 48000),
    (np.array([0.0, np.nan, 1.0]), 48000),
    (np.array([0.0, np.inf]), 48000),
    (np.array([0.0, 1e39]), 48000),
    (np.array(["1", "2"]), 48000),
    (np.array([True, False]), 48000),
    (np.array([0.0, 1.0]), 0),
    (np.array([0.0, 1.0]), -48000),
    (np.array([0.0, 1.0]), 48000.5),
    (np.array([0.0, 1.0]), True),
    (np.array([0.0, 1.0]), "48000"),
    # Befund Astra 19.12. (2): nicht darstellbare Abtastrate und bool in gemischten Listen
    ([0.0, 1.0], 10**400),
    ([0.0, 1.0], 2**31),
    ([True, 0.0], 48000),
    ([0.0, np.bool_(False)], 48000),
    (["1", 0.0], 48000),
    ([0.0, 10**400], 48000),
    ([[0.0, 1.0]], 48000),
    ([], 48000),
])
def test_import_ir_ungueltige_eingabe_erreicht_rew_nicht(h, fs):
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        vorher = len(rew.aufrufe)
        with pytest.raises(ValueError):
            ws.import_ir("Sonde", h, fs)
        assert rew.aufrufe[vorher:] == []
    assert set(rew.messungen) == {"1"}


@pytest.mark.parametrize("h", [[0.0, 1.0, 0.5], (0, 1, 0), np.array([0.0, 1.0], dtype=np.float32)])
def test_import_ir_gueltige_liste_und_array(h):
    rew = FakeRew()
    with RewWorkspace(rew, profil=_testprofil(), warte_s=0) as ws:
        assert ws.import_ir("Sonde", h, 48000) in ws.eigene


@pytest.mark.parametrize("schritt", ["import", "prozess"])
def test_timeout_nach_erfolgreicher_anlage_wird_gemeldet_nie_geloescht(schritt):
    # Befund Astra 19.12.: REW legt die Messung an, die Antwort kommt aber nicht (Timeout).
    rew = FakeRew()
    ziel = "/import/impulse-response-data" if schritt == "import" else "/measurements/process-measurements"

    def transport(m, p, v):
        antwort = rew(m, p, v)
        if m == "POST" and p == ziel and getattr(transport, "scharf", False):
            raise TimeoutError("keine Antwort")
        return antwort

    ws = RewWorkspace(transport, profil=_testprofil(), warte_s=0)
    with pytest.raises(RewStepError, match="ohne eindeutige Zuordnung") as info:
        with ws:
            if schritt == "prozess":
                u = ws.import_ir("Sonde", H, 48000)
            transport.scharf = True
            with pytest.raises(TimeoutError):
                if schritt == "import":
                    ws.import_ir("Sonde", H, 48000)
                else:
                    ws.prozess([u], "RMS average")
    neu = [x["uuid"] for x in rew.messungen.values() if x["uuid"] != "fremd-1"]
    assert neu and all(n in str(info.value) for n in neu)  # gemeldet und in REW belassen
    assert all(n in ws.unklar for n in neu)


def test_start_bricht_bei_doppelter_uuid_ab():
    # Live b156 (19.12.2026): dieselbe .mdat zweimal geladen ergibt gleiche UUIDs in REW.
    rew = FakeRew()
    rew.messungen["2"] = dict(rew.messungen["1"])
    with pytest.raises(RewStepError, match="gleicher UUID"):
        with RewWorkspace(rew, warte_s=0):
            pass
    assert not [a for a in rew.aufrufe if a[0] != "GET"]
