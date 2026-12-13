import numpy as np
import pytest

from spatial_analyzer.rew_workspace import RewStepError, RewWorkspace
from spatial_analyzer.tool_profile import ToolProfileError


class FakeRew:
    def __init__(self, version="5.40 Beta 154 API 0.9.9"):
        self.version = version
        self.messungen = {"1": {"uuid": "fremd-1", "title": "Nutzer"}}
        self.settings = {"/eq/match-target-settings": {"startFrequency": 20}}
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
        if method == "GET" and path.startswith("/measurements/") and path.count("/") == 2:
            uuid = path.rsplit("/", 1)[1]
            return next(m for m in self.messungen.values() if m["uuid"] == uuid)
        if path == "/import/impulse-response-data":
            self.n += 1
            self.messungen[str(self.n)] = {"uuid": f"u{self.n}", "title": body["identifier"]}
            return None
        if method == "DELETE":
            uuid = path.rsplit("/", 1)[1]
            self.messungen = {k: v for k, v in self.messungen.items() if v["uuid"] != uuid}
            return None
        if path == "/measurements/process-measurements":
            self.n += 1
            self.messungen[str(self.n)] = {"uuid": f"u{self.n}", "title": body["processName"]}
            return None
        if method == "POST" and path.endswith("/command") and "/measurements/" in path:
            if body["command"] == "Fehler":
                self.errors.append({"title": "x", "message": "kaputt"})
            return None
        if method == "POST":
            wert = body
            if self.verfaelsche and isinstance(body, dict):
                wert = {**body, "extra": 1, **{k: "falsch" for k in list(body)[:1]}}
            self.settings[path] = wert
            return None
        if method == "GET":
            return self.settings.get(path)
        raise AssertionError((method, path))


H = np.r_[np.zeros(10), 1.0, 0.5, np.zeros(100)]


def test_import_eigene_messung_und_aufraeumen():
    rew = FakeRew()
    with RewWorkspace(rew, warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        assert u in ws.eigene
        assert rew.settings["/measurements/2/ir-windows"]["leftWindowType"] == "Rectangular"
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
    ws = RewWorkspace(rew, warte_s=0)
    ws.profil.funktionen["minimum_phase_version"]["status"] = "belegt"  # nur fuer diesen Test
    ws.profil.funktionen["minimum_phase_version"]["kennungen"] = ["mcmd:Fehler"]
    with pytest.raises(RewStepError, match="REW meldet Fehler"):
        with ws:
            u = ws.import_ir("Sonde", H, 48000)
            ws.messungsbefehl(u, "Fehler")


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
    with RewWorkspace(rew, warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        with pytest.raises(ToolProfileError, match="keinen Profileintrag"):
            ws.messungsbefehl(u, "Generate waterfall")


def test_fremde_messung_als_eingang_fuer_rms_mittel_erlaubt():
    rew = FakeRew()
    with RewWorkspace(rew, warte_s=0) as ws:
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
    with RewWorkspace(rew, warte_s=0, lauf="T1") as ws:
        u = ws.import_ir("Sonde", H, 48000)
        m = ws.prozess([u], "RMS average")
        titel = {x["uuid"]: x["title"] for x in rew.messungen.values()}
        assert titel[u] == "[SPATIAL T1] Sonde"
        assert titel[m] == "[SPATIAL T1] RMS average"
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
