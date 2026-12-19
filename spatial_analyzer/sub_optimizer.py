"""Subwoofer-Uebergangs- & Delay-Optimierer (KEF LS50 Wireless + Saxx DS 120 DSP).

Siehe docs/SPECIFICATION.md Abschnitt 3.E und Zwischenstand-Doku Abschnitt
6a/11: vektorisierte Grid-Search ueber den vollen 3D-Suchraum
(Pegel g, Delay tau, Polaritaet p) im Uebergangsbereich 50-120 Hz.

H_Gesamt(f, g, tau, p) = H_LR(f) + p * 10**(g/20) * H_Sub(f) * exp(-j*2*pi*f*tau)

Zielfunktion (verbindlich festgelegt, als Modell-Gewichtung gekennzeichnet -
siehe Zwischenstand-Doku Abschnitt 11, Punkt 1):
70% RMSE zur Zielkurve + 30% raeumliche Streuung ueber alle Positionen.
Das bekannte Modenband 60-62 Hz wird getrennt ausgewiesen, damit eine
Verbesserung/Verschlechterung dort nicht als "Mode behoben" statt als
Interferenzeffekt zwischen zwei Quellen fehlinterpretiert wird.

Sensitivitaet der 70/30-Gewichtung (Prioritaet 6 der Roadmap, Stand
2026-11-22, siehe tests/test_sub_optimizer.py `TestObjectiveWeightSensitivity`
fuer die konkreten, deterministischen Mehrpunkt-Szenarien): die 70/30-
Standardgewichtung selbst wird durch diese Haertungsrunde NICHT veraendert -
untersucht wurde nur, wie empfindlich das gefundene Optimum (Gain/Delay/
Polaritaet) auf eine Variation der Gewichtung reagiert, bei sonst gleichen
synthetischen Eingaben:

- Stabiles Regime: sind alle Positionen identisch (keine raeumliche
  Streuung), ist das Ergebnis exakt gewichtungsinvariant - der
  Streuungsterm ist ueberall 0 und wird dadurch unabhaengig von
  `spatial_weight` neutral.
- Empfindliches Regime: bei spuerbarer Streuung zwischen den Positionen
  (unterschiedliche Phase und/oder Pegel der Sub-Ankopplung je Position)
  kann bereits eine Verschiebung der Gewichtung zwischen z. B. 80/20 und
  70/30 einen anderen Delay-Kandidaten liefern (haeufiger beobachtet als
  ein Polaritaetswechsel bei den hier untersuchten Szenarien). In einem
  der untersuchten Szenarien liegt die Standardgewichtung 70/30 in der
  Mitte eines breiteren, bis 50/50 stabilen Plateaus; direkt daneben
  (z. B. 95/5 oder 40/60) kippt das Optimum bereits auf einen anderen
  Delay-Kandidaten. Das belegt nur, dass 70/30 in DIESEM synthetischen
  Szenario nicht unmittelbar an einer Kipp-Schwelle liegt - keine
  allgemeine Aussage ueber Stabilitaet bei echten Raum-/Fahrzeugdaten.

Alle Befunde hierzu sind ausschliesslich algorithmische Verifikation an
rein synthetischen, konstruierten Testfaellen - keine Aussage ueber ein
reales Fahrzeug- oder Wohnzimmerverhalten, und kein Beleg dafuer, dass
70/30 (oder eine andere Gewichtung) "richtig" ist.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

DEFAULT_GAIN_RANGE_DB = (-6.0, 6.0)
DEFAULT_DELAY_RANGE_MS = (0.0, 20.0)
DEFAULT_POLARITIES = (0.0, 180.0)
DEFAULT_MODE_BAND_HZ = (60.0, 62.0)
DEFAULT_TARGET_WEIGHT = 0.7
DEFAULT_SPATIAL_WEIGHT = 0.3


_MAX_GRID_POINTS = 1_000_000


def _search_grid(name: str, value_range: tuple[float, float], step: float) -> np.ndarray:
    """Suchraster [lo, hi] mit Schrittweite step; ungueltige Angaben sind ein Fehler.

    Ohne diese Pruefung ergaeben vertauschte Grenzen oder eine negative Schrittweite ein
    leeres Raster: Die Suche wuerde keinen Kandidaten pruefen und trotzdem den Default
    (gain=0, delay=0, score=inf) wie ein Ergebnis liefern (Befund Astra 18.12.).
    """
    try:
        lo, hi = (float(v) for v in value_range)
        step = float(step)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name}: Grenzen und Schrittweite muessen Zahlen sein") from None
    if not (np.isfinite(lo) and np.isfinite(hi) and np.isfinite(step)):
        raise ValueError(f"{name}: Grenzen und Schrittweite muessen endlich sein")
    if step <= 0:
        raise ValueError(f"{name}: Schrittweite muss positiv sein, war {step}")
    if lo > hi:
        raise ValueError(f"{name}: untere Grenze {lo} groesser als obere {hi}")
    # Befund Astra 19.12.: np.arange(lo, hi + step / 2, step) lieferte fuer (0, 0.8) mit
    # step 1 das Raster [0, 1] - ein Punkt ueber der Obergrenze. Deshalb Punktzahl explizit
    # bestimmen und Rundungsueberschuss am letzten Punkt auf hi begrenzen.
    n_steps = (hi - lo) / step
    if not np.isfinite(n_steps) or n_steps > _MAX_GRID_POINTS:
        raise ValueError(f"{name}: Suchraster zu gross ({n_steps:.3g} Schritte)")
    n = int(np.floor(n_steps + 1e-9)) + 1
    grid = np.minimum(lo + step * np.arange(n, dtype=np.float64), hi)
    return grid



@dataclass(frozen=True)
class ObjectiveWeights:
    """Bewusst gewaehlte Modell-Gewichtung (keine gemessene/abgeleitete
    Zahl) - siehe Zwischenstand-Doku Abschnitt 11, Punkt 1.

    Unveraendert als 70/30 (`DEFAULT_TARGET_WEIGHT`/`DEFAULT_SPATIAL_WEIGHT`)
    belassen. Siehe Modul-Docstring und tests/test_sub_optimizer.py
    `TestObjectiveWeightSensitivity` fuer die Sensitivitaetsanalyse dieser
    Gewichtung gegenueber 50/50 bis 90/10 an synthetischen Szenarien."""

    target_weight: float = DEFAULT_TARGET_WEIGHT
    spatial_weight: float = DEFAULT_SPATIAL_WEIGHT

    def __post_init__(self) -> None:
        if not (0 <= self.target_weight <= 1 and 0 <= self.spatial_weight <= 1):
            raise ValueError("target_weight und spatial_weight muessen jeweils in [0, 1] liegen")
        total = self.target_weight + self.spatial_weight
        if not np.isclose(total, 1.0):
            raise ValueError(f"target_weight + spatial_weight muss 1.0 ergeben, war {total}")


@dataclass
class SubOptimizerResult:
    best_gain_db: float
    best_delay_ms: float
    best_polarity_deg: float
    best_score: float
    gain_grid_db: np.ndarray
    delay_grid_ms: np.ndarray
    polarity_grid_deg: np.ndarray
    score_grid: np.ndarray
    mode_band_hz: tuple[float, float]
    mode_band_rmse_at_best_db: float


def _complex_sum(
    h_lr: np.ndarray,
    h_sub: np.ndarray,
    gain_db: float,
    delay_ms: float,
    polarity_deg: float,
    freq_hz: np.ndarray,
) -> np.ndarray:
    """Phasenrichtige Summe im Frequenzbereich.

    Haertungshinweis (ab 2026-11-22 verifiziert, siehe test_sub_optimizer.py
    `TestSubSampleDelayPrecision`): `delay_s` ist ein kontinuierlicher
    Gleitkommawert, keine Sample-Index-Grosse - die Verzoegerung wird
    ausschliesslich ueber den linearen Phasenterm `exp(-j*2*pi*f*delay_s)`
    auf die bereits im Frequenzbereich vorliegende Uebertragungsfunktion
    angewendet. Es findet an keiner Stelle eine Rundung auf ganze Samples
    statt (kein `int(delay_s / sample_interval_s)`, kein Array-Verschieben)
    - die Aufloesung ist dadurch ausschliesslich durch die Gleitkomma-
    genauigkeit und die Schrittweite des Such-Grids (`delay_step_ms` in
    `optimize()`) begrenzt, nicht durch die Sample-Periode der zugrunde-
    liegenden Messung.
    """
    polarity = 1.0 if np.isclose(polarity_deg % 360.0, 0.0) else -1.0
    gain_lin = 10.0 ** (gain_db / 20.0)
    delay_s = delay_ms / 1000.0
    return h_lr + polarity * gain_lin * h_sub * np.exp(-2j * np.pi * freq_hz * delay_s)


def optimize(
    freq_hz: np.ndarray,
    h_lr_per_position: np.ndarray,
    h_sub_per_position: np.ndarray,
    target_spl_db: np.ndarray,
    band_hz: tuple[float, float] = (50.0, 120.0),
    mode_band_hz: tuple[float, float] = DEFAULT_MODE_BAND_HZ,
    gain_range_db: tuple[float, float] = DEFAULT_GAIN_RANGE_DB,
    gain_step_db: float = 0.5,
    delay_range_ms: tuple[float, float] = DEFAULT_DELAY_RANGE_MS,
    delay_step_ms: float = 0.2,
    polarities_deg: tuple[float, ...] = DEFAULT_POLARITIES,
    weights: ObjectiveWeights = ObjectiveWeights(),
) -> SubOptimizerResult:
    """3D-Grid-Search ueber (g, tau, p) im Uebergangsband.

    `h_lr_per_position` und `h_sub_per_position`: komplexe Uebertragungs-
    funktionen, Form (n_positions, n_freqs) - siehe complex_response.py zur
    Erzeugung aus SPL/Phase. `target_spl_db`: Zielkurve in dB, Form
    (n_freqs,) (siehe docs/SPECIFICATION.md Abschnitt 3.F - als Modell
    gekennzeichnet).

    Bekannte, dokumentierte Grenze - 360-Grad-Periodizitaet bei schmalen
    Baendern (verifiziert, siehe test_sub_optimizer.py
    `TestNarrowBandDelayAmbiguity`): der Phasenterm `exp(-j*2*pi*f*tau)` ist
    fuer eine EINZELNE Frequenz f periodisch in tau mit Periode 1/f. Fuer ein
    schmales Band (z. B. `DEFAULT_MODE_BAND_HZ` = 60-62 Hz) sind Delays, die
    sich um ein ganzzahliges Vielfaches von ~1/f_mitte unterscheiden (bei
    61 Hz: ~16.39 ms), deshalb NAHEZU, aber nicht exakt, gleichwertig - die
    Scores an solchen Kandidaten liegen typischerweise nur im Bereich von
    1e-4 (Score-Einheiten) auseinander, waehrend ein eindeutig falscher
    Delay (z. B. die halbe Periode) einen um Groessenordnungen schlechteren
    Score ergibt. Diese Mehrdeutigkeit ist eine Eigenschaft der Zielfunktion
    bei schmalen Baendern, kein Implementierungsfehler - `delay_range_ms`
    sollte deshalb nicht pauschal weit ueber mehrere Perioden hinaus
    gewaehlt werden, ohne diese Mehrdeutigkeit beim Interpretieren des
    Ergebnisses zu beruecksichtigen. Alle hierzu gehoerenden Tests sind
    ausschliesslich algorithmische Verifikation an synthetischen Daten,
    keine Aussage ueber ein reales Fahrzeug- oder Wohnzimmerverhalten.
    """
    # _complex_sum kennt nur 0/180 Grad (Vorzeichen); jeder andere Wert wuerde
    # stillschweigend als 180 Grad gerechnet. Phasendrehungen in 45-Grad-
    # Stufen: optimize_phase_only().
    if not polarities_deg:
        raise ValueError("polarities_deg darf nicht leer sein")
    bad = [p for p in polarities_deg if not np.isclose(p % 180.0, 0.0)]
    if bad:
        raise ValueError(
            f"polarities_deg {bad} nicht zulaessig: optimize() kennt nur 0/180 Grad. "
            "Fuer Phasenstufen optimize_phase_only() verwenden."
        )
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    h_lr_per_position = np.asarray(h_lr_per_position, dtype=np.complex128)
    h_sub_per_position = np.asarray(h_sub_per_position, dtype=np.complex128)
    target_spl_db = np.asarray(target_spl_db, dtype=np.float64)

    # Befund #53: volle Formpruefung wie in optimize_phase_only (vorher fehlten
    # ndim und die Spaltenzahl von h_sub).
    if h_lr_per_position.ndim != 2 or h_sub_per_position.shape != h_lr_per_position.shape:
        raise ValueError("h_lr_per_position und h_sub_per_position brauchen gleiche Form (n_positions, n_freqs)")
    if freq_hz.ndim != 1 or target_spl_db.ndim != 1:
        raise ValueError("freq_hz und target_spl_db muessen eindimensional sein")
    n_positions = h_lr_per_position.shape[0]
    # Befund #51: std(ddof=1) ueber eine Position ist NaN, kein Score waere je
    # < inf und das Default-Ergebnis (gain=0, delay=0) saehe gueltig aus.
    if n_positions < 2:
        raise ValueError("mindestens 2 Positionen noetig (raeumliche Streuung)")
    if h_sub_per_position.shape[0] != n_positions:
        raise ValueError("h_lr_per_position und h_sub_per_position brauchen gleich viele Positionen")
    if h_lr_per_position.shape[1] != freq_hz.shape[0] or target_spl_db.shape[0] != freq_hz.shape[0]:
        raise ValueError("freq_hz, h_*_per_position (Spalten) und target_spl_db muessen gleich lang sein")

    band_mask = (freq_hz >= band_hz[0]) & (freq_hz <= band_hz[1])
    if not np.any(band_mask):
        raise ValueError(f"Uebergangsband {band_hz} Hz liegt ausserhalb von freq_hz")
    mode_mask = band_mask & (freq_hz >= mode_band_hz[0]) & (freq_hz <= mode_band_hz[1])

    # Haertung (ab 2026-11-22, Prioritaet 2 der Roadmap): np.mean()/np.std()
    # unten propagieren NaN stillschweigend durch die GESAMTE Zielfunktion -
    # ein einziger NaN-Bin (z. B. aus einer Interpolation ausserhalb des
    # Quellbereichs, siehe grid.py) macht score_grid an jedem Gitterpunkt zu
    # NaN. Da `NaN < best_score` immer False ist, wuerde `best` dann NIE
    # aktualisiert und die Funktion liefert unbemerkt den Default
    # (gain=0, delay=0, erste Polaritaet, score=inf) zurueck, als sei das
    # ein echtes Optimierungsergebnis. Deshalb hier hart und fruehzeitig
    # pruefen, statt das stillschweigend durchzureichen.
    for name, arr in (
        ("h_lr_per_position", h_lr_per_position[:, band_mask]),
        ("h_sub_per_position", h_sub_per_position[:, band_mask]),
        ("target_spl_db", target_spl_db[band_mask]),
        ("freq_hz", freq_hz[band_mask]),
    ):
        if not np.all(np.isfinite(arr)):
            raise ValueError(
                f"{name} enthaelt NaN/Inf innerhalb des Uebergangsbands {band_hz} Hz - "
                "die Grid-Search wuerde sonst stillschweigend einen bedeutungslosen "
                "Default (gain=0, delay=0, score=inf) statt eines echten Ergebnisses "
                "liefern. Bitte vorher interpolieren/maskieren (siehe grid.py) oder "
                "das Band so waehlen, dass es den betroffenen Bereich ausschliesst."
            )

    gains = _search_grid("gain_range_db", gain_range_db, gain_step_db)
    delays = _search_grid("delay_range_ms", delay_range_ms, delay_step_ms)

    best_score = np.inf
    best = (0.0, 0.0, polarities_deg[0])
    score_grid = np.empty((len(polarities_deg), len(gains), len(delays)), dtype=np.float64)

    band_freq = freq_hz[band_mask]
    band_target = target_spl_db[band_mask]

    for pi, p in enumerate(polarities_deg):
        for gi, g in enumerate(gains):
            for di, tau in enumerate(delays):
                total_spl_per_position = np.empty((n_positions, band_freq.size), dtype=np.float64)
                for pos in range(n_positions):
                    h_total = _complex_sum(
                        h_lr_per_position[pos, band_mask],
                        h_sub_per_position[pos, band_mask],
                        g,
                        tau,
                        p,
                        band_freq,
                    )
                    with np.errstate(divide="ignore"):
                        total_spl_per_position[pos, :] = 20.0 * np.log10(
                            np.maximum(np.abs(h_total), 1e-12)
                        )
                mean_over_positions = np.mean(total_spl_per_position, axis=0)
                rmse_to_target = float(np.sqrt(np.mean((mean_over_positions - band_target) ** 2)))
                spatial_std = float(np.mean(np.std(total_spl_per_position, axis=0, ddof=1)))
                score = (
                    weights.target_weight * rmse_to_target + weights.spatial_weight * spatial_std
                )
                score_grid[pi, gi, di] = score
                if score < best_score:
                    best_score = score
                    best = (g, tau, p)

    best_gain, best_delay, best_polarity = best
    mode_band_rmse = _mode_band_rmse(
        freq_hz, h_lr_per_position, h_sub_per_position, target_spl_db, mode_mask,
        best_gain, best_delay, best_polarity,
    )

    if not np.isfinite(best_score):
        raise ValueError("Sub-Optimierung ohne endlichen Score: kein Kandidat ausgewertet")
    return SubOptimizerResult(
        best_gain_db=best_gain,
        best_delay_ms=best_delay,
        best_polarity_deg=best_polarity,
        best_score=best_score,
        gain_grid_db=gains,
        delay_grid_ms=delays,
        polarity_grid_deg=np.asarray(polarities_deg, dtype=np.float64),
        score_grid=score_grid,
        mode_band_hz=mode_band_hz,
        mode_band_rmse_at_best_db=mode_band_rmse,
    )


# Issue #181: Randpruefung des Delay-Suchbereichs (nur Bericht, keine Aenderung der Suche oder eines Gates).
DELAY_CHECK_RANGE_MS = (-250.0, 250.0)  # negativ = L/R verzoegern (Sub kommt spaeter als L/R)
DELAY_CHECK_MIN_LOSS = 0.5  # Hinweisschwelle in Einheiten der Zielfunktion (dB), wie im Befund #181


@dataclass(frozen=True)
class DelayRangeCheck:
    """Ergebnis der erweiterten Delay-Auswertung mit derselben Zielfunktion wie `optimize`."""

    at_upper_edge: bool
    outside_best_delay_ms: float
    outside_best_gain_db: float
    outside_best_polarity_deg: float
    outside_best_score: float
    loss: float  # best_score im Suchbereich minus bestes Ergebnis ausserhalb (>0: ausserhalb besser)

    @property
    def outside_better(self) -> bool:
        return self.loss >= DELAY_CHECK_MIN_LOSS


def _scores_over_delays(
    band_freq: np.ndarray, h_lr: np.ndarray, h_sub: np.ndarray, band_target: np.ndarray,
    gain_db: float, polarity_deg: float, delays_ms: np.ndarray, weights: ObjectiveWeights,
) -> np.ndarray:
    """Zielfunktion von `optimize` fuer viele Delays auf einmal (vektorisiert, gleiche Formel)."""
    polarity = 1.0 if np.isclose(polarity_deg % 360.0, 0.0) else -1.0
    gain_lin = 10.0 ** (gain_db / 20.0)
    phase = np.exp(-2j * np.pi * band_freq[None, :] * (delays_ms[:, None] / 1000.0))  # (D, F)
    total = h_lr[None, :, :] + polarity * gain_lin * h_sub[None, :, :] * phase[:, None, :]  # (D, P, F)
    with np.errstate(divide="ignore"):
        spl = 20.0 * np.log10(np.maximum(np.abs(total), 1e-12))
    mean_over_positions = np.mean(spl, axis=1)
    rmse = np.sqrt(np.mean((mean_over_positions - band_target[None, :]) ** 2, axis=1))
    spatial = np.mean(np.std(spl, axis=1, ddof=1), axis=1)
    return weights.target_weight * rmse + weights.spatial_weight * spatial


def check_delay_range(
    freq_hz: np.ndarray,
    h_lr_per_position: np.ndarray,
    h_sub_per_position: np.ndarray,
    target_spl_db: np.ndarray,
    result: SubOptimizerResult,
    band_hz: tuple[float, float] = (50.0, 120.0),
    check_range_ms: tuple[float, float] = DELAY_CHECK_RANGE_MS,
    weights: ObjectiveWeights = ObjectiveWeights(),
) -> DelayRangeCheck:
    """Issue #181: Wertet dieselbe Zielfunktion ausserhalb des Delay-Suchbereichs von `optimize` aus.

    Gleiche Pegel- und Polaritaetsstufen und gleiche Schrittweite wie `result`, Delays ueber
    `check_range_ms` ohne den eigentlichen Suchbereich. Negative Delays bedeuten, dass L/R
    verzoegert werden muessten (|h_lr + g*h_sub*e^{-jwt}| = |h_lr*e^{jwt} + g*h_sub|). Aendert das
    Ergebnis von `optimize` nicht.
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    band_mask = (freq_hz >= band_hz[0]) & (freq_hz <= band_hz[1])
    h_lr = np.asarray(h_lr_per_position, dtype=np.complex128)[:, band_mask]
    h_sub = np.asarray(h_sub_per_position, dtype=np.complex128)[:, band_mask]
    band_target = np.asarray(target_spl_db, dtype=np.float64)[band_mask]
    band_freq = freq_hz[band_mask]

    grid = np.asarray(result.delay_grid_ms, dtype=np.float64)
    step = float(grid[1] - grid[0]) if grid.size > 1 else 0.2
    lo, hi = float(grid[0]), float(grid[-1])
    n = int(round((check_range_ms[1] - check_range_ms[0]) / step))
    delays = check_range_ms[0] + step * np.arange(n + 1)
    delays = delays[(delays < lo - step / 2) | (delays > hi + step / 2)]

    best = (np.inf, 0.0, 0.0, float(result.polarity_grid_deg[0]))
    if delays.size:
        for p in result.polarity_grid_deg:
            for g in result.gain_grid_db:
                scores = _scores_over_delays(band_freq, h_lr, h_sub, band_target, float(g), float(p), delays, weights)
                i = int(np.argmin(scores))
                if scores[i] < best[0]:
                    best = (float(scores[i]), float(delays[i]), float(g), float(p))
    score, delay, gain, pol = best
    return DelayRangeCheck(
        at_upper_edge=bool(np.isclose(result.best_delay_ms, hi)),
        outside_best_delay_ms=delay,
        outside_best_gain_db=gain,
        outside_best_polarity_deg=pol,
        outside_best_score=score,
        loss=float(result.best_score - score),
    )


