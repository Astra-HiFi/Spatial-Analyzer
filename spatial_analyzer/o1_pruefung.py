"""O1 - messtechnische Sweep-Prüfung (Opus, 20.12.2026). Zweiter unabhängiger Prüfer neben Astra (todo.txt, O-Paket).
Spezifikation: docs/SPECIFICATION.md Abschnitt 3.I.

Prinzip: Der gespielte Sweep ist bekannt. Was nicht zu Sweep, seinen Harmonischen oder seinem Nachhall passt, ist Störung.
Vier Detektoren, alle Schwellen VORAB fest (unten, mit Begründung), nie an A0-Stücken eingestellt:
  Clipping   >= 3 Samples exakt auf dem Betragsmaximum (Plateau). Sauber: Gleichstand am Maximum praktisch unmöglich.
  Aussetzer  Gleitendes Betragsmaximum (Fenster = halbe Periode der Sweep-Frequenz, mind. 0,5 ms) fällt >= 1 ms
             6 dB UNTER das Raumrauschen (digitale Stille), während der Sweep ringsum (20 ms) >= 20 dB darüber liegt.
  Transiente (Klopfen/Rascheln/Sonstiges) STFT-Bins außerhalb der Sweep-Maske (Grundton + 2..6. Harmonische, +-10 %,
             mind. 3 Bins), die >= 10 dB über ihrem zeitlichen Median (+-150 ms) UND >= 10 dB über dem Grundrauschen
             liegen; >= 8 solche Bins in einem Rahmen = Treffer. Nachhall steigt nie sprunghaft an, der Sweep ist maskiert.
  Brummen    Linie bei 50/100/150 Hz (+-0,3 Hz) mit Prominenz >= 12 dB gegen 0,8-3 Hz Nachbarschaft UND >= 10 dB über der
             Prominenz in der Ruhe-Referenz (Brumm-Ruhepegel vor der Reihe), bewertet nur im Sweep-Teil ab 1 kHz bis
             Stückende. Raummoden sind breiter als 0,8 Hz. Zeitangabe 0-99 s = ganzes Stück (Platzhalter).
  Transienten-Referenz: Referenz-Sweeps vor der Reihe (Kette normal); Ereignisse ganz in Kettenzonen = "Kette".
Geprüft nur mit >= 1 s Vorlauf, >= 1,2 s Nachlauf und 9 s Ruhe-Referenz; diese Bedingungen erzwingt o1_live.py.
Nicht beurteilbar: Sweep nicht sicher gefunden (Korrelationsspitze < 10x Median).
Art Klopfen/Rascheln ist nur Zusatzangabe (Dauer < 0,25 s und Schwerpunkt < 2,5 kHz -> Klopfen).

Aufruf A0-a: python o1_pruefung.py <ordner> --sweep Pruefsweep.wav --ruhe Ruhe_Referenz.wav --out A0_URTEILE_O1.csv
Die Stücke werden in 1-s-Stücken eingespeist (wie live, #258); gemessen wird die Zeit vom letzten Stück bis zum Urteil.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import stft

FS = 48000
F1, F2 = 20.0, 20000.0
# --- Schwellen (vorab fest, 20.12.2026) ---
KORR_MIN = 10.0
CLIP_MIN_SAMPLES = 3
AUS_MIN_MS, AUS_UMGEBUNG_DB, AUS_RAUSCH_DB = 1.0, 20.0, 6.0  # Lücke >= 1 ms, 6 dB UNTER Rauschen
TR_NF, TR_HOP, TR_MED_S = 1024, 256, 0.150
TR_UEBER_MED_DB, TR_UEBER_RAUSCH_DB, TR_MIN_BINS = 10.0, 10.0, 8
TR_FMIN, TR_FMAX = 100.0, 16000.0
TR_UEBER_REF_DB = 10.0  # über der Referenz (Median der Referenz-Sweeps vor der Reihe, gleiche Kette)
REF_VOR, REF_NACH = 1.0, 1.2
KETTE_RAND_S = 0.030  # Kettenzone +-30 ms
BR_LINIEN, BR_PROM_DB, BR_UEBER_REF_DB = (50.0, 100.0, 150.0), 12.0, 10.0  # 10: Streuung im Abschnitt bis ~8,4 dB (Entw.)
BR_AB_HZ = 1000.0


@dataclass
class Ereignis:
    art: str
    start_s: float
    ende_s: float
    staerke_db: float


@dataclass
class Urteil:
    urteil: str
    ereignisse: list[Ereignis] = field(default_factory=list)
    bemerkung: str = ""
    latenz_s: float = 0.0


def _db(x: float) -> float:
    return float(10 * np.log10(max(x, 1e-30)))


def finde_start(x: np.ndarray, sweep: np.ndarray) -> tuple[int, float]:
    m = 1 << int(np.ceil(np.log2(len(x) + len(sweep))))
    k = np.abs(np.fft.irfft(np.fft.rfft(x, m) * np.conj(np.fft.rfft(sweep, m)), m)[: len(x)])
    i = int(np.argmax(k))
    return i, float(k[i] / (np.median(k) + 1e-30))


def f_sweep(t: np.ndarray, T: float) -> np.ndarray:
    """Momentanfrequenz des Log-Sweeps; außerhalb [0, T] NaN."""
    f = F1 * np.exp(t / T * np.log(F2 / F1))
    return np.where((t >= 0) & (t <= T), f, np.nan)


def pruefe_clipping(x: np.ndarray) -> list[Ereignis]:
    m = float(np.max(np.abs(x)))
    idx = np.flatnonzero(np.abs(x) >= m * (1 - 1e-6))
    if len(idx) >= CLIP_MIN_SAMPLES:
        return [Ereignis("Clipping", idx[0] / FS, idx[-1] / FS, float(len(idx)))]
    return []


def pruefe_aussetzer(x: np.ndarray, s0: int, n: int) -> list[Ereignis]:
    """Aussetzer = digitale Stille mitten im Sweep: gleitendes Betragsmaximum (Fenster = halbe Periode der momentanen
    Sweep-Frequenz, mind. 0,5 ms) fällt UNTER das Raumrauschen (Hälfte des typischen 0,5-ms-Maximums vor dem Sweep),
    während der Sweep ringsum >= 20 dB darüber liegt. Hilbert-Hüllkurve ungeeignet (nicht lokal, streut in Lücken)."""
    from scipy.ndimage import maximum_filter1d
    vor = np.abs(x[: max(0, s0 - int(0.05 * FS))])
    if len(vor) < FS // 10:
        return []
    rausch = float(np.median(maximum_filter1d(vor, 24)))
    a, b = s0 + int(0.05 * FS), min(len(x), s0 + n - int(0.05 * FS))
    fs_t = f_sweep((np.arange(a, b) - s0) / FS, n / FS)
    fenster = np.maximum(24, np.ceil(0.5 * FS / fs_t)).astype(int)
    stufen = 24 * 2 ** np.arange(0, 8)  # 0,5 ms ... 64 ms
    wahl = np.searchsorted(stufen, fenster)
    ax = np.abs(x[a:b])
    rmax = np.empty(b - a)
    for i, w in enumerate(stufen):
        sel = wahl == i
        if sel.any():
            rmax[sel] = maximum_filter1d(ax, int(w))[sel]
    umg = maximum_filter1d(ax, int(0.02 * FS))
    tief = (rmax <= rausch * 10 ** (-AUS_RAUSCH_DB / 20)) & (umg >= rausch * 10 ** (AUS_UMGEBUNG_DB / 20))
    kanten = np.flatnonzero(np.diff(np.concatenate(([0], tief.astype(np.int8), [0]))))
    out = []
    for p, q in zip(kanten[::2], kanten[1::2]):
        w = int(stufen[min(wahl[p], len(stufen) - 1)])
        dauer = (q - p + w) / FS  # Kern + Fensterbreite = Lückenlänge
        if dauer * 1000 >= AUS_MIN_MS:
            out.append(Ereignis("Aussetzer", (a + p - w // 2) / FS, (a + q + w // 2) / FS, round(dauer * 1000, 1)))
    return out

def ausschnitt(x: np.ndarray, s0: int, n: int) -> np.ndarray:
    """Sweep-bezogenes Fenster [s0 - VOR, s0 + n + NACH], fehlende Teile mit Nullen (gleiches Raster für Referenz)."""
    a, b = s0 - int(REF_VOR * FS), s0 + n + int(REF_NACH * FS)
    out = np.zeros(b - a)
    q0, q1 = max(a, 0), min(b, len(x))
    out[q0 - a:q1 - a] = x[q0:q1]
    return out


def spektrogramm(seg: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    f, t, Z = stft(seg, FS, window="hann", nperseg=TR_NF, noverlap=TR_NF - TR_HOP, boundary=None, padded=False)  # pyright: ignore[reportArgumentType]
    return f, t, np.abs(Z) ** 2


def referenz_spektrum(refs: list[np.ndarray], sweep: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Median der Referenz-Sweeps (Kette normal), sweep-bezogen ausgerichtet, je Referenz auf gleiche Sweep-Energie
    normiert, dann +-1 Rahmen/+-1 Bin maximiert (Ausrichtungsreserve)."""
    if not refs:
        return None
    S = []
    for r in refs:
        s0, q = finde_start(r, sweep)
        if q < KORR_MIN:
            continue
        f, t, P = spektrogramm(ausschnitt(r, s0, len(sweep)))
        S.append(P / np.sum(P))
    if not S:
        return None
    # Entwicklung 20.12. (nur Nicht-A0-Daten): Kettenereignisse (JBL bei ~105-120 Hz) sind rauschartig und schwanken
    # je Sweep um +-4 dB -> Median reicht nicht. Je Referenz Maximum über +-1 Rahmen/Bin, dann über die Referenzen
    # der zweitgrößte Wert (ein Einzelgeräusch in nur einer Referenz maskiert nichts). Ab 2 Referenzen.
    from scipy.ndimage import maximum_filter
    M = np.sort(np.stack([maximum_filter(s, size=(3, 3)) for s in S]), axis=0)
    # Kettenzonen je Referenz einzeln (Hüllkurve glättet Sprünge weg), Vereinigung über alle Referenzen.
    T = len(sweep) / FS
    zone = np.any([kettenzonen(s, f, t - REF_VOR, T) for s in S], axis=0)  # pyright: ignore[reportPossiblyUnboundVariable, reportArgumentType]
    return (M[-2] if len(M) >= 2 else M[-1]), zone


