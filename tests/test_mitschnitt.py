"""A-Paket: Mitschnitt in Stuecken, WAV mit Pruefsumme, Ueberlauf getrennt gekennzeichnet."""

import hashlib
import json
import threading
import time

import numpy as np
import pytest

from spatial_analyzer.mitschnitt import Mitschnitt, lies_wav24


class Ersatzquelle:
    """Liefert vorgegebene Bloecke synchron beim Start (wie ein sehr schneller Strom)."""

    name = "Ersatz (Test)"

    def __init__(self, bloecke, ueberlauf_bei=()):
        self.bloecke = bloecke
        self.ueberlauf_bei = set(ueberlauf_bei)
        self.gestoppt = False

    def start(self, rueckruf):
        for i, b in enumerate(self.bloecke):
            rueckruf(b, i in self.ueberlauf_bei)

    def stop(self):
        self.gestoppt = True


def _signal(n, rate=48000):
    t = np.arange(n) / rate
    return (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)


def test_stuecke_wav_und_metadaten(tmp_path):
    x = _signal(48000 * 2 + 12000)  # 2,25 s
    bloecke = [x[i:i + 1000] for i in range(0, x.size, 1000)]
    erhalten = []
    m = Mitschnitt(Ersatzquelle(bloecke), tmp_path, "P01_A1", stueck_s=1.0, bei_stueck=erhalten.append)
    with m:
        pass
    assert [s.index for s in erhalten] == [0, 1, 2]
    assert [s.samples.size for s in erhalten] == [48000, 48000, 12000]
    assert erhalten[1].start_s == pytest.approx(1.0)
    np.testing.assert_array_equal(np.concatenate([s.samples for s in erhalten]), x)
    y, rate = lies_wav24(tmp_path / "P01_A1.wav")
    assert rate == 48000 and y.size == x.size
    assert np.max(np.abs(y - x)) < 2.0 ** -22  # 24-Bit-Quantisierung
    meta = json.loads((tmp_path / "P01_A1.json").read_text(encoding="utf-8"))
    assert meta["sha256"] == hashlib.sha256((tmp_path / "P01_A1.wav").read_bytes()).hexdigest()
    assert meta["dauer_s"] == pytest.approx(2.25) and meta["ueberlauf_gesamt"] == 0
    assert meta["geraet"] == "Ersatz (Test)" and len(meta["stuecke"]) == 3


def test_ueberlauf_nur_im_betroffenen_stueck(tmp_path):
    # Aussetzer im Mitschnitt sind kein akustischer Befund: nur das betroffene Stueck markieren.
    x = _signal(48000 * 3)
    bloecke = [x[i:i + 4800] for i in range(0, x.size, 4800)]  # 10 Bloecke je Sekunde
    erhalten = []
    with Mitschnitt(Ersatzquelle(bloecke, ueberlauf_bei={13}), tmp_path, "k", bei_stueck=erhalten.append):
        pass
    assert [s.ueberlauf for s in erhalten] == [False, True, False]
    assert m_meta(tmp_path)["ueberlauf_gesamt"] == 1


def m_meta(p):
    return json.loads((p / "k.json").read_text(encoding="utf-8"))


def test_langsamer_empfaenger_blockiert_quelle_nicht(tmp_path):
    # Der Rueckruf (z. B. Netz zu Astra) laeuft nicht im Audio-Callback.
    x = _signal(48000 * 3)
    bloecke = [x[i:i + 4800] for i in range(0, x.size, 4800)]
    frei = threading.Event()
    reihenfolge = []

    def langsam(st):
        frei.wait(2.0)
        reihenfolge.append(st.index)

    t0 = time.perf_counter()
    m = Mitschnitt(Ersatzquelle(bloecke), tmp_path, "k", bei_stueck=langsam)
    m.__enter__()
    dauer_start = time.perf_counter() - t0
    frei.set()
    m.__exit__(None, None, None)
    assert dauer_start < 1.0  # Quelle lief durch, obwohl der Empfaenger wartete
    assert reihenfolge == [0, 1, 2]


