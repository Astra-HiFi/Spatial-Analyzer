import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from spatial_analyzer.messkampagne import sollzustand, vorbereiten
from spatial_analyzer.rew_workspace import RewWorkspace


# E1: Alle Basisantworten sind GETs ohne Parameter. Pfad = Schlüssel in
# "antworten", REW 5.40 Beta 156, API 0.9.9. Git-Zeilenenden normalisieren.
BELEG = Path(__file__).parents[1] / "docs/belege/rew_messkampagne_b156_20261220.json"
SHA256_LF = "34f38fe096ee494e39aed79a5760af1e5b08fefac69686fea29292bc61eccad3"


class FakeRew:
    def __init__(self):
        daten = BELEG.read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(daten).hexdigest() == SHA256_LF
        self.s = json.loads(daten)["antworten"]
        self.aufrufe = []
        self.gesperrt = {p for p in self.s if p.startswith("/measure/")}

    def __call__(self, method, path, body):
        self.aufrufe.append((method, path))
        if method == "GET":
            return deepcopy(self.s[path])
        # Simulierte Schreibversuche der Szenarien, kein Teil der GET-Aufnahme.
        if path in self.gesperrt:
            raise RuntimeError("HTTP 401")
        self.s[path] = deepcopy(body)
        return None


def _testgeraete():
    rew = FakeRew()
    rew.s["/audio/java/output-device"]["device"] = "Lautsprecher A"
    rew.s["/audio/java/input-device"]["device"] = "Mic X"
    return rew


def mit_schreibprofil_b154():
    """Nur Profiltest mit simulierten Abweichungen, keine b154-Aufnahme.

    Nur das ältere Profil erlaubt den Schreibweg für Rate und Ausgang.
    Version aus docs/belege/rew_get_live_20261219.json, restliche GET-Basis b156.
    """
    rew = _testgeraete()
    alt = BELEG.with_name("rew_get_live_20261219.json").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(alt).hexdigest() == "6ed55d86098ced7ef28e0aaa905eafd900f333e48012deec2412820009b49922"
    rew.s["/version"]["message"] = json.loads(alt)["rew_version"]
    rew.s["/audio/samplerate"]["value"] = 44100.0
    rew.s["/measure/level"]["value"] = -6.0
    rew.s["/measure/protection-options"]["dBSPLLimit"] = 90
    return rew


def test_b156_aufgezeichneter_zustand_ist_ohne_handgriffe_bereit():
    rew = FakeRew()
    assert rew("GET", "/version", None)["message"] == "5.40 Beta 156 API 0.9.9"
    punkte = sollzustand("Speakers (Realtek(R) Audio)",
                        "Microphone Array (Intel® Smart Sound Technology for Digital Microphones)",
                        None, schutz_db=85, messgrenze_db=110)
    assert {p.pfad for p in punkte} <= rew.s.keys()
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, punkte, eingabe=lambda text: pytest.fail(text))
        assert v.bereit and all(e.status == "ok" for e in v.ergebnisse)
    assert set(rew.aufrufe) == {("GET", pfad) for pfad in rew.s}


@pytest.mark.parametrize("pfad,feld", [
    ("/audio/input-cal", "currentInputSelection"),
    ("/audio/output-cal", "currentOutputSelection"),
])
def test_get_liefert_unabhaengige_kalibrierantworten(pfad, feld):
    rew = FakeRew()
    antwort = rew("GET", pfad, None)
    assert antwort[feld]
    antwort.clear()
    assert rew("GET", pfad, None)[feld]


def test_b156_abweichende_rate_und_ausgang_nur_per_handgriff():
    rew = _testgeraete()
    rew.s["/audio/samplerate"]["value"] = 44100.0
    punkte = sollzustand("Lautsprecher B", "Mic X", None, schutz_db=85, messgrenze_db=110)
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, punkte, eingabe=lambda _: "", ausgabe=lambda _: None, max_versuche=1)
        assert not v.bereit
        assert {e.name for e in v.ergebnisse if e.status == "offen"} == {
            "Abtastrate 48 kHz", "Ausgang Lautsprecher B",
        }
        assert rew.s["/audio/samplerate"]["value"] == 44100.0
        assert rew.s["/audio/java/output-device"]["device"] == "Lautsprecher A"
    assert all(method == "GET" for method, _ in rew.aufrufe)


