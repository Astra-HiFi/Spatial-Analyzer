"""Vorab-Check-Auswertung vor Block 1/2 (raum_akustik.md 16.3, Kriterium Rev. 33).

Nur lesend: holt die Vorab-Check-Messungen per Namensmuster ueber die
REW-API (GET) und rechnet die Kriterien aus 16.3. Die Entscheidung trifft der
Nutzer; das Skript schlaegt nur vor. Zugriff auf REW nur per GET
(docs/SPECIFICATION.md Abschnitt 2, wie guided_session).

Namensschema (Startanleitung 5a):
- a) Phasenkorrektur:  VC_PK_EIN_1..3, VC_PK_AUS_1..3  (P01, Startkombination HP 90/LP 80/135 Grad)
- b) Stufe 1 (P01):    VC_S1_HP<80|90>_LP<60|80|BYP>_<090|135|180>
- b) Stufe 2:          VC_S2_HP.._LP.._<phase>_<P01|P04>
- Kontrollcheck vor Block 3 (P01): KC_HP.._LP.._<phase>

Kriterium seit Rev. 33 (Fable-Review 4, B4/B5): **Taltiefe D** statt Std.
Fuer jede Frequenz f in 60-140 Hz der 1/6-Oktav-geglaetteten Kurve c:
D(f) = min(max c in [f/sqrt2, f], max c in [f, f*sqrt2]) - c(f); D = Maximum ueber
f. Bewertet nur Einbrueche (Neigung, Pegelstufe, Ueberhoehung -> 0), weil ein
Cut-only-EQ Ueberhoehungen korrigieren kann, Einbrueche nicht.
- Phasenkorrektur: Ist-Stand EIN bleibt, ausser D_AUS < D_EIN - max(1,0 dB; 2x
  Wiederholstreuung).
- Trennfrequenz: kleinstes D (Mittel P01/P04); Gleichstand innerhalb
  +-max(0,5 dB; 2x P01-Wiederholdifferenz) -> kleinere Std -> hoeherer KEF-HP.
  Die Max-Min-Nebenbedingung entfaellt.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from typing import Any, Callable, Sequence

import numpy as np

from .rew_client import require_spl

EVAL_BAND_HZ = (60.0, 140.0)
FLANK_OCT = 0.5
POINTS_PER_OCTAVE = 48
SMOOTH_HALF_OCT = 1.0 / 12.0
PK_MIN_ADVANTAGE_DB = 1.0
TIE_MIN_DB = 0.5

ASSUMPTIONS: tuple[str, ...] = (
    "Gitter 48 Punkte/Oktave; 1/6-Oktav-Glaettung als Leistungsmittel ueber +-1/12 Oktave.",
    "Taltiefe D: Flanken +-1/2 Oktave, Kurve dafuer 42-198 Hz; D = Maximum ueber 60-140 Hz.",
    "Wiederholstreuung (Phasenkorrektur) = groesste Spanne von D innerhalb EIN bzw. AUS.",
    "P01-Wiederholdifferenz = groesste |D(Stufe 2, P01) - D(Stufe 1)| ueber alle in beiden "
    "gemessenen Kombinationen (konservativ).",
    "Stufe 1: sechs Grundkombinationen und zwei Phasenvarianten am besten Paar.",
    "Std-Vergleich im Gleichstand ohne Toleranz; der hoehere HP entscheidet nur bei gleicher Std.",
)

_COMBO = r"HP(?P<hp>\d+)_LP(?P<lp>\d+|BYP)_(?P<phase>\d{2,3})"
RE_PK = re.compile(r"^VC_PK_(?P<state>EIN|AUS)_(?P<rep>\d+)$", re.IGNORECASE)
RE_S1 = re.compile(rf"^VC_S1_{_COMBO}$", re.IGNORECASE)
RE_S2 = re.compile(rf"^VC_S2_{_COMBO}_(?P<pos>P01|P04)$", re.IGNORECASE)
RE_KC = re.compile(rf"^KC_{_COMBO}$", re.IGNORECASE)


class VorabCheckError(ValueError):
    """Eingabe erlaubt keine Auswertung."""


@dataclass(frozen=True)
class Combo:
    hp: int
    lp: str
    phase: int

    @property
    def label(self) -> str:
        return f"KEF HP {self.hp} / Saxx LP {self.lp} / {self.phase} Grad"


def _combo(match: re.Match[str]) -> Combo:
    return Combo(int(match["hp"]), match["lp"].upper(), int(match["phase"]))


def anchored_grid(band: tuple[float, float]) -> np.ndarray:
    """Log. Gitter (48/Okt.), verankert bei 60 Hz, mit den Bandgrenzen 60/140 Hz
    als exakten Punkten (Review PR #70: sonst wurde nur 60,8-138,1 Hz bewertet)."""
    lo, hi = band
    k = np.arange(int(np.floor(np.log2(lo / EVAL_BAND_HZ[0]) * POINTS_PER_OCTAVE)),
                  int(np.ceil(np.log2(hi / EVAL_BAND_HZ[0]) * POINTS_PER_OCTAVE)) + 1)
    grid = EVAL_BAND_HZ[0] * 2 ** (k / POINTS_PER_OCTAVE)
    grid = grid[(grid >= lo * (1 - 1e-12)) & (grid <= hi * (1 + 1e-12))]
    extra = [g for g in (lo, hi, *EVAL_BAND_HZ) if lo - 1e-9 <= g <= hi + 1e-9]
    return np.unique(np.round(np.concatenate([grid, extra]), 9))


def smoothed_curve(freq_hz: Sequence[float], spl_db: Sequence[float], band: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
    """(Gitter, 1/6-Oktav-geglaetteter Pegel in dB) auf einem log. Gitter im Band."""
    f = np.asarray(freq_hz, dtype=np.float64)
    spl = np.asarray(spl_db, dtype=np.float64)
    if f.shape != spl.shape or f.size < 2:
        raise VorabCheckError("Frequenz und Pegel passen nicht zusammen")
    ok = np.isfinite(f) & np.isfinite(spl) & (f > 0)
    f, spl = f[ok], spl[ok]
    if f.size < 2:
        raise VorabCheckError("zu wenige gueltige Messpunkte")
    order = np.argsort(f)
    f, spl = f[order], spl[order]
    lo, hi = band
    if f[0] > lo * 2 ** -SMOOTH_HALF_OCT or f[-1] < hi * 2 ** SMOOTH_HALF_OCT:
        raise VorabCheckError(f"Messung deckt {lo:g}-{hi:g} Hz samt Glaettungsrand nicht ab")
    grid = anchored_grid(band)
    power = 10 ** (spl / 10)
    out = np.empty(grid.size)
    for i, fc in enumerate(grid):
        sel = (f >= fc * 2 ** -SMOOTH_HALF_OCT) & (f <= fc * 2 ** SMOOTH_HALF_OCT)
        if not sel.any():
            raise VorabCheckError(f"keine Messpunkte um {fc:.1f} Hz")
        out[i] = 10 * np.log10(np.mean(power[sel]))
    return grid, out


def smoothed_band(freq_hz, spl_db, band: tuple[float, float]) -> np.ndarray:
    return smoothed_curve(freq_hz, spl_db, band)[1]


@dataclass(frozen=True)
class Metrics:
    valley_db: float  # Taltiefe D (Hauptkriterium)
    std_db: float  # Std 60-140 Hz (nur Gleichstandsregel)
    valley_hz: float  # Frequenz des tiefsten Tals


def metrics(freq_hz, spl_db) -> Metrics:
    """Taltiefe D und Std im Band 60-140 Hz (1/6-Oktav-Kurve)."""
    lo, hi = EVAL_BAND_HZ
    wide = (lo * 2 ** -FLANK_OCT, hi * 2 ** FLANK_OCT)
    grid, curve = smoothed_curve(freq_hz, spl_db, wide)
    best, best_f = 0.0, float("nan")
    for i, fc in enumerate(grid):
        if fc < lo - 1e-9 or fc > hi + 1e-9:
            continue
        left = curve[(grid >= fc * 2 ** -FLANK_OCT - 1e-9) & (grid <= fc + 1e-9)]
        right = curve[(grid >= fc - 1e-9) & (grid <= fc * 2 ** FLANK_OCT + 1e-9)]
        depth = min(left.max(), right.max()) - curve[i]
        if depth > best:
            best, best_f = float(depth), float(fc)
    band = curve[(grid >= lo - 1e-9) & (grid <= hi + 1e-9)]
    return Metrics(best, float(np.std(band)), best_f)


@dataclass
class PkResult:
    d_ein: float
    d_aus: float
    spread_db: float
    choose_ein: bool
    text: str


def evaluate_phase_correction(ein: list[float], aus: list[float]) -> PkResult:
    """16.3 a) Rev. 33: Taltiefe je Zustand (Startkombination); Ist-Stand EIN bleibt,
    ausser AUS ist um mehr als max(1,0 dB; 2x Wiederholstreuung) besser."""
    if len(ein) < 2 or len(aus) < 2:
        raise VorabCheckError("Phasenkorrektur: je Zustand mindestens 2 Wiederholungen noetig (Plan: 3)")
    d_ein, d_aus = float(np.mean(ein)), float(np.mean(aus))
    spread = max(max(ein) - min(ein), max(aus) - min(aus))
    margin = max(PK_MIN_ADVANTAGE_DB, 2 * spread)
    switch_to_aus = d_aus < d_ein - margin
    text = (
        f"Taltiefe EIN {d_ein:.2f} dB, AUS {d_aus:.2f} dB, Wiederholstreuung {spread:.2f} dB, "
        f"noetiger Vorteil fuer AUS {margin:.2f} dB -> Vorschlag: Phasenkorrektur "
        f"{'AUS' if switch_to_aus else 'EIN (Ist-Stand)'}"
    )
    return PkResult(d_ein, d_aus, spread, not switch_to_aus, text)


@dataclass
class Candidate:
    combo: Combo
    valley_db: float
    std_db: float
    detail: str = ""


def rank_stage1(results: dict[Combo, Metrics]) -> list[Candidate]:
    """Stufe 1/Kontrollcheck: nach Taltiefe an P01 sortiert (kleinste zuerst)."""
    cands = [
        Candidate(c, m.valley_db, m.std_db, f"Tal bei {m.valley_hz:.0f} Hz" if m.valley_db > 0 else "kein Tal")
        for c, m in results.items()
    ]
    return sorted(cands, key=lambda c: (c.valley_db, c.std_db, -c.combo.hp))


def choose_stage2(
    p01: dict[Combo, Metrics], p04: dict[Combo, Metrics], repeat_diff_db: float = 0.0
) -> tuple[list[Candidate], Candidate, str]:
    """Stufe 2: kleinste mittlere Taltiefe; Gleichstand -> kleinere Std -> hoeherer HP."""
    both = sorted(set(p01) & set(p04), key=lambda c: (c.hp, c.lp, c.phase))
    single = sorted(set(p01) ^ set(p04), key=lambda c: (c.hp, c.lp, c.phase))
    if not both:
        raise VorabCheckError("Stufe 2: noch keine Kombination an P01 UND P04 gemessen")
    cands = []
    for c in both:
        d = (p01[c].valley_db + p04[c].valley_db) / 2
        s = (p01[c].std_db + p04[c].std_db) / 2
        cands.append(Candidate(c, d, s, f"D P01 {p01[c].valley_db:.2f} / P04 {p04[c].valley_db:.2f}"))
    tie = max(TIE_MIN_DB, 2 * abs(repeat_diff_db))
    best_d = min(c.valley_db for c in cands)
    tied = [c for c in cands if c.valley_db <= best_d + tie + 1e-9]
    winner = sorted(tied, key=lambda c: (round(c.std_db, 6), -c.combo.hp))[0]
    # Gleichstandsregel 16.3: innerhalb des Gleichstands kleinere Std, bei gleicher Std hoeherer HP
    note = f"Gleichstand +-{tie:.2f} dB um D = {best_d:.2f} dB: {len(tied)} Kandidat(en)"
    if single:
        note += "; nur an einer Position gemessen (nicht gewertet): " + "; ".join(c.label for c in single)
    return sorted(cands, key=lambda c: c.valley_db), winner, note


def parsed_key(title: str) -> tuple | None:
    """Normalisierter Schluessel (gleiche Messung trotz 090/90, EIN_01/EIN_1)."""
    if m := RE_PK.match(title):
        return ("PK", m["state"].upper(), int(m["rep"]))
    if m := RE_S1.match(title):
        return ("S1", _combo(m))
    if m := RE_S2.match(title):
        return ("S2", _combo(m), m["pos"].upper())
    if m := RE_KC.match(title):
        return ("KC", _combo(m))
    return None


def _fetch(client: Any, print_fn: Callable[[str], None]) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Titel -> (freq, spl) aller Messungen, deren Titel zum Namensschema passt."""
    data: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    seen: dict[tuple, str] = {}
    for meta in client.list_measurements():
        title = (meta.title or "").strip()
        key = parsed_key(title)
        if key is None:
            if re.match(r"^(VC|KC)[\W_]", title, re.IGNORECASE):
                print_fn(f"WARNUNG: {title!r} passt nicht zum Namensschema und wird ignoriert - umbenennen")
            continue
        if key in seen:
            raise VorabCheckError(
                f"Messung doppelt in REW: {seen[key]!r} und {title!r} - eine davon umbenennen oder loeschen"
            )
        seen[key] = title
        fr = client.get_frequency_response(meta.uuid)
        require_spl(fr, title)
        data[title] = (np.asarray(fr["freq_hz"], float), np.asarray(fr["spl_db"], float))
    print_fn(f"{len(data)} Vorab-Check-Messungen gefunden.")
    return data


def evaluate(data: dict[str, tuple[np.ndarray, np.ndarray]], print_fn: Callable[[str], None] = print, *,
             pilot: bool = False) -> dict[str, Any]:
    """Wertet alle vorhandenen Teile aus und gibt Text aus. Rueckgabe fuer Tests."""
    result: dict[str, Any] = {}
    pk: dict[str, list[float]] = {"EIN": [], "AUS": []}
    s1: dict[Combo, Metrics] = {}
    s2: dict[str, dict[Combo, Metrics]] = {"P01": {}, "P04": {}}
    kc: dict[Combo, Metrics] = {}
    keys: set[tuple] = set()
    for title, (f, spl) in sorted(data.items()):
        key = parsed_key(title)
        if key is None:
            continue
        if key in keys:
            raise VorabCheckError(f"Messung doppelt: {title}")
        keys.add(key)
        if m := RE_PK.match(title):
            pk[m["state"].upper()].append(metrics(f, spl).valley_db)
        elif m := RE_S1.match(title):
            s1[_combo(m)] = metrics(f, spl)
        elif m := RE_S2.match(title):
            s2[m["pos"].upper()][_combo(m)] = metrics(f, spl)
        elif m := RE_KC.match(title):
            kc[_combo(m)] = metrics(f, spl)

    print_fn("== a) Phasenkorrektur (Taltiefe 60-140 Hz, Startkombination) ==")
    if pk["EIN"] or pk["AUS"]:
        try:
            if {k for k in keys if k[0] == "PK"} != {
                ("PK", state, i) for state in pk for i in (1, 2, 3)
            }:
                raise VorabCheckError("Phasenkorrektur braucht EIN und AUS mit den Nummern 1 bis 3")
            res = evaluate_phase_correction(pk["EIN"], pk["AUS"])
            result["pk"] = res
            print_fn(res.text)
        except VorabCheckError as exc:
            print_fn(f"unvollstaendig: {exc} (EIN {len(pk['EIN'])}, AUS {len(pk['AUS'])})")
    else:
        print_fn("keine VC_PK_*-Messungen")

    print_fn("== b) Stufe 1 an P01 (Taltiefe D, kleinste zuerst) ==")
    grund = {Combo(hp, lp, 135) for hp in (80, 90) for lp in ("60", "80", "BYP")}
    s1_ok = False
    ranked = rank_stage1(s1)
    if s1:
        result["s1"] = ranked
        for c in ranked:
            print_fn(f"  {c.combo.label:40s} D {c.valley_db:5.2f} dB  Std {c.std_db:5.2f} dB  ({c.detail})")
        at135 = [c for c in ranked if c.combo.phase == 135]
        if {c.combo for c in at135} == grund:
            basis = at135[0].combo
            print_fn(f"Bester bei 135 Grad (danach 90/180 Grad messen): {basis.label}")
            s1_ok = set(s1) == grund | {Combo(basis.hp, basis.lp, phase) for phase in (90, 180)}
        if not s1_ok:
            print_fn("Zwischenstand: sechs Grundkombinationen und beide Phasen am besten Paar erforderlich.")
        elif pilot:
            print_fn("Pilot: alle acht Kombinationen erneut an P01 und P04 messen.")
        else:
            print_fn("Top-3 fuer Stufe 2: " + "; ".join(c.combo.label for c in ranked[:3]))
        if not pilot and len(ranked) > 3 and ranked[3].valley_db - ranked[2].valley_db <= TIE_MIN_DB:
            print_fn(f"Hinweis: Platz 4 ({ranked[3].combo.label}) liegt im aktuellen Vergleich "
                     f"hoechstens {TIE_MIN_DB} dB hinter Platz 3.")
            if s1_ok:
                print_fn("Optional ebenfalls an beiden Orten messen.")
    else:
        print_fn("keine VC_S1_*-Messungen")

    print_fn("== b) Stufe 2, Mittel P01/P04 ==")
    if s2["P01"] or s2["P04"]:
        repeat = [
            (c, s2["P01"][c].valley_db - s1[c].valley_db)
            for c in sorted(s2["P01"], key=lambda c: (c.hp, c.lp, c.phase))
            if c in s1
        ]
        if not repeat:
            print_fn("Hinweis: Wiederholdifferenz unbekannt. Kein abschliessender Vergleich.")
        if repeat:
            print_fn("Wiederholdifferenz P01 (D Stufe 2 minus Stufe 1): " + "; ".join(
                f"{c.label}: {d:+.2f} dB" for c, d in repeat))
            result["repeat_p01"] = repeat
        try:
            if "pk" not in result or not s1_ok:
                raise VorabCheckError("Phasenkorrektur oder Stufe 1 fehlt oder passt nicht zum Plan")
            # Ohne expliziten Pilotmodus auch den optionalen vierten Platz zulassen.
            n = 8 if pilot else (4 if len(s2["P01"]) == 4 or len(s2["P04"]) == 4 else 3)
            erwartet = {c.combo for c in ranked[:n]}
            if any(set(messungen) != erwartet for messungen in s2.values()):
                raise VorabCheckError(f"Stufe 2 braucht dieselben {n} geplanten Kandidaten an P01 und P04")
            repeat_max = max(abs(d) for _, d in repeat)
            cands, winner, note = choose_stage2(s2["P01"], s2["P04"], repeat_max)
            result["s2"] = (cands, winner)
            for c in cands:
                print_fn(f"  {c.combo.label:40s} D {c.valley_db:5.2f} dB  Std {c.std_db:5.2f} dB  ({c.detail})")
            print_fn(note)
            print_fn(f"VORSCHLAG fuer Block 2 und 3: {winner.combo.label}")
        except VorabCheckError as exc:
            print_fn(f"unvollstaendig: {exc}")
    else:
        print_fn("keine VC_S2_*-Messungen")

    if kc:
        print_fn("== Kontrollcheck vor Block 3 (nur Notiz, aendert Block 3 nicht) ==")
        ranked_kc = rank_stage1(kc)
        result["kc"] = ranked_kc
        for c in ranked_kc:
            print_fn(f"  {c.combo.label:40s} D {c.valley_db:5.2f} dB")
        if len(ranked_kc) >= 2:
            print_fn(f"Bester getesteter Kandidat fuer _port_offen an P01: {ranked_kc[0].combo.label}")
        else:
            print_fn("Kontrollcheck: Vergleichsmessung fehlt.")

    print_fn("Annahmen (16.3 laesst offen):")
    for a in ASSUMPTIONS:
        print_fn(f"  - {a}")
    print_fn("Entscheidung trifft der Nutzer; Ergebnis ins REW-Notes-Feld/Protokoll uebernehmen.")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="spatial_analyzer.vorab_check",
        description="Vorab-Check 16.3 auswerten (nur GET an REW, schlaegt vor, entscheidet nicht)",
    )
    from spatial_analyzer.rew_client import DEFAULT_BASE_URL, ReadOnlyRewClient, RewApiError

    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="REW-API-Basis-URL")
    parser.add_argument("--pilot", action="store_true", help="Alle acht Paare in Stufe 2 verlangen")
    args = parser.parse_args(argv)
    from . import rew_client
    print(f"REW-Modul: {rew_client.__file__}")
    try:
        data = _fetch(ReadOnlyRewClient(base_url=args.base_url), print)
        if not data:
            print("Keine Messungen nach dem Namensschema (VC_PK_*, VC_S1_*, VC_S2_*, KC_*) gefunden.")
            return 2
        result = evaluate(data, pilot=args.pilot)
        if any(RE_S2.match(title) for title in data) and "s2" not in result:
            return 2
    except (RewApiError, VorabCheckError) as exc:
        print(f"Auswertung nicht moeglich: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
