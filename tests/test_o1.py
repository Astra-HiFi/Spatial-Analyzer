"""O1: synthetische Logiktests (bekannte Wahrheit) und Übergabeweg am Mitschnitt.

Die Fehlalarmquote an der echten Kette prüfen diese Tests NICHT (Lehre E1, 19.12.): Sie ist im A0-a-Blindtest an echten
Aufnahmen belegt (todo.txt, A0-Abschnitt). Hier wird nur die Detektor-Logik und die Stückprüfung abgesichert.
"""

from __future__ import annotations

import dataclasses
import threading
import time

import numpy as np
import pytest

from spatial_analyzer.mitschnitt import Mitschnitt
from spatial_analyzer.o1_live import ENTSCHEIDEND, O1Live, entscheidet
from spatial_analyzer.o1_pruefung import Ereignis, O1Pruefer, Urteil

FS = 48000
N = 262144


def _sweep() -> np.ndarray:
    t = np.arange(N) / FS
    T, k = N / FS, np.log(1000)
    fade = np.minimum(1, np.minimum(t / 0.05, (T - t) / 0.01))
    return np.sin(2 * np.pi * 20 * T / k * (np.exp(t * k / T) - 1)) * fade


SW = _sweep()
IR = np.r_[1.0, np.zeros(479), 0.3, np.zeros(959), 0.1]  # Direktschall + zwei Reflexionen


def aufnahme(seed: int) -> np.ndarray:
    r = np.random.default_rng(seed)
    x = np.convolve(np.r_[np.zeros(FS), SW, np.zeros(int(1.2 * FS))], IR)[: FS + N + int(1.2 * FS)]
    return 0.3 * x + r.standard_normal(len(x)) * 0.3 * 10 ** (-45 / 20)


@pytest.fixture(scope="module")
def pruefer() -> O1Pruefer:
    return O1Pruefer(SW, aufnahme(99)[:FS], [aufnahme(100 + i) for i in range(5)])


def urteil(pr: O1Pruefer, x: np.ndarray) -> Urteil:
    for i in range(0, len(x), FS):
        pr.einspeisen(x[i:i + FS])
    return pr.fertig()


@pytest.mark.parametrize("seed", range(3))
def test_sauber(pruefer, seed):
    assert urteil(pruefer, aufnahme(seed)).urteil == "sauber"


def test_klopfen(pruefer):
    x = aufnahme(10)
    k = int(3.0 * FS)
    tt = np.arange(int(0.05 * FS)) / FS
    x[k:k + len(tt)] += 0.02 * np.exp(-tt / 0.005) * np.random.default_rng(1).standard_normal(len(tt))
    u = urteil(pruefer, x)
    assert u.urteil == "stoerung" and any(2.5 < e.start_s < 3.5 for e in u.ereignisse)


def test_brummen_minus_30_db(pruefer):
    x = aufnahme(11)
    t = np.arange(len(x)) / FS
    x += 0.3 * 10 ** (-30 / 20) * np.sin(2 * np.pi * 50 * t)  # ~ -30 dB rel. Sweep-RMS
    assert any(e.art == "Brummen" for e in urteil(pruefer, x).ereignisse)


def test_clipping(pruefer):
    x = np.clip(aufnahme(12) / np.quantile(np.abs(aufnahme(12)), 0.999), -1, 1)
    assert any(e.art == "Clipping" for e in urteil(pruefer, x).ereignisse)


def test_aussetzer(pruefer):
    x = aufnahme(13)
    k = int(4.0 * FS)
    x[k:k + int(0.01 * FS)] = 0.0
    assert any(e.art == "Aussetzer" and 3.9 < e.start_s < 4.1 for e in urteil(pruefer, x).ereignisse)


def test_ohne_sweep_nicht_beurteilbar(pruefer):
    rauschen = np.random.default_rng(2).standard_normal(FS + N) * 0.01
    assert urteil(pruefer, rauschen).urteil == "nicht_beurteilbar"


# --- Übergabeweg (echter Mitschnitt #258 mit Ersatzquelle) -------------------------------------
# Astra-Gegenkontrolle 20.12. (F1-F4) und Review 20.12.: jeder Fehler im Übergabeweg -> nie 'sauber'.

RUHE9 = np.random.default_rng(98).standard_normal(9 * FS) * 0.3 * 10 ** (-45 / 20)
REFS = [aufnahme(100 + i) for i in range(3)]


class Quelle:
    name = "Ersatz (Test)"

    def __init__(self, x: np.ndarray, ueberlauf_bei=(), leerer_endblock_mit_ueberlauf=False):
        self.x, self.ue, self.leer = x.astype(np.float32), set(ueberlauf_bei), leerer_endblock_mit_ueberlauf

    def start(self, rueckruf):
        for j, i in enumerate(range(0, len(self.x), 4800)):
            rueckruf(self.x[i:i + 4800], j in self.ue)
        if self.leer:
            rueckruf(np.zeros(0, dtype=np.float32), True)

    def stop(self):
        pass