def test_empfaengerfehler_beendet_mitschnitt_nicht(tmp_path):
    def kaputt(st):
        raise RuntimeError("Netz weg")

    m = Mitschnitt(Ersatzquelle([_signal(48000)]), tmp_path, "k", bei_stueck=kaputt)
    with m:
        pass
    assert m.fehler_rueckruf and "Netz weg" in m.fehler_rueckruf[0]
    assert (tmp_path / "k.wav").exists() and m.ergebnis is not None


def test_spitze_meldet_clipping_hinweis(tmp_path):
    x = _signal(48000)
    x[100] = 1.0
    erhalten = []
    with Mitschnitt(Ersatzquelle([x]), tmp_path, "k", bei_stueck=erhalten.append):
        pass
    assert erhalten[0].spitze == pytest.approx(1.0)


@pytest.mark.parametrize("kennung", ["", "a/b", "c:\\x", "a\\b", "x?", "../x"])
def test_ungueltige_kennung(tmp_path, kennung):
    with pytest.raises(ValueError):
        Mitschnitt(Ersatzquelle([]), tmp_path, kennung)


def test_leerer_mitschnitt(tmp_path):
    m = Mitschnitt(Ersatzquelle([]), tmp_path, "leer")
    with m:
        pass
    assert m.ergebnis is not None and m.ergebnis.dauer_s == 0 and m.ergebnis.stuecke == []


# --- Befunde Astra 19.12.2026 (Gegenkontrolle #258) ---

def test_wiederholte_kennung_ueberschreibt_nie(tmp_path):
    x = _signal(4800)
    with Mitschnitt(Ersatzquelle([x]), tmp_path, "P01_A1"):
        pass
    vorher = (tmp_path / "P01_A1.wav").read_bytes()
    quelle = Ersatzquelle([x * 0])
    with pytest.raises(FileExistsError):
        with Mitschnitt(quelle, tmp_path, "P01_A1"):
            pass
    assert (tmp_path / "P01_A1.wav").read_bytes() == vorher
    assert not quelle.gestoppt  # Quelle wurde gar nicht erst gestartet


def test_empfaengerfehler_steht_im_ergebnis_und_json(tmp_path):
    x = _signal(48000 * 2)

    def empfaenger(st):
        if st.index == 1:
            raise ZeroDivisionError("1/0")

    m = Mitschnitt(Ersatzquelle([x]), tmp_path, "E1", bei_stueck=empfaenger)
    with m:
        pass
    meta = json.loads((tmp_path / "E1.json").read_text(encoding="utf-8"))
    assert len(meta["empfaenger_fehler"]) == 1 and "Stueck 1" in meta["empfaenger_fehler"][0]
    assert m.ergebnis is not None and m.ergebnis.empfaenger_fehler == meta["empfaenger_fehler"]


def test_haengender_empfaenger_blockiert_sicherung_nicht(tmp_path):
    frei = threading.Event()
    m = Mitschnitt(Ersatzquelle([_signal(48000)]), tmp_path, "H1",
                   bei_stueck=lambda st: frei.wait(5), empfaenger_frist_s=0.2)
    t0 = time.monotonic()
    with m:
        pass
    dauer = time.monotonic() - t0
    frei.set()
    assert dauer < 2
    meta = json.loads((tmp_path / "H1.json").read_text(encoding="utf-8"))
    assert meta["empfaenger_vollstaendig"] is False and meta["empfaenger_fehler"]
    assert (tmp_path / "H1.wav").exists()


@pytest.mark.parametrize("stueck_s", [1e-8, float("nan"), float("inf"), 0.0, -1.0])
def test_unbrauchbare_stuecklaenge_wird_abgelehnt(tmp_path, stueck_s):
    with pytest.raises(ValueError):
        Mitschnitt(Ersatzquelle([]), tmp_path, "S1", stueck_s=stueck_s)


