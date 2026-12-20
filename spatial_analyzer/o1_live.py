"""O1 am Mitschnitt (#258): Anschluss der messtechnischen Sweep-Prüfung an die Live-Stücke.

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.I.

Herkunft und Stand (todo.txt, A0-Abschnitt, 20.12.2026):
- Der Detektor `o1_pruefung.py` ist eingefroren. Geprüft wurde Fassung SHA-256 ea8a7ade… im A0-a-Blindtest
  (60 Stücke, Schlüssel versiegelt): 0 Fehlalarme. Bei −30 dB bestanden Brummen, Rascheln und Clipping.
  Nicht bestanden: Klopfen 2/4 und Aussetzer 3/4.
- Die Repo-Fassung enthält nur Typkorrekturen, einen verschobenen Import und Doku. Sie liefert auf allen 60 Stücken
  bitgenau dieselben Urteile (Beleg im PR). Jede Verhaltensänderung braucht ein neues A0-a mit neuem Material.
- Am Messabend entscheiden nur die in A0-a bestandenen Klassen (`ENTSCHEIDEND`). Die übrigen werden nur protokolliert.

Diese Schicht sichert den Übergabeweg und die Prüfbedingungen, ohne den Detektor anzufassen (Review 20.12.):
- Erlaubt ist nur die Stückfolge genau 0..n-1 ohne Überlauf, mit n = erwartete Stückzahl, und ein vollständiger
  Empfänger. Sonst `nicht_beurteilbar`, nie `sauber`. Das deckt fehlende, doppelte und verspätete Stücke ab
  (A0-KRITERIEN).
- O1 wurde nur mit >= 1 s Vorlauf, >= 1,2 s Nachlauf und 9 s Ruhe-Referenz geprüft. Bei kürzerem Vor- oder Nachlauf
  folgt `nicht_beurteilbar`. Eine kürzere Ruhe-Referenz wird abgelehnt: Sie würde die Brumm-Prominenz der Referenz
  senken, also lockerer prüfen.
- Jeder Fehler im Detektor ergibt `nicht_beurteilbar`, nie einen Abbruch des Messabends.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

import numpy as np

from spatial_analyzer.mitschnitt import Stueck
from spatial_analyzer.o1_pruefung import FS, REF_NACH, REF_VOR, O1Pruefer, Urteil, finde_start

#: In A0-a bestanden (20.12.2026). Nur diese Klassen lösen am Abend eine Wiederholung aus.
ENTSCHEIDEND: frozenset[str] = frozenset({"Brummen", "Rascheln", "Clipping"})
#: Länge der Ruhe-Referenz im A0-a (Sekunden). Kürzer wird abgelehnt (lockerer), länger ist zulässig (strenger).
RUHE_MIN_S = 9.0


class O1Live:
    """Nimmt Live-Stücke des Mitschnitts entgegen und urteilt je Sweep."""

    def __init__(self, sweep: np.ndarray, ruhe: np.ndarray | None = None,
                 referenzen: Sequence[np.ndarray] | None = None):
        if ruhe is not None and len(ruhe) < RUHE_MIN_S * FS:
            raise ValueError(f"Ruhe-Referenz {len(ruhe) / FS:.1f} s < {RUHE_MIN_S} s (so geprüft)")
        self._sweep = np.asarray(sweep, dtype=np.float64)
        self._pruefer = O1Pruefer(self._sweep, ruhe, list(referenzen or []))
        self._sperre = threading.Lock()
        self._stuecke: list[Stueck] = []

    def bei_stueck(self, stueck: Stueck) -> None:
        """Als `bei_stueck`-Rückruf des Mitschnitts verwendbar (läuft im Mitschnitt-Thread)."""
        with self._sperre:
            self._stuecke.append(stueck)

    def fertig(self, erwartete_stuecke: int, empfaenger_vollstaendig: bool = True) -> Urteil:
        """Urteil für den Sweep. Pflichtangaben aus dem Mitschnitt-Ergebnis: erwartete Stückzahl und ob der
        Empfänger alle Stücke rechtzeitig verarbeitet hat."""
        with self._sperre:
            st, self._stuecke = self._stuecke, []
        indizes = [s.index for s in st]
        grund = []
        if not empfaenger_vollstaendig:
            grund.append("Empfänger unvollständig")
        if indizes != list(range(erwartete_stuecke)):
            grund.append(f"Stückfolge {indizes[:12]}{'…' if len(indizes) > 12 else ''} statt 0..{erwartete_stuecke - 1}")
        ueber = [s.index for s in st if s.ueberlauf]
        if ueber:
            grund.append(f"Überlauf in Stück {ueber}")
        if grund:
            return Urteil("nicht_beurteilbar", bemerkung="; ".join(grund))
        x = np.concatenate([np.asarray(s.samples, dtype=np.float64) for s in st])
        try:
            n = len(self._sweep)
            if len(x) < n:
                return Urteil("nicht_beurteilbar", bemerkung="Aufnahme kürzer als Sweep")
            s0, _ = finde_start(x, self._sweep)
            if s0 < REF_VOR * FS or len(x) - (s0 + n) < REF_NACH * FS:
                return Urteil("nicht_beurteilbar", bemerkung=(
                    f"Vorlauf {s0 / FS:.2f} s / Nachlauf {(len(x) - s0 - n) / FS:.2f} s kürzer als geprüft "
                    f"({REF_VOR} / {REF_NACH} s)"))
            for i in range(0, len(x), FS):
                self._pruefer.einspeisen(x[i:i + FS])
            return self._pruefer.fertig()
        except Exception as fehler:  # noqa: BLE001 - am Abend nie abbrechen, nie 'sauber' behaupten
            self._pruefer.stuecke = []
            return Urteil("nicht_beurteilbar", bemerkung=f"O1-Fehler: {type(fehler).__name__}: {fehler}")


def entscheidet(urteil: Urteil) -> bool:
    """True, wenn das Urteil am Abend eine Wiederholung auslöst: nicht beurteilbar oder Störung einer
    in A0-a bestandenen Klasse. Andere Störungen werden nur protokolliert (Beobachtung)."""
    if urteil.urteil == "nicht_beurteilbar":
        return True
    return any(e.art in ENTSCHEIDEND for e in urteil.ereignisse)