def kettenzonen(ref: np.ndarray | None, f: np.ndarray, t_rel: np.ndarray, T: float) -> np.ndarray:
    """Rahmen, in denen die Kette selbst (in den Referenzen) breitbandig außerhalb der Sweep-Maske Energie erzeugt
    (>= TR_MIN_BINS Bins >= 10 dB über dem Referenz-Rauschen), +-KETTE_RAND_S erweitert. Ereignisse ganz darin = 'Kette'."""
    if ref is None:
        return np.zeros(len(t_rel), dtype=bool)
    vor = t_rel < -0.05
    rausch = np.median(ref[:, vor], axis=1) if np.sum(vor) >= 10 else np.percentile(ref, 10, axis=1)
    maske = sweep_maske(f, f_sweep(t_rel, T))
    band = (f >= TR_FMIN) & (f <= TR_FMAX)
    med = median_filter(ref, size=(1, 2 * int(TR_MED_S * FS / TR_HOP) + 1), mode="nearest")
    # gleiche Regel wie ein Treffer (plötzlicher Anstieg über zeitlichen Median UND über Rauschen), nur auf der Referenz
    sprung = (ref > med * 10 ** (TR_UEBER_MED_DB / 10)) & (ref > rausch[:, None] * 10 ** (TR_UEBER_RAUSCH_DB / 10))
    aktiv = (sprung & ~maske & band[:, None]).sum(axis=0) >= TR_MIN_BINS
    rand = int(KETTE_RAND_S * FS / TR_HOP)
    from scipy.ndimage import binary_dilation
    return binary_dilation(aktiv, iterations=rand) if aktiv.any() else aktiv


