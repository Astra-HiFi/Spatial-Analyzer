import json

import numpy as np
import pytest

from tests.release_fixture import valid_provenance

from spatial_analyzer.exporters import BLOCKED_PROFILE_KEY

VALID_IMPORT = {"import_status": "GUELTIG"}

from spatial_analyzer.pipeline import (
    _build_id_index_map,
    _build_joint_lr_data,
    _interpolate_channel_to_common_grid,
    _unwrap_phase_deg,
    run_pipeline,
)


def test_common_grid_respects_each_channels_measured_limits():
    lo = np.nextafter(100.0, np.inf)
    hi = np.nextafter(1000.0, -np.inf)

    def channel(start, end):
        return {"freq_hz": [start, 300.0, end], "spl_db": [65.0] * 3, "phase_deg": [15.0] * 3}

    positions = [
        {"id": "a", "l": channel(90.0, 1100.0), "r": channel(90.0, hi)},
        {"id": "b", "l": channel(lo, 1100.0), "r": channel(90.0, 1100.0)},
    ]
    left = _interpolate_channel_to_common_grid(positions, "l")
    assert left.freq_hz[0] >= lo
    np.testing.assert_allclose(left.spl_db, 65.0)
    joint = _build_joint_lr_data(positions)
    assert not joint.native_grid
    assert lo <= joint.freq_hz[0] < joint.freq_hz[-1] <= hi
    for spl, phase in [(joint.l_spl_db, joint.l_phase_deg), (joint.r_spl_db, joint.r_phase_deg)]:
        np.testing.assert_allclose(spl, 65.0)
        np.testing.assert_allclose(phase, 15.0)


def _synthetic_ir_with_slow_decay(fs=4000.0, n=8000, f0=60.0, true_tau_60db=1.0):
    dt = 1.0 / fs
    t = np.arange(n) * dt
    slope_db_per_s = -60.0 / true_tau_60db
    amplitude = 10 ** ((slope_db_per_s * t) / 20.0)
    samples = amplitude * np.sin(2 * np.pi * f0 * t)
    return {"samples": samples.tolist(), "sample_interval_s": dt}


def _synthetic_position(position_id, with_ir=False, ir_tau_60db=1.0):
    freq = np.linspace(20.0, 2000.0, 400)
    spl = np.full_like(freq, 70.0)
    # Konsistenter Peak bei ~60 Hz (Lorentz-Form), an jeder Position vorhanden.
    spl += 8.0 / (1.0 + ((freq - 60.0) / 3.0) ** 2)
    phase = np.zeros_like(freq)

    # Phase konstant 0 Grad: Energieanteil grober Rohphasenschritte tatsaechlich 0 (G1:
    # ohne belegte Quellaufloesung gaebe es keine Freigabe).
    l_entry = {"freq_hz": freq.tolist(), "spl_db": spl.tolist(), "phase_deg": phase.tolist(),
               "source_coarse_phase_fraction": 0.0}
    if with_ir:
        l_entry["impulse_response"] = _synthetic_ir_with_slow_decay(true_tau_60db=ir_tau_60db)

    r_entry = {"freq_hz": freq.tolist(), "spl_db": spl.tolist(), "phase_deg": phase.tolist(),
               "source_coarse_phase_fraction": 0.0}
    return {"id": position_id, "l": l_entry, "r": r_entry}


def _write_synthetic_input(path, provenance=None):
    positions = [_synthetic_position("sofa_mitte", with_ir=True)]
    positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
    data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
    if provenance is not None:
        data["provenance"] = valid_provenance(positions) if provenance == VALID_IMPORT else provenance
    path.write_text(json.dumps(data), encoding="utf-8")


def _synthetic_position_with_sub(position_id):
    pos = _synthetic_position(position_id)
    sub_freq = np.linspace(20.0, 2000.0, 400)
    sub_spl = np.full_like(sub_freq, 65.0)
    sub_phase = np.zeros_like(sub_freq)
    pos["sub"] = {
        "freq_hz": sub_freq.tolist(), "spl_db": sub_spl.tolist(), "phase_deg": sub_phase.tolist()
    }
    # #231: Konstante Phase hat keine groben Schritte; ohne diese Angabe gilt die
    # Quelle als unbekannt und der Sub-Kandidat als nicht belastbar.
    for ch in ("l", "r", "sub"):
        pos[ch]["source_coarse_phase_fraction"] = 0.0
    return pos