def test_setzt_belegtes_und_sagt_handgriffe_an_dann_wiederherstellen():
    rew = mit_schreibprofil_b154()
    angesagt = []

    def eingabe(_):  # Mensch fuehrt den zuletzt angesagten Handgriff aus
        if "Pegel" in angesagt[-1]:
            rew.s["/measure/level"] = {"value": -12.0, "unit": "dBFS"}
        if "Schutz" in angesagt[-1]:
            rew.s["/measure/protection-options"] = {**rew.s["/measure/protection-options"], "dBSPLLimit": 85}
        if "Eingabegeraet" in angesagt[-1]:
            rew.s["/audio/java/input-device"] = {"device": "Mic Y"}
        return ""

    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher B", "Mic Y", None, schutz_db=85, messgrenze_db=110), eingabe=eingabe,
                        ausgabe=lambda t: angesagt.append(t))
        st = {e.name: e.status for e in v.ergebnisse}
        assert v.bereit
        assert st["Abtastrate 48 kHz"] == "gesetzt" and st["Ausgang Lautsprecher B"] == "gesetzt"
        assert st["Eingang Mic Y"] == "handgriff_ok"  # Eingang unbelegt -> Handgriff statt Setzen
        assert st["Messpegel -12 dBFS"] == "handgriff_ok"
        assert rew.s["/audio/samplerate"]["value"] == 48000.0
    assert rew.s["/audio/samplerate"]["value"] == 44100.0  # Workspace stellt am Ende wieder her
    assert rew.s["/audio/java/output-device"] == {"device": "Lautsprecher A"}


def test_offen_wenn_handgriff_nicht_erfolgt():
    rew = _testgeraete()
    rew.s["/measure/level"]["value"] = -6.0
    rew.s["/measure/protection-options"]["dBSPLLimit"] = 90
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), eingabe=lambda _: "",
                        ausgabe=lambda _: None, max_versuche=2)
    assert not v.bereit
    assert {e.name for e in v.ergebnisse if e.status == "offen"} == {"Messpegel -12 dBFS", "Lautstaerke-Schutz 85 dB"}


def _fake_mit_liste():
    rew = _testgeraete()
    rew.liste = {}

    def call(method, path, body, _alt=rew.__call__):
        if path == "/measurements" and method == "GET":
            return dict(rew.liste)
        return _alt(method, path, body)
    return rew, call


def _klick(rew, snr):
    n = str(len(rew.liste) + 1)
    rew.liste[n] = {"uuid": f"m{n}", "title": f"Messung {n}"}
    rew.s[f"/measurements/m{n}"] = {"title": f"Messung {n}", "signalToNoisedB": snr, "sampleRate": 48000,
                                    "timingReference": "Akustische Referenz"}
    rew.s[f"/measurements/m{n}/ir-windows"] = {"addFDW": False, "addMTW": False}


