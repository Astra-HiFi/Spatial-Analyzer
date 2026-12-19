"""Schnittstellen-Stand von REW pruefen (#233 G4, Regel 22 P1: stille REW-Updates).

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.H (Werkzeugprofil und Entdecken).

Die Discovery (tool_discovery) vergleicht nur, welche Endpunkte es gibt. Ein Update,
das bei einem genutzten Endpunkt einen Parameter umbenennt (belegt: micCalFilePath ->
micCalPath), einen Default aendert (steht bei REW oft nur in der Beschreibung, z. B.
"default is the measurement's current smoothing") oder das Antwortschema aendert,
bliebe unbemerkt. Daher: je Endpunkt, den das Profil nutzt, ein Fingerabdruck der
vollstaendigen Operation aus /doc.json (Parameter, Beschreibungen, Antworten, mit
aufgeloesten $ref-Definitionen). Jede Abweichung heisst: Profil neu pruefen, nicht
weiterarbeiten. Nur lesend; erzeugt nie 'belegt'.
"""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from typing import Any

from spatial_analyzer.tool_discovery import endpunkt
from spatial_analyzer.tool_profile import ToolProfile


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def _aufloesen(obj: Any, defs: dict[str, Any], kette: tuple[str, ...] = ()) -> Any:
    """$ref auf #/definitions/... rekursiv einsetzen (Zyklen bleiben als Verweis)."""
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/definitions/"):
            name = ref.rsplit("/", 1)[1]
            if name in kette or name not in defs:
                return {"$ref": ref}
            return {"$def": name, "schema": _aufloesen(defs[name], defs, (*kette, name))}
        return {k: _aufloesen(v, defs, kette) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_aufloesen(v, defs, kette) for v in obj]
    return obj


def operation_fingerprint(spec: dict[str, Any], methode: str, pfad: str) -> str | None:
    """SHA-256 der Operation `methode pfad` mit aufgeloesten Typen, None wenn nicht angeboten."""
    op = ((spec.get("paths") or {}).get(pfad) or {}).get(methode.lower())
    if op is None:
        return None
    return _sha(_aufloesen(op, spec.get("definitions") or {}))


# Befehls-Kennungen laufen ueber feste Endpunkte (Befund Astra 19.12.: fehlten im Stand).
# Je Art: Befehl senden, Befehlsliste (Parameter/Defaults), ggf. Ergebnisabruf.
BEFEHLS_ENDPUNKTE = {
    "mcmd": ("path:POST /measurements/{id}/command", "path:GET /measurements/{id}/commands"),
    "process": ("path:POST /measurements/process-measurements", "path:GET /measurements/process-commands",
                "path:GET /measurements/process-result"),
    "eq": ("path:POST /measurements/{id}/eq/command", "path:GET /measurements/eq/commands"),
    "mscmd": ("path:POST /measurements/command", "path:GET /measurements/commands"),
}
#: Live-Befehlslisten, deren Inhalt mitgeprueft wird (Befehlsnamen und Parameter stehen nur dort).
BEFEHLSLISTEN = ("/measurements/commands", "/measurements/process-commands", "/measurements/eq/commands")


def _genutzte_endpunkte(profil: ToolProfile) -> list[str]:
    genutzt = set()
    for e in profil.funktionen.values():
        for k in e.get("kennungen", []):
            art = k.removeprefix("uuid:").split(":", 1)[0]
            if art == "path":
                genutzt.add(endpunkt(k.removeprefix("uuid:")))
            else:
                genutzt.update(BEFEHLS_ENDPUNKTE.get(art, ()))
    return sorted(genutzt)


def erstelle_stand(spec: dict[str, Any], version: str, profil: ToolProfile,
                   befehlslisten: dict[str, Any] | None = None) -> dict[str, Any]:
    """Referenzstand: Fingerabdruck je vom Profil genutztem Endpunkt (nur angebotene),
    optional dazu je Live-Befehlsliste (`BEFEHLSLISTEN`, Antwort von GET) ein Fingerabdruck."""
    endpunkte = {}
    for k in _genutzte_endpunkte(profil):
        methode, pfad = k[len("path:"):].split(" ", 1)
        fp = operation_fingerprint(spec, methode, pfad)
        if fp is not None:
            endpunkte[k] = fp
    stand = {"werkzeug": profil.werkzeug, "version": version, "spec_sha256": _sha(spec),
             "endpunkte": endpunkte}
    if befehlslisten is not None:
        stand["befehlslisten"] = {p: _sha(befehlslisten[p]) for p in BEFEHLSLISTEN if p in befehlslisten}
    return stand


def pruefe_stand(spec: dict[str, Any], version: str, stand: dict[str, Any],
                 befehlslisten: dict[str, Any] | None = None) -> dict[str, Any]:
    """Live-Spezifikation gegen Referenzstand. `ok` nur ohne jede Abweichung genutzter Endpunkte.
    Enthaelt der Stand Befehlslisten, sind die Live-Listen Pflicht (fehlend = nicht ok)."""
    geaendert, fehlend = [], []
    for liste, fp_alt in sorted(stand.get("befehlslisten", {}).items()):
        if befehlslisten is None or liste not in befehlslisten:
            fehlend.append(f"liste:{liste}")
        elif _sha(befehlslisten[liste]) != fp_alt:
            geaendert.append(f"liste:{liste}")
    for k, fp_alt in sorted(stand["endpunkte"].items()):
        methode, pfad = k[len("path:"):].split(" ", 1)
        fp = operation_fingerprint(spec, methode, pfad)
        if fp is None:
            fehlend.append(k)
        elif fp != fp_alt:
            geaendert.append(k)
    version_gleich = version == stand["version"]
    return {"ok": version_gleich and not geaendert and not fehlend,
            "version_gleich": version_gleich,
            "spec_gleich": _sha(spec) == stand["spec_sha256"],
            "geaendert": geaendert, "fehlend": fehlend}


def stand_fuer_version(version: str) -> dict[str, Any]:
    """Genau ein gespeicherter Schnittstellenstand zur Profilversion, sonst Fehler (fail-closed)."""
    treffer = []
    for eintrag in resources.files("spatial_analyzer.tool_profiles").iterdir():
        if eintrag.name.endswith("_schnittstelle.json"):
            stand = json.loads(eintrag.read_text(encoding="utf-8"))
            if stand.get("version") == version:
                treffer.append(stand)
    if len(treffer) != 1:
        raise ValueError(f"{len(treffer)} Schnittstellenstaende fuer {version!r}")
    return treffer[0]


def lade_stand(dateiname: str) -> dict[str, Any]:
    """Gespeicherten Referenzstand aus spatial_analyzer/tool_profiles/ laden."""
    text = resources.files("spatial_analyzer.tool_profiles").joinpath(dateiname).read_text(encoding="utf-8")
    return json.loads(text)