def sweep_maske(f: np.ndarray, fs_t: np.ndarray) -> np.ndarray:
    df = f[1]
    maske = np.zeros((len(f), len(fs_t)), dtype=bool)
    for j, fs in enumerate(fs_t):
        if np.isnan(fs):
            continue
        for h in range(1, 7):
            maske[:, j] |= np.abs(f - h * fs) <= max(0.10 * h * fs, 3 * df)
    return maske


def pruefe_transienten(x: np.ndarray, s0: int, T: float, refpaar: tuple[np.ndarray, np.ndarray] | None) -> list[Ereignis]:
    ref, refzone = refpaar if refpaar is not None else (None, None)
    seg = ausschnitt(x, s0, round(T * FS))
    f, t, P = spektrogramm(seg)
    t = t + (s0 / FS - REF_VOR)  # Zeit im Stück
    vor = t < s0 / FS - 0.05
    rausch_bin = np.median(P[:, vor], axis=1) if np.sum(vor) >= 10 else np.percentile(P, 10, axis=1)
    med = median_filter(P, size=(1, 2 * int(TR_MED_S * FS / TR_HOP) + 1), mode="nearest")
    erwartet = ref * np.sum(P) if ref is not None and ref.shape == P.shape else None
    maske = sweep_maske(f, f_sweep(t - s0 / FS, T))
    zone = refzone if erwartet is not None and refzone is not None else np.zeros(len(t), dtype=bool)
    band = (f >= TR_FMIN) & (f <= TR_FMAX)
    hit = (P > med * 10 ** (TR_UEBER_MED_DB / 10)) & (P > rausch_bin[:, None] * 10 ** (TR_UEBER_RAUSCH_DB / 10))
    hit &= ~maske & band[:, None]
    if erwartet is not None:  # was die Kette bei dieser Sweep-Zeit normal liefert, ist keine Störung
        hit &= P > erwartet * 10 ** (TR_UEBER_REF_DB / 10)
    anz = hit.sum(axis=0)
    rahmen = np.flatnonzero(anz >= TR_MIN_BINS)
    if len(rahmen) == 0:
        return []
    gruppen, cur = [], [rahmen[0]]
    for r in rahmen[1:]:
        if (r - cur[-1]) * TR_HOP / FS <= 0.05:
            cur.append(r)
        else:
            gruppen.append(cur)
            cur = [r]
    gruppen.append(cur)
    out = []
    for g in gruppen:
        ts, te = t[g[0]] - TR_NF / 2 / FS, t[g[-1]] + TR_NF / 2 / FS
        ex = (P[:, g] * hit[:, g]).sum(axis=1)
        schwer = float((f * ex).sum() / (ex.sum() + 1e-30))
        art = "Klopfen" if (te - ts) < 0.25 and schwer < 2500 else ("Rascheln" if schwer >= 1000 else "Sonstiges")
        if zone[g].all():
            art = "Kette"  # liegt ganz in einer Kettenzone der Referenzen: protokolliert, keine Störung
        out.append(Ereignis(art, float(max(0.0, ts)), float(te), float(anz[g].max())))
    return out