def test_messen_gut_im_ersten_versuch_und_nutzermessung_unveraendert():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    punkte = sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110)
    with RewWorkspace(call, warte_s=0) as ws:
        b = messen(ws, punkte, "Mikrofon auf Position 1.", eingabe=lambda _: _klick(rew, 45.0) or "",
                   ausgabe=lambda _: None, warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
    assert b.urteil == "gut" and b.titel == "Messung 1"
    assert rew.liste["1"]["title"] == "Messung 1"


def test_messen_wiederholt_bei_stoergeraeusch_und_bei_umgeschaltetem_geraet():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    punkte = sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110)
    folge = iter([("snr", 12.0), ("geraet", 45.0), ("ok", 45.0)])
    texte = []

    def eingabe(_):
        art, snr = next(folge)
        rew.s["/audio/java/output-device"] = {"device": "Standardgeraet" if art == "geraet" else "Lautsprecher A"}
        _klick(rew, snr)
        return ""
    with RewWorkspace(call, warte_s=0) as ws:
        b = messen(ws, punkte, "Position 2.", eingabe=eingabe, ausgabe=texte.append,
                   warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
    assert b.urteil == "gut" and b.titel == "Messung 3"
    alles = "\n".join(texte)
    assert "zu leise" in alles and "Einstellung hat sich geaendert: Ausgang" in alles


def test_kampagnenmessung_eindeutig_benannt_alte_messung_unberuehrt_und_knapp_hinweis():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    rew.liste["0"] = {"uuid": "alt", "title": "Messung alt"}
    rew.s["/measurements/alt"] = {"title": "Messung alt"}

    def call2(method, path, body):
        if method == "PUT" and path.startswith("/measurements/"):
            u = path.split("/")[2]
            for v in rew.liste.values():
                if v["uuid"] == u:
                    v["title"] = body["title"]
            rew.s[path]["title"] = body["title"]
            return None
        return call(method, path, body)
    texte = []
    with RewWorkspace(call2, warte_s=0, lauf="T") as ws:
        b = messen(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), "Pos 1.", eingabe=lambda _: _klick(rew, 21.0) or "",
                   ausgabe=texte.append, kurzname="Pos1",
                   warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
        import pytest
        with pytest.raises(Exception):
            ws.benenne_kampagnenmessung("alt", "x")
    assert b.urteil == "gut" and b.titel == "[SPATIAL T] Pos1 V1 gut"
    assert rew.liste["0"]["title"] == "Messung alt"
    assert any("knapp" in t for t in texte)
    assert "m2" in ws.kampagne and "m2" not in ws.eigene  # nie geloescht


def test_kein_signal_wird_anders_erklaert_als_knapp():
    from spatial_analyzer.messkampagne import sofortpruefung
    rew, call = _fake_mit_liste()
    with RewWorkspace(call, warte_s=0) as ws:
        _klick(rew, 9.0)
        ws.registriere_nutzermessungen(["m1"], "Test")  # wie messen() nach dem Messfenster
        a = sofortpruefung(ws, "m1", [])
        _klick(rew, 19.0)
        ws.registriere_nutzermessungen(["m2"], "Test")
        b = sofortpruefung(ws, "m2", [])
    assert "kommt kaum" in a.gruende[0] and "Knapp" in b.gruende[0]


def test_fehlversuche_werden_entfernt_nur_gute_bleiben():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    rew.liste["0"] = {"uuid": "alt", "title": "Messung alt"}
    rew.s["/measurements/alt"] = {"title": "Messung alt"}

    def call2(method, path, body):
        if method == "PUT" and path.startswith("/measurements/"):
            u = path.split("/")[2]
            for v in rew.liste.values():
                if v["uuid"] == u:
                    v["title"] = body["title"]
            rew.s[path]["title"] = body["title"]
            return None
        if method == "DELETE":
            u = path.split("/")[2]
            for k in [k for k, v in rew.liste.items() if v["uuid"] == u]:
                del rew.liste[k]
            return None
        return call(method, path, body)
    folge = iter([12.0, 30.0])
    with RewWorkspace(call2, warte_s=0, lauf="T") as ws:
        b = messen(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), "Pos 1.",
                   eingabe=lambda _: _klick(rew, next(folge)) or "", ausgabe=lambda _: None, kurzname="Pos1",
                   warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
    titel = sorted(v["title"] for v in rew.liste.values())
    assert b.urteil == "gut"
    assert titel == ["Messung alt", "[SPATIAL T] Pos1 V2 gut"]
    assert any(e["schritt"] == "fehlversuch_verworfen" for e in ws.protokoll)


def test_ohne_timing_referenz_nicht_bereit():
    rew = _testgeraete()
    rew.s["/measure/timing/reference"] = "None"
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), eingabe=lambda _: "",
                        ausgabe=lambda _: None, max_versuche=1)
    assert not v.bereit
    assert [e.name for e in v.ergebnisse if e.status == "offen"] == ["Timing-Referenz akustisch"]


