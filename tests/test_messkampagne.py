from spatial_analyzer.messkampagne import sollzustand, vorbereiten
from spatial_analyzer.rew_workspace import RewWorkspace


class FakeRew:
    def __init__(self):
        self.s = {
            "/version": {"message": "5.40 Beta 154 API 0.9.9"},
            "/audio/samplerate": {"value": 44100.0, "unit": "Hz"},
            "/audio/java/output-device": {"device": "Lautsprecher A"},
            "/audio/java/input-device": {"device": "Mic X"},
            "/audio/input-cal": {"calDataAllInputs": {"calFilePath": ""}},
            "/measure/level": {"value": -6.0, "unit": "dBFS"},
            "/measure/protection-options": {"splLimitAbort": True, "clippingAbort": True, "dBSPLLimit": 90},
            "/measure/sweep/configuration": {"startFrequency": 0, "endFrequency": 20000, "length": "256k"},
            "/measure/timing/reference": "None",
        }
        self.gesperrt = {p for p in self.s if p.startswith("/measure/")}

    def __call__(self, method, path, body):
        if path in ("/application/warnings", "/application/errors"):
            return []
        if path == "/measurements":
            return {}
        if method == "GET":
            return self.s.get(path)
        if path in self.gesperrt:
            raise RuntimeError("HTTP 401")
        self.s[path] = body
        return None


def test_setzt_belegtes_und_sagt_handgriffe_an_dann_wiederherstellen():
    rew = FakeRew()
    angesagt = []

    def eingabe(_):  # Mensch fuehrt den zuletzt angesagten Handgriff aus
        if "Pegel" in angesagt[-1]:
            rew.s["/measure/level"] = {"value": -12.0, "unit": "dBFS"}
        if "Schutz" in angesagt[-1]:
            rew.s["/measure/protection-options"] = {"splLimitAbort": True, "clippingAbort": True, "dBSPLLimit": 85}
        if "Eingabegeraet" in angesagt[-1]:
            rew.s["/audio/java/input-device"] = {"device": "Mic Y"}
        return ""

    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher B", "Mic Y", None), eingabe=eingabe,
                        ausgabe=lambda t: angesagt.append(t))
        st = {e.name: e.status for e in v.ergebnisse}
        assert v.bereit
        assert st["Abtastrate 48 kHz"] == "gesetzt" and st["Ausgang Lautsprecher B"] == "gesetzt"
        assert st["Eingang Mic Y"] == "handgriff_ok"  # Eingang unbelegt -> Handgriff statt Setzen
        assert st["Messpegel hoechstens -12 dBFS"] == "handgriff_ok"
        assert rew.s["/audio/samplerate"]["value"] == 48000.0
    assert rew.s["/audio/samplerate"]["value"] == 44100.0  # Workspace stellt am Ende wieder her
    assert rew.s["/audio/java/output-device"] == {"device": "Lautsprecher A"}


def test_offen_wenn_handgriff_nicht_erfolgt():
    rew = FakeRew()
    with RewWorkspace(rew, warte_s=0) as ws:
        v = vorbereiten(ws, sollzustand("Lautsprecher A", "Mic X", None), eingabe=lambda _: "",
                        ausgabe=lambda _: None, max_versuche=2)
    assert not v.bereit
    assert {e.name for e in v.ergebnisse if e.status == "offen"} == {"Messpegel hoechstens -12 dBFS", "Lautstaerke-Schutz 85 dB"}


def _fake_mit_liste():
    rew = FakeRew()
    rew.s["/measure/protection-options"]["dBSPLLimit"] = 85
    rew.s["/measure/level"] = {"value": -12.0, "unit": "dBFS"}
    rew.s["/audio/samplerate"] = {"value": 48000.0, "unit": "Hz"}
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
                                    "timingReference": "Keine Timing-Referenz"}
    rew.s[f"/measurements/m{n}/ir-windows"] = {"addFDW": False, "addMTW": False}


def test_messen_gut_im_ersten_versuch_und_nutzermessung_unveraendert():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    punkte = sollzustand("Lautsprecher A", "Mic X", None)
    with RewWorkspace(call, warte_s=0) as ws:
        b = messen(ws, punkte, "Mikrofon auf Position 1.", eingabe=lambda _: _klick(rew, 45.0) or "",
                   ausgabe=lambda _: None, warten=lambda bek: [u["uuid"] for u in rew.liste.values() if u["uuid"] not in bek])
    assert b.urteil == "gut" and b.titel == "Messung 1"
    assert rew.liste["1"]["title"] == "Messung 1"


def test_messen_wiederholt_bei_stoergeraeusch_und_bei_umgeschaltetem_geraet():
    from spatial_analyzer.messkampagne import messen
    rew, call = _fake_mit_liste()
    punkte = sollzustand("Lautsprecher A", "Mic X", None)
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
    assert "Stoergeraeusch" in alles and "Einstellung hat sich geaendert: Ausgang" in alles
