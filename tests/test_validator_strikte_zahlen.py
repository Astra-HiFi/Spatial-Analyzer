"""Befund Astra 18.12.: bool/str duerfen Mess- und Raumwerte nicht per float() bestehen."""
import json

import pytest

from spatial_analyzer.models import FrequencyGrid, RoomModel
from spatial_analyzer.pipeline import run_pipeline
from spatial_analyzer.validator import validate_input
from tests.test_pipeline import _synthetic_position


def _data():
    positions = [_synthetic_position(f"p{i}") for i in range(3)]
    return {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}


def _fehler(data):
    return [str(i) for i in validate_input(data) if i.severity == "error"]


def test_gueltige_eingabe_ohne_fehler():
    assert _fehler(_data()) == []


@pytest.mark.parametrize("feld", ["freq_hz", "spl_db"])
@pytest.mark.parametrize("wert", [True, False, "70.0"])
def test_messwerte_bool_oder_str_sind_fehler(feld, wert):
    data = _data()
    data["positions"][0]["l"][feld][5] = wert
    assert any("nicht-numerisch" in f for f in _fehler(data))


@pytest.mark.parametrize("wert", [True, "2.4"])
def test_raummass_bool_oder_str_ist_fehler(wert):
    data = _data()
    data["room_dimensions_m"][2] = wert
    assert any("room_dimensions_m" in f and "nicht-numerisch" in f for f in _fehler(data))


def test_pipeline_weist_bool_raummass_ab(tmp_path):
    data = _data()
    data["room_dimensions_m"][0] = True
    path = tmp_path / "in.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    # Vor #122 greift RoomModel, danach schon validate_input in run_pipeline.
    with pytest.raises(ValueError, match="room_dimensions_m|length_m muss eine Zahl sein"):
        run_pipeline(path, tmp_path / "out")


@pytest.mark.parametrize("wert", [True, "5.72"])
def test_roommodel_weist_nicht_zahlen_ab(wert):
    with pytest.raises(ValueError, match="muss eine Zahl sein"):
        RoomModel(length_m=wert, width_m=3.72, height_m=2.40)


def test_roommodel_nimmt_numpy_zahlen():
    import numpy as np

    RoomModel(length_m=np.float64(5.72), width_m=np.int64(4), height_m=2.40)


@pytest.mark.parametrize("grenze", ["valid_start_hz", "valid_end_hz"])
@pytest.mark.parametrize("wert", [float("nan"), float("inf"), float("-inf"), True, "100"])
def test_frequencygrid_grenzen_endlich_und_numerisch(grenze, wert):
    with pytest.raises(ValueError, match=grenze):
        FrequencyGrid([20.0, 100.0, 1000.0], **{grenze: wert})


def test_frequencygrid_gueltige_grenzen():
    import numpy as np

    g = FrequencyGrid([20.0, 100.0, 1000.0], valid_start_hz=50, valid_end_hz=np.float64(900.0))
    assert g.valid_mask.tolist() == [False, True, False]


def _mit_ir(start):
    data = _data()
    ir = {"samples": [0.0, 1.0, 0.5, 0.1], "sample_interval_s": 1 / 48000}
    if start is not ...:
        ir["start_time_s"] = start
    data["positions"][0]["l"]["impulse_response"] = ir
    return data


@pytest.mark.parametrize("start", [float("nan"), float("inf"), True, "0.1"])
def test_validator_start_time_s_endlich(start):
    assert any("start_time_s" in f for f in _fehler(_mit_ir(start)))


@pytest.mark.parametrize("start", [..., None, -0.01, 0])
def test_validator_start_time_s_optional_oder_zahl(start):
    assert not any("start_time_s" in f for f in _fehler(_mit_ir(start)))


@pytest.mark.parametrize("start", [float("nan"), True, "0.1"])
def test_impulse_response_data_start_time_s(start):
    from spatial_analyzer.models import ImpulseResponseData

    with pytest.raises(ValueError, match="start_time_s"):
        ImpulseResponseData(samples=[0.0, 1.0], sample_interval_s=1 / 48000, start_time_s=start)


