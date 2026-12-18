"""#177: Validator fuer `native_fr`/`source_coarse_phase_fraction` und
Pipeline-Integrationstest des nativen L+R-Summenpfads (#175/#178)."""

from __future__ import annotations

import copy
import json

import numpy as np
import pytest

from spatial_analyzer import pipeline
from spatial_analyzer.rew_import import _resample_channel
from spatial_analyzer.validator import has_errors, validate_input

REFL = {"l": ((1.2e-3, 0.5), (3.5e-3, 0.3)), "r": ((1.4e-3, 0.4), (4.0e-3, 0.3))}


def _rew_fr(delay_s: float, refl, ppo: int = 96, f0: float = 10.0) -> dict:
    f = f0 * 2 ** (np.arange(int(np.floor(ppo * np.log2(24000 / f0))) + 1) / ppo)
    w = 2 * np.pi * f
    h = np.exp(-1j * w * delay_s)
    for dt, g in refl:
        h = h + g * np.exp(-1j * w * (delay_s + dt))
    return {
        "freq_hz": f,
        "spl_db": 70 + 20 * np.log10(np.abs(h)),
        "phase_deg": (np.rad2deg(np.angle(h)) + 180) % 360 - 180,
        "smoothing": None,
    }


def _data(n_pos: int = 4) -> dict:
    ids = ["sofa_mitte"] + [f"wander_{i}" for i in range(n_pos - 1)]
    positions = []
    for i, pid in enumerate(ids):
        positions.append({
            "id": pid,
            "l": _resample_channel(_rew_fr(8e-3 + 0.3e-3 * i, REFL["l"]), "L", True),
            "r": _resample_channel(_rew_fr(9e-3 + 0.2e-3 * i, REFL["r"]), "R", True),
        })
    return {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}


@pytest.fixture(scope="module")
def base_data() -> dict:
    return _data()


def _warnings(issues, suffix: str) -> list:
    return [i for i in issues if i.severity == "warning" and i.path.endswith(suffix)]


# --------------------------------------------------------------------- Validator


def test_valid_native_fr_gives_no_issue(base_data):
    issues = validate_input(base_data)
    assert not has_errors(issues)
    assert not [i for i in issues if "native_fr" in i.path or "source_coarse" in i.path]


@pytest.mark.parametrize(
    "mutate, suffix",
    [
        (lambda nf: nf.update(spl_db=nf["spl_db"][:-1]), ".native_fr"),
        (lambda nf: nf.pop("phase_deg"), ".native_fr"),
        (lambda nf: nf["spl_db"].__setitem__(3, float("nan")), ".native_fr.spl_db"),
        (lambda nf: nf["phase_deg"].__setitem__(3, "x"), ".native_fr.phase_deg"),
        (lambda nf: nf["freq_hz"].__setitem__(5, nf["freq_hz"][4]), ".native_fr.freq_hz"),
        (lambda nf: nf["freq_hz"].__setitem__(0, 0.0), ".native_fr.freq_hz"),
        (lambda nf: nf.update(freq_hz=nf["freq_hz"][:1], spl_db=nf["spl_db"][:1], phase_deg=nf["phase_deg"][:1]),
         ".native_fr"),
    ],
)
def test_invalid_native_fr_is_warning_not_error(base_data, mutate, suffix):
    data = copy.deepcopy(base_data)
    mutate(data["positions"][1]["l"]["native_fr"])
    issues = validate_input(data)
    assert not has_errors(issues)
    assert len(_warnings(issues, suffix)) == 1


def test_native_fr_not_an_object_is_warning(base_data):
    data = copy.deepcopy(base_data)
    data["positions"][0]["r"]["native_fr"] = [1, 2, 3]
    issues = validate_input(data)
    assert not has_errors(issues)
    assert len(_warnings(issues, ".native_fr")) == 1


@pytest.mark.parametrize("value", [-0.1, 1.5, float("nan"), "0.01", True, None])
def test_invalid_coarse_fraction_is_warning(base_data, value):
    data = copy.deepcopy(base_data)
    data["positions"][2]["l"]["source_coarse_phase_fraction"] = value
    issues = validate_input(data)
    assert not has_errors(issues)
    assert len(_warnings(issues, ".source_coarse_phase_fraction")) == 1


# ------------------------------------------------------------ Pipeline-Integration


