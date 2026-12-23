"""O1 am Mitschnitt (#258): Anschluss der messtechnischen Sweep-Prüfung an die Live-Stücke.

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.I.

Herkunft und Stand (todo.txt, A0-Abschnitt, 20.12.2026):
- Detektor `o1_pruefung.py` ist eingefroren. Geprüft wurde Fassung SHA-256 ea8a7ade… im A0-a-Blindtest (60 Stücke,
  Schlüssel versiegelt): 0 Fehlalarme. Bei −30 dB bestanden: Brummen, Rascheln, Clipping. Nicht bestanden: Klopfen 2/4,
  Aussetzer 3/4. Die Repo-Fassung enthält nur Typkorrekturen, einen verschobenen Import und Doku und liefert auf allen
  60 Stücken bitgenau dieselben Urteile. Jede Verhaltensänderung braucht ein neues A0-a mit neuem Material.
- Am Messabend entscheiden nur die in A0-a bestandenen Klassen (`ENTSCHEIDEND`). Die übrigen werden protokolliert.

Übergabeweg (Review 20.12. und Astra-Gegenkontrolle F1–F4, 20.12.):
- Je Sweep ein eigener `Empfaenger` (`O1Live.empfaenger()`), als `bei_stueck` an genau einen Mitschnitt gebunden.
  Verspätete Stücke eines früheren Laufs landen in dessen Empfänger, nie im neuen (F1).
- Das Urteil (`O1Live.urteil(empfaenger, ergebnis)`) bekommt das vollständige Mitschnitt-`Ergebnis`.
  `sauber` ist nur möglich, wenn alle diese Bedingungen gelten:
  - Empfänger noch nicht beurteilt, jedes Stück passt zum Protokoll dieses Mitschnitts (Start, Länge, Spitze, Flag).
  - Empfänger vollständig und ohne Fehler; die Fehlerliste wird ausgewertet (F1).
  - Quelle ohne Fehler.
  - Kein Überlauf, weder je Stück noch gesamt (F2).
  - Die empfangene Stückfolge ist genau 0..n-1, mit n = Stückzahl laut Ergebnis, mindestens 1 Stück (F3).
  - Mindestens 1 s Vorlauf und 1,2 s Nachlauf.
  - Kein Fehler im Detektor.
  Sonst gilt `nicht_beurteilbar`.
- Ohne Ruhe-Referenz (>= 9 s) oder mit weniger als 3 Referenz-Sweeps wird O1Live nicht gebaut (F4, §3.I).
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

import numpy as np

from spatial_analyzer.mitschnitt import Ergebnis, Stueck
from spatial_analyzer.o1_pruefung import (
    F1, F2, FS, REF_NACH, REF_VOR, O1Pruefer, Urteil, finde_start, pruefe_clipping,
)

#: In A0-a bestanden (20.12.2026). Nur diese Klassen lösen am Abend eine Wiederholung aus.
ENTSCHEIDEND: frozenset[str] = frozenset({"Brummen", "Rascheln", "Clipping"})
#: Länge der Ruhe-Referenz im A0-a (Sekunden). Kürzer wird abgelehnt (lockerer), länger ist zulässig (strenger).
RUHE_MIN_S = 9.0
#: Referenz-Sweeps vor der Reihe (§3.I: 3× P01_L).
REFERENZEN_MIN = 3


class Empfaenger:
    """Sammelt die Stücke GENAU EINES Mitschnitts (Rückruf `bei_stueck`, läuft im Mitschnitt-Thread)."""

    def __init__(self) -> None:
        self._sperre = threading.Lock()
        self._stuecke: list[Stueck] = []
        self._abgeschlossen = False

    def bei_stueck(self, stueck: Stueck) -> None:
        with self._sperre:
            if not self._abgeschlossen:  # nach dem Urteil eintreffende Stücke zählen nie
                self._stuecke.append(stueck)

    def abschliessen(self) -> list[Stueck] | None:
        """Schließt den Empfänger und liefert seine Stücke; None, wenn er schon abgeschlossen war (Doppelurteil)."""
        with self._sperre:
            if self._abgeschlossen:
                return None
            self._abgeschlossen = True
            return list(self._stuecke)


class Bereichshinweis(Urteil):
    """Außerhalb des geprüften Bereichs hat O1 keine Stimme bei der Wiederholung."""


class O1Live:
    """O1 für den Messabend: je Sweep `empfaenger()` an den Mitschnitt geben, danach `urteil()`."""

    def __init__(self, sweep: np.ndarray, ruhe: np.ndarray, referenzen: Sequence[np.ndarray],
                 *, sweepbereich: tuple[int, int] | None = None):
        if ruhe is None or len(ruhe) < RUHE_MIN_S * FS:
            laenge = 0.0 if ruhe is None else len(ruhe) / FS
            raise ValueError(f"Ruhe-Referenz {laenge:.1f} s < {RUHE_MIN_S} s (so geprüft, §3.I)")
        if len(referenzen) < REFERENZEN_MIN:
            raise ValueError(f"{len(referenzen)} Referenz-Sweeps < {REFERENZEN_MIN} (§3.I: 3× P01_L vor der Reihe)")
        self._sweep = np.asarray(sweep, dtype=np.float64)
        self._ruhe = ruhe
        self._referenzen = list(referenzen)
        self._validiert = sweepbereich == (F1, F2)
        if self._validiert:
            O1Pruefer(self._sweep, ruhe, self._referenzen)  # Referenzen früh prüfen

    def empfaenger(self) -> Empfaenger:
        return Empfaenger()

    def urteil(self, empfaenger: Empfaenger, ergebnis: Ergebnis | None) -> Urteil:
        u = self._pruefen(empfaenger, ergebnis)
        if self._validiert:
            return u
        grund = "Sweepbereich nicht validiert"
        if u.bemerkung:
            grund += f". {u.bemerkung}"
        return Bereichshinweis("nicht_beurteilbar", u.ereignisse, bemerkung=grund)

    def _pruefen(self, empfaenger: Empfaenger, ergebnis: Ergebnis | None) -> Urteil:
        st = empfaenger.abschliessen()
        if st is None:
            return Urteil("nicht_beurteilbar", bemerkung="Empfänger bereits beurteilt")
        if ergebnis is None:
            return Urteil("nicht_beurteilbar", bemerkung="kein Mitschnitt-Ergebnis")
        n = len(ergebnis.stuecke)
        indizes = [s.index for s in st]
        grund = []
        # Empfänger gehört zu diesem Mitschnitt: jedes Stück stimmt mit dessen Protokoll überein.
        fremd = [s.index for s in st if not (0 <= s.index < n and _passt(s, ergebnis.stuecke[s.index]))]
        if fremd:
            grund.append(f"Stücke {fremd[:12]} passen nicht zum Mitschnitt-Protokoll")
        if not ergebnis.empfaenger_vollstaendig:
            grund.append("Empfänger unvollständig")
        if ergebnis.empfaenger_fehler:
            grund.append(f"Empfängerfehler ({len(ergebnis.empfaenger_fehler)})")
        if ergebnis.quelle_fehler:
            grund.append(f"Quellfehler: {ergebnis.quelle_fehler}")
        if ergebnis.ueberlauf_gesamt:
            grund.append(f"Überlauf gesamt {ergebnis.ueberlauf_gesamt}")
        if n == 0 or indizes != list(range(n)):
            grund.append(f"Stückfolge {indizes[:12]}{'…' if len(indizes) > 12 else ''} statt 0..{n - 1}")
        ueber = [s.index for s in st if s.ueberlauf]
        if ueber:
            grund.append(f"Überlauf in Stück {ueber}")
        if grund:
            return Urteil("nicht_beurteilbar", bemerkung="; ".join(grund))
        try:
            x = np.concatenate([np.asarray(s.samples, dtype=np.float64) for s in st])
            m = len(self._sweep)
            if len(x) < m:
                return Urteil("nicht_beurteilbar", bemerkung="Aufnahme kürzer als Sweep")
            if not self._validiert:
                # Keine Frequenzmaske für fremde Sweeps. Stille ist kein Clipping.
                hinweise = pruefe_clipping(x) if np.isfinite(x).all() and np.any(x) else []
                return Urteil("nicht_beurteilbar", hinweise)
            s0, _ = finde_start(x, self._sweep)
            if s0 < REF_VOR * FS or len(x) - (s0 + m) < REF_NACH * FS:
                return Urteil("nicht_beurteilbar", bemerkung=(
                    f"Vorlauf {s0 / FS:.2f} s / Nachlauf {(len(x) - s0 - m) / FS:.2f} s kürzer als geprüft "
                    f"({REF_VOR} / {REF_NACH} s)"))
            # Eigener Prüfer je Urteil: kein geteilter Zustand zwischen Sweeps oder Threads (F1).
            pr = O1Pruefer(self._sweep, self._ruhe, self._referenzen)
            for i in range(0, len(x), FS):
                pr.einspeisen(x[i:i + FS])
            return pr.fertig()
        except Exception as fehler:  # noqa: BLE001 - am Abend nie abbrechen, nie 'sauber' behaupten
            return Urteil("nicht_beurteilbar", bemerkung=f"O1-Fehler: {type(fehler).__name__}: {fehler}")


def _passt(s: Stueck, protokoll: dict) -> bool:
    return (abs(float(protokoll["start_s"]) - s.start_s) < 1e-9
            and abs(float(protokoll["dauer_s"]) * FS - s.samples.size) < 0.5
            and float(protokoll["spitze"]) == s.spitze and bool(protokoll["ueberlauf"]) == s.ueberlauf)


def entscheidet(urteil: Urteil) -> bool:
    """True, wenn das Urteil am Abend eine Wiederholung auslöst: nicht beurteilbar oder Störung einer
    in A0-a bestandenen Klasse. Andere Störungen werden nur protokolliert (Beobachtung)."""
    if isinstance(urteil, Bereichshinweis):
        return False
    if urteil.urteil == "nicht_beurteilbar":
        return True
    return any(e.art in ENTSCHEIDEND for e in urteil.ereignisse)