def test_verzerrungskompensation_muss_neutral_sein_und_checkliste_wird_protokolliert():
    from spatial_analyzer.messkampagne import windows_checkliste
    rew = _testgeraete()
    rew.s["/audio/input-distortion-compensation-polynomial"] = {"compensations": {"2": {"polyCoefficients": [1.0, 0.01], "polyPhases": [0.0, 0.0]}}}
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), eingabe=lambda _: "",
                        ausgabe=lambda _: None, max_versuche=1)
        windows_checkliste(ws, eingabe=lambda _: "", ausgabe=lambda _: None)
    assert [e.name for e in v.ergebnisse if e.status == "offen"] == ["Keine Eingangs-Verzerrungskompensation"]
    assert any(e["schritt"] == "checkliste_ausserhalb_rew" for e in ws.protokoll)


def test_warte_auf_rew_wartet_bis_erreichbar(capsys):
    from spatial_analyzer.messkampagne import warte_auf_rew

    antworten = iter([False, False, True])
    schlaefe: list[float] = []
    assert warte_auf_rew("http://localhost:4735", 10, pruefe=lambda _u: next(antworten), schlafe=schlaefe.append)
    assert schlaefe == [2.0, 2.0]
    assert "REW erreichbar" in capsys.readouterr().out


def test_warte_auf_rew_gibt_nach_frist_auf(capsys):
    from spatial_analyzer.messkampagne import warte_auf_rew

    schlaefe: list[float] = []
    assert not warte_auf_rew("http://localhost:4735", 5, pruefe=lambda _u: False, schlafe=schlaefe.append)
    assert len(schlaefe) == 3
    assert "nicht erreichbar" in capsys.readouterr().out


def test_rew_erreichbar_ohne_server_false(monkeypatch):
    import requests

    def unreachable(*args, **kwargs):
        raise requests.ConnectionError("Test ohne Server")

    monkeypatch.setattr(requests.Session, "request", unreachable)
    from spatial_analyzer.messkampagne import rew_erreichbar

    assert rew_erreichbar("http://localhost:1", timeout_s=0.5) is False


def test_checkliste_warnt_bei_messung_vor_enter():
    from spatial_analyzer.messkampagne import windows_checkliste
    rew, call = _fake_mit_liste()
    texte: list[str] = []
    with RewWorkspace(call, warte_s=0) as ws:
        windows_checkliste(ws, eingabe=lambda _: _klick(rew, 25.0) or "", ausgabe=texte.append)
    assert any("ACHTUNG" in t and "zählen nicht" in t for t in texte)
    assert any(e["schritt"] == "messungen_vor_start" for e in ws.protokoll)


def test_checkliste_ohne_fruehe_messung_keine_warnung():
    from spatial_analyzer.messkampagne import windows_checkliste
    rew, call = _fake_mit_liste()
    texte: list[str] = []
    with RewWorkspace(call, warte_s=0) as ws:
        windows_checkliste(ws, eingabe=lambda _: "", ausgabe=texte.append)
    assert not any("ACHTUNG" in t for t in texte)


def test_feste_lautstaerke_raet_nie_lauter():
    from spatial_analyzer.messkampagne import Anzeige, messen
    rew, call = _fake_mit_liste()
    folge = iter([19.0, 9.0, 21.0])
    gesehen: list[str] = []
    with RewWorkspace(call, warte_s=0) as ws:
        b = messen(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), "Pos 2.",
                   eingabe=lambda _: _klick(rew, next(folge)) or "",
                   ausgabe=lambda _: None, anzeige=Anzeige(gesehen.append), lautstaerke_fest=True,
                   verwerfen=False, warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
    alles = "\n".join(gesehen)
    assert b.urteil == "gut"
    assert "NICHT verstellen" in alles
    assert "lauter stellen." not in alles and "deutlich lauter" not in alles
    assert "knapp" in alles and "nicht mehr verstellen" in alles


def test_pegelprobe_bei_geringem_snr_erst_stoerquellen_pruefen():
    from spatial_analyzer.messkampagne import _rat_bei_fester_lautstaerke, sofortpruefung
    rew, call = _fake_mit_liste()
    with RewWorkspace(call, warte_s=0) as ws:
        _klick(rew, 19.0)
        ws.registriere_nutzermessungen(["m1"], "Test")  # wie messen() nach dem Messfenster
        b = sofortpruefung(ws, "m1", [])
    assert "Stoerquellen" in b.gruende[0] and "lauter stellen" not in b.gruende[0]
    assert "NICHT verstellen" in _rat_bei_fester_lautstaerke(b.gruende)[0]


