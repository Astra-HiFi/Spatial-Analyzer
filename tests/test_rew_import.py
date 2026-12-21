import json

import numpy as np
import pytest

from spatial_analyzer import cli
from spatial_analyzer.grid import R160_STEPS_PER_DECADE
from spatial_analyzer.pipeline import run_pipeline
from spatial_analyzer.rew_import import (
    _resample_channel,
    IR_WINDOW_AFTER_S,
    IR_WINDOW_BEFORE_S,
    RewImportError,
    build_pipeline_input,
    import_from_manifest,
    import_warnings,
)
from spatial_analyzer.rew_client import RewApiError
from spatial_analyzer.validator import has_errors, validate_file

FS = 48000.0


def test_resample_keeps_measured_edges_without_extrapolation():
    lo = np.nextafter(100.0, np.inf)
    hi = np.nextafter(1000.0, -np.inf)
    raw = {"freq_hz": [lo, 350.0, hi], "spl_db": [64.0] * 3, "phase_deg": [12.0] * 3}
    channel = _resample_channel(raw, "Randprobe", with_phase=True)
    freq = channel["freq_hz"]
    assert (freq[0], freq[-1]) == (lo, hi)
    assert np.all(np.diff(freq) > 0)
    np.testing.assert_allclose(channel["spl_db"], 64.0)
    np.testing.assert_allclose(channel["phase_deg"], 12.0)


def _entry(position, channel, uuid, status="completed", aba_state=None, notes="KEF-Lautstaerke: 40"):
    return {
        "measurement_name": f"{position}_{channel}",
        "position_id": position,
        "channel": channel,
        "aba_state": aba_state,
        "uuid": uuid,
        "status": status,
        "notes_text": notes,
    }


def _manifest(entries, **overrides):
    manifest = {
        "manifest_version": 2,
        "profile": "wohnzimmer",
        "dry_run": False,
        "entries": entries,
        "timing_qc": {"status": "INCONCLUSIVE", "reason": "keine dokumentierte REW-Timing-Information verfuegbar"},
    }
    manifest.update(overrides)
    return manifest


TIMING_OK = {"timing_qc": {"status": "OK", "reason": "Test"}}


def _lr_entries(positions=("P01", "P02", "P03")):
    return [_entry(p, ch, f"{p}-{ch}") for p in positions for ch in ("L", "R")]


class FakeRewClient:
    """Liefert dekodierte Antworten wie `ReadOnlyRewClient` (Format am echten
    REW V5.20.13 belegt): linearer, ungeglaetteter Frequenzgang, IR mit t=0
    bei Index -startTime/sampleInterval."""

    def __init__(
        self, smoothing="None", phase_delay_s=1e-4, start_hz=15.0, broken=False, add_fdw=False, add_mtw=False
    ):
        self.add_fdw = add_fdw
        self.add_mtw = add_mtw
        self.start_hz = start_hz
        self.broken = broken
        self.smoothing = smoothing
        self.phase_delay_s = phase_delay_s
        self.ir_calls = []
        self.meta_error = None
        self.mic_cal_path = r"C:\cal\7029991_90deg.txt"
        self.sample_rate = 48000

    def get_frequency_response(self, uuid):
        if self.broken:
            return {"freq_hz": np.array([20.0, 10.0]), "spl_db": np.array([1.0, 2.0]),
                    "smoothing": "None", "unit": "SPL"}
        freq = self.start_hz + np.arange(8000) * 0.5  # linear, 0,5 Hz
        seed = sum(map(ord, uuid))
        spl = 75.0 + 3.0 * np.sin(freq / 37.0 + seed) + 6.0 * np.exp(-(((freq - 46.0) / 4.0) ** 2))
        phase = -360.0 * freq * self.phase_delay_s
        wrapped = (phase + 180.0) % 360.0 - 180.0
        return {"freq_hz": freq, "spl_db": spl, "phase_deg": wrapped, "smoothing": self.smoothing, "unit": "SPL"}

    def get_ir_windows(self, uuid):
        # Feldsatz wie REW 5.40 (siehe test_rew_client REAL_540); seit Befund #43
        # ist eine vollstaendige Fenster-Signatur Pflicht.
        raw = {
            "leftWindowType": "Tukey 0.25", "leftWindowWidthms": 125.0,
            "rightWindowType": "Tukey 0.25", "rightWindowWidthms": 500.0,
            "refTimems": 0.0, "addFDW": self.add_fdw, "addMTW": self.add_mtw,
        }
        return {"add_fdw": self.add_fdw, "add_mtw": self.add_mtw, "raw": raw}

    def get_measurement_meta(self, uuid):
        if self.meta_error is not None:
            raise self.meta_error
        return {
            "uuid": uuid, "title": uuid.replace("-", "_"), "rewVersion": "5.40",
            "sampleRate": self.sample_rate, "micCalPath": self.mic_cal_path,
        }

    def get_impulse_response(self, uuid):
        self.ir_calls.append(uuid)
        # IR in der von REW gemeldeten Abtastrate (#153 prueft IR-Rate gegen sampleRate).
        fs = float(self.sample_rate) if isinstance(self.sample_rate, (int, float)) and not isinstance(
            self.sample_rate, bool) and np.isfinite(self.sample_rate) and 0 < self.sample_rate < 1e6 else FS
        n = int(5 * fs)
        t0 = int(1.0 * fs)
        rng = np.random.default_rng(0)
        samples = rng.normal(0.0, 1e-5, n)
        t = np.arange(n - t0) / fs
        samples[t0:] += np.exp(-t / 0.3) * np.sin(2 * np.pi * 46.0 * t)
        return {
            "samples": samples,
            "sample_interval_s": 1.0 / fs,
            "start_time_s": -1.0,
            "sample_rate_hz": fs,
            "timing_reference": "Keine Timing-Referenz",
            "unit": "percent",
        }


