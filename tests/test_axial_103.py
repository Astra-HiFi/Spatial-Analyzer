"""#103: bekannte Knoten, unabhängige IRs und unveränderte Filterentscheidungen."""

import json
import math

import numpy as np
import pytest

from spatial_analyzer import axial_diagnosis as axial
from spatial_analyzer import cli, pipeline, rew_client
from spatial_analyzer.models import RoomModel
from spatial_analyzer.validator import validate_input
from tests.test_pipeline import _synthetic_ir_with_slow_decay, _synthetic_position
from tests.test_rew_import import FakeRewClient, _lr_entries, _manifest

LENGTH = 343 / 60  # zweite Längsmode bei 60 Hz
ROOM = RoomModel(LENGTH, 4, 2.5)
GEOMETRY = {
    "source_positions_m": {"l": [0, 1.4, 0], "r": [2, 0, 0]},
    "dimension_ranges_m": {"length": [5.5, 5.8], "width": [4, 4], "height": [2.5, 2.5]},
}


def _flat(t=None):
    entry = {"freq_hz": list(range(20, 201)), "spl_db": [70.0] * 181}
    if t is not None:
        entry["impulse_response"] = _synthetic_ir_with_slow_decay(true_tau_60db=t)
    return entry


def _diagnose(positions, geometry=GEOMETRY):
    return axial.diagnose_axial(positions, ROOM, geometry, pipeline.MODE_BAND_HZ)


def _second(diag):
    return {(r["position"], r["quelle"]): r for r in diag["faelle"] if r["mode"] == "length_2"}


def test_minimum_interior_both_nodes_and_boundary():
    # Bei D=6 liegen beide Knoten im Inneren. Beide Endwerte liegen über 0,12.
    for y in (1.5, 4.5):
        assert all(abs(math.cos(2 * math.pi * y / d)) > 0.12 for d in (5, 7))
        assert axial.minimum_coupling(y, 2, [5, 7]) == 0
    assert axial.minimum_coupling(1, 1, [3, 5]) == pytest.approx(0.5)
    assert axial.minimum_coupling(3, 1, [3, 4]) == pytest.approx(math.sqrt(0.5))


def test_individual_decay_no_peak_source_only_and_all_cases_counted():
    pos = [
        {"id": "A", "position_m": [0, 1.4, 0], "l": _flat(0.8), "r": _flat(1.3)},
        {"id": "B", "r": _flat(0.1), "sub": _flat(), "lr": _flat()},
        {"id": "C", "r": _flat()},
    ]
    diag = _diagnose(pos)
    assert len(diag["faelle"]) == sum(diag["bilanz"].values()) == 5 * 6
    rows = _second(diag)
    left, right = rows["A", "l"], rows["A", "r"]
    assert left["quellkopplung_min"] == 0 and left["status"] == "Hinweis"
    assert left["gruende"] == ["Quellkopplung gering"]
    assert left["abklingzeit_s"] == pytest.approx(0.8, abs=0.05)
    assert right["abklingzeit_s"] == pytest.approx(1.3, abs=0.05)
    assert right["quellkopplung_min"] == 1  # Empfänger im Knoten ist kein Kriterium
    assert right["status"] == "nicht beobachtet, Ursache offen"
    assert rows["B", "r"]["gruende"] == ["Abklingzeit nicht belastbar"]
    assert rows["C", "r"]["gruende"] == ["keine IR"]
    assert rows["B", "sub"]["gruende"] == ["Quellposition/Geometrie fehlt", "keine IR"]
    assert all(rows[k]["status"] == "nicht beurteilbar" for k in rows if k[0] != "A")
    width = next(r for r in diag["faelle"] if r["mode"] == "width_1" and r["quelle"] == "r")
    assert width["quellkopplung_min"] == 0
    json.dumps(diag, allow_nan=False)


@pytest.mark.parametrize("geometry", [None, {}, {"source_positions_m": {"l": [0, 0, 0]}},
                                      {"dimension_ranges_m": {"length": [5, 6]}}])
def test_no_estimated_input(geometry):
    diag = _diagnose([{"id": "A", "l": _flat(1)}], geometry)
    row = _second(diag)["A", "l"]
    assert row["status"] == "nicht beurteilbar"
    assert row["quellkopplung_min"] is None and row["gruende"] == ["Quellposition/Geometrie fehlt"]


@pytest.mark.parametrize("delta,found", [(2, True), (3, False)])
def test_peak_tolerance_and_priority(delta, found):
    entry = _flat()
    entry["spl_db"][60 + delta - 20] += 15
    row = _second(_diagnose([{"id": "p", "l": entry}]))["p", "l"]
    assert (row["status"] == "Peak beobachtet") is found
    assert row["peak_hz"] == (60 + delta if found else None)
    assert row["abklingproblem"] == "keine IR"
    if not found:
        assert row["status"] == "nicht beurteilbar"
        assert row["gruende"] == ["keine IR", "Quellkopplung gering"]