def test_strg_c_ohne_traceback(monkeypatch, capsys):
    from spatial_analyzer import messkampagne as mk

    def abbruch(*_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(mk, "warte_auf_rew", abbruch)
    assert mk.main(["--ausgang", "A", "--eingang", "B", "--schutz-db", "85", "--messgrenze-db", "110"]) == 130
    assert "Abgebrochen mit Strg+C" in capsys.readouterr().out


def test_strg_c_im_arbeitsbereich_setzt_zurueck_und_meldet_belegt():
    from spatial_analyzer.messkampagne import abbruch_meldung
    rew = mit_schreibprofil_b154()
    rew.s["/measure/protection-options"]["dBSPLLimit"] = 85
    rew.s["/measure/level"] = {"value": -12.0, "unit": "dBFS"}
    vorher = rew.s["/audio/samplerate"]
    ws = RewWorkspace(rew, warte_s=0)
    try:
        with ws:
            vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110), eingabe=lambda _: "",
                        ausgabe=lambda _: None, max_versuche=1)
            assert rew.s["/audio/samplerate"] != vorher  # Spatial hat 48 kHz gesetzt
            raise KeyboardInterrupt
    except KeyboardInterrupt:
        pass
    assert rew.s["/audio/samplerate"] == vorher
    assert any(e["schritt"] == "wiederhergestellt" and e["ok"] for e in ws.protokoll)
    assert "zurückgesetzt" in abbruch_meldung(ws.protokoll)


def test_abbruch_meldung_behauptet_nur_belegtes():
    from spatial_analyzer.messkampagne import abbruch_meldung
    assert "bevor Spatial fertig aufräumen" in abbruch_meldung([{"schritt": "start"}])
    m = abbruch_meldung([{"schritt": "ende", "fehler": ["wiederherstellen /x: Ruecklesen weicht ab"]}])
    assert "UNVOLLSTÄNDIG" in m and "/x" in m and "zurückgesetzt;" not in m


def test_kaum_an_bei_fester_lautstaerke_behaelt_geraetehinweis():
    from spatial_analyzer.messkampagne import _rat_bei_fester_lautstaerke
    g = _rat_bei_fester_lautstaerke(["Ton kommt kaum an (8.0 dB, nötig 20.0 dB). -> Lautsprecher deutlich lauter"])[0]
    assert "Bluetooth" in g and "NICHT verstellen" in g and "deutlich lauter" not in g


def test_checkliste_ohne_lesbare_liste_keine_warnung():
    from spatial_analyzer.messkampagne import windows_checkliste
    rew, call = _fake_mit_liste()
    texte: list[str] = []
    with RewWorkspace(call, warte_s=0) as ws:
        def kaputt():
            raise RuntimeError("REW antwortet nicht")
        ws._liste = kaputt  # type: ignore[method-assign]
        windows_checkliste(ws, eingabe=lambda _: "", ausgabe=texte.append)
        del ws._liste
    assert not any("ACHTUNG" in t for t in texte)


@pytest.mark.parametrize("limit", [None, True, 0, -5, 85.9, "85", float("nan"), float("inf"), 110, 111, 10**400])
def test_ungueltiger_schutzplan(limit):
    with pytest.raises(ValueError):
        sollzustand("A", "B", None, schutz_db=limit, messgrenze_db=110)


@pytest.mark.parametrize("grenze", [None, False, 0, 85, float("nan"), float("inf"), "110", 10**400])
def test_unbelegte_oder_zu_kleine_messgrenze(grenze):
    with pytest.raises(ValueError):
        sollzustand("A", "B", None, schutz_db=85, messgrenze_db=grenze)