def brumm_prominenz(x: np.ndarray) -> dict[float, float]:
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / FS)
    out = {}
    for fl in BR_LINIEN:
        spitze = X[np.abs(f - fl) <= 0.3].max()
        nb = X[(np.abs(f - fl) >= 0.8) & (np.abs(f - fl) <= 3.0)]
        out[fl] = _db(spitze) - _db(float(np.median(nb)))
    return out


def pruefe_brummen(x: np.ndarray, ref_prom: dict[float, float] | None) -> list[Ereignis]:
    prom = brumm_prominenz(x)
    for fl, p in prom.items():
        ref = ref_prom.get(fl, -np.inf) if ref_prom else -np.inf
        if p >= BR_PROM_DB and p >= ref + BR_UEBER_REF_DB:
            return [Ereignis("Brummen", 0.0, 99.0, p)]  # liegt über dem ganzen Stück
    return []


class O1Pruefer:
    """Einspeisen in Stücken (live wie #258), Urteil mit fertig()."""

    def __init__(self, sweep: np.ndarray, ruhe: np.ndarray | None = None, referenzen: list[np.ndarray] | None = None):
        self.sweep = np.asarray(sweep, dtype=np.float64)
        self.ref_prom = brumm_prominenz(ruhe) if ruhe is not None else None
        self.ref_spek = referenz_spektrum([np.asarray(r, dtype=np.float64) for r in referenzen or []], self.sweep)
        self.stuecke: list[np.ndarray] = []

    def einspeisen(self, stueck: np.ndarray) -> None:
        self.stuecke.append(np.asarray(stueck, dtype=np.float64))

    def fertig(self) -> Urteil:
        t0 = time.perf_counter()
        x = np.concatenate(self.stuecke) if self.stuecke else np.zeros(0)
        self.stuecke = []
        u = self._urteil(x)
        u.latenz_s = time.perf_counter() - t0
        return u

    def _urteil(self, x: np.ndarray) -> Urteil:
        n = len(self.sweep)
        if len(x) < n:
            return Urteil("nicht_beurteilbar", bemerkung="Aufnahme kürzer als Sweep")
        s0, q = finde_start(x, self.sweep)
        if q < KORR_MIN:
            return Urteil("nicht_beurteilbar", bemerkung=f"Sweep nicht sicher gefunden (Güte {q:.1f})")
        ev = pruefe_clipping(x) + pruefe_aussetzer(x, s0, n)
        # Brummen nur, wo der Sweep weit weg ist (ab 1 kHz bis Stückende): 50-150 Hz samt Nachhall abgeklungen.
        # Entwicklung 20.12.: synthetischer Sweep mit voller Bassenergie verdeckte die Linie (wichtig für März mit Sub).
        ab = s0 + int(n * np.log(BR_AB_HZ / F1) / np.log(F2 / F1))
        ev += pruefe_transienten(x, s0, n / FS, self.ref_spek) + pruefe_brummen(x[ab:], self.ref_prom)
        kette = [e for e in ev if e.art == "Kette"]
        ev = [e for e in ev if e.art != "Kette"]
        bem = f"Start {s0 / FS:.3f} s, Güte {q:.0f}" + (f", Kette {len(kette)}x" if kette else "")
        return Urteil("stoerung" if ev else "sauber", ev, bemerkung=bem)


