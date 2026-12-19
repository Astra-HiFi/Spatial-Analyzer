"""Werkzeugprofil: welche Funktion eines externen Werkzeugs Spatial nutzen darf.

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.H.

Leitidee (Projektleiter 13.12.2026): Spatial nutzt Werkzeuge wie ein Fachanwender
(erschliessen, einrichten, ausfuehren, kontrollieren). Eine Werkzeugfunktion wird
nur genutzt, wenn ihr Profileintrag 'belegt' ist UND die laufende Werkzeugversion
der Profilversion entspricht. Bei anderer Version gilt jede Funktion als 'unbelegt'.

Der Status 'belegt' entsteht nur durch eine unabhaengige Validierung ausserhalb von
Spatial; dieses Modul liest Profile, es schreibt sie nie.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any

STATUS = ("belegt", "unbelegt", "gesperrt")
PFLICHTFELDER = ("status", "zugriff", "datengrundlage", "pflichtzustand", "fallen", "beleg")


class ToolProfileError(RuntimeError):
    """Funktion darf nicht genutzt werden (unbelegt, gesperrt, unbekannt oder Version abweichend)."""


@dataclass(frozen=True)
class ToolProfile:
    werkzeug: str
    version: str
    stand: str
    funktionen: dict[str, dict[str, Any]]

    def status(self, funktion: str, laufende_version: str | None = None) -> str:
        if funktion not in self.funktionen:
            raise ToolProfileError(f"{self.werkzeug}: Funktion '{funktion}' nicht im Profil")
        if laufende_version is not None and laufende_version.strip() != self.version:
            return "unbelegt"
        return self.funktionen[funktion]["status"]

    def require(self, funktion: str, laufende_version: str) -> dict[str, Any]:
        """Eintrag zurueckgeben, wenn die Funktion genutzt werden darf, sonst ToolProfileError."""
        st = self.status(funktion, laufende_version)
        if laufende_version.strip() != self.version:
            raise ToolProfileError(
                f"{self.werkzeug}: Version '{laufende_version.strip()}' ungleich Profil "
                f"'{self.version}' - '{funktion}' gilt als unbelegt")
        if st != "belegt":
            raise ToolProfileError(f"{self.werkzeug}: '{funktion}' ist {st}")
        return self.funktionen[funktion]


def validate_profile(data: dict[str, Any]) -> list[str]:
    """Strukturfehler eines Profils (leer = gueltig)."""
    fehler = [f"Feld '{k}' fehlt" for k in ("werkzeug", "version", "stand", "funktionen") if k not in data]
    for name, e in (data.get("funktionen") or {}).items():
        fehler += [f"{name}: Feld '{k}' fehlt" for k in PFLICHTFELDER if k not in e]
        if e.get("status") not in STATUS:
            fehler.append(f"{name}: Status '{e.get('status')}' ungueltig")
        if e.get("status") == "belegt" and str(e.get("beleg", "-")).strip() in ("", "-"):
            fehler.append(f"{name}: 'belegt' ohne Beleg")
        if not isinstance(e.get("fallen", []), list):
            fehler.append(f"{name}: 'fallen' ist keine Liste")
        if not isinstance(e.get("kennungen", []), list):
            fehler.append(f"{name}: 'kennungen' ist keine Liste")
    return fehler


def load_profile(dateiname: str) -> ToolProfile:
    """Profil aus spatial_analyzer/tool_profiles/<dateiname> laden und pruefen."""
    text = resources.files("spatial_analyzer.tool_profiles").joinpath(dateiname).read_text(encoding="utf-8")
    data = json.loads(text)
    fehler = validate_profile(data)
    if fehler:
        raise ToolProfileError(f"Profil {dateiname} ungueltig: {fehler}")
    return ToolProfile(data["werkzeug"], data["version"], data["stand"], data["funktionen"])


REW_PROFIL = "rew_5_40_b154.json"


def alle_profile(praefix: str = "rew_", lader: Any = None) -> list[ToolProfile]:
    """Alle Profile eines Werkzeugs (ohne Schnittstellenstaende), nach Dateiname sortiert."""
    lader = lader or load_profile
    ordner = resources.files("spatial_analyzer.tool_profiles")
    return [lader(e.name) for e in sorted(ordner.iterdir(), key=lambda e: e.name)
            if e.name.startswith(praefix) and e.name.endswith(".json")
            and not e.name.endswith("_schnittstelle.json")]


def profil_fuer_version(version: str, praefix: str = "rew_", lader: Any = None) -> ToolProfile:
    """Profil, dessen Version der laufenden Werkzeugversion entspricht.

    Gibt es keines, wird das Standardprofil geliefert; dessen `require` scheitert dann an
    der Versionspruefung (fail-closed: unbekannte Version = alles unbelegt). Dateien
    `*_schnittstelle.json` sind Schnittstellenstaende, keine Profile.
    """
    lader = lader or load_profile
    for profil in alle_profile(praefix, lader):
        if profil.version == version.strip():
            return profil
    return lader(REW_PROFIL)
