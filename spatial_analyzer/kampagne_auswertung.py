"""Gefuehrte Messkampagne, Stufe 3: Auswertung (beschreibend, ohne Korrekturvorschlag).

Regeln (Absprache 13.12.2026, siehe docs/SPECIFICATION.md 3.H):
- Mehrere Positionen: zuerst die Streuung je Frequenzbereich. Ein Pegelmittel ist nur dort eine
  Grundlage, wo die Positionen uebereinstimmen; nie ein Mittel mit Phase ueber Positionen.
- Alle Messungen an derselben Stelle (Funktionstest ohne Messmikrofon): Wiederholbarkeit statt Streuung.
- Daten: Frequenzgang je Messung ohne Abrufparameter (Profil `fr_abruf_ohne_parameter`), Raster,
  Glaettung und IR-Fenster je Messung stehen im Bericht. REW-Mittelwerte werden nicht benutzt.
- Klang wird relativ verglichen: jede Kurve auf ihren Pegel 500 Hz-2 kHz bezogen; der
  Gesamtpegel-Unterschied steht getrennt. Die Grenzen 3/6 dB sind Arbeitshypothesen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .rew_client import decode_frequency_response, require_spl
from .rew_workspace import RewWorkspace

BEREICHE = (
    ("Tiefbass", 20.0, 60.0), ("Bass", 60.0, 200.0), ("Grundton", 200.0, 800.0),
    ("Mitten", 800.0, 3000.0), ("Höhen", 3000.0, 10000.0), ("Brillanz", 10000.0, 20000.0),
)
BEZUG_HZ = (500.0, 2000.0)
GRENZE_GLEICH_DB = 3.0  # Arbeitshypothese
GRENZE_ORTSABH_DB = 6.0  # Arbeitshypothese


@dataclass
class Auswertung:
    art: str  # "positionen" | "wiederholbarkeit"
    beurteilbar: bool
    grund: str = ""
    bereiche: list[dict[str, Any]] = field(default_factory=list)
    gesamtpegel_unterschied_db: float | None = None
    datengrundlage: list[dict[str, Any]] = field(default_factory=list)


def bandpegel(f: np.ndarray, spl: np.ndarray, lo: float, hi: float) -> float:
    """Energetischer Mittelwert der Kurve im Bereich [lo, hi)."""
    m = (f >= lo) & (f < hi)
    if not m.any():
        return float("nan")
    return float(10.0 * np.log10(np.mean(10.0 ** (spl[m] / 10.0))))


def lies_kurven(ws: RewWorkspace, uuids: list[str], positionen: list[str] | None = None) -> list[dict[str, Any]]:
    """`positionen`: Messplan-Position je UUID (z. B. "Pos2"), wie sie dem Menschen angesagt wurde.
    Sie ist die Positionsidentitaet fuer den Vorher/Nachher-Vergleich (#251); ob das Mikrofon
    physisch dort stand, kann die Software nicht pruefen."""
    if positionen is not None and len(positionen) != len(uuids):
        raise ValueError("positionen und uuids muessen gleich lang sein")
    ws._erlaube("fr_abruf_ohne_parameter")
    kurven = []
    for i, u in enumerate(uuids):
        roh = ws._t("GET", f"/measurements/{u}/frequency-response", None)
        fr = decode_frequency_response(roh)
        titel = ws.kampagne.get(u, u)
        require_spl(fr, titel)
        kurven.append({"uuid": u, "titel": titel,
                       **({"position": positionen[i]} if positionen is not None else {}),
                       "f": fr["freq_hz"], "spl": fr["spl_db"],
                       "glaettung": fr["smoothing"], "freqStep": (roh or {}).get("freqStep"),
                       "ppo": (roh or {}).get("ppo"), "startFreq": (roh or {}).get("startFreq"),
                       "ir_fenster": ws._lies(f"/measurements/{u}/ir-windows")})
    return kurven


def urteil(streuung: float, art: str) -> str:
    if not np.isfinite(streuung):
        return "keine Daten"
    if streuung <= GRENZE_GLEICH_DB:
        return "stimmt überein" if art == "positionen" else "wiederholbar"
    if streuung <= GRENZE_ORTSABH_DB:
        return "teils abweichend" if art == "positionen" else "schwankt"
    return "ortsabhängig" if art == "positionen" else "schwankt stark"


def auswerten(kurven: list[dict[str, Any]], gleiche_stelle: bool) -> Auswertung:
    art = "wiederholbarkeit" if gleiche_stelle else "positionen"
    erg = Auswertung(art, False, datengrundlage=[
        {k: v for k, v in k_.items() if k not in ("f", "spl")} for k_ in kurven])
    if len(kurven) < 2:
        erg.grund = "Weniger als zwei gute Messungen - nichts zu vergleichen."
        return erg
    f0 = kurven[0]["f"]
    if any(k["f"].shape != f0.shape or not np.array_equal(k["f"], f0) for k in kurven[1:]):
        erg.grund = "Die Messungen haben verschiedene Frequenzraster - nicht vergleichbar."
        return erg
    bezug = [bandpegel(k["f"], k["spl"], *BEZUG_HZ) for k in kurven]
    erg.gesamtpegel_unterschied_db = float(np.max(bezug) - np.min(bezug))
    for name, lo, hi in BEREICHE:
        rel = [bandpegel(k["f"], k["spl"], lo, hi) - b for k, b in zip(kurven, bezug)]
        s = float(np.max(rel) - np.min(rel)) if all(np.isfinite(rel)) else float("nan")
        erg.bereiche.append({"bereich": name, "von_hz": lo, "bis_hz": hi, "streuung_db": s,
                             "urteil": urteil(s, art), "relativpegel_db": rel})
    erg.beurteilbar = True
    return erg


def seite(a: Auswertung) -> list[str]:
    titel = ("AUSWERTUNG - Wiederholbarkeit (alle an derselben Stelle)" if a.art == "wiederholbarkeit"
             else "AUSWERTUNG - Streuung zwischen den Positionen")
    if not a.beurteilbar:
        return [titel, f"   {a.grund}"]
    zeilen = [titel, f"   {'Bereich':<10}{'Hz':>12}{'Streuung':>10}   Urteil"]
    for b in a.bereiche:
        hz = f"{b['von_hz']:g}-{b['bis_hz']:g}"
        s = "-" if not np.isfinite(b["streuung_db"]) else f"{b['streuung_db']:.1f} dB"
        zeilen.append(f"   {b['bereich']:<10}{hz:>12}{s:>10}   {b['urteil']}")
    zeilen.append(f"   Gesamtpegel-Unterschied: {a.gesamtpegel_unterschied_db:.1f} dB")
    zeilen.append(f"   Grenzen {GRENZE_GLEICH_DB:g}/{GRENZE_ORTSABH_DB:g} dB sind Arbeitswerte; keine Korrekturvorschläge.")
    return zeilen


def als_json(a: Auswertung) -> dict[str, Any]:
    def rein(x: Any) -> Any:
        if isinstance(x, float) and not np.isfinite(x):
            return None
        if isinstance(x, (np.floating,)):
            return rein(float(x))
        if isinstance(x, list):
            return [rein(v) for v in x]
        if isinstance(x, dict):
            return {k: rein(v) for k, v in x.items()}
        return x
    return rein({"art": a.art, "beurteilbar": a.beurteilbar, "grund": a.grund, "bezug_hz": list(BEZUG_HZ),
                 "bereiche": a.bereiche,
                 "gesamtpegel_unterschied_db": a.gesamtpegel_unterschied_db, "datengrundlage": a.datengrundlage})
