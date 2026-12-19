"""Werkzeug entdecken (Stufe W2): Faehigkeiten eines Werkzeugs aus seiner eigenen Schnittstelle.

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.H. Nur lesende Abrufe.

Fuer REW: API-Spezifikation (/doc.json), Befehls- und Auswahllisten, Version. Jede
gefundene Faehigkeit erhaelt eine Kennung (z. B. "eq:Match target",
"path:GET /measurements/{id}/rt60"). Der Abgleich mit dem Werkzeugprofil meldet
- Kandidaten: gefunden, aber in keinem Profileintrag -> Status 'unbelegt';
- Verschwunden: im Profil, aber nicht mehr angeboten (Signal fuer Versionswechsel).
Entdecken erzeugt nie 'belegt'.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from spatial_analyzer.tool_profile import ToolProfile

# Liste -> Kennungspraefix. Am echten REW 5.40 b154 vorhanden (13.12.2026).
REW_LISTEN = {
    "/measurements/commands": "mcoll",
    "/measurements/process-commands": "process",
    "/measurements/arithmetic-functions": "arith",
    "/measurements/eq/commands": "eq",
    "/eq/commands": "eqglobal",
    "/alignment-tool/commands": "align",
    "/stepped-measurement/types": "stepped",
    "/measure/commands": "measure",
    "/application/commands": "app",
}
HTTP_METHODEN = ("get", "post", "put", "delete", "patch")


def discover_rew(get: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Inventar aus der laufenden REW-Instanz. `get(path)` liefert dekodiertes JSON (nur GET)."""
    if get is None:
        from .rew_client import ReadOnlyRewClient

        get = ReadOnlyRewClient()._request
    version = get("/version")
    version = version.get("message", "") if isinstance(version, dict) else str(version)
    kennungen: set[str] = set()
    spec = get("/doc.json")
    for pfad, methoden in (spec.get("paths") or {}).items():
        for m in methoden:
            if m.lower() in HTTP_METHODEN:
                kennungen.add(f"path:{m.upper()} {pfad}")
    listen_fehler = {}
    for pfad, praefix in REW_LISTEN.items():
        try:
            werte = get(pfad)
        except Exception as x:  # noqa: BLE001 - fehlende Liste ist ein Befund, kein Abbruch
            listen_fehler[pfad] = f"{type(x).__name__}: {x}"
            continue
        for w in werte if isinstance(werte, list) else []:
            kennungen.add(f"{praefix}:{w if isinstance(w, str) else w.get('model', w)}")
    messungen = get("/measurements") or {}
    if messungen:
        erste = next(iter(messungen))
        for w in get(f"/measurements/{erste}/commands") or []:
            kennungen.add(f"mcmd:{w}")
    else:
        listen_fehler["/measurements/{id}/commands"] = "keine Messung geladen - Messungsbefehle nicht erkundet"
    return {"werkzeug": "REW", "version": version.strip(), "kennungen": sorted(kennungen),
            "nicht_erkundet": listen_fehler}


def endpunkt(kennung: str) -> str:
    """Kennung auf den Endpunkt aus /doc.json zurueckfuehren.

    Profilkennungen duerfen enger sein als der Endpunkt (Abfrageparameter wie
    `?smoothing=None`, Platzhalter `{uuid}` statt `{id}`, siehe
    rew_client._permission). Fuer den Abgleich zaehlt, ob REW den Endpunkt noch
    anbietet - sonst meldet jede engere Kennung faelschlich 'verschwunden'.
    """
    if not kennung.startswith("path:"):
        return kennung
    return kennung.split("?", 1)[0].replace("{uuid}", "{id}")


def abgleich(inventar: dict[str, Any], profil: ToolProfile) -> dict[str, Any]:
    """Inventar gegen Profil: Kandidaten (unbelegt), verschwundene Kennungen, Versionsgleichheit."""
    profil_kennungen = {k for e in profil.funktionen.values() for k in e.get("kennungen", [])}
    abgedeckt = {endpunkt(k) for k in profil_kennungen}
    gefunden = set(inventar["kennungen"])
    kandidaten = sorted(gefunden - abgedeckt)
    nicht_erkundet = inventar.get("nicht_erkundet", {})
    offen_praefixe = {REW_LISTEN[p] for p in nicht_erkundet if p in REW_LISTEN}
    if "/measurements/{id}/commands" in nicht_erkundet:
        offen_praefixe.add("mcmd")
    fehlend = {k for k in profil_kennungen if endpunkt(k) not in gefunden}
    nicht_pruefbar = sorted(k for k in fehlend if k.split(":", 1)[0] in offen_praefixe)
    return {
        "version_gleich": inventar["version"] == profil.version,
        "gefunden": len(gefunden),
        "im_profil": len(gefunden & abgedeckt),
        "kandidaten_unbelegt": kandidaten,
        "verschwunden": sorted(fehlend - set(nicht_pruefbar)),
        "nicht_pruefbar": nicht_pruefbar,
        "nicht_erkundet": nicht_erkundet,
    }
