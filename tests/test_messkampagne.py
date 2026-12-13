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