@pytest.fixture(scope="module")
def live() -> O1Live:
    return O1Live(SW, RUHE9, REFS, sweepbereich=(20, 20000))


def lauf(lv: O1Live, x: np.ndarray, ziel, kennung: str, *, bei_stueck=None, frist: float = 10.0, **q) -> Urteil:
    emp = lv.empfaenger()
    m = Mitschnitt(Quelle(x, **q), ziel, kennung, bei_stueck=bei_stueck or emp.bei_stueck, empfaenger_frist_s=frist)
    with m:
        pass
    return lv.urteil(emp, m.ergebnis)


def test_live_sauber(live, tmp_path):
    assert lauf(live, aufnahme(20), tmp_path, "a").urteil == "sauber"


def test_live_ohne_bereich_kein_urteil(tmp_path):
    u = lauf(O1Live(SW, RUHE9, REFS), aufnahme(20), tmp_path, "a")
    assert u.urteil == "nicht_beurteilbar" and "Sweepbereich nicht validiert" in u.bemerkung
    assert not u.ereignisse and not entscheidet(u)


@pytest.mark.parametrize("clipping", [False, True])
def test_live_kurzer_bereich_nur_clippinghinweis(tmp_path, clipping):
    # 15–2000 Hz, 512k, ausreichend Vor-/Nachlauf. Die alte 20-kHz-Maske passt hier nicht.
    n = 524288
    t = np.arange(n) / FS
    k = np.log(2000 / 15) / (n / FS)
    sw = np.sin(2 * np.pi * 15 * np.expm1(k * t) / k)
    x = np.pad(0.2 * sw, (FS + 200, int(1.2 * FS) + 200))
    x += np.random.default_rng(147).normal(0, 0.0005, len(x))
    live = O1Live(sw, RUHE9, [x.copy() for _ in range(3)], sweepbereich=(15, 2000))
    if clipping:
        x[3 * FS:3 * FS + 20] = 0.9
    u = lauf(live, x, tmp_path, "bass")
    assert u.urteil == "nicht_beurteilbar" and "Sweepbereich nicht validiert" in u.bemerkung
    assert [e.art for e in u.ereignisse] == (["Clipping"] if clipping else [])
    assert not entscheidet(u)


def test_live_ueberlauf_im_stueck(live, tmp_path):
    u = lauf(live, aufnahme(21), tmp_path, "a", ueberlauf_bei={7})
    assert u.urteil == "nicht_beurteilbar" and "Überlauf in Stück" in u.bemerkung


def test_live_ueberlauf_nur_im_stueck_ohne_gesamtzaehler(live, tmp_path):
    """Stückflag allein (Gesamtzähler künstlich 0) muss reichen."""
    emp = live.empfaenger()
    m = Mitschnitt(Quelle(aufnahme(21), ueberlauf_bei={7}), tmp_path, "a", bei_stueck=emp.bei_stueck)
    with m:
        pass
    assert m.ergebnis is not None
    u = live.urteil(emp, dataclasses.replace(m.ergebnis, ueberlauf_gesamt=0))
    assert u.urteil == "nicht_beurteilbar" and "Überlauf in Stück" in u.bemerkung


def test_live_f2_ueberlauf_nur_im_leeren_endblock(live, tmp_path):
    """F2: Überlauf ohne Samples am Ende markiert kein Stück; der Gesamtzähler muss greifen."""
    x = np.r_[aufnahme(22), np.zeros(8 * FS - len(aufnahme(22)))]
    u = lauf(live, x, tmp_path, "a", leerer_endblock_mit_ueberlauf=True)
    assert u.urteil == "nicht_beurteilbar" and "Überlauf gesamt" in u.bemerkung


def test_live_f1_empfaengerfehler_nie_sauber(live, tmp_path):
    """F1b: Empfänger wirft (Stücke kommen nicht an), Mitschnitt meldet Fehler -> nicht beurteilbar."""
    emp = live.empfaenger()

    def kaputt(_st):
        raise RuntimeError("Injektion")

    m = Mitschnitt(Quelle(aufnahme(23)), tmp_path, "a", bei_stueck=kaputt)
    with m:
        pass
    u = live.urteil(emp, m.ergebnis)
    assert u.urteil == "nicht_beurteilbar" and "Empfängerfehler" in u.bemerkung


def test_live_f1_fehler_nach_weitergabe_nie_sauber(live, tmp_path):
    """Alle Stücke kommen an, der Rückruf wirft danach: allein die Fehlerliste muss greifen."""
    emp = live.empfaenger()

    def weiter_dann_fehler(st):
        emp.bei_stueck(st)
        if st.index == 3:
            raise RuntimeError("Injektion")

    m = Mitschnitt(Quelle(aufnahme(24)), tmp_path, "a", bei_stueck=weiter_dann_fehler)
    with m:
        pass
    u = live.urteil(emp, m.ergebnis)
    assert u.urteil == "nicht_beurteilbar" and "Empfängerfehler" in u.bemerkung and "Stückfolge" not in u.bemerkung