class TestBuildPipelineInput:
    def test_maps_positions_channels_and_reference(self):
        client = FakeRewClient()
        result = build_pipeline_input(_manifest(_lr_entries()), client, (5.72, 3.72, 2.40))
        ids = [p["id"] for p in result["positions"]]
        assert ids == ["sofa_mitte", "P02", "P03"]
        assert result["room_dimensions_m"] == [5.72, 3.72, 2.40]
        ref = result["positions"][0]
        assert set(ref) == {"id", "l", "r"}
        assert ref["l"]["notes"] == "KEF-Lautstaerke: 40"
        # #153: IR jeder Messung wird geprueft, uebernommen wird sie nur an der Referenzposition L/R.
        assert sorted(client.ir_calls) == sorted(f"{p}-{c}" for p in ("P01", "P02", "P03") for c in "LR")
        assert "impulse_response" not in result["positions"][1]["l"]
        assert "impulse_response" in result["positions"][0]["l"]

    def test_frequency_grid_contains_full_r160_lattice(self):
        result = build_pipeline_input(_manifest(_lr_entries(), **TIMING_OK), FakeRewClient())
        freq = np.asarray(result["positions"][1]["r"]["freq_hz"])
        steps = np.log10(freq) * R160_STEPS_PER_DECADE
        on_lattice = np.isclose(steps, np.round(steps), atol=1e-9)
        expected = np.arange(np.ceil(np.log10(15.0) * 160), np.floor(np.log10(15.0 + 7999 * 0.5) * 160) + 1)
        np.testing.assert_allclose(np.sort(steps[on_lattice]), expected, atol=1e-9)
        assert np.all(np.diff(freq) > 0)
        assert len(result["positions"][1]["r"]["spl_db"]) == freq.size
        assert len(result["positions"][1]["r"]["phase_deg"]) == freq.size

    def test_phase_is_unwrapped_before_interpolation(self):
        result = build_pipeline_input(_manifest(_lr_entries(), **TIMING_OK), FakeRewClient(phase_delay_s=1e-4))
        channel = result["positions"][1]["l"]
        expected = -360.0 * np.asarray(channel["freq_hz"]) * 1e-4
        # Rohphase ist gewickelt; entpackt+interpoliert muss die Gerade herauskommen.
        np.testing.assert_allclose(np.asarray(channel["phase_deg"]) - expected, 0.0, atol=0.5)

    def test_reference_ir_is_windowed_around_t0(self):
        result = build_pipeline_input(_manifest(_lr_entries()), FakeRewClient())
        ir = result["positions"][0]["l"]["impulse_response"]
        assert ir["sample_interval_s"] == pytest.approx(1.0 / FS)
        expected = int(round(IR_WINDOW_BEFORE_S * FS)) + int(round(IR_WINDOW_AFTER_S * FS))
        assert len(ir["samples"]) == expected
        peak = int(np.argmax(np.abs(ir["samples"])))
        assert int(round(IR_WINDOW_BEFORE_S * FS)) <= peak < int(round((IR_WINDOW_BEFORE_S + 0.05) * FS))

    def test_skipped_and_aba_entries_are_ignored(self):
        entries = _lr_entries() + [
            _entry("P04", "L", "x", status="skipped"),
            _entry("P01", "L", "aba", aba_state="A1"),
        ]
        result = build_pipeline_input(_manifest(entries), FakeRewClient())
        assert [p["id"] for p in result["positions"]] == ["sofa_mitte", "P02", "P03"]

    def test_sub_everywhere_is_included(self):
        entries = _lr_entries() + [_entry(p, "SAXX", f"{p}-S") for p in ("P01", "P02", "P03")]
        result = build_pipeline_input(_manifest(entries), FakeRewClient())
        assert all("sub" in p for p in result["positions"])

    @pytest.mark.parametrize(
        "manifest, match",
        [
            (_manifest(_lr_entries(), dry_run=True), "Dry-Run"),
            (_manifest(_lr_entries(), manifest_version=1), "manifest_version"),
            (_manifest(_lr_entries(), profile="smart453"), "Profil"),
            (_manifest(_lr_entries()[:-1]), "P03: Kanal/Kanaele r fehlen"),
            (_manifest(_lr_entries() + [_entry("P02", "L", "dup")]), "doppelt"),
            (_manifest(_lr_entries(("P02", "P03"))), "Referenzposition P01"),
            (_manifest(_lr_entries() + [_entry("P01", "SAXX", "s1")]), "Sub nur an einem Teil"),
            (_manifest(_lr_entries() + [_entry("P02", "C", "c")]), "Kanal 'C' unbekannt"),
            (_manifest(_lr_entries() + [_entry("P04", "L", None)]), "ohne REW-UUID"),
            (_manifest([]), "keine abgeschlossenen"),
        ],
    )
    def test_rejects_ambiguous_or_incomplete_manifests(self, manifest, match):
        with pytest.raises(RewImportError, match=match):
            build_pipeline_input(manifest, FakeRewClient())

    def test_rejects_smoothed_frequency_response(self):
        with pytest.raises(RewImportError, match="geglaettet"):
            build_pipeline_input(_manifest(_lr_entries()), FakeRewClient(smoothing="Psy"))

    def test_fast_rotating_phase_is_refined_not_rejected(self):
        # 20 ms Restlaufzeit wie bei echten REW-Daten: Raster wird verdichtet,
        # jeder Phasenschritt < 90 Grad, Phase bleibt die korrekte Gerade.
        result = build_pipeline_input(_manifest(_lr_entries(), **TIMING_OK), FakeRewClient(phase_delay_s=0.02))
        channel = result["positions"][1]["l"]
        freq = np.asarray(channel["freq_hz"])
        phase = np.asarray(channel["phase_deg"])
        assert np.all(np.abs(np.diff(phase)) < 90.0)
        np.testing.assert_allclose(phase - (-360.0 * freq * 0.02), 0.0, atol=1.0)
        # Erneutes Entpacken (wie in der Pipeline) aendert nichts.
        np.testing.assert_allclose(np.rad2deg(np.unwrap(np.deg2rad(phase))), phase, atol=1e-9)

    def test_pipeline_grid_values_match_direct_interpolation_of_raw(self):
        # Die Pipeline interpoliert auf R160; aus den Konverterdaten muss an
        # den R160-Punkten dasselbe herauskommen wie direkt aus den Rohdaten.
        from spatial_analyzer.grid import interpolate_to_grid, r160_grid

        client = FakeRewClient(phase_delay_s=0.02)
        raw = client.get_frequency_response("P02-L")
        result = build_pipeline_input(_manifest(_lr_entries(), **TIMING_OK), client)
        channel = result["positions"][1]["l"]
        grid = r160_grid(min(channel["freq_hz"]), max(channel["freq_hz"]))
        raw_grid = r160_grid(float(raw["freq_hz"][0]), float(raw["freq_hz"][-1]))
        np.testing.assert_array_equal(grid, raw_grid)
        raw_unwrapped = np.rad2deg(np.unwrap(np.deg2rad(raw["phase_deg"])))
        np.testing.assert_allclose(
            interpolate_to_grid(np.asarray(channel["freq_hz"]), np.asarray(channel["spl_db"]), grid),
            interpolate_to_grid(raw["freq_hz"], raw["spl_db"], grid),
            atol=1e-9,
        )
        np.testing.assert_allclose(
            interpolate_to_grid(np.asarray(channel["freq_hz"]), np.asarray(channel["phase_deg"]), grid),
            interpolate_to_grid(raw["freq_hz"], raw_unwrapped, grid),
            atol=1e-6,
        )


    def test_without_timing_ok_no_phase_is_exported(self):
        result = build_pipeline_input(_manifest(_lr_entries()), FakeRewClient())
        assert all("phase_deg" not in p[ch] for p in result["positions"] for ch in ("l", "r"))

    def test_grid_matches_raw_when_start_is_on_non_idempotent_r160_node(self):
        # k=192: ceil(log10(10**(192/160))/(1/160)) ergibt 193 (Fliesskomma) -
        # der Knoten ist nicht idempotent (Review PR #36, Befund 3).
        k = 192
        step = 1.0 / 160  # wie in grid.r160_grid
        start = float(np.power(10.0, k * step))
        assert int(np.ceil(np.log10(start) / step)) != k
        client = FakeRewClient(start_hz=start)
        result = build_pipeline_input(_manifest(_lr_entries()), client)
        freq = result["positions"][1]["l"]["freq_hz"]
        raw = client.get_frequency_response("P02-L")["freq_hz"]
        assert freq[0] == raw[0] and freq[-1] == raw[-1]
        from spatial_analyzer.grid import r160_grid

        np.testing.assert_array_equal(
            r160_grid(min(freq), max(freq)), r160_grid(float(raw[0]), float(raw[-1]))
        )

    def test_aba_only_manifest_has_specific_message(self):
        entries = [_entry("P01", "L", "a", aba_state="A1"), _entry("P01", "L", "b", aba_state="B")]
        with pytest.raises(RewImportError, match="nur A-B-A"):
            build_pipeline_input(_manifest(entries), FakeRewClient())

    def test_unusable_rew_data_raises_import_error(self):
        with pytest.raises(RewImportError, match="nicht verwertbar"):
            build_pipeline_input(_manifest(_lr_entries()), FakeRewClient(broken=True))

    def test_import_warnings_report_timing_and_qc(self):
        entries = _lr_entries()
        entries[0]["qc_findings"] = [
            {"severity": "warning", "check": "clipping", "message": "nicht pruefbar"},
            {"severity": "ok", "check": "noise_floor", "message": "SNR 80 dB"},
        ]
        entries[1]["metadata_findings"] = [{"field": "micCalPath", "problem": "fehlend", "message": "keine Kalibrierdatei"}]
        warnings = import_warnings(_manifest(entries))
        assert any("Phase nicht uebernommen" in w for w in warnings)
        assert any("P01_L: QC clipping" in w for w in warnings)
        assert not any("noise_floor" in w for w in warnings)
        assert any("P01_R: Metadaten micCalPath" in w for w in warnings)
        assert not any("Phase" in w for w in import_warnings(_manifest(_lr_entries(), **TIMING_OK)))