def _run(tmp_path, data, monkeypatch):
    seen: dict = {}
    real = pipeline.validate_no_harm

    def spy(freq_hz, *args, **kwargs):
        seen["freq_hz"] = np.asarray(freq_hz)
        return real(freq_hz, *args, **kwargs)

    monkeypatch.setattr(pipeline, "validate_no_harm", spy)
    path = tmp_path / "input.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    report = pipeline.run_pipeline(path, tmp_path / "out")
    return report, seen


def _hint(report) -> list[str]:
    return [n for n in report.notes if "#175" in n]


def test_pipeline_uses_native_grid_without_hint(tmp_path, monkeypatch, base_data):
    report, seen = _run(tmp_path, base_data, monkeypatch)
    native = np.asarray(base_data["positions"][0]["l"]["native_fr"]["freq_hz"])
    assert "freq_hz" in seen, "Do-No-Harm wurde nicht aufgerufen"
    np.testing.assert_array_equal(seen["freq_hz"], native)
    assert _hint(report) == []
    assert report.do_no_harm is not None


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda d: [p[ch].pop("native_fr") for p in d["positions"] for ch in ("l", "r")], "natives REW-Raster fehlt"),
        (lambda d: d["positions"][1]["r"]["native_fr"]["spl_db"].__setitem__(2, None), "natives REW-Raster ungueltig"),
    ],
)
def test_pipeline_falls_back_with_reason_in_hint(tmp_path, monkeypatch, base_data, mutate, reason):
    data = copy.deepcopy(base_data)
    mutate(data)
    report, seen = _run(tmp_path, data, monkeypatch)
    native = np.asarray(base_data["positions"][0]["l"]["native_fr"]["freq_hz"])
    assert "freq_hz" in seen
    joint = pipeline._build_joint_lr_data(data["positions"])
    assert joint.native_grid is False
    np.testing.assert_array_equal(seen["freq_hz"], joint.freq_hz)  # R160 statt nativem Raster
    assert seen["freq_hz"].size != native.size
    hints = _hint(report)
    assert len(hints) == 1
    assert reason in hints[0]


@pytest.mark.parametrize("value", [
    -0.01, 1.01, None, False, True, "0", float("nan"), float("inf"),
    -float("inf"), 10**400, [], {},
])
def test_invalid_fraction_never_falls_back_to_dense_grid(base_data, value):
    channel = {"freq_hz": [20, 20.5], "spl_db": [0, 0], "phase_deg": [0, 0]}
    assert pipeline._source_coarse_fraction(channel) == 0.0  # fehlender Schluessel
    channel["source_coarse_phase_fraction"] = value
    assert pipeline._source_coarse_fraction(channel) == float("inf")
    data = copy.deepcopy(base_data)
    data["positions"][0]["r"]["source_coarse_phase_fraction"] = value
    assert len(_warnings(validate_input(data), ".source_coarse_phase_fraction")) == 1
    assert pipeline._build_joint_lr_data(data["positions"]).native_grid


@pytest.mark.parametrize("value, reliable", [
    (0, True), (0.01, True), (0.010001, False), (1, False), (-0.01, False),
])
def test_fraction_on_r160_fallback(base_data, value, reliable):
    positions = copy.deepcopy(base_data["positions"])
    for pos in positions:
        for ch in ("l", "r"):
            del pos[ch]["native_fr"]
            pos[ch]["source_coarse_phase_fraction"] = 0
    positions[-1]["r"]["source_coarse_phase_fraction"] = value
    joint = pipeline._build_joint_lr_data(positions)
    assert not joint.native_grid
    assert joint.resampling_reliable is reliable
    if 0 <= value <= 1:
        assert pipeline._source_coarse_fraction(positions[-1]["r"]) == value


def test_negative_fraction_triggers_pipeline_hint(tmp_path, monkeypatch, base_data):
    data = copy.deepcopy(base_data)
    for pos in data["positions"]:
        for ch in ("l", "r"):
            del pos[ch]["native_fr"]
            pos[ch]["source_coarse_phase_fraction"] = 0
    data["positions"][0]["l"]["source_coarse_phase_fraction"] = -0.01
    report, seen = _run(tmp_path, data, monkeypatch)
    assert "freq_hz" in seen
    assert len(_hint(report)) == 1
    assert "unbekannt" in _hint(report)[0]