def test_live_f1_fehler_nach_erstem_stueck_nie_sauber(live, tmp_path):
    emp = live.empfaenger()

    def ab_zwei(st):
        if st.index >= 1:
            raise RuntimeError("Injektion")
        emp.bei_stueck(st)

    m = Mitschnitt(Quelle(aufnahme(24)), tmp_path, "a", bei_stueck=ab_zwei)
    with m:
        pass
    assert live.urteil(emp, m.ergebnis).urteil == "nicht_beurteilbar"


def test_live_f1_verspaetete_altstuecke_landen_nie_im_neuen_lauf(live, tmp_path):
    """F1a: Lauf A überschreitet die Frist; seine Stücke treffen erst WÄHREND Lauf B ein."""
    halt, zugestellt = threading.Event(), []
    emp_a = live.empfaenger()

    def blockiert(st):
        halt.wait(10)
        emp_a.bei_stueck(st)
        zugestellt.append(st.index)

    m_a = Mitschnitt(Quelle(aufnahme(25)), tmp_path, "A", bei_stueck=blockiert, empfaenger_frist_s=0.0)
    with m_a:
        pass
    assert live.urteil(emp_a, m_a.ergebnis).urteil == "nicht_beurteilbar"
    assert m_a.ergebnis is not None
    emp_b = live.empfaenger()
    m_b = Mitschnitt(Quelle(aufnahme(26)), tmp_path, "B", bei_stueck=emp_b.bei_stueck)
    with m_b:
        halt.set()  # Altstücke von A laufen jetzt aus, während B offen ist
        ende = time.monotonic() + 10
        while len(zugestellt) < len(m_a.ergebnis.stuecke) and time.monotonic() < ende:
            time.sleep(0.01)
    assert len(zugestellt) == len(m_a.ergebnis.stuecke)
    assert live.urteil(emp_b, m_b.ergebnis).urteil == "sauber"


def test_live_fremder_empfaenger_und_doppelurteil(live, tmp_path):
    emp_a, emp_b = live.empfaenger(), live.empfaenger()
    m_a = Mitschnitt(Quelle(aufnahme(30)), tmp_path, "A", bei_stueck=emp_a.bei_stueck)
    with m_a:
        pass
    m_b = Mitschnitt(Quelle(aufnahme(31)), tmp_path, "B", bei_stueck=emp_b.bei_stueck)
    with m_b:
        pass
    u = live.urteil(emp_a, m_b.ergebnis)  # vertauscht
    assert u.urteil == "nicht_beurteilbar" and "Protokoll" in u.bemerkung
    assert live.urteil(emp_b, m_b.ergebnis).urteil == "sauber"
    assert live.urteil(emp_b, m_b.ergebnis).bemerkung == "Empfänger bereits beurteilt"


def test_live_f3_keine_stuecke(live, tmp_path):
    u = lauf(live, np.zeros(0), tmp_path, "a")
    assert u.urteil == "nicht_beurteilbar"


def test_live_kein_ergebnis(live):
    assert live.urteil(live.empfaenger(), None).urteil == "nicht_beurteilbar"


def test_live_kurzer_vorlauf(live, tmp_path):
    u = lauf(live, aufnahme(27)[int(0.7 * FS):], tmp_path, "a")
    assert u.urteil == "nicht_beurteilbar" and "Vorlauf" in u.bemerkung


def test_live_abgeschnittenes_ende_kein_absturz(live, tmp_path):
    u = lauf(live, aufnahme(28)[: FS + int(0.62 * N)], tmp_path, "a")
    assert u.urteil == "nicht_beurteilbar"


def test_live_detektorfehler(tmp_path, monkeypatch):
    def kaputt(self) -> Urteil:
        raise ValueError("zero-size array")

    monkeypatch.setattr(O1Pruefer, "fertig", kaputt)
    u = lauf(O1Live(SW, RUHE9, REFS, sweepbereich=(20, 20000)), aufnahme(29), tmp_path, "a")
    assert u.urteil == "nicht_beurteilbar" and "O1-Fehler" in u.bemerkung


def test_live_f4_ohne_ruhe_oder_referenzen_abgelehnt():
    with pytest.raises(ValueError, match="Ruhe-Referenz"):
        O1Live(SW, None, REFS)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Ruhe-Referenz"):
        O1Live(SW, RUHE9[: 2 * FS], REFS)
    with pytest.raises(ValueError, match="Referenz-Sweeps"):
        O1Live(SW, RUHE9, REFS[:2])


def test_entscheidet_nur_bestandene_klassen():
    assert ENTSCHEIDEND == {"Brummen", "Rascheln", "Clipping"}
    assert entscheidet(Urteil("nicht_beurteilbar"))
    assert entscheidet(Urteil("stoerung", [Ereignis("Clipping", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("stoerung", [Ereignis("Klopfen", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("stoerung", [Ereignis("Aussetzer", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("sauber"))
