import base64

import numpy as np
import pytest

from spatial_analyzer.kampagne_auswertung import auswerten, bandpegel, seite


def _kurve(spl, f=None):
    f = np.arange(1, 4001) * 5.0 if f is None else f
    return {"uuid": "u", "titel": "t", "f": f, "spl": np.asarray(spl, dtype=float), "glaettung": None}


def test_bandpegel_energetisch():
    f = np.array([100.0, 150.0])
    assert abs(bandpegel(f, np.array([0.0, 0.0]), 60, 200)) < 1e-12
    assert abs(bandpegel(f, np.array([0.0, -300.0]), 60, 200) - 10 * np.log10(0.5)) < 1e-9


def test_wiederholbarkeit_und_gesamtpegel_getrennt():
    f = np.arange(1, 4001) * 5.0
    a = np.zeros_like(f)
    b = a + 4.0  # nur lauter: Klang gleich
    c = a.copy()
    c[(f >= 20) & (f < 60)] += 10.0  # Tiefbass weicht ab
    erg = auswerten([_kurve(a, f), _kurve(b, f), _kurve(c, f)], gleiche_stelle=True)
    assert erg.beurteilbar and abs(erg.gesamtpegel_unterschied_db - 4.0) < 1e-9
    st = {x["bereich"]: x for x in erg.bereiche}
    assert st["Mitten"]["streuung_db"] < 1e-9 and st["Mitten"]["urteil"] == "wiederholbar"
    assert st["Tiefbass"]["urteil"] == "schwankt stark"
    assert "Wiederholbarkeit" in seite(erg)[0]


def test_nicht_beurteilbar_bei_einer_messung_oder_anderem_raster():
    f = np.arange(1, 4001) * 5.0
    assert not auswerten([_kurve(np.zeros_like(f), f)], False).beurteilbar
    g = np.arange(1, 4001) * 5.5
    erg = auswerten([_kurve(np.zeros_like(f), f), _kurve(np.zeros_like(g), g)], False)
    assert not erg.beurteilbar and "Frequenzraster" in erg.grund


@pytest.mark.parametrize("unit", ["SPL", "dBFS", None])
def test_lies_kurven_ueber_workspace(unit):
    from spatial_analyzer.rew_client import RewApiError
    from spatial_analyzer.kampagne_auswertung import lies_kurven
    from spatial_analyzer.rew_workspace import RewWorkspace
    spl = np.full(10, 60.0, dtype=">f4").tobytes()

    def t(method, path, body):
        if path == "/version":
            return {"message": "5.40 Beta 154 API 0.9.9"}
        if path in ("/application/warnings", "/application/errors"):
            return []
        if path == "/measurements":
            return {}
        if path.endswith("/frequency-response"):
            fr = {"magnitude": base64.b64encode(spl).decode(), "startFreq": 0.5,
                  "freqStep": 0.5, "smoothing": "None"}
            if unit is not None:
                fr["unit"] = unit
            return fr
        return {}
    with RewWorkspace(t, warte_s=0) as ws:
        if unit != "SPL":
            with pytest.raises(RewApiError, match="Einheit.*SPL"):
                lies_kurven(ws, ["x"])
            return
        k = lies_kurven(ws, ["x"])
        kp = lies_kurven(ws, ["x", "y"], ["Pos1", "Pos3"])
        with pytest.raises(ValueError, match="gleich lang"):
            lies_kurven(ws, ["x", "y"], ["Pos1"])
    assert k[0]["freqStep"] == 0.5 and k[0]["spl"].shape == (10,)
    assert "position" not in k[0]
    # #251: Messplan-Position wandert in die Datengrundlage
    from spatial_analyzer.kampagne_auswertung import auswerten
    assert [d["position"] for d in auswerten(kp, gleiche_stelle=False).datengrundlage] == ["Pos1", "Pos3"]