@pytest.mark.parametrize("value,expected", [(0.12, "Hinweis"), (0.120001, "nicht beobachtet, Ursache offen")])
def test_inclusive_threshold(monkeypatch, value, expected):
    monkeypatch.setattr(axial, "minimum_coupling", lambda *_: value)
    row = _second(_diagnose([{"id": "p", "r": _flat(1)}]))["p", "r"]
    assert row["status"] == expected


@pytest.mark.parametrize("geometry", [
    None, [], {"unknown": 1}, {"source_positions_m": {"lr": [1, 2, 3]}},
    {"source_positions_m": {"l": [True, 0, 0]}}, {"source_positions_m": {"l": [0, -1, 0]}},
    {"source_positions_m": {"l": [0, 5.6, 0]}, "dimension_ranges_m": {"length": [5.5, 6]}},
    {"dimension_ranges_m": {"height": [0, 3]}}, {"dimension_ranges_m": {"width": [4, 3]}},
    {"dimension_ranges_m": {"length": [5, 5.5]}}, {"dimension_ranges_m": {"length": [5, np.inf]}},
])
def test_invalid_input(geometry):
    issues = validate_input({"room_dimensions_m": [LENGTH, 4, 2.5], "axial_geometry": geometry})
    assert any(i.severity == "error" and "axial_geometry" in str(i) for i in issues)


def test_absent_room_no_synthetic_modes_and_short_ir_not_missing():
    data = _flat()
    data["impulse_response"] = {"samples": [1.0], "sample_interval_s": 1 / 48000}
    pos = [{"id": "p", "r": data}]
    missing = axial.diagnose_axial(pos, None, GEOMETRY, pipeline.MODE_BAND_HZ)
    assert missing["faelle"] == [] and "Raumnennmaße fehlen" in missing["hinweis"]
    row = _second(_diagnose(pos))["p", "r"]
    assert row["gruende"] == ["Abklingzeit nicht auswertbar"]


def test_missing_frequency_support_and_distinct_equal_modes():
    room = RoomModel(4, 4, 4)
    data = {"freq_hz": [100, 101, 102], "spl_db": [70, 70, 70]}
    diag = axial.diagnose_axial([{"id": "p", "sub": data}], room, None, pipeline.MODE_BAND_HZ)
    assert len({row["mode"] for row in diag["faelle"]}) == 6
    assert all("kein auswertbarer Frequenzpunkt" in row["gruende"] for row in diag["faelle"])


def test_pipeline_reports_even_without_average_peak_and_keeps_gate(tmp_path):
    data = {"room_dimensions_m": [LENGTH, 4, 2.5], "positions": [_synthetic_position("sofa_mitte")]}
    data["positions"][0]["l"]["spl_db"] = [70.0] * 400
    path = tmp_path / "data.json"
    path.write_text(json.dumps(data))
    old = pipeline.run_pipeline(path, tmp_path / "old").to_dict()
    data["axial_geometry"] = GEOMETRY
    path.write_text(json.dumps(data))
    out = tmp_path / "new"
    pipeline.run_pipeline(path, out)
    new = json.loads((out / "report.json").read_bytes())
    diag = new["diagnose_bass"]["axiale_sichtbarkeit"]
    assert diag["geometrie"] == GEOMETRY and len(diag["faelle"]) == 12
    assert _second(diag)["sofa_mitte", "l"]["quellkopplung_min"] == 0
    html = (out / "report.html").read_text(encoding="utf8")
    assert "Tangentiale/oblique Moden nicht bewertet" in html and "Quellkopplung gering" in html
    for key in ("empfehlungen", "modellannahmen", "konsistenzpruefung"):
        assert new[key] == json.loads(json.dumps(old[key]))


def test_import_geometry_separate_from_microphone_positions(tmp_path, monkeypatch):
    monkeypatch.setattr(rew_client, "ReadOnlyRewClient", lambda **kwargs: FakeRewClient())
    manifest, geo, out = (tmp_path / name for name in ("manifest.json", "geo.json", "out.json"))
    manifest.write_text(json.dumps(_manifest(_lr_entries())))
    args = ["import-rew", str(manifest), str(out), "--room", str(LENGTH), "4", "2.5",
            "--modengeometrie", str(geo)]
    geo.write_text(json.dumps({"source_positions_m": {"l": [5, 0, 0]}}))
    assert cli.main(args) == 1 and not out.exists()
    geo.write_text(json.dumps(GEOMETRY))
    assert cli.main(args) == 0
    result = json.loads(out.read_bytes())
    assert result["axial_geometry"] == GEOMETRY
    assert all("position_m" not in pos for pos in result["positions"])
