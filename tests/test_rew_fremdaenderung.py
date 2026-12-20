"""G2: fremde Eingriffe und Antwortausfall an der vorhandenen Workspace-Attrappe."""

import pytest

from spatial_analyzer.rew_workspace import RewStepError, RewWorkspace
from tests.test_rew_workspace import FakeRew

MATCH = "/eq/match-target-settings"
LEVEL = "/eq/default-target-level"
FUNKTION = "eq_einstellungen"


@pytest.mark.parametrize("fremd", [MATCH, LEVEL])
def test_fremde_aenderung_sperrt_gesamte_wiederherstellung(fremd):
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(rew) as ws:
            ws.setze(MATCH, {"startFrequency": 31}, FUNKTION)
            rew.settings[fremd] = 11 if fremd == LEVEL else {"startFrequency": 12}
            nach_eingriff = dict(rew.settings)
            rew.aufrufe.clear()
    assert rew.settings == nach_eingriff
    assert all(m == "GET" for m, _ in rew.aufrufe)
    assert not ws.protokoll[-1]["voreinstellungen_unveraendert"]


def test_stopp_bleibt_auch_wenn_wert_zurueckwechselt():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(rew) as ws:
            ws.setze(LEVEL, 42, FUNKTION)
            rew.settings[LEVEL] = 15
            rew.aufrufe.clear()
            with pytest.raises(RewStepError, match="Schreibstopp"):
                ws.setze(LEVEL, 41, FUNKTION)
            rew.settings[LEVEL] = 42
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_aenderung_waehrend_ruecksetzen_sperrt_folgeschritte():
    rew = FakeRew()

    def transport(m, p, v):
        result = rew(m, p, v)
        if m == "POST" and p == LEVEL and v == 75:
            rew.settings[MATCH] = {"startFrequency": 7}
        return result

    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(transport) as ws:
            ws.setze(MATCH, {"startFrequency": 41}, FUNKTION)
            rew.aufrufe.clear()
    assert rew.settings[MATCH] == {"startFrequency": 7}
    assert [p for m, p in rew.aufrufe if m != "GET"] == [LEVEL]


def test_kein_blindes_zuruecksetzen_wenn_abruf_ausfaellt():
    rew = FakeRew()
    ausfall = False

    def transport(m, p, v):
        if ausfall and m == "GET" and p == MATCH:
            raise TimeoutError
        return rew(m, p, v)

    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(transport) as ws:
            ws.setze(LEVEL, 41, FUNKTION)
            rew.aufrufe.clear()
            ausfall = True
    assert all(m == "GET" for m, _ in rew.aufrufe)


@pytest.mark.parametrize("fremd", [True, False])
def test_abbruch_nach_post_nur_exakter_sollwert_erlaubt_ruecksetzen(fremd):
    rew = FakeRew()

    def transport(m, p, v):
        antwort = rew(m, p, v)
        if (m, p, v) == ("POST", LEVEL, 43):
            if fremd:
                rew.settings[LEVEL] = 21
            raise KeyboardInterrupt
        return antwort

    with pytest.raises(KeyboardInterrupt) as exc:
        with RewWorkspace(transport) as ws:
            ws.setze(LEVEL, 43, FUNKTION)
    assert rew.settings[LEVEL] == (21 if fremd else 75)
    assert ws.protokoll[-1]["voreinstellungen_unveraendert"] is not fremd
    if fremd:
        assert "Schreibstopp" in exc.value.__notes__[0]


def test_raumkurvenwechsel_verhindert_auch_eq_ruecksetzen():
    rew = FakeRew()
    kurve = "/eq/default-room-curve-settings"
    rew.settings[kurve] = {"addRoomCurve": False}
    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(rew) as ws:
            ws.setze(LEVEL, 41, FUNKTION)
            rew.settings[kurve]["addRoomCurve"] = True
            rew.aufrufe.clear()
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_fremde_aenderung_vor_erster_sicherung():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(rew) as ws:
            rew.settings[MATCH]["startFrequency"] = 37
            ws.setze(LEVEL, 41, FUNKTION)
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_messkampagne_bietet_bei_stopp_keinen_handgriff_an(monkeypatch):
    from spatial_analyzer import messkampagne as mk
    from spatial_analyzer.rew_workspace import RewSchreibstopp
    from tests.test_messkampagne import mit_schreibprofil_b154

    def verweigert(*args, **kwargs):
        raise RewSchreibstopp("Schreibstopp")

    with RewWorkspace(mit_schreibprofil_b154()) as ws:
        monkeypatch.setattr(ws, "setze", verweigert)
        punkte = mk.sollzustand("Lautsprecher B", "Mic X", None, schutz_db=85, messgrenze_db=110)
        with pytest.raises(RewSchreibstopp):
            mk.vorbereiten(ws, punkte, eingabe=lambda _: pytest.fail("Handgriff trotz Stopp"))


def test_versionswechsel_verhindert_ruecksetzen_vor_erstem_post():
    rew = FakeRew()
    with pytest.raises(RewStepError, match="Schreibstopp"):
        with RewWorkspace(rew) as ws:
            ws.setze(LEVEL, 41, FUNKTION)
            rew.aufrufe.clear()
            rew.version = "5.40 Beta 156 API 0.9.9"
    assert all(m == "GET" for m, _ in rew.aufrufe)


def test_cli_zeigt_stopp_auch_bei_vorherigem_fehler(monkeypatch, capsys):
    from spatial_analyzer import messkampagne as mk

    def abbruch(*args):
        rew = FakeRew()
        with RewWorkspace(rew) as ws:
            ws.setze(LEVEL, 41, FUNKTION)
            rew.settings[LEVEL] = 40
            raise mk.RewApiError("urspruenglicher Fehler")

    monkeypatch.setattr(mk, "warte_auf_rew", lambda *args: True)
    monkeypatch.setattr(mk, "fenster_anordnen", lambda: None)
    monkeypatch.setattr(mk, "fenster_nach_vorne", lambda: None)
    monkeypatch.setattr(mk, "_kampagne", abbruch)
    assert mk.main(["--ausgang", "A", "--eingang", "B", "--schutz-db", "85", "--messgrenze-db", "110"]) == 2
    text = capsys.readouterr().out
    assert "urspruenglicher Fehler" in text and "Schreibstopp" in text and LEVEL in text