def delay_range_notes(check: DelayRangeCheck, search_range_ms: tuple[float, float] = DEFAULT_DELAY_RANGE_MS) -> list[str]:
    """Berichtshinweise zu #181. Leere Liste, wenn das Optimum im Suchbereich liegt."""
    notes: list[str] = []
    if check.outside_better:
        if check.outside_best_delay_ms < 0:
            richtung = f"L/R um {-check.outside_best_delay_ms:.1f} ms verzoegern (Sub kommt spaeter als L/R)"
        else:
            richtung = f"Sub um {check.outside_best_delay_ms:.1f} ms verzoegern"
        notes.append(
            f"Sub-Delay (#181): Das beste Ergebnis liegt ausserhalb des Suchbereichs "
            f"{search_range_ms[0]:g}-{search_range_ms[1]:g} ms: {richtung}, Zielfunktion um "
            f"{check.loss:.1f} dB besser. Der Vorschlag bleibt im Suchbereich. Sub-Laufzeit messen, "
            "bevor der Bereich erweitert oder L/R verzoegert wird."
        )
    elif check.at_upper_edge:
        notes.append(
            f"Sub-Delay (#181): Gewaehltes Delay liegt am oberen Rand des Suchbereichs "
            f"({search_range_ms[1]:g} ms). Ausserhalb kein um mindestens {DELAY_CHECK_MIN_LOSS:g} dB "
            "besseres Ergebnis gefunden."
        )
    return notes


