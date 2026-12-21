"""Gemeinsame, rein lesende Bewertung von Messkampagne und geführter Sitzung.

Siehe docs/SPECIFICATION.md, Startprüfung der geführten Sitzung (#278).
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# Nur eine Einheiten-/Tippfehlerpruefung fuer Raumakustik in Luft:
# Schalldruck in der Groessenordnung des Atmosphaerendrucks ist hier unplausibel.
# Keine Aussage ueber eine sichere Exposition oder die Belastbarkeit des Geraets.
_REFERENZ_ATMOSPHAERE_DB_SPL = 20 * math.log10(101325 / 20e-6)
SCHUTZ_PFAD = "/measure/protection-options"
SCHUTZ_FLAGS = ("splLimitAbort", "clippingAbort", "warnForLowLevels", "warnForHighDistortion", "warnForLowSNR")


class SchutzFehler(ValueError):
    """Keine Startanweisung ohne passenden Pegelschutz."""


def _schutzpunkt(schutz_db: int, messgrenze_db: int) -> Pruefpunkt:
    # REW 5.40 b154: dBSPLLimit ist int32. Die Messgrenze stammt aus dem
    # dokumentierten Eingangsbereich der Kette, nicht aus REWs Schutz-Sollwert.
    if not (type(schutz_db) is int and type(messgrenze_db) is int
            and 0 < schutz_db < messgrenze_db < _REFERENZ_ATMOSPHAERE_DB_SPL):
        raise SchutzFehler("Pegelplan unplausibel. Einheit und Messbereich pruefen. Die positive Schutzgrenze muss unter der belegten Messgrenze liegen (ganze dB SPL).")

    def stimmt(v: Any) -> bool:
        return (isinstance(v, dict) and type(v.get("dBSPLLimit")) is int
                and v["dBSPLLimit"] == schutz_db and all(v.get(k) is True for k in SCHUTZ_FLAGS))

    def beschreibe(v: Any) -> str:
        if not isinstance(v, dict):
            return "Schutzeinstellungen nicht lesbar"
        fehlt = ", ".join(k for k in SCHUTZ_FLAGS if v.get(k) is not True)
        return f"Grenze {v.get('dBSPLLimit')} dB; aus oder unklar: {fehlt or 'nichts'}"

    return Pruefpunkt(
        f"Lautstaerke-Schutz {schutz_db} dB", SCHUTZ_PFAD, stimmt,
        "Im Messen-Fenster > Schutz: SPL-Abbruch, Clipping-Abbruch und Warnungen bei zu leisem Signal, "
        f"hoher Verzerrung und geringem Rauschabstand aktivieren. Messplan: {schutz_db} dB SPL. "
        "Bei niedrigerer Schutzgrenze zuerst den Messplan pruefen. Schutz nicht automatisch anheben.",
        beschreibe=beschreibe,
    )


@dataclass(frozen=True)
class Pruefpunkt:
    name: str
    pfad: str
    pruefe: Callable[[Any], bool]
    anweisung: str
    soll_wert: Any = None
    funktion: str | None = None
    methode: str = "POST"
    hinweis_wenn_ok: str | None = None
    beschreibe: Callable[[Any], str] = repr  # Ist-Zustand in Worten fuer den Menschen

    def auswerten(self, ist: Any) -> Ergebnis:
        if self.pruefe(ist):
            return Ergebnis(self.name, "ok", ist, self.hinweis_wenn_ok or "")
        return Ergebnis(self.name, "offen", ist, self.anweisung)


@dataclass
class Ergebnis:
    name: str
    status: str  # ok | gesetzt | handgriff_ok | offen
    ist: Any = None
    meldung: str = ""
