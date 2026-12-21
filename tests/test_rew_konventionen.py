"""Unabhängige Anker. Die Sollwerte kommen aus der Aufnahme, nicht aus der Attrappe."""
import json
from pathlib import Path

import numpy as np

from spatial_analyzer import rew_konventionen as rk


def test_konventionen_gegen_b156():
    path = Path(__file__).parents[1] / "docs/belege/rew_rohdaten_b156_20261219.json"
    live = json.loads(path.read_bytes())
    assert live["rew_version"] == "5.40 Beta 156 API 0.9.9"
    assert rk.IR_EINHEIT == live["ir_detail"]["meta"]["unit"]
    assert type(rk.IR_FAKTOR) is np.float32
    assert np.isclose(rk.IR_FAKTOR, live["ir_detail"]["skalierung"], rtol=2e-7, atol=0)
    assert rk.IR_ROH == "/impulse-response?normalised=false"
    assert rk.IR_NORMIERT == "/impulse-response?normalised=true"
    assert rk.FR_LINEAR == "/frequency-response?smoothing=None"
    assert live["fr_gegen_fft"]["frequenzraster_exakt"]
    for name in ("RMS-Mittelwert 1", "fr"):
        antwort = live["rms_average"]["ohne_ir"][name]
        assert rk.OHNE_IR_STATUS == antwort["ir_status"] == antwort["fenster_status"]
        text = json.loads(antwort["ir_kurz"])["message"]
        assert text.split(" uuid ")[1].split(" ", 1)[1] == rk.OHNE_IR_ENDE
        # Die Aufnahme kürzt die Fensterantwort auf 120 Zeichen. Der Text
        # inklusive des abschließenden Anführungszeichens ist vollständig.
        assert antwort["fenster"] == antwort["ir_kurz"][:120]
        assert json.dumps(text) in antwort["fenster"]
    assert rk.SAVE_ALL_STATUS == live["sicherung_mdat"]["save"][0]
    assert rk.LOAD_STATUS == live["sicherung_mdat"]["load"][0]