SAXX_PHASE_STEPS_DEG = (0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0)


def _rotated_spl_db(h_lr: np.ndarray, h_sub: np.ndarray, gain_db: float, phase_deg: float) -> np.ndarray:
    """|H_LR + 10**(g/20) * H_Sub * exp(-j*phi)| in dB, Form (n_positions, n_freqs)."""
    h = h_lr + 10.0 ** (gain_db / 20.0) * h_sub * np.exp(-1j * np.deg2rad(phase_deg))
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))


def optimize_phase_only(
    freq_hz: np.ndarray,
    h_lr_per_position: np.ndarray,
    h_sub_per_position: np.ndarray,
    target_spl_db: np.ndarray,
    band_hz: tuple[float, float] = (50.0, 120.0),
    mode_band_hz: tuple[float, float] = DEFAULT_MODE_BAND_HZ,
    gain_range_db: tuple[float, float] = DEFAULT_GAIN_RANGE_DB,
    gain_step_db: float = 0.5,
    phases_deg: tuple[float, ...] = SAXX_PHASE_STEPS_DEG,
    weights: ObjectiveWeights = ObjectiveWeights(),
) -> SubOptimizerResult:
    """Grid-Search ueber (Pegel, Phase) OHNE Delay - fuer Ketten ohne Sub-Delay
    (Saxx DS 120: Phase 0..315 Grad in 45-Grad-Stufen, kein Delay; KEF-Sub-Out
    ohne Delay). Zielfunktion identisch zu optimize() (70/30).

    Modell: frequenzunabhaengige Phasendrehung exp(-j*phi). Ob der Saxx eine
    konstante Drehung oder ein Allpass realisiert und welches Vorzeichen seine
    Phasenangabe hat, ist NICHT hardwarevalidiert - 45/315, 90/270 und
    135/225 Grad koennen vertauscht sein (0 und 180 Grad sind eindeutig).
    Ergebnis: best_delay_ms = 0.0, best_polarity_deg = beste Phase,
    score_grid Form (n_phases, n_gains, 1).
    """
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    h_lr = np.asarray(h_lr_per_position, dtype=np.complex128)
    h_sub = np.asarray(h_sub_per_position, dtype=np.complex128)
    target = np.asarray(target_spl_db, dtype=np.float64)
    if h_lr.ndim != 2 or h_sub.shape != h_lr.shape:
        raise ValueError("h_lr_per_position und h_sub_per_position brauchen gleiche Form (n_positions, n_freqs)")
    if freq_hz.ndim != 1 or target.ndim != 1:
        raise ValueError("freq_hz und target_spl_db muessen eindimensional sein")
    if h_lr.shape[0] < 2:
        raise ValueError("mindestens 2 Positionen noetig (raeumliche Streuung)")
    if h_lr.shape[1] != freq_hz.shape[0] or target.shape[0] != freq_hz.shape[0]:
        raise ValueError("freq_hz, h_*_per_position (Spalten) und target_spl_db muessen gleich lang sein")
    if not phases_deg:
        raise ValueError("phases_deg darf nicht leer sein")
    band = (freq_hz >= band_hz[0]) & (freq_hz <= band_hz[1])
    if not np.any(band):
        raise ValueError(f"Uebergangsband {band_hz} Hz liegt ausserhalb von freq_hz")
    if not (np.all(np.isfinite(h_lr[:, band])) and np.all(np.isfinite(h_sub[:, band]))
            and np.all(np.isfinite(target[band]))):
        raise ValueError(f"NaN/Inf innerhalb des Uebergangsbands {band_hz} Hz")
    mode = band & (freq_hz >= mode_band_hz[0]) & (freq_hz <= mode_band_hz[1])

    gains = _search_grid("gain_range_db", gain_range_db, gain_step_db)
    score_grid = np.empty((len(phases_deg), len(gains), 1), dtype=np.float64)
    best_score, best = np.inf, (0.0, float(phases_deg[0]))
    for pi, phi in enumerate(phases_deg):
        for gi, g in enumerate(gains):
            spl = _rotated_spl_db(h_lr[:, band], h_sub[:, band], g, phi)
            rmse = float(np.sqrt(np.mean((np.mean(spl, axis=0) - target[band]) ** 2)))
            spatial = float(np.mean(np.std(spl, axis=0, ddof=1)))
            score = weights.target_weight * rmse + weights.spatial_weight * spatial
            score_grid[pi, gi, 0] = score
            if score < best_score:
                best_score, best = score, (float(g), float(phi))

    mode_rmse = float("nan")
    if np.any(mode):
        spl = _rotated_spl_db(h_lr[:, mode], h_sub[:, mode], best[0], best[1])
        mode_rmse = float(np.sqrt(np.mean((np.mean(spl, axis=0) - target[mode]) ** 2)))

    if not np.isfinite(best_score):
        raise ValueError("Sub-Optimierung ohne endlichen Score: kein Kandidat ausgewertet")
    return SubOptimizerResult(
        best_gain_db=best[0],
        best_delay_ms=0.0,
        best_polarity_deg=best[1],
        best_score=best_score,
        gain_grid_db=gains,
        delay_grid_ms=np.zeros(1),
        polarity_grid_deg=np.asarray(phases_deg, dtype=np.float64),
        score_grid=score_grid,
        mode_band_hz=mode_band_hz,
        mode_band_rmse_at_best_db=mode_rmse,
    )


def _mode_band_rmse(
    freq_hz: np.ndarray,
    h_lr_per_position: np.ndarray,
    h_sub_per_position: np.ndarray,
    target_spl_db: np.ndarray,
    mode_mask: np.ndarray,
    gain_db: float,
    delay_ms: float,
    polarity_deg: float,
) -> float:
    if not np.any(mode_mask):
        return float("nan")
    n_positions = h_lr_per_position.shape[0]
    mode_freq = freq_hz[mode_mask]
    mode_target = target_spl_db[mode_mask]
    total_spl = np.empty((n_positions, mode_freq.size), dtype=np.float64)
    for pos in range(n_positions):
        h_total = _complex_sum(
            h_lr_per_position[pos, mode_mask],
            h_sub_per_position[pos, mode_mask],
            gain_db,
            delay_ms,
            polarity_deg,
            mode_freq,
        )
        with np.errstate(divide="ignore"):
            total_spl[pos, :] = 20.0 * np.log10(np.maximum(np.abs(h_total), 1e-12))
    mean_over_positions = np.mean(total_spl, axis=0)
    return float(np.sqrt(np.mean((mean_over_positions - mode_target) ** 2)))