class TestEndToEnd:
    def test_import_output_runs_through_validator_and_pipeline(self, tmp_path):
        manifest_path = tmp_path / "session_manifest.json"
        manifest_path.write_text(json.dumps(_manifest(_lr_entries())), encoding="utf-8")
        out = tmp_path / "input.json"
        import_from_manifest(manifest_path, out, FakeRewClient(), (5.72, 3.72, 2.40))
        assert not has_errors(validate_file(out))
        report = run_pipeline(out, tmp_path / "run")
        assert not any("sofa_mitte" in n and "Keine Position" in n for n in report.notes)
        # Ohne Timing-Freigabe keine Phase -> Gate INCONCLUSIVE, Export gesperrt.
        assert any("Do-No-Harm-Check uebersprungen" in n for n in report.notes)
        assert (tmp_path / "run" / "NICHT_FREIGEGEBEN.txt").exists()
        assert (tmp_path / "run").is_dir()

    def test_cli_import_rew(self, tmp_path, monkeypatch, capsys):
        import spatial_analyzer.rew_client as rew_client

        monkeypatch.setattr(rew_client, "ReadOnlyRewClient", lambda **kwargs: FakeRewClient())
        manifest_path = tmp_path / "m.json"
        manifest_path.write_text(json.dumps(_manifest(_lr_entries())), encoding="utf-8")
        out = tmp_path / "in.json"
        rc = cli.main(["import-rew", str(manifest_path), str(out), "--room", "5.72", "3.72", "2.40"])
        assert rc == 0
        out_text = capsys.readouterr().out
        assert "Positionen: 3" in out_text
        assert "Hinweis: Phase nicht uebernommen" in out_text
        assert out.exists()

    def test_cli_import_rew_reports_error(self, tmp_path, monkeypatch, capsys):
        import spatial_analyzer.rew_client as rew_client

        monkeypatch.setattr(rew_client, "ReadOnlyRewClient", lambda **kwargs: FakeRewClient())
        manifest_path = tmp_path / "m.json"
        manifest_path.write_text(json.dumps(_manifest(_lr_entries(), dry_run=True)), encoding="utf-8")
        rc = cli.main(["import-rew", str(manifest_path), str(tmp_path / "x.json")])
        assert rc == 1
        assert "Import nicht moeglich" in capsys.readouterr().out


