"""Gefuehrte Messkampagne, Stufe 4: Vorher/Nachher-Vergleich zweier Kampagnen (Wirkungskontrolle).

Regeln (Entscheidung Projektleitung 14.12.2026, siehe docs/SPECIFICATION.md 3.H):
- Verglichen werden zwei gespeicherte Kampagnenberichte (Stufe 3), nur lesend; REW wird nicht gebraucht.
- Erst die Datengrundlage: beide beurteilbar, gleiche Art, gleiche Kalibrierdatei, gleiches Raster,
  gleiche Glaettung, gleiche IR-Fenster, gleiche Geraete (soweit im Bericht). Sonst kein Vergleich.
- Je Frequenzbereich: Aenderung = Mittel der Relativpegel nachher minus vorher. Belegt ist sie nur,
  wenn sie groesser ist als die Streuung beider Kampagnen in diesem Bereich und als die
  Mindestschwelle (1 dB, Arbeitshypothese). Sonst: "keine belegte Aenderung".
- Aufbau-Streuung: Die Streuung innerhalb einer Kampagne (Sweeps direkt nacheinander) erfasst nicht,
  wie stark ein neuer Aufbau allein streut (Beleg 14.12.2026: zwei JBL-Funktionstests ohne bewusste
  Aenderung, Bass -2,2 dB). Ein Nullvergleich (zwei Kampagnen ohne Aenderung, neu aufgebaut) hebt die
  Schwelle je Bereich auf dessen Betrag. Ohne Nullvergleich ist jedes Urteil VORLAEUFIG.
- Bezug 500 Hz-2 kHz wie in Stufe 3: Aenderungen dort und des Gesamtpegels sind nicht Teil des Vergleichs.
- Beschreibend, ohne Bewertung "besser/schlechter" und ohne Korrekturvorschlag.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .kampagne_auswertung import BEZUG_HZ
from .messkampagne import standard_berichtordner

MINDEST_AENDERUNG_DB = 1.0  # Arbeitshypothese
_GRUNDLAGE_FELDER = ("glaettung", "freqStep", "ppo", "startFreq")
_FENSTER_FELDER = ("leftWindowType", "rightWindowType", "leftWindowWidthms", "rightWindowWidthms",
                   "addFDW", "addMTW")


@dataclass
class Vergleich:
    vorher: str
    nachher: str
    vergleichbar: bool
    gruende: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    bereiche: list[dict[str, Any]] = field(default_factory=list)
    nullvergleich: str | None = None  # "A -> B" der Kampagnen ohne Aenderung, sonst vorlaeufig


def lies_bericht(pfad: str | Path) -> dict[str, Any]:
    with open(pfad, encoding="utf-8") as fh:
        return json.load(fh)


def letzte_berichte(ordner: Path | None = None, anzahl: int = 2) -> list[Path]:
    """Die neuesten Berichte, aelteste zuerst (Lauf-Kennung im Namen ist zeitlich sortierbar)."""
    if ordner is None:
        ordner = standard_berichtordner()
    return sorted(ordner.glob("kampagne_*.json"))[-anzahl:]


def _strukturfehler(aw: dict[str, Any]) -> str | None:
    """Befund Astra 19.12.: Eine nicht auswertbare Datengrundlage (keine Liste, leer, Eintraege ohne
    dict, ir_fenster kein dict) liess _grundlage mit AttributeError/TypeError abbrechen, bevor
    _positionen sperren konnte. Deshalb vor allen Auswertungen pruefen; None = Struktur in Ordnung."""
    dg = aw.get("datengrundlage")
    if not isinstance(dg, list) or not dg:
        return "keine Datengrundlage"
    if not all(isinstance(d, dict) for d in dg):
        return "Eintraege der Datengrundlage sind keine Messungsangaben"
    # Befund Astra 19.12. (2): "or {}" machte aus False/[]/None/0/"" ein leeres Fenster; zwei
    # ungueltige Berichte galten dann als gleich gefenstert. Rohwert muss ein dict mit allen
    # Vergleichsfeldern sein (alle echten Berichte seit #206 fuehren sie).
    for d in dg:
        fenster = d.get("ir_fenster")
        if not isinstance(fenster, dict):
            return "IR-Fenster fehlt oder ist nicht lesbar"
        for feld in _FENSTER_FELDER:
            wert = fenster.get(feld)
            if feld.endswith("Type"):
                ok = isinstance(wert, str) and bool(wert.strip())
            elif feld.endswith("Widthms"):
                try:
                    ok = isinstance(wert, (int, float)) and not isinstance(wert, bool) and math.isfinite(wert)
                except OverflowError:
                    ok = False
            else:  # addFDW, addMTW
                ok = isinstance(wert, bool)
            if not ok:
                return f"IR-Fenster: {feld} fehlt oder ist ungueltig"
    return None


def _grundlage(bericht: dict[str, Any]) -> set[str]:
    aus = bericht.get("auswertung") or {}
    werte = set()
    for d in aus.get("datengrundlage", []):
        fenster = d["ir_fenster"]  # von _strukturfehler als vollstaendiges dict geprueft
        werte.add(json.dumps({**{k: d.get(k) for k in _GRUNDLAGE_FELDER},
                              **{k: fenster.get(k) for k in _FENSTER_FELDER}}, sort_keys=True))
    return werte


_POS_IM_TITEL = re.compile(r"\]\s*(Pos\d+)\b")


def _positionen(aw: dict[str, Any]) -> tuple[list[str] | None, str]:
    """Messplan-Positionen der guten Messungen (#251). Gleiche Anzahl reicht nicht: Faellt in einer
    Kampagne Pos2, in der anderen Pos3 aus, waeren sonst verschiedene Orte verglichen worden.
    Berichte vor 18.12.2026 fuehren kein Feld "position"; dann aus dem REW-Titel
    "[SPATIAL ...] PosN ..." (von messkampagne vergeben). Doppelte oder fehlende -> None.
    Befund Astra 19.12.: Leere oder gemischte Grundlage (einige Eintraege mit "position", andere
    ohne) wird gesperrt; der Titel gilt nur fuer vollstaendig alte Berichte ganz ohne Feld."""
    dg = aw.get("datengrundlage", [])
    if not isinstance(dg, list) or not dg or not all(isinstance(d, dict) for d in dg):
        return None, "Keine auswertbare Datengrundlage."
    mit_feld = sum("position" in d for d in dg)
    if mit_feld == len(dg):
        pos, hinweis = [d.get("position") for d in dg], ""
    elif mit_feld == 0:
        pos = [(m.group(1) if (m := _POS_IM_TITEL.search(str(d.get("titel", "")))) else None) for d in dg]
        hinweis = "Position bei aelteren Berichten aus dem REW-Titel gelesen."
    else:
        return None, "Datengrundlage gemischt: Position nur bei einem Teil der Messungen angegeben."
    gueltig = [p for p in pos if isinstance(p, str) and p]
    if len(gueltig) != len(pos) or len(set(gueltig)) != len(gueltig):
        return None, hinweis
    return gueltig, hinweis


def _bereichsraster(aw: dict[str, Any]) -> tuple[Any, ...]:
    """Bereiche mit Grenzen plus Bezugsband; Berichte vor 14.12.2026 fuehren kein Bezugsband
    (Stufe 3 hatte seit Beginn nur 500 Hz-2 kHz), dafuer gilt BEZUG_HZ."""
    return (tuple((x.get("bereich"), x.get("von_hz"), x.get("bis_hz")) for x in aw.get("bereiche", [])),
            tuple(aw.get("bezug_hz") or BEZUG_HZ))


def _mittel(werte: list[Any]) -> float:
    zahlen = [float(w) for w in werte if w is not None and math.isfinite(float(w))]
    return sum(zahlen) / len(zahlen) if zahlen and len(zahlen) == len(werte) else float("nan")


def pruefe_vergleichbarkeit(a: dict[str, Any], b: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(Gruende gegen den Vergleich, Hinweise). Leere Gruende = vergleichbar."""
    gruende: list[str] = []
    hinweise: list[str] = []
    aa, ab = a.get("auswertung") or {}, b.get("auswertung") or {}
    for name, aw in (("vorher", aa), ("nachher", ab)):
        if not aw.get("beurteilbar"):
            gruende.append(f"Kampagne {name} hat keine beurteilbare Auswertung"
                           + (f": {aw.get('grund')}" if aw.get("grund") else "."))
    if gruende:
        return gruende, hinweise
    for name, aw in (("vorher", aa), ("nachher", ab)):
        if (fehler := _strukturfehler(aw)) is not None:
            gruende.append(f"Kampagne {name}: Datengrundlage nicht auswertbar ({fehler}).")
    if gruende:
        return gruende, hinweise
    if aa.get("art") != ab.get("art"):
        gruende.append(f"Verschiedene Art: {aa.get('art')} gegen {ab.get('art')}.")
    if _bereichsraster(aa) != _bereichsraster(ab):
        gruende.append("Frequenzbereiche oder Bezugsband unterscheiden sich - Auswertungen verschieden definiert.")
    if a.get("kalibrierdatei") != b.get("kalibrierdatei"):
        gruende.append("Verschiedene Kalibrierdatei - Mikrofon oder Kalibrierung gewechselt.")
    ga, gb = _grundlage(a), _grundlage(b)
    if len(ga) != 1 or len(gb) != 1:
        gruende.append("Innerhalb einer Kampagne unterscheiden sich Raster, Glättung oder IR-Fenster.")
    elif ga != gb:
        gruende.append("Raster, Glättung oder IR-Fenster unterscheiden sich zwischen den Kampagnen.")
    if aa.get("art") == "positionen":
        pa, ha = _positionen(aa)
        pb, hb = _positionen(ab)
        hinweise += sorted({h for h in (ha, hb) if h})
        if pa is None or pb is None:
            gruende.append("Messplan-Position nicht fuer jede gute Messung belegt - Zuordnung ungeprueft.")
        elif len(pa) != len(pb):
            gruende.append(f"Verschieden viele gute Positionen ({len(pa)} gegen {len(pb)}).")
        elif sorted(pa) != sorted(pb):
            gruende.append(f"Verschiedene Positionen: {', '.join(sorted(pa))} gegen {', '.join(sorted(pb))}.")
    gera, gerb = a.get("geraete"), b.get("geraete")
    if gera is None or gerb is None:
        hinweise.append("Geräte stehen nicht in beiden Berichten - Gleichheit nicht geprüft.")
    elif gera != gerb:
        gruende.append(f"Verschiedene Geräte oder Einstellungen: {gera} gegen {gerb}.")
    return gruende, hinweise


def _deltas(a: dict[str, Any], b: dict[str, Any]) -> dict[str, float]:
    bb = {x["bereich"]: x for x in b["auswertung"]["bereiche"]}
    return {x["bereich"]: _mittel(bb[x["bereich"]]["relativpegel_db"]) - _mittel(x["relativpegel_db"])
            for x in a["auswertung"]["bereiche"] if x["bereich"] in bb}


def vergleiche(a: dict[str, Any], b: dict[str, Any], name_a: str = "vorher", name_b: str = "nachher",
               null: tuple[dict[str, Any], dict[str, Any], str] | None = None) -> Vergleich:
    """Vergleicht Kampagne a (vorher) mit b (nachher); `null` = (A, B, Name) zweier Kampagnen ohne Aenderung."""
    gruende, hinweise = pruefe_vergleichbarkeit(a, b)
    erg = Vergleich(name_a, name_b, not gruende, gruende, hinweise)
    null_delta: dict[str, float] = {}
    if null is not None:
        ng, _ = pruefe_vergleichbarkeit(null[0], null[1])
        ng += [f"Nullvergleich passt nicht zum Vergleich: {g}" for g in pruefe_vergleichbarkeit(null[0], a)[0]]
        if ng:
            erg.gruende += [f"Nullvergleich unbrauchbar: {g}" for g in ng]
            erg.vergleichbar = False
        else:
            null_delta = _deltas(null[0], null[1])
            erg.nullvergleich = null[2]
    if not erg.vergleichbar:
        return erg
    bb = {x["bereich"]: x for x in b["auswertung"]["bereiche"]}
    for ba in a["auswertung"]["bereiche"]:
        bn = bb[ba["bereich"]]  # gleiche Bereiche geprueft
        delta = _mittel(bn["relativpegel_db"]) - _mittel(ba["relativpegel_db"])
        sa, sb = ba.get("streuung_db"), bn.get("streuung_db")
        nd = abs(null_delta.get(ba["bereich"], float("nan"))) if erg.nullvergleich else 0.0
        if not math.isfinite(delta) or sa is None or sb is None or not math.isfinite(nd):
            schwelle, urteil = float("nan"), "keine Daten"  # auch: Nullvergleich ohne Wert (fail-closed)
        else:
            schwelle = max(float(sa), float(sb), MINDEST_AENDERUNG_DB, nd)
            if abs(delta) <= schwelle:
                urteil = "keine belegte Änderung"
            else:
                urteil = "lauter" if delta > 0 else "leiser"
        erg.bereiche.append({"bereich": ba["bereich"], "von_hz": ba["von_hz"], "bis_hz": ba["bis_hz"],
                             "aenderung_db": delta, "schwelle_db": schwelle, "urteil": urteil})
    return erg


def seite(v: Vergleich) -> list[str]:
    zeilen = ["VERGLEICH vorher/nachher (Wirkungskontrolle)" + ("" if v.nullvergleich or not v.vergleichbar
                                                              else " - VORLÄUFIG, ohne Nullvergleich"),
              f"   vorher:  {v.vorher}", f"   nachher: {v.nachher}"]
    if v.nullvergleich:
        zeilen.append(f"   Nullvergleich (ohne Änderung): {v.nullvergleich}")
    if not v.vergleichbar:
        zeilen.append("   NICHT vergleichbar:")
        zeilen += [f"   - {g}" for g in v.gruende]
        return zeilen
    zeilen.append(f"   {'Bereich':<10}{'Hz':>12}{'Änderung':>10}{'Schwelle':>10}   Urteil")
    for b in v.bereiche:
        hz = f"{b['von_hz']:g}-{b['bis_hz']:g}"
        d = "-" if not math.isfinite(b["aenderung_db"]) else f"{b['aenderung_db']:+.1f} dB"
        s = "-" if not math.isfinite(b["schwelle_db"]) else f"{b['schwelle_db']:.1f} dB"
        zeilen.append(f"   {b['bereich']:<10}{hz:>12}{d:>10}{s:>10}   {b['urteil']}")
    zeilen.append(f"   Bezug {BEZUG_HZ[0]:g}-{BEZUG_HZ[1]:g} Hz: Gesamtpegel und Änderungen dort sind nicht enthalten.")
    zeilen.append(f"   Belegt nur über der Streuung beider Kampagnen (mind. {MINDEST_AENDERUNG_DB:g} dB, Arbeitswert);"
                  " keine Wertung, keine Korrekturvorschläge.")
    if not v.nullvergleich:
        zeilen.append("   Ohne Nullvergleich ist unbekannt, wie stark ein neuer Aufbau allein streut;"
                      " 'lauter'/'leiser' kann dann Aufbau-Streuung sein.")
    zeilen += [f"   Hinweis: {h}" for h in v.hinweise]
    return zeilen


def als_json(v: Vergleich) -> dict[str, Any]:
    def rein(x: Any) -> Any:
        if isinstance(x, float) and not math.isfinite(x):
            return None
        if isinstance(x, list):
            return [rein(e) for e in x]
        if isinstance(x, dict):
            return {k: rein(e) for k, e in x.items()}
        return x
    return rein({"vorher": v.vorher, "nachher": v.nachher, "vergleichbar": v.vergleichbar,
                 "nullvergleich": v.nullvergleich, "gruende": v.gruende, "hinweise": v.hinweise,
                 "bereiche": v.bereiche})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Vorher/Nachher-Vergleich zweier Kampagnenberichte")
    ap.add_argument("vorher", nargs="?", help="Bericht vorher (Standard: vorletzter im Kampagnenordner)")
    ap.add_argument("nachher", nargs="?", help="Bericht nachher (Standard: letzter im Kampagnenordner)")
    ap.add_argument("--ordner", type=Path, default=standard_berichtordner(),
                    help="Kampagnenberichte (Standard: ~/Desktop/HiFi-Projekt/Spatial-Kampagnen)")
    ap.add_argument("--null", nargs=2, metavar=("A", "B"),
                    help="Nullvergleich: zwei Berichte ohne Änderung (neu aufgebaut) als Aufbau-Streuung")
    a = ap.parse_args(argv)
    if a.vorher and a.nachher:
        pfade = [Path(a.vorher), Path(a.nachher)]
    elif a.vorher or a.nachher:
        ap.error("entweder beide Berichte angeben oder keinen")
    else:
        pfade = letzte_berichte(a.ordner)
        if len(pfade) < 2:
            print(f"FEHLER Im Ordner {a.ordner} liegen weniger als zwei Kampagnenberichte.")
            return 2
    null = None
    if a.null:
        n0, n1 = Path(a.null[0]), Path(a.null[1])
        null = (lies_bericht(n0), lies_bericht(n1), f"{n0.name} -> {n1.name}")
    v = vergleiche(lies_bericht(pfade[0]), lies_bericht(pfade[1]), pfade[0].name, pfade[1].name, null)
    print("\n".join(seite(v)))
    return 0 if v.vergleichbar else 2


if __name__ == "__main__":
    raise SystemExit(main())