@pytest.mark.parametrize("limit", [79, 85, 88])
def test_schutz_ist_reihenspezifisch_und_strikt(limit):
    pts = sollzustand("A", "B", None, schutz_db=limit, messgrenze_db=110)
    punkt = next(p for p in pts if p.pfad == "/measure/protection-options")
    ok = dict(FakeRew().s[punkt.pfad], dBSPLLimit=limit)
    assert punkt.pruefe(ok)
    for bad in (None, [], "fehlend", {}, 1):
        assert not punkt.pruefe(bad)
        assert punkt.beschreibe(bad)
    for wert in (limit + 0.9, str(limit), limit - 1, limit + 1, None, True, float("nan")):
        assert not punkt.pruefe(dict(ok, dBSPLLimit=wert))
    for key in ok:
        assert not punkt.pruefe({k: v for k, v in ok.items() if k != key})
        for wert in ("false", 1, False):
            assert not punkt.pruefe({**ok, key: wert})


def test_schutzwechsel_vor_klick_stoppt_anleitung():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    pts = sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110)
    with RewWorkspace(call, warte_s=0) as ws:
        rew.s["/measure/protection-options"]["clippingAbort"] = False
        with pytest.raises(ValueError, match="Schutz"):
            messen(ws, pts, "P01", eingabe=lambda _: pytest.fail("Start trotz fehlendem Schutz"))


def test_fehlender_plan_stoppt_vor_rew(monkeypatch):
    from spatial_analyzer import messkampagne as mk
    monkeypatch.setattr(mk, "warte_auf_rew", lambda *_: pytest.fail("REW-Kontakt"))
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert mk.main(["--ausgang", "A", "--eingang", "B"]) == 2


def test_schutzwechsel_beim_sweep_stoppt_ohne_wiederholung():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    pts = sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110)

    def wechsel(_):
        _klick(rew, 40.0)
        rew.s["/measure/protection-options"]["dBSPLLimit"] = 85.9
        return ""

    with RewWorkspace(call, warte_s=0) as ws:
        with pytest.raises(ValueError, match="Schutz nach Messung"):
            messen(ws, pts, "P01", eingabe=wechsel, warten=lambda _: ["m1"])
    assert len(rew.liste) == 1


def test_interaktive_pegelfestlegung(monkeypatch):
    from spatial_analyzer import messkampagne as mk
    antworten = iter(["108", "81"])
    monkeypatch.setattr("builtins.input", lambda _: next(antworten))
    monkeypatch.setattr(mk, "warte_auf_rew", lambda *_: True)
    monkeypatch.setattr(mk, "fenster_anordnen", lambda: None)
    monkeypatch.setattr(mk, "fenster_nach_vorne", lambda: None)

    def pruefen(a, punkte, befunde):
        assert (a.schutz_db, a.messgrenze_db) == (81, 108)
        assert any(p.name == "Lautstaerke-Schutz 81 dB" for p in punkte)
        sweep = next(p for p in punkte if p.pfad == "/measure/sweep/configuration")
        original = FakeRew().s[sweep.pfad]  # b156-Mitschnitt mit 256k
        assert not sweep.pruefe(original)
        assert sweep.pruefe({**original, "length": "512k"})
        return 0

    monkeypatch.setattr(mk, "_kampagne", pruefen)
    assert mk.main(["--ausgang", "A", "--eingang", "B"]) == 0


@pytest.mark.parametrize("schutz, messgrenze", [(990, 999), (81, 1100), (100, 195)])
def test_pegelfehler_trotz_richtiger_reihenfolge(schutz, messgrenze):
    with pytest.raises(ValueError, match="unplausibel"):
        sollzustand("A", "B", None, schutz_db=schutz, messgrenze_db=messgrenze)