class TestRunPipeline:
    def test_produces_expected_output_files(self, tmp_path):
        input_path = tmp_path / "input.json"
        _write_synthetic_input(input_path)
        output_dir = tmp_path / "out"

        report = run_pipeline(input_path, output_dir)

        for name in (
            "report.json", "report.html", "frequency_table_l.csv", "frequency_table_r.csv",
            "kefplayer_profile.json", "rew_eq_L.txt", "rew_eq_R.txt",
        ):
            assert (output_dir / name).exists(), f"{name} fehlt"

        assert report.room_dimensions_m == (5.72, 3.72, 2.40)

    def test_consistent_confirmed_mode_yields_cut_proposal(self, tmp_path, monkeypatch):
        # Prueft die Cut-Regeln bei eingeschaltetem Bass-EQ (Standard: aus, Entscheidung A).
        from spatial_analyzer import pipeline

        monkeypatch.setattr(pipeline, "BASS_MODE_EQ_ENABLED", True)
        input_path = tmp_path / "input.json"
        _write_synthetic_input(input_path)
        report = run_pipeline(input_path, tmp_path / "out")

        assert len(report.mode_confirmations) >= 1
        mode_60 = min(report.mode_confirmations, key=lambda c: abs(c.freq_hz - 60.0))
        assert mode_60.classification in ("mode_candidate", "mode_candidate_unmodeled")
        assert mode_60.decay_confirmed is True

        cut_proposals = [p for p in report.eq_proposals_l if abs(p.filter.fc - 60.0) < 5.0]
        assert len(cut_proposals) >= 1
        assert all(p.filter.gain_db < 0 for p in cut_proposals)

    def test_filter_dominated_decay_yields_none_and_no_cut(self, tmp_path):
        # Kurze Abklingzeit (T60 0,1 s bei 60 Hz): B*T60 der Terz < 4,8, die Terzschaetzung
        # misst das Filter. validated_decay_time -> NaN -> decay_confirmed None, kein Mode-Cut.
        positions = [_synthetic_position("sofa_mitte", with_ir=True, ir_tau_60db=0.1)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        assert len(report.mode_confirmations) >= 1
        assert all(c.decay_confirmed is None for c in report.mode_confirmations)
        assert not [p for p in report.eq_proposals_l if abs(p.filter.fc - 60.0) < 5.0]

    def test_missing_reference_ir_adds_note_and_skips_decay(self, tmp_path):
        positions = [_synthetic_position("sofa_mitte", with_ir=False)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(2)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")
        assert any("Impulsantwort" in n for n in report.notes)
        ir_note = next(n for n in report.notes if "Impulsantwort" in n)
        assert "L" in ir_note and "R" in ir_note
        assert all(c.decay_confirmed is None for c in report.mode_confirmations)
        assert all(c.decay_confirmed is None for c in report.mode_confirmations_r)
        # Ohne Abkling-Bestaetigung duerfen keine Mode-Cuts entstehen.
        mode_cuts = [p for p in report.eq_proposals_l if "Mode" in p.reason or "mode" in p.reason.lower()]
        assert mode_cuts == []

    def test_raises_on_empty_positions(self, tmp_path):
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps({"positions": []}), encoding="utf-8")
        with pytest.raises(ValueError):
            run_pipeline(input_path, tmp_path / "out")

    def test_do_no_harm_note_present_when_phase_available(self, tmp_path):
        input_path = tmp_path / "input.json"
        _write_synthetic_input(input_path)
        report = run_pipeline(input_path, tmp_path / "out")
        assert any("Do-No-Harm" in n for n in report.notes)

    def test_sub_measurements_produce_optimizer_result(self, tmp_path):
        positions = [_synthetic_position_with_sub("sofa_mitte")]
        positions += [_synthetic_position_with_sub(f"wander_{i}") for i in range(2)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        assert report.sub_optimizer_result is not None
        assert report.sub_optimizer_result.mode_band_hz == (60.0, 62.0)
        assert not any("Keine vollstaendigen Sub-Messungen" in n for n in report.notes)

    def test_missing_sub_on_one_position_notes_and_skips(self, tmp_path):
        positions = [_synthetic_position_with_sub("sofa_mitte")]
        positions.append(_synthetic_position("wander_0"))  # kein "sub"
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        assert report.sub_optimizer_result is None
        assert any("Keine vollstaendigen Sub-Messungen" in n for n in report.notes)

    def test_reads_notes_per_position_and_channel(self, tmp_path):
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions[0]["notes"] = "KEF Highpass 90 Hz, Phasenkorrektur ein"
        positions[0]["l"]["notes"] = "Saxx Phase 180 Grad, Subpegel -5 dB"
        positions += [_synthetic_position(f"wander_{i}") for i in range(2)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        position_level = [n for n in report.measurement_notes if n.channel is None]
        channel_level = [n for n in report.measurement_notes if n.channel == "l"]
        assert position_level and position_level[0].text == "KEF Highpass 90 Hz, Phasenkorrektur ein"
        assert position_level[0].position_id == "sofa_mitte"
        assert channel_level and channel_level[0].text == "Saxx Phase 180 Grad, Subpegel -5 dB"
        # Streng getrennt von den System-Hinweisen:
        assert "KEF Highpass 90 Hz, Phasenkorrektur ein" not in report.notes

    def test_missing_notes_field_is_backward_compatible(self, tmp_path):
        input_path = tmp_path / "input.json"
        _write_synthetic_input(input_path)  # enthaelt kein "notes"-Feld

        report = run_pipeline(input_path, tmp_path / "out")

        assert report.measurement_notes == []

    def test_blank_notes_field_is_ignored(self, tmp_path):
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions[0]["notes"] = "   "
        positions += [_synthetic_position(f"wander_{i}") for i in range(2)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        assert report.measurement_notes == []


def _entry(freq, spl=None, phase=None):
    freq = list(freq)
    n = len(freq)
    return {
        "freq_hz": freq,
        "spl_db": spl if spl is not None else [70.0] * n,
        "phase_deg": phase if phase is not None else [0.0] * n,
    }


class TestBuildIdIndexMap:
    def test_unique_ids_map_to_correct_rows(self):
        assert _build_id_index_map(["a", "b", "c"]) == {"a": 0, "b": 1, "c": 2}

    def test_duplicate_ids_raise_value_error(self):
        with pytest.raises(ValueError, match="doppelte"):
            _build_id_index_map(["a", "b", "a"])

    def test_empty_list_yields_empty_map(self):
        assert _build_id_index_map([]) == {}


class TestUnwrapPhaseDeg:
    def test_wrapped_179_to_minus_179_becomes_continuous(self):
        # Ein echter Sprung von +179 Grad auf +181 Grad (gewrappt auf
        # -179 Grad abgelegt) muss nach dem Entpacken ~181 Grad sein, nicht
        # ~-179 Grad.
        result = _unwrap_phase_deg([179.0, -179.0])
        assert result[1] == pytest.approx(181.0)

    def test_no_jump_stays_unchanged(self):
        result = _unwrap_phase_deg([10.0, 20.0, 30.0])
        np.testing.assert_allclose(result, [10.0, 20.0, 30.0])


class TestInterpolateChannelToCommonGridPhaseUnwrap:
    def test_phase_wrap_does_not_interpolate_through_zero(self):
        # Die Phase dreht in Wirklichkeit von +179 auf +181 Grad weiter,
        # abgelegt (gewrappt) als -179 Grad - eine naive lineare
        # Interpolation der rohen Gradwerte wuerde den Mittelpunkt
        # faelschlich nahe 0 Grad statt nahe +-180 Grad landen lassen.
        positions = [{"id": "p1", "l": _entry([100.0, 200.0], phase=[179.0, -179.0])}]

        data = _interpolate_channel_to_common_grid(positions, "l")

        mid_freq = (100.0 * 200.0) ** 0.5
        mid_idx = int(np.argmin(np.abs(data.freq_hz - mid_freq)))
        mid_phase = data.phase_deg[0, mid_idx]
        wrapped = ((mid_phase + 180.0) % 360.0) - 180.0
        assert abs(wrapped) > 150.0, (
            f"Phase am Mittelpunkt ist {mid_phase:.1f} Grad (gewrappt {wrapped:.1f}) - "
            "sollte nahe +-180 Grad liegen, nicht nahe 0 Grad (Wrap-Bug)"
        )


class TestBuildJointLrData:
    def test_raises_when_no_full_lr_pair(self):
        positions = [
            {"id": "only_l", "l": _entry(np.linspace(20, 2000, 50))},
            {"id": "only_r", "r": _entry(np.linspace(20, 2000, 50))},
        ]
        with pytest.raises(ValueError, match="L.R-Paar"):
            _build_joint_lr_data(positions)

    def test_raises_on_duplicate_id_among_pairs(self):
        entry = _entry(np.linspace(20, 2000, 50))
        positions = [
            {"id": "dup", "l": entry, "r": entry},
            {"id": "dup", "l": entry, "r": entry},
        ]
        with pytest.raises(ValueError, match="doppelte"):
            _build_joint_lr_data(positions)

    def test_raises_when_phase_missing_on_one_pair(self):
        freq = np.linspace(20, 2000, 50).tolist()
        full = _entry(freq)
        no_phase = {"freq_hz": freq, "spl_db": [70.0] * len(freq)}
        positions = [
            {"id": "p1", "l": full, "r": full},
            {"id": "p2", "l": no_phase, "r": full},
        ]
        with pytest.raises(ValueError, match="Phase"):
            _build_joint_lr_data(positions)

    def test_excludes_position_missing_one_channel(self):
        full = _entry(np.linspace(20, 2000, 50))
        positions = [
            {"id": "p1", "l": full, "r": full},
            {"id": "p2", "l": full, "r": full},
            {"id": "incomplete", "l": full},  # kein 'r'
        ]
        joint = _build_joint_lr_data(positions)
        assert joint.position_ids == ["p1", "p2"]

    def test_builds_intersection_of_frequency_ranges_and_sorted_ids(self):
        # L und R haben absichtlich UNTERSCHIEDLICHE Frequenzbereiche - das
        # gemeinsame Raster muss die Schnittmenge sein, nicht das Raster
        # eines einzelnen Kanals.
        l_freq = np.linspace(20.0, 500.0, 50)
        r_freq = np.linspace(100.0, 2000.0, 50)
        positions = [
            {"id": "b_position", "l": _entry(l_freq), "r": _entry(r_freq)},
            {"id": "a_position", "l": _entry(l_freq), "r": _entry(r_freq)},
        ]
        joint = _build_joint_lr_data(positions)

        assert joint.position_ids == ["a_position", "b_position"]  # nach ID sortiert
        assert joint.freq_hz.min() >= 100.0 - 1e-6
        assert joint.freq_hz.max() <= 500.0 + 1e-6
        assert joint.l_spl_db.shape == (2, joint.freq_hz.size)
        assert joint.r_spl_db.shape == (2, joint.freq_hz.size)

    def test_unwraps_phase_discontinuity(self):
        full_wrapped = _entry([100.0, 200.0], phase=[179.0, -179.0])
        positions = [{"id": "p1", "l": full_wrapped, "r": full_wrapped}]
        joint = _build_joint_lr_data(positions)
        mid_idx = int(np.argmin(np.abs(joint.freq_hz - (100.0 * 200.0) ** 0.5)))
        wrapped = ((joint.l_phase_deg[0, mid_idx] + 180.0) % 360.0) - 180.0
        assert abs(wrapped) > 150.0


class TestRunPipelineJointLrHardening:
    def test_duplicate_id_is_rejected_before_any_output(self, tmp_path):
        # #122: run_pipeline prueft die Eingabe selbst (validate_input); doppelte IDs
        # sind ein Eingabefehler und werden vor jeder Ausgabe abgewiesen.
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions += [_synthetic_position("wander_0"), _synthetic_position("wander_0")]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        with pytest.raises(ValueError, match="doppelte id"):
            run_pipeline(input_path, tmp_path / "out")
        assert not (tmp_path / "out").exists()

    def test_mismatched_lr_frequency_ranges_still_yields_do_no_harm_verdict(self, tmp_path):
        def position_with_shifted_r(pid, r_start, r_end):
            pos = _synthetic_position(pid)
            freq_r = np.linspace(r_start, r_end, 400)
            spl_r = np.full_like(freq_r, 70.0)
            spl_r += 8.0 / (1.0 + ((freq_r - 60.0) / 3.0) ** 2)
            pos["r"] = {
                "freq_hz": freq_r.tolist(), "spl_db": spl_r.tolist(),
                "phase_deg": np.zeros_like(freq_r).tolist(),
            }
            return pos

        # L bleibt auf 20-2000 Hz, R ist bewusst auf ein ANDERES, nur
        # teilweise ueberlappendes Raster (100-1500 Hz) verschoben.
        positions = [position_with_shifted_r("sofa_mitte", 100.0, 1500.0)]
        positions += [position_with_shifted_r(f"wander_{i}", 100.0, 1500.0) for i in range(3)]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        do_no_harm_notes = [n for n in report.notes if "Do-No-Harm" in n]
        assert do_no_harm_notes, "kein Do-No-Harm-Hinweis im Report"
        assert not any("uebersprungen" in n for n in do_no_harm_notes)

    def test_incomplete_lr_pair_is_excluded_not_fatal(self, tmp_path):
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(2)]
        incomplete = _synthetic_position("incomplete")
        del incomplete["r"]
        positions.append(incomplete)
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")

        report = run_pipeline(input_path, tmp_path / "out")

        do_no_harm_notes = [n for n in report.notes if "Do-No-Harm" in n]
        # Gate lief: SAFE (ohne Importnachweis seit #160/#164 als "Vorhersage SAFE, aber
        # NICHT FREIGEGEBEN" gemeldet) oder UNSAFE.
        assert any("bestanden" in n or "Vorhersage SAFE" in n for n in do_no_harm_notes) or any(
            "vorgeschlagene Filter erhoehen" in n for n in do_no_harm_notes
        )


def _write_input(path, positions, provenance=None):
    data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
    if provenance is not None:
        data["provenance"] = valid_provenance(positions) if provenance == VALID_IMPORT else provenance
    path.write_text(json.dumps(data), encoding="utf-8")


def _lr_entry(freq, offset_db):
    """Reale L+R-Summe: L und R sind identisch und phasengleich, die kohaerente
    Summe liegt daher 6.02 dB ueber dem Einzelkanal; `offset_db` verstimmt sie."""
    pos = _synthetic_position("x")
    spl = np.asarray(pos["l"]["spl_db"]) + 20.0 * np.log10(2.0) + offset_db
    return {"freq_hz": freq, "spl_db": spl.tolist()}


class TestRunPipelineLrSumCheck:
    def _positions(self, lr_offset_db=None):
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
        if lr_offset_db is not None:
            positions[0]["lr"] = _lr_entry(positions[0]["l"]["freq_hz"], lr_offset_db)
        return positions

    def test_without_lr_channel_is_backward_compatible(self, tmp_path):
        _write_input(tmp_path / "in.json", self._positions())
        report = run_pipeline(tmp_path / "in.json", tmp_path / "out")
        assert report.lr_sum_check is None
        assert json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))[
            "konsistenzpruefung"
        ] == {"lr_summe": None}
        html = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
        assert "Keine reale L+R-Summenmessung" in html

    def test_consistent_lr_sum_gives_small_rmse(self, tmp_path):
        _write_input(tmp_path / "in.json", self._positions(lr_offset_db=0.0))
        report = run_pipeline(tmp_path / "in.json", tmp_path / "out")
        check = report.lr_sum_check
        assert check is not None
        assert check["band_hz"] == [30.0, 150.0]  # Rev. 49
        assert check["status"] == "OFFEN"  # ohne T_E0 kein Urteil
        assert check["n_points"] > 5
        assert check["rmse_db"] < 0.1
        html = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
        assert "RMSE" in html and "Konsistenz-Check" in html

    def test_inconsistent_lr_sum_gives_large_rmse(self, tmp_path):
        _write_input(tmp_path / "in.json", self._positions(lr_offset_db=-6.0))
        report = run_pipeline(tmp_path / "in.json", tmp_path / "out")
        assert report.lr_sum_check["rmse_db"] == pytest.approx(6.0, abs=0.2)
        assert report.lr_sum_check["max_abs_diff_db"] >= report.lr_sum_check["rmse_db"] - 1e-9

    def test_lr_without_phase_skips_check_with_note(self, tmp_path):
        positions = self._positions(lr_offset_db=0.0)
        del positions[0]["l"]["phase_deg"]
        _write_input(tmp_path / "in.json", positions)
        report = run_pipeline(tmp_path / "in.json", tmp_path / "out")
        assert report.lr_sum_check["status"] == "UEBERSPRUNGEN"
        assert "NICHT BEWERTBAR" in report.lr_sum_check["grund"]
        assert any("Summen-Konsistenzpruefung uebersprungen" in n and "Phase" in n for n in report.notes)

    def test_lr_on_other_position_is_ignored_with_warning(self, tmp_path):
        from spatial_analyzer.validator import validate_input

        positions = self._positions()
        positions[1]["lr"] = _lr_entry(positions[1]["l"]["freq_hz"], 0.0)
        issues = validate_input({"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions})
        assert any(i.severity == "warning" and i.path.endswith(".lr") for i in issues)
        assert not any(i.severity == "error" for i in issues)

    def test_lr_alone_does_not_count_as_l_or_r(self):
        from spatial_analyzer.validator import validate_input

        pos = {"id": "sofa_mitte", "lr": _lr_entry(_synthetic_position("x")["l"]["freq_hz"], 0.0)}
        issues = validate_input({"room_dimensions_m": [5.72, 3.72, 2.40], "positions": [pos]})
        assert any(i.severity == "error" for i in issues)


class TestRunPipelineReleaseMarking:
    def _run(self, tmp_path, monkeypatch, result, provenance=VALID_IMPORT):
        from spatial_analyzer import pipeline

        monkeypatch.setattr(pipeline, "validate_no_harm", lambda *a, **k: result)
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
        _write_input(tmp_path / "in.json", positions, provenance)
        return run_pipeline(tmp_path / "in.json", tmp_path / "out"), tmp_path / "out"

    def test_safe_exports_are_unmarked(self, tmp_path, monkeypatch):
        from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

        report, out = self._run(tmp_path, monkeypatch, NoHarmResult(NoHarmStatus.SAFE, "ok", 4))
        assert not (out / "NICHT_FREIGEGEBEN.txt").exists()
        profile = json.loads((out / "kefplayer_profile.json").read_text(encoding="utf-8"))
        assert profile["name"] == "spatial_analyzer"
        assert BLOCKED_PROFILE_KEY not in profile
        assert not (out / "rew_eq_L.txt").read_text(encoding="utf-8").startswith("#")
        assert ": OFF " not in (out / "rew_eq_L.txt").read_text(encoding="utf-8")

    @pytest.mark.parametrize("status_name,marker", [("UNSAFE", "UNSAFE - NICHT FREIGEGEBEN"),
                                                    ("INCONCLUSIVE", "UNGEPRUEFT - NICHT FREIGEGEBEN")])
    def test_unreleased_exports_are_clearly_marked(self, tmp_path, monkeypatch, status_name, marker):
        from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

        result = NoHarmResult(NoHarmStatus(status_name), "Testgrund", 4)
        report, out = self._run(tmp_path, monkeypatch, result)
        assert marker in (out / "NICHT_FREIGEGEBEN.txt").read_text(encoding="utf-8")
        profile = json.loads((out / "kefplayer_profile.json").read_text(encoding="utf-8"))
        assert marker in profile["name"]
        # Issue #158: nicht freigegeben = nicht wirksam ladbar. Das Sperrfeld ist fuer
        # KEFplayer ein unbekanntes Profilfeld (Profile.from_dict lehnt ab); die Werte
        # bleiben zur Sichtung lesbar.
        assert marker in profile[BLOCKED_PROFILE_KEY]
        assert set(profile) - {"name", "description", "preamp_db", "filters", "channels"} == {BLOCKED_PROFILE_KEY}
        for side in ("L", "R"):
            text = (out / f"rew_eq_{side}.txt").read_text(encoding="utf-8")
            assert text.startswith(f"# {marker}")
            filter_lines = [ln for ln in text.splitlines() if ln.startswith("Filter")]
            assert all(": OFF " in ln for ln in filter_lines)
        data = json.loads((out / "report.json").read_text(encoding="utf-8"))
        assert data["empfehlungen"]["freigabe_status"] == status_name
        assert "NICHT FREIGEGEBEN" in data["empfehlungen"]["freigabe"]
        html = (out / "report.html").read_text(encoding="utf-8")
        assert "NICHT FREIGEGEBEN" in html and "Testgrund" in html

    @pytest.mark.parametrize("provenance", [None, {"import_status": "EINGESCHRAENKT"}, {"import_status": "gueltig"}])
    def test_safe_without_valid_import_is_not_released(self, tmp_path, monkeypatch, provenance):
        """Issue #160: Freigabe nur mit provenance.import_status == GUELTIG (fail-closed)."""
        from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

        report, out = self._run(tmp_path, monkeypatch, NoHarmResult(NoHarmStatus.SAFE, "ok", 4), provenance)
        assert report.do_no_harm.status is NoHarmStatus.INCONCLUSIVE
        assert "Importnachweis" in report.do_no_harm.reason
        assert (out / "NICHT_FREIGEGEBEN.txt").exists()
        profile = json.loads((out / "kefplayer_profile.json").read_text(encoding="utf-8"))
        assert BLOCKED_PROFILE_KEY in profile
        data = json.loads((out / "report.json").read_text(encoding="utf-8"))
        assert data["empfehlungen"]["freigabe_status"] == "INCONCLUSIVE"

    def test_two_positions_real_run_is_never_released_with_filters(self, tmp_path):
        positions = [_synthetic_position("sofa_mitte", with_ir=True), _synthetic_position("wander_0")]
        # Beide Kanaele benoetigen ihre eigene Referenz-IR, damit der Test
        # die kanalgetrennte Filtererzeugung fuer L und R prueft.
        positions[0]["r"]["impulse_response"] = _synthetic_ir_with_slow_decay()
        _write_input(tmp_path / "in.json", positions)
        report = run_pipeline(tmp_path / "in.json", tmp_path / "out")
        # Externe Testdaten B1: mit 2 Positionen gibt es keine raeumliche Modenaussage,
        # also keine Moden-Cuts. Gibt es trotzdem Filter, sind sie nie freigegeben.
        assert all(c.classification == "unclassified" for c in report.mode_confirmations_l)
        if report.eq_proposals_l or report.eq_proposals_r:
            assert report.do_no_harm.status.value == "INCONCLUSIVE"
            assert (tmp_path / "out" / "NICHT_FREIGEGEBEN.txt").exists()


def test_pipeline_report_exports_channel_specific_mode_confirmation_keys(tmp_path):
    positions = [_synthetic_position("sofa_mitte", with_ir=True)]
    positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
    _write_input(tmp_path / "in.json", positions)
    run_pipeline(tmp_path / "in.json", tmp_path / "out")
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assumptions = data["modellannahmen"]
    assert "mode_confirmations" in assumptions
    assert "mode_confirmations_l" in assumptions
    assert "mode_confirmations_r" in assumptions


def test_pipeline_uses_each_channels_own_reference_impulse_response(tmp_path, monkeypatch):
    from spatial_analyzer import pipeline

    positions = [_synthetic_position("sofa_mitte", with_ir=True)]
    positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
    positions[0]["l"]["impulse_response"] = {"samples": [0.0, 1.0, 0.0], "sample_interval_s": 1e-4}
    positions[0]["r"]["impulse_response"] = {"samples": [0.0, 2.0, 0.0], "sample_interval_s": 1e-4}
    seen = []

    def fake_confirm(freq, averaged, positions_spl, room, reference_ir):
        seen.append(reference_ir)
        return []

    monkeypatch.setattr(pipeline, "_confirm_mode_candidates", fake_confirm)
    _write_input(tmp_path / "in.json", positions)
    pipeline.run_pipeline(tmp_path / "in.json", tmp_path / "out")

    assert len(seen) == 2
    assert seen[0]["samples"] == [0.0, 1.0, 0.0]
    assert seen[1]["samples"] == [0.0, 2.0, 0.0]


class TestSinglePosition:
    """Bei nur einer Position ist die Streuung undefiniert: report.json muss
    trotzdem gueltiges JSON sein (null statt NaN). Gefunden im Testlauf mit
    echten REW-5.40-Daten am 29.11.2026."""

    def test_report_json_has_no_nan(self, tmp_path, recwarn):
        input_path = tmp_path / "input.json"
        _write_input(input_path, [_synthetic_position("sofa_mitte", with_ir=True)])
        report = run_pipeline(input_path, tmp_path / "out")

        def reject(token):
            raise ValueError(f"ungueltiges JSON-Token {token}")

        data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"), parse_constant=reject)
        summary = report.measurement_summary
        assert summary["n_positions_l"] == 1
        assert summary["l_spread_db_mean"] is None and summary["r_spread_db_mean"] is None
        assert data is not None
        assert not [w for w in recwarn if "Mean of empty slice" in str(w.message)]


def test_bass_eq_suspended_by_default_reports_diagnosis(tmp_path):
    """Entscheidung A (#144): keine Modenband-Filter in eq_proposals, Befund als Diagnose ohne Gain/Q."""
    _write_synthetic_input(tmp_path / "in.json")
    rep = run_pipeline(tmp_path / "in.json", tmp_path / "out")
    assert all(p.filter.fc > 200.0 for p in rep.eq_proposals_l + rep.eq_proposals_r)
    assert rep.bass_eq_suspended is True
    hit = min(rep.bass_findings_l, key=lambda f: abs(f.freq_hz - 60.0))
    assert abs(hit.freq_hz - 60.0) < 5.0 and hit.excess_db > 0 and hit.meets_cut_rules
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    diag = data["diagnose_bass"]
    assert diag["bass_eq_ausgesetzt"] is True
    assert diag["befunde_l"] and not any(k in diag["befunde_l"][0] for k in ("gain_db", "q"))
    assert any("Bass-EQ ausgesetzt" in n for n in rep.notes)
    html_text = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    assert "Diagnose Bass (Modenband)" in html_text and "Bass-EQ ausgesetzt" in html_text
    # Breitbandfilter vorhanden -> Export normal; sonst kein "absichtlich flach"-Export.
    kef_path = tmp_path / "out" / "filter_export_kef.json"
    if rep.eq_proposals_l or rep.eq_proposals_r:
        assert json.loads(kef_path.read_text("utf-8"))["intentional_flat"] is False
    else:
        assert not kef_path.exists()
        assert any("nicht 'absichtlich flach'" in n for n in rep.notes)


def test_meets_cut_rules_matches_propose_mode_cuts(tmp_path, monkeypatch):
    """Paritaet: meets_cut_rules == es gibt einen Cut von propose_mode_cuts an dieser Frequenz."""
    from spatial_analyzer import pipeline

    monkeypatch.setattr(pipeline, "BASS_MODE_EQ_ENABLED", True)
    _write_synthetic_input(tmp_path / "in.json")
    rep = run_pipeline(tmp_path / "in.json", tmp_path / "out")
    for findings, props in ((rep.bass_findings_l, rep.eq_proposals_l), (rep.bass_findings_r, rep.eq_proposals_r)):
        cut_f = {round(p.filter.fc, 3) for p in props if p.filter.fc <= 200.0 and p.filter.gain_db < 0}
        assert {round(f.freq_hz, 3) for f in findings if f.meets_cut_rules} == cut_f


def test_empty_export_with_suppressed_bass_is_not_written(tmp_path):
    """Entscheidung A: leere Filterliste + unterdrueckte Bassbefunde -> kein 'intentional_flat'-Export."""
    from spatial_analyzer.eq_solver import inconclusive_result
    from spatial_analyzer.pipeline import _build_filter_exports

    src = tmp_path / "in.json"
    src.write_text("{}", encoding="utf-8")
    notes: list[str] = []
    out = _build_filter_exports(src, inconclusive_result("test"), [], [], None, notes, suppressed_bass=True)
    assert "filter_export_kef.json" not in out
    assert any("nicht 'absichtlich flach'" in n for n in notes)
    out_flat = _build_filter_exports(src, inconclusive_result("test"), [], [], None, [], suppressed_bass=False)
    assert out_flat["filter_export_kef.json"]["intentional_flat"] is True


def test_aborted_run_leaves_no_stale_release_next_to_new_report(tmp_path, monkeypatch):
    """Issue #162: bricht ein Lauf nach dem neuen Bericht ab, liegt keine alte Freigabe mehr daneben."""
    from spatial_analyzer import pipeline
    from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

    out = tmp_path / "out"
    out.mkdir()
    stale = ("filter_export_kef.json", "filter_export_saxx.json", "kefplayer_profile.json",
             "rew_eq_L.txt", "rew_eq_R.txt", "run_files.json")
    for name in stale:
        (out / name).write_text("alt", encoding="utf-8")
    monkeypatch.setattr(pipeline, "validate_no_harm", lambda *a, **k: NoHarmResult(NoHarmStatus.UNSAFE, "x", 4))

    def boom(*a, **k):
        raise OSError("injizierter Abbruch")

    monkeypatch.setattr(pipeline, "export_kefplayer_json", boom)
    _write_synthetic_input(tmp_path / "in.json", {"import_status": "GUELTIG"})
    with pytest.raises(OSError, match="injizierter Abbruch"):
        run_pipeline(tmp_path / "in.json", out)
    assert (out / "report.json").exists()
    assert not any((out / name).exists() for name in stale)


def test_abort_between_export_and_publication_keeps_kefplayer_closed(tmp_path, monkeypatch):
    """Issue #162 (Pruefpunkt Nutzer): Abbruch nach dem Export, vor der Freigabe-Veroeffentlichung.

    Ein freigebender Lauf schreibt alles unter .pending und run_files.json; bricht er bei der
    Veroeffentlichung ab, darf kein ladbares KEFplayer-Profil existieren (Profil wird zuletzt
    veroeffentlicht)."""
    import os as _os

    from spatial_analyzer import pipeline
    from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

    monkeypatch.setattr(pipeline, "validate_no_harm", lambda *a, **k: NoHarmResult(NoHarmStatus.SAFE, "ok", 4))
    real_replace = _os.replace

    def replace(src, dst, *a, **k):
        if str(src).endswith("kefplayer_profile.json.pending"):
            raise OSError("injizierter Abbruch vor Veroeffentlichung")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(pipeline.os, "replace", replace)
    _write_synthetic_input(tmp_path / "in.json", {"import_status": "GUELTIG"})
    out = tmp_path / "out"
    with pytest.raises(OSError, match="vor Veroeffentlichung"):
        run_pipeline(tmp_path / "in.json", out)
    assert (out / "run_files.json").exists()
    assert not (out / "kefplayer_profile.json").exists()
    assert (out / "kefplayer_profile.json.pending").exists()


@pytest.mark.parametrize(
    "status_name,provenance,released",
    [("SAFE", {"import_status": "GUELTIG"}, True), ("SAFE", {"import_status": "EINGESCHRAENKT"}, False),
     ("SAFE", None, False), ("UNSAFE", {"import_status": "GUELTIG"}, False),
     ("INCONCLUSIVE", {"import_status": "GUELTIG"}, False)],
)
def test_cli_status_line_matches_release(tmp_path, monkeypatch, capsys, status_name, provenance, released):
    """Issue #164: CLI nennt den Freigabestatus eindeutig; keine SAFE-Zeile ohne Sperrvermerk bei Sperre."""
    from spatial_analyzer import cli, pipeline
    from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus

    monkeypatch.setattr(pipeline, "validate_no_harm", lambda *a, **k: NoHarmResult(NoHarmStatus(status_name), "Grund", 4))
    _write_synthetic_input(tmp_path / "in.json", provenance)
    assert cli.main(["analyze", str(tmp_path / "in.json"), str(tmp_path / "out")]) == 0
    lines = capsys.readouterr().out.splitlines()
    status = [ln for ln in lines if ln.startswith("Freigabe: ")]
    assert len(status) == 1
    if released:
        assert "NICHT FREIGEGEBEN" not in status[0] and "nicht am Geraet bestaetigt" in status[0]
    else:
        assert "NICHT FREIGEGEBEN" in status[0]
        assert not [ln for ln in lines if ("SAFE" in ln or "bestanden" in ln) and "NICHT FREIGEGEBEN" not in ln]


class TestAbsoluteLevelPlausibility:
    """Issue #171: unplausibler Absolutpegel erzeugt einen Hinweis, sperrt aber nichts."""

    @staticmethod
    def _run(tmp_path, offset_db, channels=("l", "r")):
        positions = [_synthetic_position("sofa_mitte", with_ir=True)]
        positions += [_synthetic_position(f"wander_{i}") for i in range(3)]
        for pos in positions:
            for ch in channels:
                pos[ch]["spl_db"] = [v + offset_db for v in pos[ch]["spl_db"]]
        data = {"room_dimensions_m": [5.72, 3.72, 2.40], "positions": positions}
        tmp_path.mkdir(parents=True, exist_ok=True)
        input_path = tmp_path / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")
        return run_pipeline(input_path, tmp_path / "out")

    def test_plausible_level_has_no_note(self, tmp_path):
        report = self._run(tmp_path, 0.0)
        assert not any("Absolutpegel" in n for n in report.notes)

    @pytest.mark.parametrize("offset_db", [215.0, -120.0])
    def test_implausible_level_adds_note_for_both_channels(self, tmp_path, offset_db):
        report = self._run(tmp_path, offset_db)
        note = next(n for n in report.notes if "Absolutpegel unplausibel" in n)
        assert "L " in note and "R " in note

    def test_relative_results_unchanged(self, tmp_path, monkeypatch):
        from spatial_analyzer import pipeline

        monkeypatch.setattr(pipeline, "BASS_MODE_EQ_ENABLED", True)
        base = self._run(tmp_path / "a", 0.0)
        shifted = self._run(tmp_path / "b", 215.0)
        assert base.eq_proposals_l
        for a_list, b_list in ((base.eq_proposals_l, shifted.eq_proposals_l),
                               (base.eq_proposals_r, shifted.eq_proposals_r)):
            assert len(a_list) == len(b_list)
            for a, b in zip(a_list, b_list):
                assert (a.filter.fc, a.filter.q) == pytest.approx((b.filter.fc, b.filter.q))
                assert a.filter.gain_db == pytest.approx(b.filter.gain_db, abs=1e-9)

    def test_note_is_shown_under_messwerte(self, tmp_path):
        report = self._run(tmp_path, 215.0)
        summary = report.measurement_summary
        assert summary["absolutpegel_hinweis"].startswith("Absolutpegel unplausibel")
        assert set(summary["absolutpegel_mittelband_db"]) == {"L", "R"}
        html = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
        messwerte = html[html.index("<h2>Messwerte</h2>"):html.index("<pre>", html.index("<h2>Messwerte</h2>"))]
        assert "Hinweis Absolutpegel" in messwerte
        assert self._run(tmp_path / "ok", 0.0).measurement_summary["absolutpegel_hinweis"] is None

    def test_common_offset_note_limits_claim(self, tmp_path):
        note = next(n for n in self._run(tmp_path, 215.0).notes if "Absolutpegel unplausibel" in n)
        assert "nur bei gemeinsamem konstantem Versatz" in note
        assert "nicht betroffen" not in note

    def test_one_sided_offset_asks_for_channel_check_and_changes_eq(self, tmp_path, monkeypatch):
        """Gegenprobe Astra (PR #227): nur R verschoben -> Hinweis auf Kanalabgleich, R-EQ aendert sich."""
        from spatial_analyzer import pipeline

        monkeypatch.setattr(pipeline, "BASS_MODE_EQ_ENABLED", True)
        base = self._run(tmp_path / "a", 0.0)
        shifted = self._run(tmp_path / "b", 150.0, channels=("r",))
        note = next(n for n in shifted.notes if "Absolutpegel unplausibel" in n)
        assert "Nur R betroffen" in note and "Kanalabgleich pruefen" in note
        assert "L " not in note.split(";")[0]
        gains = lambda props: [round(p.filter.gain_db, 6) for p in props]  # noqa: E731
        assert gains(base.eq_proposals_l) == gains(shifted.eq_proposals_l)
        assert gains(base.eq_proposals_r) != gains(shifted.eq_proposals_r)
