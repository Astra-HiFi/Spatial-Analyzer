"""Grenzwertinventur 18.12.2026, Gruppe A. Nur synthetische Eingaben."""

import numpy as np
import pytest

from spatial_analyzer.guided_session import QcThresholds, check_pretrigger_noise
from spatial_analyzer.messkampagne import optionen_soll, sofortpruefung, sollzustand
from spatial_analyzer.pipeline import _lr_verdict
from spatial_analyzer.rew_workspace import RewWorkspace, _gleich
from spatial_analyzer.sub_optimizer import ObjectiveWeights
from spatial_analyzer.target_curve import TargetCurveConfig
from spatial_analyzer.validator import validate_input


def _befund(snr, windows):
    def transport(method, path, body):
        assert method == "GET"
        if path == "/measurements/m":
            return dict(signalToNoisedB=snr, sampleRate=48000, timingReference="Akustische Referenz")
        assert path == "/measurements/m/ir-windows"
        return windows

    return sofortpruefung(RewWorkspace(transport), "m", [])


@pytest.mark.parametrize("snr", [np.nan, np.inf, -np.inf, None, True, 19.99])
def test_snr_unbrauchbar(snr):
    assert _befund(snr, dict(addFDW=False, addMTW=False)).urteil == "wiederholen"


@pytest.mark.parametrize("windows", [None, {}, {"addMTW": False}, {"addFDW": False},
                                     {"addFDW": 0, "addMTW": False}, {"addFDW": False, "addMTW": "false"}])
def test_fenster_unbelegt(windows):
    b = _befund(25, windows)
    assert b.urteil == "wiederholen"
    assert any("Fensterzustand nicht belegt" in g for g in b.gruende)


def test_fenster_und_snr_grenzfall():
    assert _befund(20, dict(addFDW=False, addMTW=False)).urteil == "gut"
    assert _befund(20, dict(addFDW=True, addMTW=False)).urteil == "wiederholen"


@pytest.mark.parametrize("a,b", [(True, 1), (0, False), (True, False), (1, np.inf),
                                 (np.nan, np.nan), (-np.inf, -np.inf), (1, 1.001), (10**400, 1)])
def test_ruecklesen_ungleich(a, b):
    assert not _gleich(a, b)
    assert not _gleich(b, a)


def test_ruecklesen_gueltig():
    assert _gleich(True, True) and _gleich(False, False)
    assert _gleich(1, 1.0000001) and _gleich(48000, 48000.0)


@pytest.mark.parametrize("richtung", ["input", "output"])
def test_kompensation(richtung):
    p = next(p for p in optionen_soll("L", "L", "Acoustic")
             if p.pfad == f"/audio/{richtung}-distortion-compensation-polynomial")
    for v in [{}, {"compensations": {}}, {"compensations": None}]:
        assert not p.pruefe(v)
        assert "unbekannt" in p.beschreibe(v)
    assert p.pruefe({"compensations": {"2": {"polyCoefficients": [1.0], "polyPhases": [0.0]}}})
    assert not p.pruefe({"compensations": {"2": {"polyCoefficients": [0.9]}}})


@pytest.mark.parametrize("start,end,ok", [(0, 20000, True), (0.0, 20000.0, True), (0.5, 20000, False),
                                          (0, 20000.5, False), (False, 20000, False), (0, "20000", False)])
def test_sweep_grenzen(start, end, ok):
    punkte = sollzustand("A", "B", None, schutz_db=85, messgrenze_db=100)
    p = next(p for p in punkte if p.pfad == "/measure/sweep/configuration")
    assert p.pruefe(dict(length="256k", startFrequency=start, endFrequency=end, fillSilenceWithDither=False)) is ok


@pytest.mark.parametrize("feld", ["bass_boost_db", "bass_boost_below_hz", "bass_floor_hz",
                                   "treble_tilt_db_per_decade", "treble_tilt_above_hz"])
@pytest.mark.parametrize("wert", [np.nan, np.inf, -np.inf])
def test_zielkurve(feld, wert):
    with pytest.raises(ValueError, match=feld):
        TargetCurveConfig(**{feld: wert})
    assert TargetCurveConfig(**{feld: getattr(TargetCurveConfig(), feld)}) == TargetCurveConfig()


@pytest.mark.parametrize("a,b", [(-0.1, 1.1), (1.1, -0.1), (np.nan, 1), (0.1, 0.1)])
def test_gewichte(a, b):
    with pytest.raises(ValueError):
        ObjectiveWeights(a, b)
    for w in (0, 0.7, 1):
        assert ObjectiveWeights(w, 1-w).target_weight == w


@pytest.mark.parametrize("wert", [10**400, True, 0, np.nan, np.inf, "1"])
def test_t_e0(wert):
    assert _lr_verdict(0, wert)[0] == "OFFEN"
    assert any(i.path == "lr_check_t_e0_db" for i in validate_input({"lr_check_t_e0_db": wert}))
    assert _lr_verdict(1, 1)[0] == "BESTANDEN"
    assert not any(i.path == "lr_check_t_e0_db" for i in validate_input({"lr_check_t_e0_db": 1}))


@pytest.mark.parametrize("peak", [np.nan, np.inf])
def test_pretrigger_ungueltiger_peak(peak):
    samples = np.full(100, 0.001)
    samples[50] = peak
    assert check_pretrigger_noise(samples, QcThresholds()).severity == "warning"
    samples[50] = 1.0
    assert check_pretrigger_noise(samples, QcThresholds()).severity == "ok"
