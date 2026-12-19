from spatial_analyzer.tool_discovery import abgleich, discover_rew
from spatial_analyzer.tool_profile import REW_PROFIL, load_profile


def fake_get(antworten):
    def get(pfad):
        if pfad not in antworten:
            raise RuntimeError(f"404 {pfad}")
        return antworten[pfad]
    return get


BASIS = {
    "/version": {"message": "5.40 Beta 154 API 0.9.9"},
    "/doc.json": {"paths": {"/measurements/{id}/rt60": {"get": {}},
                            "/roomsim/room-size": {"get": {}, "post": {}, "parameters": []}}},
    "/measurements/process-commands": ["RMS average", "Vector sum"],
    "/measurements/eq/commands": ["Match target", "Optimise gains"],
    "/measurements": {"1": {}},
    "/measurements/1/commands": ["Smooth", "Generate waterfall"],
}


def test_entdecken_kennungen():
    inv = discover_rew(fake_get(BASIS))
    assert inv["version"] == "5.40 Beta 154 API 0.9.9"
    assert "path:POST /roomsim/room-size" in inv["kennungen"]
    assert "eq:Optimise gains" in inv["kennungen"]
    assert "mcmd:Generate waterfall" in inv["kennungen"]
    assert not any(k.startswith("path:PARAMETERS") for k in inv["kennungen"])
    assert "/alignment-tool/commands" in inv["nicht_erkundet"]


def test_abgleich_meldet_kandidaten_und_verschwundene():
    erg = abgleich(discover_rew(fake_get(BASIS)), load_profile(REW_PROFIL))
    assert erg["version_gleich"]
    assert "eq:Optimise gains" in erg["kandidaten_unbelegt"]
    assert "eq:Match target" not in erg["kandidaten_unbelegt"]
    assert "process:Align SPL" in erg["verschwunden"]


def test_ohne_messung_werden_messungsbefehle_als_nicht_erkundet_gemeldet():
    a = dict(BASIS)
    a["/measurements"] = {}
    inv = discover_rew(fake_get(a))
    assert "/measurements/{id}/commands" in inv["nicht_erkundet"]
    assert not any(k.startswith("mcmd:") for k in inv["kennungen"])


def test_nicht_erkundete_befehle_gelten_nicht_als_verschwunden():
    a = dict(BASIS)
    a["/measurements"] = {}
    erg = abgleich(discover_rew(fake_get(a)), load_profile(REW_PROFIL))
    assert "mcmd:Smooth" in erg["nicht_pruefbar"]
    assert "mcmd:Smooth" not in erg["verschwunden"]


def test_engere_profilkennung_gilt_nicht_als_verschwunden():
    # Befund Opus 19.12.: Kennungen mit Abfrageparameter/{uuid} wurden als
    # 'verschwunden' gemeldet, obwohl REW den Endpunkt anbietet (Fehlalarm fuer
    # das Versionswechselsignal).
    from spatial_analyzer.tool_discovery import endpunkt
    from spatial_analyzer.tool_profile import ToolProfile

    e = {"status": "belegt", "zugriff": "-", "datengrundlage": "-", "pflichtzustand": "-",
         "fallen": [], "beleg": "x",
         "kennungen": ["path:GET /measurements/{id}/frequency-response?smoothing=None",
                       "path:GET /measurements/{uuid}/ir-windows",
                       "path:GET /measurements/{id}/weg"]}
    profil = ToolProfile("REW", "v", "s", {"f": e})
    inv = {"version": "v", "kennungen": ["path:GET /measurements/{id}/frequency-response",
                                         "path:GET /measurements/{id}/ir-windows"],
           "nicht_erkundet": {}}
    r = abgleich(inv, profil)
    assert r["verschwunden"] == ["path:GET /measurements/{id}/weg"]
    assert r["kandidaten_unbelegt"] == []
    assert endpunkt("eq:Match target?x") == "eq:Match target?x"