RANG = {"Clipping": 0, "Aussetzer": 1, "Brummen": 2, "Klopfen": 3, "Rascheln": 3, "Sonstiges": 4, "Kette": 5}


def main() -> None:
    import soundfile as sf  # nur für den Dateiaufruf (Abhängigkeit in pyproject.toml)

    ordner = Path(sys.argv[1])
    opt = {k: sys.argv[sys.argv.index(k) + 1] for k in ("--sweep", "--ruhe", "--out") if k in sys.argv}
    sweep, fs = sf.read(ordner / opt.get("--sweep", "Pruefsweep.wav"))
    assert fs == FS
    ruhe = sf.read(ordner / opt["--ruhe"])[0] if "--ruhe" in opt else None
    refs = [sf.read(p)[0] for p in sorted(ordner.glob("Referenz_*.wav"))]
    print(f"Referenz-Sweeps: {len(refs)}, Ruhe-Referenz: {ruhe is not None}")
    pr = O1Pruefer(sweep, ruhe, refs)
    zeilen = ["datei;urteil;art;start_s;ende_s;sicherheit;bemerkung"]
    for w in sorted(ordner.glob("A0_*.wav")):
        x, fs = sf.read(w)
        assert fs == FS
        for i in range(0, len(x), FS):
            pr.einspeisen(x[i:i + FS])
        u = pr.fertig()
        if u.ereignisse:
            e = min(u.ereignisse, key=lambda e: (RANG[e.art], -e.staerke_db))
            weitere = ",".join(f"{o.art}@{o.start_s:.2f}" for o in u.ereignisse if o is not e)
            zeilen.append(f"{w.name};stoerung;{e.art};{e.start_s:.3f};{e.ende_s:.3f};;"
                          f"{u.bemerkung} | Latenz {u.latenz_s:.2f} s" + (f" | weitere {weitere}" if weitere else ""))
        else:
            zeilen.append(f"{w.name};{u.urteil};;;;;{u.bemerkung} | Latenz {u.latenz_s:.2f} s")
    ziel = ordner / opt.get("--out", "A0_URTEILE_O1.csv")
    ziel.write_text("\n".join(zeilen) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(zeilen) - 1} Urteile -> {ziel}")


if __name__ == "__main__":
    main()