class TestIrWindowsAllowList:
    @pytest.mark.parametrize("flags", [{"add_fdw": True}, {"add_mtw": True}, {"add_fdw": None}, {"add_mtw": None}])
    def test_rejects_unless_fdw_and_mtw_proven_off(self, flags):
        with pytest.raises(RewImportError, match="REW-Fensterung"):
            build_pipeline_input(_manifest(_lr_entries()), FakeRewClient(**flags))

    def test_accepts_plain_windows(self):
        result = build_pipeline_input(_manifest(_lr_entries()), FakeRewClient())
        assert result["positions"]


class TestImportMetadataCheck:
    def test_valid_metadata_imports_without_metadata_warnings(self):
        # Ohne Zustand, Begleitdatei und Seriennummer bleiben nur die #153-Hinweise.
        result = build_pipeline_input(_manifest(_lr_entries()), FakeRewClient())
        assert not [w for w in result["provenance"]["metadata_warnings"] if "Metadaten" in w]

    @pytest.mark.parametrize("cal", [None, "", "   ", 5])
    def test_missing_or_invalid_calibration_blocks_import(self, cal):
        client = FakeRewClient()
        client.mic_cal_path = cal
        with pytest.raises(RewImportError, match="micCalPath"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    @pytest.mark.parametrize("rate", [None, "48000", True])
    def test_missing_or_invalid_sample_rate_blocks_import(self, rate):
        client = FakeRewClient()
        client.sample_rate = rate
        with pytest.raises(RewImportError, match="sampleRate"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    @pytest.mark.parametrize("rate", [float("nan"), float("inf"), 0, -48000])
    def test_non_physical_sample_rate_blocks_import(self, rate):
        client = FakeRewClient()
        client.sample_rate = rate
        with pytest.raises(RewImportError, match="keine gueltige Samplerate"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    def test_other_sample_rate_is_only_a_warning(self):
        client = FakeRewClient()
        client.sample_rate = 44100
        result = build_pipeline_input(_manifest(_lr_entries()), client)
        warnings = result["provenance"]["metadata_warnings"]
        rate_warnings = [w for w in warnings if "Metadaten sampleRate" in w]
        assert len(rate_warnings) == 6 and all("44100 Hz statt 48000 Hz" in w for w in rate_warnings)

    def test_mixed_sample_rates_block_import(self):
        client = FakeRewClient()
        original = client.get_measurement_meta
        first = []

        def meta(uuid):
            data = original(uuid)
            if first:
                data["sampleRate"] = 44100
            first.append(uuid)
            return data

        client.get_measurement_meta = meta
        with pytest.raises(RewImportError, match="unterschiedlicher Samplerate"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    def test_non_90_degree_calibration_is_only_a_warning(self):
        client = FakeRewClient()
        client.mic_cal_path = r"C:\cal\7029991.txt"
        result = build_pipeline_input(_manifest(_lr_entries()), client)
        assert any("90-Grad" in w for w in result["provenance"]["metadata_warnings"])

    def test_unavailable_metadata_blocks_import(self):
        client = FakeRewClient()
        client.meta_error = RewApiError("REW nicht erreichbar")
        with pytest.raises(RewImportError, match="Metadaten nicht abrufbar"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    def test_cli_prints_metadata_warnings(self, tmp_path, capsys, monkeypatch):
        client = FakeRewClient()
        client.sample_rate = 44100
        monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: client)
        manifest_path = tmp_path / "m.json"
        manifest_path.write_text(json.dumps(_manifest(_lr_entries())), encoding="utf-8")
        rc = cli.main(["import-rew", str(manifest_path), str(tmp_path / "x.json")])
        assert rc == 0
        assert "Hinweis: P01_L: Metadaten sampleRate" in capsys.readouterr().out

    @pytest.mark.parametrize("cal", [None, "No cal file"])
    def test_cli_reports_blocked_import(self, tmp_path, capsys, monkeypatch, cal):
        # REW 5.40 b156 ohne Kalibrierung, siehe #279.
        client = FakeRewClient()
        client.mic_cal_path = cal
        monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: client)
        manifest_path = tmp_path / "m.json"
        manifest_path.write_text(json.dumps(_manifest(_lr_entries())), encoding="utf-8")
        out = tmp_path / "x.json"
        rc = cli.main(["import-rew", str(manifest_path), str(out)])
        assert rc == 1
        message = capsys.readouterr().out
        assert "Import nicht moeglich" in message and "micCalPath" in message
        assert not out.exists()

    def test_other_umik_model_is_only_a_warning(self):
        # Festgelegt: nur fehlende/ungueltige Kalibrierung sperrt, ein
        # widerspruechlicher Dateiname ist ein Hinweis.
        client = FakeRewClient()
        client.mic_cal_path = "UMIK-2 90deg.txt"
        result = build_pipeline_input(_manifest(_lr_entries()), client)
        assert any("nicht als UMIK-1 erkennbar" in w for w in result["provenance"]["metadata_warnings"])

    def test_huge_integer_sample_rate_blocks_cleanly(self):
        client = FakeRewClient()
        client.sample_rate = 10**400
        with pytest.raises(RewImportError, match="sampleRate ist keine Zahl"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    def test_missing_meta_for_one_measurement_blocks_import(self):
        # Ein einzelner kurzer API-Fehler darf die Kalibrierpruefung nicht umgehen.
        client = FakeRewClient()
        original = client.get_measurement_meta
        calls = []

        def meta(uuid):
            calls.append(uuid)
            if len(calls) == 1:
                raise RewApiError("kurz nicht erreichbar")
            return original(uuid)

        client.get_measurement_meta = meta
        with pytest.raises(RewImportError, match="Metadaten nicht abrufbar"):
            build_pipeline_input(_manifest(_lr_entries()), client)

    def test_cli_prints_identical_warning_only_once(self, tmp_path, capsys, monkeypatch):
        client = FakeRewClient()
        client.sample_rate = 44100
        monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: client)
        entries = _lr_entries()
        entries[0]["metadata_findings"] = [
            {"field": "sampleRate", "problem": "widerspruechlich", "message": "sampleRate 44100 Hz statt 48000 Hz"}
        ]
        manifest_path = tmp_path / "m.json"
        manifest_path.write_text(json.dumps(_manifest(entries)), encoding="utf-8")
        assert cli.main(["import-rew", str(manifest_path), str(tmp_path / "x.json")]) == 0
        out = capsys.readouterr().out
        line = f"Hinweis: {entries[0]['measurement_name']}: Metadaten sampleRate: sampleRate 44100 Hz statt 48000 Hz"
        assert out.count(line) == 1

    def test_rew_versions_from_manifest_reach_provenance(self):
        manifest = _manifest(_lr_entries())
        manifest["rew_versions"] = [{"version": "5.40 Beta 153 API 0.9.9", "seen_at": "t"}]
        result = build_pipeline_input(manifest, FakeRewClient())
        assert result["provenance"]["rew_versions"] == manifest["rew_versions"]

    def test_rew_settings_from_manifest_reach_provenance(self):
        manifest = _manifest(_lr_entries())
        manifest["rew_settings"] = [{"settings": {"figures": {"highPass": 20}}, "seen_at": "t"}]
        result = build_pipeline_input(manifest, FakeRewClient())
        assert result["provenance"]["rew_settings"] == manifest["rew_settings"]