def test_rew_erreichbar_folgt_keiner_weiterleitung(allow_test_server):
    """Zugriffsinventur 17.12.: ein 302 auf einen anderen Port darf keine zweite Anfrage ausloesen."""
    import http.server
    import threading

    from spatial_analyzer.messkampagne import rew_erreichbar

    hits = {"ziel": 0}

    class Ziel(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits["ziel"] += 1
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    ziel = http.server.HTTPServer(("127.0.0.1", 0), Ziel)
    ziel_port = ziel.server_address[1]

    class Umleitung(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{ziel_port}/version")
            self.end_headers()

        def log_message(self, *a):
            pass

    quelle = http.server.HTTPServer(("127.0.0.1", 0), Umleitung)
    for srv in (ziel, quelle):
        allow_test_server(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert rew_erreichbar(f"http://127.0.0.1:{quelle.server_address[1]}", timeout_s=2.0) is False
        assert hits["ziel"] == 0
    finally:
        for srv in (ziel, quelle):
            srv.shutdown()
            srv.server_close()


# --- Generalprobe 19.12.2026 an REW b156 (docs/belege/generalprobe_b156_20261219.json)

def _rew_mit_eingangswahl():
    # Der Vergleich während des Zurücksetzens erfordert einen vorherigen Schreibschritt.
    rew = mit_schreibprofil_b154()
    rew.s["/audio/input-cal"]["currentInputSelection"] = "Standardgerät Standardeingang"
    rew.s["/measure/protection-options"]["dBSPLLimit"] = 85
    rew.s["/measure/level"] = {"value": -12.0, "unit": "dBFS"}
    return rew


def test_gp1_eingangswahl_des_menschen_ist_keine_fremde_voreinstellung():
    rew = _rew_mit_eingangswahl()
    ws = RewWorkspace(rew, warte_s=0)
    with ws:
        vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110),
                    eingabe=lambda _: "", ausgabe=lambda _: None, max_versuche=1)
        # Mensch waehlt in REW das Eingabegeraet: REW spiegelt das in /audio/input-cal
        rew.s["/audio/input-cal"]["currentInputSelection"] = "Microphone Array MICROPHONE (Hauptlautstärke)"
        ws._pruefe_einstellungen()  # kein Stopp mitten im Abend
    ende = next(e for e in ws.protokoll if e["schritt"] == "ende")
    assert not any("Voreinstellungen" in str(f) for f in ende.get("fehler", []))


def test_gp1_kalibrierwechsel_bleibt_fremde_voreinstellung():
    from spatial_analyzer.rew_workspace import RewSchreibstopp
    rew = _rew_mit_eingangswahl()
    ws = RewWorkspace(rew, warte_s=0)
    with pytest.raises(RewSchreibstopp, match="input-cal"):
        with ws:
            vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None, schutz_db=85, messgrenze_db=110),
                        eingabe=lambda _: "", ausgabe=lambda _: None, max_versuche=1)
            rew.s["/audio/input-cal"]["calDataAllInputs"] = {"calFilePath": "C:/fremd.txt"}
            ws._pruefe_einstellungen()


@pytest.mark.parametrize("fehler,erwartet", [
    (KeyboardInterrupt(), "Strg+C"),
    (__import__("spatial_analyzer.rew_client", fromlist=["RewApiError"]).RewApiError(
        "GET /version fehlgeschlagen: HTTPConnectionPool(host='localhost', port=4735): Read timed out. (read timeout=60.0)"),
     "RewApiError"),
])
def test_gp2_gp3_teilbericht_und_verstaendliche_meldung(monkeypatch, tmp_path, capsys, fehler, erwartet):
    import json

    from spatial_analyzer import messkampagne as mk
    rew = _rew_mit_eingangswahl()
    monkeypatch.setattr(mk, "warte_auf_rew", lambda *a, **k: True)
    monkeypatch.setattr(mk, "fenster_anordnen", lambda *a, **k: True)
    monkeypatch.setattr(mk, "fenster_nach_vorne", lambda *a, **k: None)
    monkeypatch.setattr(mk, "RewWorkspace", lambda transport: RewWorkspace(rew, warte_s=0))

    def bricht_ab(ws, punkte, **kw):
        raise fehler
    monkeypatch.setattr(mk, "vorbereiten", bricht_ab)
    code = mk.main(["--ausgang", "A", "--eingang", "B", "--schutz-db", "85", "--messgrenze-db", "110",
                    "--berichtordner", str(tmp_path)])
    out = capsys.readouterr().out
    berichte = list(tmp_path.glob("kampagne_*.json"))
    assert len(berichte) == 1 and "Teilbericht (0 von 3 Positionen)" in out
    assert erwartet in json.loads(berichte[0].read_text(encoding="utf-8"))["abgebrochen"]
    if isinstance(fehler, KeyboardInterrupt):
        assert code == 130
    else:
        assert code == 2 and "REW antwortet nicht" in out and "Read timed out" in out


# --- Astra-Review PR #265 (R1/R2)