class _Startfehler(Ersatzquelle):
    def start(self, rueckruf):
        raise OSError("Geraet belegt")


class _Stopfehler(Ersatzquelle):
    def stop(self):
        raise OSError("Stopp fehlgeschlagen")


def _mitschnitt_threads():
    return [t for t in threading.enumerate() if t.name.startswith("mitschnitt-")]


def test_startfehler_hinterlaesst_keinen_arbeiter(tmp_path):
    vorher = len(_mitschnitt_threads())
    with pytest.raises(OSError, match="belegt"):
        with Mitschnitt(_Startfehler([]), tmp_path, "F1"):
            pass
    time.sleep(0.05)
    assert len(_mitschnitt_threads()) == vorher
    assert not (tmp_path / "F1.wav").exists()


def test_stopfehler_sichert_aufnahme_und_meldet(tmp_path):
    vorher = len(_mitschnitt_threads())
    with pytest.raises(OSError, match="Stopp"):
        with Mitschnitt(_Stopfehler([_signal(4800)]), tmp_path, "F2"):
            pass
    time.sleep(0.05)
    assert len(_mitschnitt_threads()) == vorher
    meta = json.loads((tmp_path / "F2.json").read_text(encoding="utf-8"))
    assert "Stopp fehlgeschlagen" in meta["quelle_fehler"]
    assert (tmp_path / "F2.wav").exists()


def test_ueberlappende_kennung_vor_quellenstart_gesperrt(tmp_path):
    class ZweiteQuelle(Ersatzquelle):
        def start(self, rueckruf):
            pytest.fail("zweite Quelle trotz belegter Kennung gestartet")

    with Mitschnitt(Ersatzquelle([_signal(480)]), tmp_path, "P01") as erster:
        with pytest.raises(FileExistsError):
            with Mitschnitt(ZweiteQuelle([]), tmp_path, "P01"):
                pass
        with Mitschnitt(Ersatzquelle([]), tmp_path, "P02"):
            pass
    assert erster.ergebnis.sha256 == hashlib.sha256((tmp_path / "P01.wav").read_bytes()).hexdigest()
    assert {x.name for x in tmp_path.iterdir()} == {"P01.wav", "P01.json", "P02.wav", "P02.json"}


def test_startfehler_gibt_kennung_frei(tmp_path):
    with pytest.raises(OSError, match="Geraet belegt"):
        with Mitschnitt(_Startfehler([]), tmp_path, "P01"):
            pass
    with Mitschnitt(Ersatzquelle([]), tmp_path, "P01"):
        pass
    assert (tmp_path / "P01.json").exists()


@pytest.mark.parametrize("endung", ["wav", "json"])
def test_zwischenzeitlich_erstellte_datei_bleibt_erhalten(tmp_path, endung):
    datei = tmp_path / f"P01.{endung}"
    with pytest.raises(FileExistsError):
        with Mitschnitt(Ersatzquelle([_signal(480)]), tmp_path, "P01"):
            datei.write_bytes(b"fremd")
    assert datei.read_bytes() == b"fremd"
    assert not (tmp_path / "P01.lock").exists()


def test_liegengebliebene_reservierung_wird_erklaert_und_nie_aufgeloest(tmp_path):
    # Nach hartem Prozessabbruch bleibt <kennung>.lock; die Meldung muss den Weg nennen (Review Opus 19.12.).
    (tmp_path / "P1.lock").mkdir()
    quelle = Ersatzquelle([_signal(480)])
    with pytest.raises(FileExistsError, match="hart abgebrochen") as info:
        with Mitschnitt(quelle, tmp_path, "P1"):
            pass
    assert "P1.lock" in str(info.value)
    assert (tmp_path / "P1.lock").is_dir()  # nie automatisch entfernt
    assert not quelle.gestoppt and not (tmp_path / "P1.wav").exists()