@pytest.mark.parametrize("start", [None, True, float("inf"), "0.1"])
def test_rew_import_start_time_s(start):
    from spatial_analyzer.rew_import import RewImportError, _ir_start_time_s

    ir = {} if start is None else {"start_time_s": start}
    with pytest.raises(RewImportError, match="start_time_s"):
        _ir_start_time_s(ir, "B_L")
    assert _ir_start_time_s({"start_time_s": -0.005}, "B_L") == -0.005


@pytest.mark.parametrize("start", [None, True, float("nan")])
def test_guided_session_peak_time_start_time_s(start):
    from spatial_analyzer.guided_session import ir_peak_time_s

    ir = {"samples": [0.0, 1.0, 0.2], "sample_interval_s": 1 / 48000}
    if start is not None:
        ir["start_time_s"] = start
    with pytest.raises(ValueError, match="start_time_s"):
        ir_peak_time_s(ir)


# Befund Astra PR #244: ein JSON-Integer ausserhalb des float-Bereichs darf validate_input
# nicht mit OverflowError abbrechen, sondern muss ein regulaerer Validierungsfehler sein.
RIESIG = json.loads("1" + "0" * 400)


@pytest.mark.parametrize("ort", ["freq_hz", "spl_db", "phase_deg", "room", "ir_sample", "ir_dt", "ir_start"])
def test_riesiger_integer_ist_validierungsfehler(ort):
    data = _data()
    ch = data["positions"][0]["l"]
    ir = {"samples": [0.0, 1.0, 0.5], "sample_interval_s": 1 / 48000}
    if ort in ("freq_hz", "spl_db", "phase_deg"):
        ch[ort][5] = RIESIG
    elif ort == "room":
        data["room_dimensions_m"][1] = RIESIG
    else:
        key = {"ir_sample": "samples", "ir_dt": "sample_interval_s", "ir_start": "start_time_s"}[ort]
        ir[key] = [0.0, RIESIG] if key == "samples" else RIESIG
        ch["impulse_response"] = ir
    assert _fehler(data), ort


@pytest.mark.parametrize("bau", ["room", "grid", "start"])
def test_riesiger_integer_in_modellen_ist_valueerror(bau):
    from spatial_analyzer.models import ImpulseResponseData

    with pytest.raises(ValueError, match="endlich"):
        if bau == "room":
            RoomModel(length_m=RIESIG, width_m=3.72, height_m=2.40)
        elif bau == "grid":
            FrequencyGrid([20.0, 100.0, 1000.0], valid_end_hz=RIESIG)
        else:
            ImpulseResponseData(samples=[0.0, 1.0], sample_interval_s=1 / 48000, start_time_s=RIESIG)


# Befund Astra PR #244: direkte Modellkonstruktion, nicht nur ueber den Validator.
@pytest.mark.parametrize("feld", ["sample_interval_s", "measurement_delay_s", "spl_offset_db"])
@pytest.mark.parametrize("wert", [True, "0.001", float("nan"), float("inf"), RIESIG])
def test_impulse_response_data_zahlenfelder_direkt(feld, wert):
    from spatial_analyzer.models import ImpulseResponseData

    kwargs = {"samples": [0.0, 1.0, 0.5], "sample_interval_s": 1 / 48000, feld: wert}
    with pytest.raises(ValueError, match=feld):
        ImpulseResponseData(**kwargs)


@pytest.mark.parametrize("wert", [True, 1.0, -1, 3, "1"])
def test_impulse_response_data_peak_index_direkt(wert):
    from spatial_analyzer.models import ImpulseResponseData

    with pytest.raises(ValueError, match="peak_index"):
        ImpulseResponseData(samples=[0.0, 1.0, 0.5], sample_interval_s=1 / 48000, peak_index=wert)


def test_impulse_response_data_gueltige_werte_bleiben():
    import numpy as np

    from spatial_analyzer.models import ImpulseResponseData

    ir = ImpulseResponseData(samples=[0.0, 1.0, 0.5], sample_interval_s=np.float64(1 / 48000),
                             start_time_s=-0.01, measurement_delay_s=0, spl_offset_db=-3, peak_index=np.int64(1))
    assert ir.sample_interval_s == pytest.approx(1 / 48000) and ir.peak_index == 1
    assert ImpulseResponseData(samples=[0.0, 1.0, 0.5], sample_interval_s=1e-5).peak_index == 1
