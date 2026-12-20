"""O1: synthetische Logiktests (bekannte Wahrheit) und Übergabeweg am Mitschnitt.

Die Fehlalarmquote an der echten Kette prüfen diese Tests NICHT (Lehre E1, 19.12.): Sie ist im A0-a-Blindtest an echten
Aufnahmen belegt (todo.txt, A0-Abschnitt). Hier wird nur die Detektor-Logik und die Stückprüfung abgesichert.
"""

from __future__ import annotations

import numpy as np
import pytest

from spatial_analyzer.mitschnitt import Stueck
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


# --- Übergabeweg (Mitschnitt-Stücke) ---------------------------------------------------------

RUHE9 = np.random.default_rng(98).standard_normal(9 * FS) * 0.3 * 10 ** (-45 / 20)


@pytest.fixture(scope="module")
def live() -> O1Live:
    return O1Live(SW, RUHE9, [aufnahme(100 + i) for i in range(5)])


def stuecke(x: np.ndarray) -> list[Stueck]:
    return [Stueck(i, i, x[i * FS:(i + 1) * FS].astype(np.float32), False, 0.0)
            for i in range((len(x) + FS - 1) // FS)]


def speise(lv: O1Live, st: list[Stueck], erwartet: int, vollstaendig: bool = True) -> Urteil:
    for s in st:
        lv.bei_stueck(s)
    return lv.fertig(erwartet, vollstaendig)


def test_live_vollstaendig_sauber(live):
    st = stuecke(aufnahme(20))
    assert speise(live, st, len(st)).urteil == "sauber"


def test_live_fehlendes_stueck_nie_sauber(live):
    st = stuecke(aufnahme(21))
    n = len(st)
    del st[3]
    assert speise(live, st, n).urteil == "nicht_beurteilbar"


def test_live_fehlende_anfangsstuecke_nie_sauber(live):
    """Review 20.12.: fehlende Stücke 0/1 dürfen nicht als lückenlos gelten."""
    st = stuecke(aufnahme(22))
    assert speise(live, st[2:], len(st)).urteil == "nicht_beurteilbar"


def test_live_fehlendes_endstueck_nie_sauber(live):
    st = stuecke(aufnahme(23))
    assert speise(live, st[:-1], len(st)).urteil == "nicht_beurteilbar"


def test_live_doppeltes_oder_altes_stueck_nie_sauber(live):
    st = stuecke(aufnahme(24))
    alt = stuecke(aufnahme(25))[5:7]
    assert speise(live, alt + st, len(st)).urteil == "nicht_beurteilbar"
    assert speise(live, st[:4] + st[3:], len(st)).urteil == "nicht_beurteilbar"


def test_live_ueberlauf_nie_sauber(live):
    st = stuecke(aufnahme(26))
    st[2] = Stueck(st[2].index, st[2].start_s, st[2].samples, True, 0.0)
    u = speise(live, st, len(st))
    assert u.urteil == "nicht_beurteilbar" and "Überlauf" in u.bemerkung


def test_live_empfaenger_unvollstaendig_nie_sauber(live):
    st = stuecke(aufnahme(27))
    assert speise(live, st, len(st), vollstaendig=False).urteil == "nicht_beurteilbar"


def test_live_kurzer_vorlauf_nicht_beurteilbar(live):
    """Review 20.12.: O1 ist nur mit >= 1 s Vorlauf geprüft (sonst falsches 'Rascheln' an der Nullkante)."""
    x = aufnahme(28)[int(0.7 * FS):]
    st = stuecke(x)
    u = speise(live, st, len(st))
    assert u.urteil == "nicht_beurteilbar" and "Vorlauf" in u.bemerkung


def test_live_abgeschnittenes_ende_kein_absturz(live):
    """Review 20.12.: kurzer Abschnitt ließ brumm_prominenz abstürzen; jetzt nie Abbruch, nie 'sauber'."""
    x = aufnahme(29)[: FS + int(0.62 * N)]
    st = stuecke(x)
    assert speise(live, st, len(st)).urteil == "nicht_beurteilbar"


def test_live_detektorfehler_wird_nicht_beurteilbar(monkeypatch):
    lv = O1Live(SW, RUHE9, [aufnahme(100 + i) for i in range(3)])

    def kaputt() -> Urteil:
        raise ValueError("zero-size array")

    monkeypatch.setattr(lv._pruefer, "fertig", kaputt)
    st = stuecke(aufnahme(30))
    u = speise(lv, st, len(st))
    assert u.urteil == "nicht_beurteilbar" and "O1-Fehler" in u.bemerkung


def test_live_nach_fehler_wieder_sauber(live):
    """Ein verworfener Sweep darf den nächsten nicht verfälschen (Puffer geleert)."""
    st = stuecke(aufnahme(31))
    speise(live, st[:2], len(st))
    st2 = stuecke(aufnahme(32))
    assert speise(live, st2, len(st2)).urteil == "sauber"


def test_live_kurze_ruhe_referenz_abgelehnt():
    with pytest.raises(ValueError, match="Ruhe-Referenz"):
        O1Live(SW, RUHE9[: 2 * FS])


def test_entscheidet_nur_bestandene_klassen():
    assert ENTSCHEIDEND == {"Brummen", "Rascheln", "Clipping"}
    assert entscheidet(Urteil("nicht_beurteilbar"))
    assert entscheidet(Urteil("stoerung", [Ereignis("Clipping", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("stoerung", [Ereignis("Klopfen", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("stoerung", [Ereignis("Aussetzer", 1.0, 1.1, 5.0)]))
    assert not entscheidet(Urteil("sauber"))