def _main_mit_fake(monkeypatch, rew, *extra):
    from spatial_analyzer import messkampagne as mk
    monkeypatch.setattr(mk, "warte_auf_rew", lambda *a, **k: True)
    monkeypatch.setattr(mk, "fenster_anordnen", lambda *a, **k: True)
    monkeypatch.setattr(mk, "fenster_nach_vorne", lambda *a, **k: None)
    monkeypatch.setattr(mk, "RewWorkspace", lambda transport: RewWorkspace(rew, warte_s=0))
    return mk.main(["--ausgang", "A", "--eingang", "B", "--schutz-db", "85", "--messgrenze-db", "110", *extra])


@pytest.mark.parametrize("abbruch", ["strg_c", "stopp"])
def test_r1_jbl_bericht_wird_nach_abbruch_nicht_ueberschrieben(monkeypatch, tmp_path, abbruch):
    import json

    from spatial_analyzer import messkampagne as mk
    from spatial_analyzer.rew_workspace import RewSchreibstopp
    monkeypatch.setattr(mk, "sollzustand", lambda *a, **k: [])
    monkeypatch.setattr(mk, "vorbereiten", lambda ws, punkte, **k: mk.Vorbereitung())
    monkeypatch.setattr(mk, "windows_checkliste", lambda ws, **k: None)
    aufrufe = []

    def messen(ws, checks, ansage, **kw):
        aufrufe.append(kw["kurzname"])
        if len(aufrufe) == 1:
            return mk.Messbefund("u1", "V01", "gut", [], {"signalToNoisedB": 40.0})
        if abbruch == "strg_c":
            raise KeyboardInterrupt
        raise RewSchreibstopp("REW-Schreibstopp bei Sicherung: Test")
    monkeypatch.setattr(mk, "messen", messen)
    code = _main_mit_fake(monkeypatch, _rew_mit_eingangswahl(), "--jbl-vorabtest", "--berichtordner", str(tmp_path))
    assert code == (130 if abbruch == "strg_c" else 2)
    berichte = list(tmp_path.glob("kampagne_*.json"))
    assert len(berichte) == 1
    bericht = json.loads(berichte[0].read_text(encoding="utf-8"))
    schritt, (variante, _ende, _laenge) = next(iter(mk.SWEEP_TEST.items()))
    assert bericht["profil"] == "JBL-Vorabtest" and "abgebrochen" not in bericht
    assert [(m["schritt"], m["variante"], m["urteil"]) for m in bericht["messungen"]] == [(schritt, variante, "gut")]


def test_r2_zeitablauf_hinter_schreibstopp_wird_erkannt(monkeypatch, tmp_path, capsys):
    from spatial_analyzer import messkampagne as mk
    from spatial_analyzer.rew_client import RewApiError
    from spatial_analyzer.rew_workspace import RewSchreibstopp

    def bricht_ab(ws, punkte, **kw):
        try:
            raise RewApiError("GET /measurements/x/frequency-response fehlgeschlagen: Read timed out.")
        except RewApiError:
            raise RewSchreibstopp("REW-Schreibstopp bei Sicherung: Messungen nicht lesbar") from None
    monkeypatch.setattr(mk, "vorbereiten", bricht_ab)
    assert _main_mit_fake(monkeypatch, _rew_mit_eingangswahl(), "--berichtordner", str(tmp_path)) == 2
    out = capsys.readouterr().out
    assert "REW antwortet nicht" in out and "Teilbericht (0 von 3" in out


def test_r2_zeitablauf_vor_versionsabruf_ohne_teilbericht_behauptung(monkeypatch, tmp_path, capsys):
    from spatial_analyzer.rew_client import RewApiError

    class Haengt(FakeRew):
        def __call__(self, method, path, body):
            if path == "/version":
                raise RewApiError("GET /version fehlgeschlagen: Read timed out. (read timeout=60.0)")
            return super().__call__(method, path, body)
    assert _main_mit_fake(monkeypatch, Haengt(), "--berichtordner", str(tmp_path)) == 2
    out = capsys.readouterr().out
    assert "REW antwortet nicht" in out and "Teilbericht" not in out and not list(tmp_path.iterdir())
