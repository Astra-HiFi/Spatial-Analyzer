"""#233 G4: Fingerabdruck genutzter REW-Endpunkte gegen stille Updates."""

import copy

import pytest

from spatial_analyzer.rew_schnittstelle import BEFEHLS_ENDPUNKTE, erstelle_stand, lade_stand, pruefe_stand
from spatial_analyzer.tool_discovery import endpunkt
from spatial_analyzer.tool_profile import ToolProfile, load_profile

_E = {"status": "belegt", "zugriff": "-", "datengrundlage": "-", "pflichtzustand": "-",
      "fallen": [], "beleg": "x"}


def _spec():
    return {
        "swagger": "2.0",
        "paths": {
            "/measurements/{id}/frequency-response": {"get": {
                "description": "FR",
                "parameters": [{"name": "smoothing", "in": "query", "type": "string",
                                "description": "default is the measurement's current smoothing"}],
                "responses": {"200": {"schema": {"$ref": "#/definitions/FrequencyResponse"}}}}},
            "/audio/java/input-cal": {"post": {"parameters": [{"name": "micCalFilePath", "in": "body"}]}},
            "/unbenutzt": {"get": {"description": "x"}},
        },
        "definitions": {"FrequencyResponse": {"properties": {"freqStep": {"type": "number"},
                                                              "magnitude": {"type": "string"}}}},
    }


def _profil():
    return ToolProfile("REW", "5.40", "s", {"f": {**_E, "kennungen": [
        "path:GET /measurements/{uuid}/frequency-response?smoothing=None",
        "path:POST /audio/java/input-cal"]}})


def _stand():
    return erstelle_stand(_spec(), "5.40", _profil())


def test_unveraendert_ok():
    r = pruefe_stand(_spec(), "5.40", _stand())
    assert r["ok"] and r["spec_gleich"]
    assert set(_stand()["endpunkte"]) == {"path:GET /measurements/{id}/frequency-response",
                                          "path:POST /audio/java/input-cal"}


def _param_umbenannt(s):
    s["paths"]["/audio/java/input-cal"]["post"]["parameters"][0]["name"] = "micCalPath"


def _default_in_beschreibung(s):
    s["paths"]["/measurements/{id}/frequency-response"]["get"]["parameters"][0]["description"] = "default is None"


def _schema_feld(s):
    s["definitions"]["FrequencyResponse"]["properties"]["ppo"] = {"type": "number"}


@pytest.mark.parametrize("aendern", [_param_umbenannt, _default_in_beschreibung, _schema_feld])
def test_stilles_update_genutzter_endpunkt_wird_erkannt(aendern):
    s = copy.deepcopy(_spec())
    aendern(s)
    r = pruefe_stand(s, "5.40", _stand())
    assert not r["ok"] and len(r["geaendert"]) == 1


def test_entfernter_endpunkt_und_versionswechsel():
    s = copy.deepcopy(_spec())
    del s["paths"]["/audio/java/input-cal"]
    r = pruefe_stand(s, "5.40", _stand())
    assert not r["ok"] and r["fehlend"] == ["path:POST /audio/java/input-cal"]
    r = pruefe_stand(_spec(), "5.41", _stand())
    assert not r["ok"] and not r["version_gleich"]


def test_aenderung_an_unbenutztem_endpunkt_kein_alarm():
    s = copy.deepcopy(_spec())
    s["paths"]["/unbenutzt"]["get"]["description"] = "y"
    r = pruefe_stand(s, "5.40", _stand())
    assert r["ok"] and not r["spec_gleich"]


def test_zyklische_definition_bricht_nicht():
    s = copy.deepcopy(_spec())
    s["definitions"]["FrequencyResponse"]["properties"]["selbst"] = {"$ref": "#/definitions/FrequencyResponse"}
    assert pruefe_stand(s, "5.40", erstelle_stand(s, "5.40", _profil()))["ok"]


@pytest.mark.parametrize("datei", ["rew_5_40_b154.json", "rew_5_40_b156.json"])
def test_gespeicherter_stand_deckt_alle_profilendpunkte(datei):
    # Wer dem Profil eine path-Kennung hinzufuegt, muss den Referenzstand neu erzeugen.
    profil = load_profile(datei)
    stand = lade_stand(datei.replace(".json", "_schnittstelle.json"))
    genutzt = {endpunkt(k) for e in profil.funktionen.values() for k in e.get("kennungen", [])
               if k.startswith("path:")}
    befehle = {k.removeprefix("uuid:").split(":", 1)[0] for e in profil.funktionen.values()
               for k in e.get("kennungen", []) if not k.startswith("path:")}
    for art in befehle:
        genutzt.update(BEFEHLS_ENDPUNKTE[art])
    # /doc.json beschreibt die Operationen, ist selbst keine Swagger-Operation.
    if "path:GET /doc.json" in genutzt:
        assert stand["spec_sha256"]
        genutzt.remove("path:GET /doc.json")
    assert genutzt == set(stand["endpunkte"])
    assert stand["version"] == profil.version


# --- Befund Astra 19.12.2026: Befehls-Kennungen und Befehlslisten fehlten im Stand ---

def _spec_befehle():
    spec = _spec()
    spec["paths"]["/measurements/{id}/command"] = {"post": {"description": "Befehl an Messung"}}
    spec["paths"]["/measurements/{id}/commands"] = {"get": {"description": "Liste"}}
    spec["paths"]["/measurements/process-measurements"] = {"post": {"description": "Prozess"}}
    return spec


def _profil_befehle():
    return ToolProfile("REW", "5.40", "s", {"g": {**_E, "kennungen": ["mcmd:Smooth", "uuid:mcmd:Smooth"]},
                                            "p": {**_E, "kennungen": ["process:RMS average"]}})


def test_befehlskennungen_decken_ihre_endpunkte_ab():
    stand = erstelle_stand(_spec_befehle(), "5.40", _profil_befehle())
    assert {"path:POST /measurements/{id}/command", "path:GET /measurements/{id}/commands",
            "path:POST /measurements/process-measurements"} <= set(stand["endpunkte"])
    spec = _spec_befehle()
    spec["paths"]["/measurements/{id}/command"]["post"]["description"] = "geaendert"
    assert pruefe_stand(spec, "5.40", stand)["geaendert"] == ["path:POST /measurements/{id}/command"]


def test_befehlsliste_geaendert_oder_fehlend_ist_nicht_ok():
    listen = {"/measurements/commands": [{"command": "Smooth", "parameters": ["smoothing"]}]}
    stand = erstelle_stand(_spec(), "5.40", _profil(), listen)
    assert pruefe_stand(_spec(), "5.40", stand, listen)["ok"]
    neu = {"/measurements/commands": [{"command": "Smooth", "parameters": ["glaettung"]}]}
    erg = pruefe_stand(_spec(), "5.40", stand, neu)
    assert not erg["ok"] and erg["geaendert"] == ["liste:/measurements/commands"]
    erg = pruefe_stand(_spec(), "5.40", stand)
    assert not erg["ok"] and erg["fehlend"] == ["liste:/measurements/commands"]


@pytest.mark.parametrize("datei", ["rew_5_40_b154_schnittstelle.json", "rew_5_40_b156_schnittstelle.json"])
def test_gespeicherte_staende_enthalten_befehle_und_listen(datei):
    stand = lade_stand(datei)
    assert "path:POST /measurements/process-measurements" in stand["endpunkte"]
    assert "path:POST /measurements/{id}/command" in stand["endpunkte"]
    assert len(stand["befehlslisten"]) == 3
