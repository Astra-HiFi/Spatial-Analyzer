import copy
import hashlib
import itertools
import json

import numpy as np
import pytest

from tests.rew_sweep_fixture import java_chain

from spatial_analyzer.guided_session import (
    BLOCKS,
    MANIFEST_VERSION,
    PROFILES,
    ManifestReadError,
    OperatingState,
    OperatingStateError,
    PhaseEvaluationBlocked,
    QcThresholds,
    SessionManifest,
    SessionManifestEntry,
    SessionStep,
    TimingQcResult,
    TimingQcStatus,
    add_nachtrag,
    build_measurement_name,
    build_notes_text,
    build_parser,
    build_plan,
    check_aba_drift,
    check_clipping,
    check_pretrigger_noise,
    check_rew_metadata,
    detect_new_measurement,
    determine_timing_qc,
    load_manifest,
    main,
    parse_user_action,
    prompt_operating_state,
    prompt_setup_notes,
    prompt_smart453_preset,
    prompt_user_action,
    read_kef_snapshot,
    require_phase_evaluation,
    resolve_block,
    run_guided_session,
    validate_operating_state,
    write_notes_sidecar,
)
from spatial_analyzer.rew_client import ReadOnlyRewClient, RewApiError, RewMeasurementMeta


def _meta(uuid, title="", is_sweep=True):
    return RewMeasurementMeta(uuid=uuid, title=title, is_sweep=is_sweep, raw={})


class _FakeClient:
    """Minimaler Ersatz fuer ReadOnlyRewClient, der nur die drei vom Modul
    genutzten Methoden anbietet - absichtlich kein echter Netzwerk-Client."""

    def __init__(
        self, measurements, freq_responses=None, impulse_responses=None, raise_on_list=None, ir_timing=None,
        ir_windows=None,
    ):
        self._measurements = measurements
        self._ir_windows = ir_windows or {}
        self._ir_timing = ir_timing or {}
        self._freq_responses = freq_responses or {}
        self._impulse_responses = impulse_responses or {}
        self._raise_on_list = raise_on_list

    def list_measurements(self):
        if self._raise_on_list:
            raise self._raise_on_list
        return self._measurements

    def get_frequency_response(self, uuid):
        return self._freq_responses[uuid]

    def get_impulse_response_raw(self, uuid):
        return self._impulse_responses[uuid]

    def get_ir_windows(self, uuid):
        window = self._ir_windows.get(uuid, {"add_fdw": False, "add_mtw": False})
        if isinstance(window, Exception):
            raise window
        return {**window, "raw": {}}

    def get_impulse_response(self, uuid):
        # Standard: t=0 weit hinter den kurzen Test-IRs (10-%-Regel greift).
        start_time_s, interval_s = self._ir_timing.get(uuid, (-1.0, 1e-3))
        return {
            "samples": np.asarray(self._impulse_responses[uuid], dtype=np.float64),
            "start_time_s": start_time_s,
            "sample_interval_s": interval_s,
        }


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


class TestProfiles:
    def test_wohnzimmer_profile_has_11_positions_and_lr_channels(self):
        profile = PROFILES["wohnzimmer"]
        assert profile.position_ids == tuple(f"P{i:02d}" for i in range(1, 8))
        assert profile.channels == ("L", "R")
        assert profile.supports_aba is True

    def test_smart453_profile_has_cube_positions_and_no_aba(self):
        profile = PROFILES["smart453"]
        assert len(profile.position_ids) == 9
        assert all(pid.startswith("C") for pid in profile.position_ids)
        assert profile.supports_aba is False

    def test_build_plan_wohnzimmer_lr(self):
        profile = PROFILES["wohnzimmer"]
        plan = build_plan(profile, use_aba=False)
        assert len(plan) == 7 * 2
        assert plan[0] == SessionStep("P01", "L", None)
        assert plan[1] == SessionStep("P01", "R", None)

    def test_build_plan_wohnzimmer_aba(self):
        profile = PROFILES["wohnzimmer"]
        plan = build_plan(profile, use_aba=True)
        assert len(plan) == 7 * 3
        assert plan[0] == SessionStep("P01", None, "A1")
        assert plan[1] == SessionStep("P01", None, "B")
        assert plan[2] == SessionStep("P01", None, "A2")

    def test_build_plan_smart453_rejects_aba(self):
        profile = PROFILES["smart453"]
        with pytest.raises(ValueError):
            build_plan(profile, use_aba=True)

    def test_build_plan_smart453_mic_channel(self):
        profile = PROFILES["smart453"]
        plan = build_plan(profile, use_aba=False)
        assert len(plan) == 9
        assert plan[0] == SessionStep("C01", "MIC", None)


class TestBuildMeasurementName:
    def test_plain_channel_name(self):
        profile = PROFILES["wohnzimmer"]
        assert build_measurement_name(profile, "P03", channel="L") == "P03_L"

    def test_aba_name_has_prefix(self):
        profile = PROFILES["wohnzimmer"]
        assert build_measurement_name(profile, "P03", aba_state="A1") == "ABA_A1_P03"
        assert build_measurement_name(profile, "P03", aba_state="B") == "ABA_B_P03"

    def test_aba_rejected_for_unsupported_profile(self):
        profile = PROFILES["smart453"]
        with pytest.raises(ValueError):
            build_measurement_name(profile, "C01", aba_state="A1")

    def test_unknown_aba_state_rejected(self):
        profile = PROFILES["wohnzimmer"]
        with pytest.raises(ValueError):
            build_measurement_name(profile, "P01", aba_state="X")

    def test_unknown_channel_rejected(self):
        profile = PROFILES["wohnzimmer"]
        with pytest.raises(ValueError):
            build_measurement_name(profile, "P01", channel="SUB")

    def test_position_only_name(self):
        profile = PROFILES["smart453"]
        assert build_measurement_name(profile, "C01") == "C01"


# ---------------------------------------------------------------------------
# Benutzer-Eingabe
# ---------------------------------------------------------------------------


class TestUserAction:
    @pytest.mark.parametrize(
        "raw,expected",
        [("", "confirm"), ("  ", "confirm"), ("r", "repeat"), ("R", "repeat"), ("s", "skip"), ("q", "quit")],
    )
    def test_parse_user_action(self, raw, expected):
        from spatial_analyzer.guided_session import UserAction

        assert parse_user_action(raw) == UserAction(expected)

    def test_parse_user_action_unknown_returns_none(self):
        assert parse_user_action("xyz") is None

    def test_prompt_user_action_retries_on_unknown_input(self):
        inputs = iter(["???", "q"])
        messages = []
        from spatial_analyzer.guided_session import UserAction

        action = prompt_user_action(input_fn=lambda _: next(inputs), print_fn=messages.append)
        assert action == UserAction.QUIT
        assert any("Unbekannte Eingabe" in m for m in messages)


# ---------------------------------------------------------------------------
# ID-Diff-Pruefung (0, 1, > 1 neue Messungen)
# ---------------------------------------------------------------------------


class TestDetectNewMeasurement:
    def test_zero_new_measurements(self):
        known = {"u1", "u2"}
        current = [_meta("u1"), _meta("u2")]
        result = detect_new_measurement(known, current)
        assert result.status == "none_found"
        assert result.new_measurements == []

    def test_exactly_one_new_measurement(self):
        known = {"u1"}
        current = [_meta("u1"), _meta("u2")]
        result = detect_new_measurement(known, current)
        assert result.status == "ok"
        assert [m.uuid for m in result.new_measurements] == ["u2"]

    def test_more_than_one_new_measurement(self):
        known = {"u1"}
        current = [_meta("u1"), _meta("u2"), _meta("u3")]
        result = detect_new_measurement(known, current)
        assert result.status == "multiple_found"
        assert len(result.new_measurements) == 2


# ---------------------------------------------------------------------------
# QC: Clipping
# ---------------------------------------------------------------------------


class TestCheckClipping:
    def test_quiet_signal_is_ok(self):
        samples = np.full(100, 0.1)
        finding = check_clipping(samples, QcThresholds())
        assert finding.severity == "ok"

    def test_near_full_scale_warns(self):
        samples = np.full(100, 0.95)  # ~ -0.45 dBFS, innerhalb 1 dB Marge
        finding = check_clipping(samples, QcThresholds(clip_margin_dbfs=1.0))
        assert finding.severity == "warning"
        assert "clipping" == finding.check

    def test_empty_array_warns(self):
        finding = check_clipping(np.array([]), QcThresholds())
        assert finding.severity == "warning"

    def test_all_zero_warns(self):
        finding = check_clipping(np.zeros(10), QcThresholds())
        assert finding.severity == "warning"


# ---------------------------------------------------------------------------
# QC: Rauschboden/SNR
# ---------------------------------------------------------------------------


class TestCheckPretriggerNoise:
    def test_clean_signal_is_ok(self):
        rng = np.random.default_rng(0)
        samples = np.zeros(1000)
        samples[:100] = rng.normal(0, 1e-5, 100)  # sehr leiser Pre-Trigger
        samples[500] = 1.0  # deutlicher Peak
        finding = check_pretrigger_noise(samples, QcThresholds())
        assert finding.severity == "ok"

    def test_noisy_pretrigger_warns(self):
        samples = np.zeros(1000)
        samples[:100] = 0.5  # lauter "Rauschboden"
        samples[500] = 0.6  # Peak kaum ueber dem Rauschen
        finding = check_pretrigger_noise(samples, QcThresholds(min_pretrigger_snr_db=20.0))
        assert finding.severity == "warning"

    def test_too_few_samples_warns(self):
        finding = check_pretrigger_noise(np.array([1.0, 2.0]), QcThresholds())
        assert finding.severity == "warning"

    def test_pretrigger_end_caps_noise_segment_before_peak(self):
        # Peak liegt innerhalb der ersten 10 %: ohne Begrenzung landet er im
        # Rauschsegment (SNR ~0 dB), mit pretrigger_end davor nicht.
        rng = np.random.default_rng(0)
        samples = rng.normal(0.0, 1e-4, 1000)
        samples[50] = 1.0
        assert check_pretrigger_noise(samples, QcThresholds()).severity == "warning"
        assert check_pretrigger_noise(samples, QcThresholds(), pretrigger_end=40).severity == "ok"

    def test_pretrigger_end_negative_gives_warning(self):
        samples = np.concatenate([np.full(100, 1e-6), [1.0]])
        finding = check_pretrigger_noise(samples, QcThresholds(), pretrigger_end=-5)
        assert finding.severity == "warning"


# ---------------------------------------------------------------------------
# QC: A1/A2-Drift
# ---------------------------------------------------------------------------


class TestCheckAbaDrift:
    def test_identical_curves_are_ok(self):
        freqs = np.linspace(20, 200, 50)
        spl = np.full(50, 70.0)
        finding = check_aba_drift(spl, spl, freqs, QcThresholds())
        assert finding.severity == "ok"

    def test_large_drift_warns(self):
        freqs = np.linspace(20, 200, 50)
        a1 = np.full(50, 70.0)
        a2 = np.full(50, 73.0)  # 3 dB Drift, ueber Default-Schwelle 1 dB
        finding = check_aba_drift(a1, a2, freqs, QcThresholds(aba_drift_max_db=1.0))
        assert finding.severity == "warning"
        assert "aba_drift" == finding.check

    def test_drift_outside_band_is_ignored(self):
        freqs = np.linspace(200, 400, 50)  # komplett ausserhalb 20-120 Hz
        a1 = np.full(50, 70.0)
        a2 = np.full(50, 90.0)
        finding = check_aba_drift(a1, a2, freqs, QcThresholds())
        assert finding.severity == "warning"
        assert "keine Frequenzpunkte" in finding.message

    def test_mismatched_shapes_warns(self):
        finding = check_aba_drift(np.array([1.0]), np.array([1.0, 2.0]), np.array([1.0, 2.0]), QcThresholds())
        assert finding.severity == "warning"


# ---------------------------------------------------------------------------
# aiokef-Snapshot + Offline-Fallback
# ---------------------------------------------------------------------------


class TestReadKefSnapshot:
    def test_successful_snapshot_via_injected_factory(self):
        class _Mode:
            desk_mode = "0dB"
            wall_mode = "0dB"
            phase_correction = True
            high_pass = "90Hz"
            sub_polarity = "+"
            bass_extension = "Standard"

        class _FakeSpeaker:
            async def get_mode(self):
                return _Mode()

            async def get_volume(self):
                return 0.4

        snapshot = read_kef_snapshot("192.168.1.50", client_factory=lambda host: _FakeSpeaker())
        assert snapshot == {
            "volume": 0.4,  # #147: Lautstaerke gehoert zum Zustand
            "desk_mode": "0dB",
            "wall_mode": "0dB",
            "phase_correction": True,
            "high_pass": "90Hz",
            "sub_polarity": "+",
            "bass_extension": "Standard",
        }

    def test_missing_aiokef_falls_back_to_none(self):
        messages = []

        def factory(host):
            raise ImportError("aiokef nicht installiert")

        result = read_kef_snapshot("192.168.1.50", client_factory=factory, print_fn=messages.append)
        assert result is None
        assert any("aiokef" in m for m in messages)

    def test_network_error_falls_back_to_none(self):
        messages = []

        class _BrokenSpeaker:
            async def get_mode(self):
                raise OSError("device unreachable")

        result = read_kef_snapshot(
            "192.168.1.50", client_factory=lambda host: _BrokenSpeaker(), print_fn=messages.append
        )
        assert result is None
        assert any("fehlgeschlagen" in m for m in messages)


class TestPromptSmart453Preset:
    def test_returns_stripped_input(self):
        assert prompt_smart453_preset(input_fn=lambda _: "  Preset A  \n") == "Preset A"


# ---------------------------------------------------------------------------
# Notes-Text & lokale Sidecar-Datei (kein REW-API-Write)
# ---------------------------------------------------------------------------


class TestNotesTextAndSidecar:
    def test_notes_text_contains_core_fields(self):
        text = build_notes_text(
            "P01",
            "L",
            None,
            kef_snapshot={"wall_mode": "0dB"},
            smart453_preset=None,
            port_state="stopfen_ein",
            signal_path="USB",
        )
        assert "Position: P01" in text
        assert "Kanal: L" in text
        assert "KEF wall_mode: 0dB" in text
        assert "Messweg: USB" in text

    def test_notes_text_marks_missing_kef_snapshot(self):
        text = build_notes_text("P01", "L", None, None, None, None, None)
        assert "nicht verfuegbar" in text

    def test_write_notes_sidecar_creates_file(self, tmp_path):
        path = write_notes_sidecar(tmp_path / "notes", "P01_L", "Position: P01")
        assert path.exists()
        assert path.read_text(encoding="utf-8") == "Position: P01"

    def test_read_only_client_has_no_notes_write_method(self):
        # Architektur-Invariante dieses PRs: rew_client.py bleibt GET-only,
        # kein Notes-Write ueber die REW-API (siehe Modul-Docstring).
        client = ReadOnlyRewClient()
        public_methods = [m for m in dir(client) if not m.startswith("_")]
        assert not any("notes" in m.lower() for m in public_methods)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


class TestSessionManifest:
    def test_write_and_reload(self, tmp_path):
        manifest = SessionManifest(profile="wohnzimmer", dry_run=True, created_at="2026-11-23T00:00:00+00:00")
        manifest.add(
            SessionManifestEntry(
                measurement_name="P01_L",
                position_id="P01",
                channel="L",
                aba_state=None,
                uuid="u1",
                detection_status="ok",
                qc_findings=[{"severity": "ok", "check": "clipping", "message": "..."}],
                kef_snapshot=None,
                smart453_preset=None,
                notes_text="Position: P01",
                timestamp="2026-11-23T00:00:01+00:00",
            )
        )
        path = tmp_path / "manifest.json"
        manifest.write(path)

        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert loaded["profile"] == "wohnzimmer"
        assert len(loaded["entries"]) == 1
        assert loaded["entries"][0]["measurement_name"] == "P01_L"


# ---------------------------------------------------------------------------
# --dry-run (End-zu-End ueber run_guided_session)
# ---------------------------------------------------------------------------


class TestRunGuidedSessionDryRun:
    def test_dry_run_completes_all_steps_without_real_client_calls(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        client = _FakeClient(measurements=[], raise_on_list=RewApiError("sollte nicht aufgerufen werden"))

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            input_fn=lambda _: "",
            print_fn=lambda _: None,
        )

        assert len(manifest.entries) == 7 * 2
        assert all(e.detection_status == "none_found" for e in manifest.entries)
        assert (tmp_path / "manifest.json").exists()

    def test_dry_run_quit_is_not_triggered_by_confirm_simulation(self, tmp_path):
        # Im --dry-run-Modus wird CONFIRM simuliert, nicht REPEAT/QUIT - die
        # Session muss daher trotz einer rein zur Deko uebergebenen 'q'-
        # Eingabefunktion komplett durchlaufen.
        profile = PROFILES["smart453"]
        client = _FakeClient(measurements=[])

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            input_fn=lambda _: "q",
            print_fn=lambda _: None,
        )
        assert len(manifest.entries) == 9


# ---------------------------------------------------------------------------
# run_guided_session mit Fake-Client: ID-Erkennung, QC, A1/A2-Drift, Quit
# ---------------------------------------------------------------------------


class TestRunGuidedSessionWithFakeClient:
    def test_quit_stops_early_and_saves_manifest(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        client = _FakeClient(measurements=[])
        inputs = iter(["q"])

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=lambda _: None,
        )
        assert len(manifest.entries) == 0
        assert (tmp_path / "manifest.json").exists()

    def test_skip_is_logged_as_skipped_entry_without_detection(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        client = _FakeClient(measurements=[])
        # 14 Schritte (7 Positionen x L/R) - jeden ueberspringen, dann quit
        inputs = iter(["s"] * 14)

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=lambda _: None,
        )
        assert len(manifest.entries) == 14
        assert all(e.status == "skipped" for e in manifest.entries)
        assert all(e.uuid is None and e.detection_status is None for e in manifest.entries)

    def test_confirm_with_clean_measurement_detected_and_logged(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        freqs = np.linspace(20, 200, 10)
        ir = np.concatenate([np.full(10, 1e-6), [0.5], np.zeros(20)])
        client = _FakeClient(
            measurements=[],
            freq_responses={"u1": {"unit": "SPL", "freq_hz": freqs.tolist(), "spl_db": np.full(10, 70.0).tolist()}},
            impulse_responses={"u1": ir},
        )
        # Baseline (vor dem ersten Sweep) ist leer, erst nach der
        # Bestaetigung "erscheint" u1 in REW - genau das soll als neue
        # Messung erkannt werden.
        responses = [[], [_meta("u1")]]
        call_log = {"n": 0}

        def list_measurements():
            idx = min(call_log["n"], len(responses) - 1)
            call_log["n"] += 1
            return responses[idx]

        client.list_measurements = list_measurements

        # Erster Schritt P01_L bestaetigen, dann sofort beenden.
        inputs = iter(["", "q"])

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=lambda _: None,
        )
        assert len(manifest.entries) == 1
        entry = manifest.entries[0]
        assert entry.measurement_name == "P01_L"
        assert entry.uuid == "u1"
        assert entry.detection_status == "ok"
        clipping = [f for f in entry.qc_findings if f["check"] == "clipping"]
        assert len(clipping) == 1
        # REW normiert die IR auf Peak 1.0 -> Clipping ist nicht pruefbar
        # und darf nicht als "ok" erscheinen.
        assert clipping[0]["severity"] == "warning"
        assert "nicht pruefbar" in clipping[0]["message"]
        assert any(f["check"] == "noise_floor" for f in entry.qc_findings)
        assert (tmp_path / "notes" / "P01_L.txt").exists()
        timing = [f for f in entry.qc_findings if f["check"] == "timing_reference"]
        assert len(timing) == 1 and timing[0]["severity"] == "warning"  # Fake liefert keinen REW-Text

    def test_session_passes_t0_limit_to_pretrigger_check(self, tmp_path):
        # Peak bei Index 1500 liegt in den ersten 10 % (2000 Samples). Ohne
        # t0-Grenze waere noise_floor eine Warnung; die Session leitet aus
        # startTime/sampleInterval t0=1500 ab, Ende = 1500 - 0,1 s/1e-4 = 500.
        profile = PROFILES["wohnzimmer"]
        freqs = np.linspace(20, 200, 10)
        rng = np.random.default_rng(1)
        ir = rng.normal(0.0, 1e-4, 20000)
        ir[1500:1900] += np.exp(-np.arange(400) / 100.0)  # Peak + Nachklingen
        client = _FakeClient(
            measurements=[],
            freq_responses={"u1": {"unit": "SPL", "freq_hz": freqs.tolist(), "spl_db": np.full(10, 70.0).tolist()}},
            impulse_responses={"u1": ir},
            ir_timing={"u1": (-0.15, 1e-4)},
        )
        assert check_pretrigger_noise(ir, QcThresholds()).severity == "warning"
        responses = [[], [_meta("u1")]]
        call_log = {"n": 0}

        def list_measurements():
            idx = min(call_log["n"], len(responses) - 1)
            call_log["n"] += 1
            return responses[idx]

        client.list_measurements = list_measurements
        inputs = iter(["", "q"])
        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=lambda _: None,
        )
        noise = [f for f in manifest.entries[0].qc_findings if f["check"] == "noise_floor"]
        assert len(noise) == 1
        assert noise[0]["severity"] == "ok"

    def test_multiple_new_measurements_detected_warns_and_skips_qc(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        client = _FakeClient(measurements=[])
        # Baseline ist leer; nach der Bestaetigung "erscheinen" zwei neue
        # Messungen gleichzeitig (z. B. versehentlich doppelt ausgeloester
        # Sweep) - das muss als "multiple_found" erkannt werden.
        responses = [[], [_meta("u1"), _meta("u2")]]
        call_log = {"n": 0}

        def list_measurements():
            idx = min(call_log["n"], len(responses) - 1)
            call_log["n"] += 1
            return responses[idx]

        client.list_measurements = list_measurements
        messages = []
        inputs = iter(["", "q"])

        manifest = run_guided_session(
            profile,
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=messages.append,
        )
        # Seit 09.12.2026: ohne eindeutige UUID kein Manifest-Eintrag (sonst
        # ueberspringt --resume den Schritt und import-rew bricht spaeter ab).
        assert manifest.entries == []
        assert any("neue Messungen erkannt" in m for m in messages)
        assert any("kann nicht uebernommen werden" in m for m in messages)
        assert any("keine eindeutige REW-Messung (multiple_found)" in m for m in messages)
        assert any("Messung verworfen" in m for m in messages)

    def test_aba_a1_a2_drift_alarm_is_attached_to_a2_entry(self, tmp_path):
        profile = PROFILES["wohnzimmer"]
        freqs = np.linspace(20, 200, 10)
        a1_spl = np.full(10, 70.0)
        a2_spl = np.full(10, 75.0)  # 5 dB Drift im Band 20-120 Hz
        quiet_ir = np.concatenate([np.full(5, 1e-6), [0.1], np.zeros(5)])

        client = _FakeClient(
            measurements=[],
            freq_responses={
                "a1": {"unit": "SPL", "freq_hz": freqs.tolist(), "spl_db": a1_spl.tolist()},
                "a2": {"unit": "SPL", "freq_hz": freqs.tolist(), "spl_db": a2_spl.tolist()},
            },
            impulse_responses={"a1": quiet_ir, "a2": quiet_ir},
        )

        # list_measurements() liefert nacheinander: [] (Baseline), [a1] (nach
        # bestaetigtem A1). B wird uebersprungen und ruft list_measurements()
        # nicht auf, danach [a1, a2] (nach bestaetigtem A2).
        call_log = {"n": 0}
        responses = [[], [_meta("a1")], [_meta("a1"), _meta("a2")]]

        def list_measurements():
            idx = min(call_log["n"], len(responses) - 1)
            call_log["n"] += 1
            return responses[idx]

        client.list_measurements = list_measurements

        # Schritte fuer P01: A1 (bestaetigen), B (ueberspringen), A2 (bestaetigen), dann quit.
        inputs = iter(["", "s", "", "q"])

        manifest = run_guided_session(
            profile,
            use_aba=True,
            client=client,
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: next(inputs),
            print_fn=lambda _: None,
        )

        a2_entries = [e for e in manifest.entries if e.aba_state == "A2"]
        assert len(a2_entries) == 1
        drift_findings = [f for f in a2_entries[0].qc_findings if f["check"] == "aba_drift"]
        assert len(drift_findings) == 1
        assert drift_findings[0]["severity"] == "warning"


# ---------------------------------------------------------------------------
# Auto-Save nach jedem Schritt & --resume
# ---------------------------------------------------------------------------


def _scripted_client(responses, uuids=("u1", "u2", "u3", "u4")):
    """Fake-Client, dessen `list_measurements()` nacheinander die Eintraege
    aus `responses` liefert (letzter Eintrag wiederholt sich), inkl. gueltiger
    Frequenzgang-/Impulsantwort-Daten fuer alle `uuids`."""
    freqs = np.linspace(20, 200, 10)
    ir = np.concatenate([np.full(10, 1e-6), [0.5], np.zeros(20)])
    client = _FakeClient(
        measurements=[],
        freq_responses={u: {"unit": "SPL", "freq_hz": freqs.tolist(), "spl_db": np.full(10, 70.0).tolist()} for u in uuids},
        impulse_responses={u: ir for u in uuids},
    )
    state = {"n": 0}

    def list_measurements():
        idx = min(state["n"], len(responses) - 1)
        state["n"] += 1
        return [_meta(u) for u in responses[idx]]

    client.list_measurements = list_measurements
    return client


@pytest.mark.parametrize("unit", ["SPL", "dBFS", None])
def test_qc_uses_only_spl_for_drift(unit):
    from spatial_analyzer.guided_session import _detect_and_qc

    client = _scripted_client([["u1"]])
    fr = client._freq_responses["u1"]
    if unit is None:
        del fr["unit"]
    else:
        fr["unit"] = unit
    _, findings, data, _ = _detect_and_qc(
        client=client, known_uuids=set(), qc_thresholds=QcThresholds(), dry_run=False, print_fn=lambda _: None,
    )
    warnings = [f for f in findings if f.check == "frequency_response"]
    assert "ir_samples" in data
    if unit == "SPL":
        assert not warnings
        np.testing.assert_array_equal(data["spl_db"], np.full(10, 70.0))
    else:
        assert "spl_db" not in data and "freq_hz" not in data
        assert len(warnings) == 1 and warnings[0].severity == "warning" and "Einheit" in warnings[0].message


def _paused_dry_run(path, **kwargs):
    SessionManifest(profile="wohnzimmer", dry_run=True, run_id="dry", created_at="t0",
                    timing_qc=determine_timing_qc(legacy=False).to_dict(), **kwargs).write(path)


def _run(profile, client, path, tmp_path, inputs, *, use_aba=False, resume=None, messages=None, **kwargs):
    it = iter(inputs)
    return run_guided_session(
        profile,
        use_aba=use_aba,
        client=client,
        manifest_path=path,
        notes_dir=tmp_path / "notes",
        kef_host=None,
        dry_run=False,
        input_fn=lambda _: next(it),
        print_fn=(messages.append if messages is not None else (lambda _: None)),
        resume_manifest=resume,
        **kwargs,
    )


class TestAutoSave:
    def test_manifest_is_written_after_every_completed_or_skipped_step(self, tmp_path):
        path = tmp_path / "manifest.json"
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        entries_seen_at_prompt = []
        script = iter(["", "s", "", "q"])

        def input_fn(_):
            # Vor jeder Eingabe: wie viele Eintraege stehen bereits auf der Platte?
            entries_seen_at_prompt.append(len(json.loads(path.read_text(encoding="utf-8"))["entries"]) if path.exists() else 0)
            return next(script)

        run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=False,
            client=client,
            manifest_path=path,
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=input_fn,
            print_fn=lambda _: None,
        )
        # Schritt 1 (confirm), Schritt 2 (skip), Schritt 3 (confirm), dann q:
        # direkt nach jedem Schritt ist der Stand bereits auf der Platte.
        assert entries_seen_at_prompt == [0, 1, 2, 3]

    def test_write_is_atomic_and_leaves_no_temp_file(self, tmp_path):
        manifest = SessionManifest(profile="wohnzimmer", dry_run=False, created_at="t0")
        path = tmp_path / "sub" / "manifest.json"
        manifest.write(path)
        assert path.exists()
        assert not (tmp_path / "sub" / "manifest.json.tmp").exists()
        assert json.loads(path.read_text(encoding="utf-8"))["profile"] == "wohnzimmer"

    def test_manifest_stores_mode_and_conditions_for_resume(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(
            PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"],
            use_aba=True, port_state="offen", signal_path="Bluetooth",
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["use_aba"] is True
        assert data["port_state"] == "offen"
        assert data["signal_path"] == "Bluetooth"


class TestResume:
    def test_quit_after_step_two_then_resume_continues_at_step_three_without_duplicates(self, tmp_path):
        path = tmp_path / "manifest.json"
        profile = PROFILES["wohnzimmer"]
        # Session 1: Baseline [], nach Schritt 1 [u1], nach Schritt 2 [u1,u2].
        # Session 2: Baseline [u1,u2], nach Schritt 3 [u1,u2,u3].
        client = _scripted_client([[], ["u1"], ["u1", "u2"], ["u1", "u2"], ["u1", "u2", "u3"]])

        _run(profile, client, path, tmp_path, ["", "", "q"])
        first = load_manifest(path)
        assert [e.measurement_name for e in first.entries] == ["P01_L", "P01_R"]

        messages = []
        resumed = _run(profile, client, path, tmp_path, ["", "q"], resume=first, messages=messages)

        names = [e.measurement_name for e in resumed.entries]
        assert names == ["P01_L", "P01_R", "P02_L"]  # fortgesetzt bei Schritt 3, keine Duplikate
        assert resumed is first  # dieselbe, erweiterte Manifest-Instanz
        assert [e.uuid for e in resumed.entries] == ["u1", "u2", "u3"]
        assert any("2 von 14 Schritten bereits abgeschlossen" in m for m in messages)
        assert any("Fortsetzung bei: P02_L" in m for m in messages)
        assert not any("=== P01_L ===" in m or "=== P01_R ===" in m for m in messages)
        # Auch der fortgesetzte Stand liegt sofort auf der Platte.
        assert [e.measurement_name for e in load_manifest(path).entries] == names

    def test_resume_offers_previously_skipped_step_again(self, tmp_path):
        path = tmp_path / "manifest.json"
        profile = PROFILES["wohnzimmer"]
        client = _scripted_client([[], ["u1"]])

        _run(profile, client, path, tmp_path, ["s", "q"])
        first = load_manifest(path)
        assert [e.status for e in first.entries] == ["skipped"]

        messages = []
        _run(profile, client, path, tmp_path, ["q"], resume=first, messages=messages)
        assert any("0 von 14 Schritten bereits abgeschlossen" in m for m in messages)
        assert any("=== P01_L ===" in m for m in messages)  # wird erneut angeboten

    def test_resume_with_all_steps_completed_does_nothing_more(self, tmp_path):
        path = tmp_path / "manifest.json"
        profile = PROFILES["smart453"]
        # Vollstaendige Dry-Run-Session erzeugen, dann fortsetzen.
        run_guided_session(
            profile, use_aba=False, client=_scripted_client([[]]), manifest_path=path,
            notes_dir=tmp_path / "notes", kef_host=None, dry_run=True,
            input_fn=lambda _: "", print_fn=lambda _: None,
        )
        first = load_manifest(path)
        assert len(first.entries) == 9

        messages = []
        resumed = run_guided_session(
            profile, use_aba=False, client=_scripted_client([[]]), manifest_path=path,
            notes_dir=tmp_path / "notes", kef_host=None, dry_run=True,
            resume_manifest=first, print_fn=messages.append,
        )
        assert resumed.dry_run is True and len(resumed.entries) == 9
        assert any("bereits abgeschlossen" in m for m in messages)

    def test_old_manifest_without_status_field_counts_as_completed(self, tmp_path):
        path = tmp_path / "old.json"
        path.write_text(
            json.dumps(
                {
                    "profile": "wohnzimmer",
                    "dry_run": False,
                    "created_at": "t0",
                    "entries": [
                        {
                            "measurement_name": "P01_L",
                            "position_id": "P01",
                            "channel": "L",
                            "aba_state": None,
                            "uuid": "u1",
                            "detection_status": "ok",
                            "qc_findings": [],
                            "kef_snapshot": None,
                            "smart453_preset": None,
                            "notes_text": "x",
                            "timestamp": "t1",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        loaded = load_manifest(path)
        assert loaded.entries[0].status == "completed"
        assert loaded.use_aba is False and loaded.port_state is None

    def test_main_resume_takes_profile_mode_and_conditions_from_manifest(self, tmp_path, capsys):
        path = tmp_path / "manifest.json"
        # Unterbrochene A-B-A-Session (Bluetooth, Port offen) ohne einen Schritt.
        _paused_dry_run(path, use_aba=True, port_state="offen", signal_path="Bluetooth")

        # Widerspruechliche CLI-Flags muessen von --resume uebersteuert werden.
        exit_code = main(
            ["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--profile", "smart453",
             "--port-state", "stopfen_ein", "--signal-path", "USB", "--notes-dir", str(tmp_path / "notes")]
        )
        assert exit_code == 0
        out = capsys.readouterr().out
        assert "Fortsetzung: 0 von 21 Schritten bereits abgeschlossen" in out

        loaded = load_manifest(path)
        assert loaded.profile == "wohnzimmer"
        assert loaded.use_aba is True
        assert loaded.port_state == "offen"
        assert loaded.signal_path == "Bluetooth"
        assert len(loaded.entries) == 21
        assert loaded.entries[0].measurement_name == "ABA_A1_P01"

    def test_main_resume_with_missing_manifest_exits(self, tmp_path):
        with pytest.raises(SystemExit):
            main(["--resume", str(tmp_path / "gibt_es_nicht.json")])

    def test_main_resume_with_unknown_profile_exits(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"profile": "unbekannt", "entries": []}), encoding="utf-8")
        with pytest.raises(SystemExit):
            main(["--resume", str(path)])

    def test_main_resume_with_corrupt_json_exits(self, tmp_path):
        path = tmp_path / "corrupt.json"
        path.write_text("{ nicht json", encoding="utf-8")
        with pytest.raises(SystemExit):
            main(["--resume", str(path)])


# ---------------------------------------------------------------------------
# Block-Auswahl (--block 1..4) & Setup-Notiz (--notes)
# ---------------------------------------------------------------------------

_BLOCK_EXPECTED = {
    1: {"steps": 14, "aba": False, "port": "stopfen_ein", "sweep": "20 Hz - 20.000 Hz", "first": "P01_L"},
    # Geführter Vollplan mit A2 überall, zusätzlich A1_R und B_LR an P01.
    2: {"steps": 21, "aba": True, "port": "stopfen_ein", "sweep": "15 Hz - 2.000 Hz (Rev. 33)", "first": "ABA_A1_L_P01"},
    3: {"steps": 30, "aba": True, "port": "offen", "sweep": "15 Hz - 2.000 Hz (Rev. 33)", "first": "ABA_A1_L_P01"},
    4: {"steps": 14, "aba": False, "port": "offen", "sweep": "20 Hz - 20.000 Hz", "first": "P01_L"},
}


class TestBlocks:
    @pytest.mark.parametrize("block", [1, 2, 3, 4])
    def test_run_with_block_uses_plan_port_state_and_sweep_hint(self, tmp_path, block):
        exp = _BLOCK_EXPECTED[block]
        messages = []
        manifest = run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=exp["aba"],
            client=_FakeClient(measurements=[]),
            manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            port_state=exp["port"],
            block=block,
            input_fn=lambda _: "",
            print_fn=messages.append,
        )
        assert len(manifest.entries) == exp["steps"]
        assert manifest.entries[0].measurement_name == exp["first"]
        assert manifest.block == block
        assert manifest.port_state == exp["port"]
        assert any(f"Block {block}:" in m for m in messages)
        assert any("REW-Sweep-Hinweis: " + exp["sweep"] in m for m in messages)
        data = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))
        assert data["block"] == block and data["port_state"] == exp["port"] and data["use_aba"] is exp["aba"]
        # Der Block steht in jedem Notes-Entwurf.
        assert f"Block: {block}" in manifest.entries[0].notes_text

    def test_blocks_table_matches_plan_in_raum_akustik_section_16(self):
        assert {n: (b.use_aba, b.port_state, b.sweep_hint) for n, b in BLOCKS.items()} == {
            1: (False, "stopfen_ein", "20 Hz - 20.000 Hz"),
            2: (True, "stopfen_ein", "15 Hz - 2.000 Hz (Rev. 33)"),
            3: (True, "offen", "15 Hz - 2.000 Hz (Rev. 33)"),
            4: (False, "offen", "20 Hz - 20.000 Hz"),
        }

    def test_resolve_block_rejects_unknown_block_and_other_profile(self):
        with pytest.raises(ValueError):
            resolve_block(PROFILES["wohnzimmer"], 5)
        with pytest.raises(ValueError):
            resolve_block(PROFILES["smart453"], 1)

    @pytest.mark.parametrize(
        "block,use_aba,port",
        [(1, True, "stopfen_ein"), (1, False, "offen"), (3, True, "stopfen_ein"), (2, False, "stopfen_ein")],
    )
    def test_run_rejects_settings_that_contradict_block(self, tmp_path, block, use_aba, port):
        with pytest.raises(ValueError):
            run_guided_session(
                PROFILES["wohnzimmer"],
                use_aba=use_aba,
                client=_FakeClient(measurements=[]),
                manifest_path=tmp_path / "m.json",
                notes_dir=tmp_path / "notes",
                kef_host=None,
                dry_run=True,
                port_state=port,
                block=block,
                input_fn=lambda _: "",
                print_fn=lambda _: None,
            )

    def test_without_block_behaviour_is_unchanged(self, tmp_path):
        manifest = run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=False,
            client=_FakeClient(measurements=[]),
            manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            input_fn=lambda _: "",
            print_fn=lambda _: None,
        )
        assert manifest.block is None and manifest.setup_notes is None
        assert "Block:" not in manifest.entries[0].notes_text
        assert "Setup-Notiz" not in manifest.entries[0].notes_text

    @pytest.mark.parametrize("block", [1, 2, 3, 4])
    def test_main_block_sets_mode_and_port_state(self, tmp_path, capsys, block):
        exp = _BLOCK_EXPECTED[block]
        path = tmp_path / "m.json"
        exit_code = main(
            ["--block", str(block), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", str(path), "--notes-dir", str(tmp_path / "n")]
        )
        assert exit_code == 0
        loaded = load_manifest(path)
        assert loaded.block == block
        assert loaded.port_state == exp["port"]
        assert loaded.use_aba is exp["aba"]
        assert len(loaded.entries) == exp["steps"]
        assert "REW-Sweep-Hinweis: " + exp["sweep"] in capsys.readouterr().out

    def test_main_block_accepts_matching_explicit_port_state(self, tmp_path):
        exit_code = main(
            ["--block", "3", "--port-state", "offen", "--aba", "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus",
             "--manifest", str(tmp_path / "m.json"), "--notes-dir", str(tmp_path / "n")]
        )
        assert exit_code == 0

    @pytest.mark.parametrize(
        "argv",
        [
            ["--block", "1", "--aba"],
            ["--block", "3", "--port-state", "stopfen_ein"],
            ["--block", "4", "--port-state=stopfen_ein"],
            ["--block", "1", "--profile", "smart453"],
            ["--block", "5"],
        ],
    )
    def test_main_rejects_contradicting_or_invalid_block_flags(self, tmp_path, argv):
        with pytest.raises(SystemExit):
            main([*argv, "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", str(tmp_path / "m.json")])
        assert not (tmp_path / "m.json").exists()

    def test_parser_block_default_is_none(self):
        args = build_parser().parse_args([])
        assert args.block is None and args.notes is None


class TestSetupNotes:
    def test_build_notes_text_includes_block_and_setup_notes_only_when_given(self):
        text = build_notes_text("P01", "L", None, None, None, "stopfen_ein", "USB", 1, "Phasenkorrektur EIN, Saxx-Pegel 0 dB")
        assert "Block: 1" in text
        assert "Setup-Notiz: Phasenkorrektur EIN, Saxx-Pegel 0 dB" in text
        plain = build_notes_text("P01", "L", None, None, None, None, None)
        assert "Block:" not in plain and "Setup-Notiz" not in plain

    def test_prompt_setup_notes_enter_skips_and_text_is_stripped(self):
        assert prompt_setup_notes(lambda _: "") is None
        assert prompt_setup_notes(lambda _: "   ") is None
        assert prompt_setup_notes(lambda _: "  KEF HP 90 Hz  ") == "KEF HP 90 Hz"

    def test_notes_flag_is_saved_in_manifest_and_notes_sidecar(self, tmp_path):
        path = tmp_path / "m.json"
        note = "Phasenkorrektur AUS, KEF HP 90 Hz, Saxx LP 80 Hz, Phase 135, Pegelregler -3 dB"
        exit_code = main(
            ["--block", "2", "--notes", note, "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", str(path), "--notes-dir", str(tmp_path / "n")]
        )
        assert exit_code == 0
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["setup_notes"] == note
        assert f"Setup-Notiz: {note}" in data["entries"][0]["notes_text"]
        sidecar = (tmp_path / "n" / "ABA_A1_L_P01.txt").read_text(encoding="utf-8")  # Rev. 49: Kanal im Namen
        assert f"Setup-Notiz: {note}" in sidecar

    def test_interactive_start_asks_once_and_enter_skips(self, tmp_path):
        prompts = []
        script = iter(["", "q"])  # Notiz: Enter, danach sofort Quit

        def input_fn(prompt):
            prompts.append(prompt)
            return next(script)

        manifest = run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=False,
            client=_scripted_client([[]]),
            manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=False,
            input_fn=input_fn,
            print_fn=lambda _: None,
            ask_setup_notes=True,
        )
        assert manifest.setup_notes is None
        assert sum("Setup-Notiz" in p for p in prompts) == 1

    def test_interactive_start_stores_typed_note(self, tmp_path):
        manifest = _run(
            PROFILES["wohnzimmer"], _scripted_client([[]]), tmp_path / "m.json", tmp_path,
            ["Saxx-Pegel 0 dB", "q"], ask_setup_notes=True,
        )
        assert manifest.setup_notes == "Saxx-Pegel 0 dB"
        assert json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))["setup_notes"] == "Saxx-Pegel 0 dB"

    def test_given_notes_skip_the_prompt(self, tmp_path):
        # Nur ein Eintrag im Skript (Quit): ein Prompt wuerde StopIteration ausloesen.
        manifest = _run(
            PROFILES["wohnzimmer"], _scripted_client([[]]), tmp_path / "m.json", tmp_path,
            ["q"], setup_notes="vorab gesetzt", ask_setup_notes=True,
        )
        assert manifest.setup_notes == "vorab gesetzt"

    def test_old_manifest_without_block_and_notes_loads_with_defaults(self, tmp_path):
        path = tmp_path / "old.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": []}), encoding="utf-8")
        loaded = load_manifest(path)
        assert loaded.block is None and loaded.setup_notes is None

    def test_resume_keeps_block_and_notes_and_new_notes_replace_them(self, tmp_path, capsys):
        path = tmp_path / "m.json"
        _paused_dry_run(path, use_aba=True, port_state="offen", block=3, setup_notes="Stand 1")
        assert load_manifest(path).block == 3

        # Resume ohne --notes: Block und Notiz bleiben erhalten.
        assert main(["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")]) == 0
        loaded = load_manifest(path)
        assert loaded.block == 3 and loaded.setup_notes == "Stand 1"
        assert loaded.port_state == "offen" and loaded.use_aba is True
        assert len(loaded.entries) == 30  # Rev. 52: zusätzliche Kontrolle A1_R
        assert "Block: 3" in loaded.entries[0].notes_text
        assert "Setup-Notiz: Stand 1" in loaded.entries[0].notes_text
        assert "REW-Sweep-Hinweis: 15 Hz - 2.000 Hz (Rev. 33)" in capsys.readouterr().out

    def test_resume_with_new_notes_replaces_stored_note(self, tmp_path):
        path = tmp_path / "m.json"
        _paused_dry_run(path, use_aba=True, port_state="stopfen_ein", block=2, setup_notes="alt")
        main(["--resume", str(path), "--notes", "neu", "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])
        assert load_manifest(path).setup_notes == "neu"

    def test_resume_continues_block_without_duplicates(self, tmp_path):
        path = tmp_path / "m.json"
        profile = PROFILES["wohnzimmer"]
        # Session 1: Block 1, zwei Schritte bestaetigt, dann Quit.
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        chains = iter(java_chain(ch) for ch in ("L", "L", "R", "R", "L"))
        client.get_chain_settings = lambda: next(chains)
        _run(
            profile, client, path, tmp_path, ["", "", "q"],
            port_state="stopfen_ein", block=1, setup_notes="Phasenkorrektur EIN",
        )
        assert [e.measurement_name for e in load_manifest(path).entries] == ["P01_L", "P01_R"]
        # Session 2: identischer Messmodus und REW-Bestand, dann zwölf weitere Messungen.
        ids = [f"u{i}" for i in range(1, 15)]
        client = _scripted_client([ids[:n] for n in range(2, 15)], uuids=ids)
        chains = iter(java_chain(ch) for ch in ("L", "L", "R", "R") * 6)
        client.get_chain_settings = lambda: next(chains)
        _run(profile, client, path, tmp_path, ["", ""] * 12, resume=load_manifest(path),
             port_state="stopfen_ein", block=1)
        loaded = load_manifest(path)
        assert loaded.dry_run is False and loaded.block == 1 and loaded.setup_notes == "Phasenkorrektur EIN"
        assert [e.uuid for e in loaded.entries] == ids
        names = [e.measurement_name for e in loaded.entries]
        assert len(names) == 14 and len(set(names)) == 14
        assert names[:3] == ["P01_L", "P01_R", "P02_L"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class TestCli:
    def test_parser_resume_default_is_none(self):
        assert build_parser().parse_args([]).resume is None

    def test_parser_defaults(self):
        parser = build_parser()
        args = parser.parse_args([])
        assert args.profile == "wohnzimmer"
        assert args.aba is False
        assert args.dry_run is False
        assert args.port_state == "stopfen_ein"
        assert args.signal_path == "USB"
        assert args.manifest == "session_manifest.json"

    def test_parser_accepts_smart453_profile(self):
        parser = build_parser()
        args = parser.parse_args(["--profile", "smart453"])
        assert args.profile == "smart453"

    def test_aba_with_smart453_is_rejected_by_main(self, tmp_path, capsys):
        with pytest.raises(SystemExit):
            main(["--profile", "smart453", "--aba"])

    def test_main_dry_run_end_to_end(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        exit_code = main(["--profile", "wohnzimmer", "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", "m.json", "--notes-dir", "notes"])
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "Manifest geschrieben" in captured.out
        assert (tmp_path / "m.json").exists()


def test_port_state_parser_accepts_teilstopfen():
    from spatial_analyzer.guided_session import build_parser

    args = build_parser().parse_args(["--port-state", "teilstopfen"])
    assert args.port_state == "teilstopfen"


def test_repeat_refreshes_known_rew_uuids_before_next_confirmation(tmp_path):
    client = _scripted_client([[], ["old"], ["old", "new"]], uuids=("old", "new"))
    manifest = _run(
        PROFILES["wohnzimmer"], client, tmp_path / "manifest.json", tmp_path,
        ["r", "", "q"],
    )
    assert len(manifest.entries) == 1
    assert manifest.entries[0].uuid == "new"
    assert manifest.entries[0].detection_status == "ok"


# ---------------------------------------------------------------------------
# Paket B (Rev. 26): Timing-QC, REW-Metadaten, Betriebszustand, Manifest-Version,
# Legacy-Fortsetzung, Nachtraege. Bestehende Tests oben bleiben unveraendert.
# ---------------------------------------------------------------------------


class TestTimingQc:
    def test_status_values_are_separate_from_no_harm(self):
        assert [s.value for s in TimingQcStatus] == ["OK", "INCONCLUSIVE"]

    @pytest.mark.parametrize("legacy", [True, False])
    def test_timing_is_never_ok_without_documented_field(self, legacy):
        result = determine_timing_qc(legacy=legacy)
        assert result.status is TimingQcStatus.INCONCLUSIVE
        assert result.reason

    def test_phase_evaluation_is_blocked_while_inconclusive(self):
        timing = determine_timing_qc(legacy=False)
        with pytest.raises(PhaseEvaluationBlocked):
            require_phase_evaluation(timing)

    def test_phase_evaluation_only_passes_with_ok(self):
        require_phase_evaluation(TimingQcResult(TimingQcStatus.OK, "nachgewiesen"))

    def test_legacy_timing_is_inconclusive_with_reason(self):
        result = determine_timing_qc(legacy=True)
        assert result.status is TimingQcStatus.INCONCLUSIVE
        assert "Legacy" in result.reason


class TestRewMetadataCheck:
    VALID = {"sampleRate": 48000.0, "micCalPath": "C:\\cal\\UMIK-1 90deg.txt"}

    def test_valid_metadata_has_no_findings(self):
        assert check_rew_metadata(dict(self.VALID)) == []

    def test_missing_fields_are_reported_not_filled(self):
        raw: dict = {}
        findings = check_rew_metadata(raw)
        assert {(f.field, f.problem) for f in findings} == {("sampleRate", "fehlend"), ("micCalPath", "fehlend")}
        assert raw == {}  # nichts ergaenzt

    @pytest.mark.parametrize("name", ["7029991_90deg.txt", "702-9991_90deg.txt", r"C:\Users\x\7029991_90deg.txt"])
    def test_minidsp_serial_file_name_is_accepted(self, name):
        # Echte UMIK-1-Kalibrierdateien heissen nach der Seriennummer (Audit 01.12.2026).
        assert check_rew_metadata({"sampleRate": 48000.0, "micCalPath": name}) == []

    def test_serial_file_name_without_90_degree_is_contradictory(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "7029991.txt"})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    @pytest.mark.parametrize("name", ["12345_90deg.txt", "70299912_90deg.txt", "mic_7029991_90deg.txt"])
    def test_non_serial_names_are_not_accepted(self, name):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": name})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    @pytest.mark.parametrize("name", ["7090123.txt", "7019045.txt", "7029990.txt"])
    def test_serial_digits_do_not_count_as_90_degree(self, name):
        # Review PR #61: "90" in der Seriennummer ist keine 90-Grad-Kennung.
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": name})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]
        assert "90-Grad" in findings[0].message

    def test_serial_name_naming_other_umik_is_contradictory(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "7029991 UMIK-2 90deg.txt"})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    def test_empty_cal_path_counts_as_missing(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "   "})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "fehlend")]

    def test_wrong_sample_rate_is_contradictory(self):
        findings = check_rew_metadata({"sampleRate": 44100.0, "micCalPath": "UMIK-1 90deg.txt"})
        assert [(f.field, f.problem) for f in findings] == [("sampleRate", "widerspruechlich")]

    def test_non_numeric_sample_rate_is_invalid(self):
        findings = check_rew_metadata({"sampleRate": "48000", "micCalPath": "UMIK-1 90deg.txt"})
        assert [(f.field, f.problem) for f in findings] == [("sampleRate", "ungueltig")]

    def test_cal_file_not_umik_is_contradictory(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "other_mic_90deg.txt"})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    def test_umik_without_90_degree_is_contradictory(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "UMIK-1 0deg.txt"})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    def test_messages_do_not_expose_cal_path(self):
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "C:\\Users\\privat\\x.txt"})
        assert all("privat" not in f.message for f in findings)

    def test_metadata_check_does_not_change_timing_status(self):
        before = determine_timing_qc(legacy=False)
        check_rew_metadata({"sampleRate": 48000.0, "micCalPath": "UMIK-1 90deg.txt"})
        assert determine_timing_qc(legacy=False) == before


class TestOperatingState:
    def test_valid_state_has_no_problems(self):
        assert validate_operating_state("5cm_keil", "aus", "aus") == []

    def test_missing_or_invalid_values_are_reported(self):
        problems = validate_operating_state("  ", "vielleicht", None)
        assert len(problems) == 3

    def test_high_active_adds_warning_line(self):
        state = OperatingState("5cm_keil", "aktiv", "high active")
        assert any(line.startswith("WARNUNG: Dynamic EQ") for line in state.notes_lines())

    def test_aus_has_no_warning_line(self):
        state = OperatingState("5cm_keil", "aus", "aus")
        assert not any("WARNUNG" in line for line in state.notes_lines())

    def test_given_values_are_used_without_prompting(self):
        def no_input(_):
            raise AssertionError("keine Abfrage erwartet")

        state = prompt_operating_state(no_input, lambda _: None, door_state="5cm_keil", saxx_lpf="aus", dynamic_eq="aus")
        assert state == OperatingState("5cm_keil", "aus", "aus")

    def test_missing_values_are_prompted(self):
        answers = iter(["5cm_keil", "aktiv", "high active"])
        state = prompt_operating_state(lambda _: next(answers), lambda _: None)
        assert state == OperatingState("5cm_keil", "aktiv", "high active")

    def test_three_invalid_answers_abort_without_default(self):
        answers = iter(["", "vielleicht", "nein"])
        with pytest.raises(OperatingStateError):
            prompt_operating_state(lambda _: next(answers), lambda _: None, door_state="5cm_keil")

    def test_notes_without_state_are_unchanged(self):
        text = build_notes_text("P01", "L", None, None, None, "stopfen_ein", "USB")
        assert "Dynamic EQ" not in text and "Tuer-Zustand" not in text

    def test_notes_with_state_contain_all_lines(self):
        state = OperatingState("5cm_keil", "aktiv", "high active")
        text = build_notes_text("P01", "L", None, None, None, "stopfen_ein", "USB", operating_state=state)
        assert "Tuer-Zustand: 5cm_keil" in text
        assert "Saxx-LPF: aktiv" in text
        assert "Dynamic EQ: high active" in text
        assert "WARNUNG" in text


class TestManifestVersioning:
    def test_new_manifest_is_current_version_and_has_run_id_after_session(self, tmp_path):
        manifest = _run(PROFILES["wohnzimmer"], _scripted_client([[]]), tmp_path / "m.json", tmp_path, ["q"])
        assert manifest.manifest_version == MANIFEST_VERSION
        assert manifest.run_id
        assert manifest.timing_qc["status"] == "INCONCLUSIVE"
        assert not manifest.is_legacy

    def test_legacy_file_without_version_loads_as_legacy_without_filled_fields(self, tmp_path):
        path = tmp_path / "legacy.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": []}), encoding="utf-8")
        loaded = load_manifest(path)
        assert loaded.is_legacy
        assert loaded.run_id is None
        assert loaded.operating_state is None
        assert loaded.timing_qc is None
        assert loaded.nachtraege == []

    def test_entries_without_metadata_findings_load_with_empty_list(self, tmp_path):
        path = tmp_path / "legacy.json"
        path.write_text(
            json.dumps({"profile": "wohnzimmer", "entries": [{"measurement_name": "P01_L", "position_id": "P01", "channel": "L", "aba_state": None, "uuid": "u1", "detection_status": "ok", "qc_findings": [], "kef_snapshot": None, "smart453_preset": None, "notes_text": "x", "timestamp": "t"}]}),
            encoding="utf-8",
        )
        loaded = load_manifest(path)
        assert loaded.entries[0].metadata_findings == []

    def test_paket_b_fields_round_trip(self, tmp_path):
        manifest = SessionManifest(
            profile="wohnzimmer",
            dry_run=True,
            created_at="t0",
            run_id="abc",
            operating_state=OperatingState("5cm_keil", "aus", "aus").to_dict(),
            timing_qc=determine_timing_qc(legacy=False).to_dict(),
        )
        path = tmp_path / "m.json"
        manifest.write(path)
        loaded = load_manifest(path)
        assert loaded.run_id == "abc"
        assert loaded.operating_state == {"door_state": "5cm_keil", "saxx_lpf": "aus", "dynamic_eq": "aus"}
        assert loaded.timing_qc["status"] == "INCONCLUSIVE"
        assert not loaded.is_legacy


class TestNachtrag:
    def _manifest_with_entry(self):
        manifest = SessionManifest(profile="wohnzimmer", dry_run=False, created_at="t0")
        manifest.add(
            SessionManifestEntry(
                measurement_name="P01_L", position_id="P01", channel="L", aba_state=None, uuid="u1",
                detection_status="ok", qc_findings=[], kef_snapshot=None, smart453_preset=None,
                notes_text="x", timestamp="t1",
            )
        )
        return manifest

    def test_nachtrag_is_separate_and_marked_and_entries_unchanged(self):
        manifest = self._manifest_with_entry()
        before = [e.to_dict() for e in manifest.entries]
        item = add_nachtrag(manifest, "P01_L", "Tuer war offen", timestamp="2026-11-26T10:00:00+00:00")
        assert item["source"] == "nachtrag"
        assert item["timestamp"] == "2026-11-26T10:00:00+00:00"
        assert manifest.nachtraege == [item]
        assert [e.to_dict() for e in manifest.entries] == before

    def test_nachtrag_for_unknown_measurement_is_refused(self):
        with pytest.raises(ValueError):
            add_nachtrag(self._manifest_with_entry(), "P99_X", "irgendwas")

    def test_empty_nachtrag_is_refused(self):
        with pytest.raises(ValueError):
            add_nachtrag(self._manifest_with_entry(), "P01_L", "   ")


def _legacy_manifest_file(tmp_path, name="legacy.json", *, dry_run=False):
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "profile": "wohnzimmer",
                "dry_run": dry_run,
                "created_at": "t0",
                "entries": [
                    {
                        "measurement_name": "P01_L", "position_id": "P01", "channel": "L", "aba_state": None,
                        "uuid": None if dry_run else "u1", "detection_status": "dry_run" if dry_run else "ok",
                        "qc_findings": [], "kef_snapshot": None,
                        "smart453_preset": None, "notes_text": "historisch", "timestamp": "t1",
                        "status": "completed",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _predecessor_for(path):
    return {
        "path": str(path.resolve()),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "manifest_version": 1,
        "entries_inherited": 1,
    }


class TestLegacyContinuation:
    def test_legacy_file_is_never_modified_and_continuation_is_separate(self, tmp_path):
        legacy_path = _legacy_manifest_file(tmp_path)
        legacy_bytes = legacy_path.read_bytes()
        new_path = tmp_path / "fortsetzung.json"
        client = _scripted_client([["u1"], ["u1", "u2"]])

        _run(
            PROFILES["wohnzimmer"], client, new_path, tmp_path, ["", "q"],
            resume=load_manifest(legacy_path), predecessor=_predecessor_for(legacy_path),
        )

        assert legacy_path.read_bytes() == legacy_bytes  # Legacy unveraendert
        continued = load_manifest(new_path)
        assert not continued.is_legacy
        assert continued.run_id
        assert continued.predecessor["sha256"] == hashlib.sha256(legacy_bytes).hexdigest()
        names = [e.measurement_name for e in continued.entries]
        assert names == ["P01_L", "P01_R"]  # historischer Eintrag uebernommen, nicht dupliziert
        assert continued.entries[0].notes_text == "historisch"
        assert continued.timing_qc["status"] == "INCONCLUSIVE"

    def test_legacy_continuation_refuses_existing_target(self, tmp_path):
        legacy_path = _legacy_manifest_file(tmp_path)
        existing = tmp_path / "existiert.json"
        existing.write_text("{}", encoding="utf-8")
        with pytest.raises(FileExistsError):
            _run(
                PROFILES["wohnzimmer"], _scripted_client([[]]), existing, tmp_path, ["q"],
                resume=load_manifest(legacy_path), predecessor=_predecessor_for(legacy_path),
            )
        assert existing.read_text(encoding="utf-8") == "{}"

    def test_legacy_continuation_refuses_legacy_path_as_target(self, tmp_path):
        legacy_path = _legacy_manifest_file(tmp_path)
        before = legacy_path.read_bytes()
        with pytest.raises(FileExistsError):
            _run(
                PROFILES["wohnzimmer"], _scripted_client([[]]), legacy_path, tmp_path, ["q"],
                resume=load_manifest(legacy_path), predecessor=_predecessor_for(legacy_path),
            )
        assert legacy_path.read_bytes() == before

    def test_legacy_continuation_requires_predecessor(self, tmp_path):
        legacy_path = _legacy_manifest_file(tmp_path)
        with pytest.raises(ValueError):
            _run(
                PROFILES["wohnzimmer"], _scripted_client([[]]), tmp_path / "neu.json", tmp_path, ["q"],
                resume=load_manifest(legacy_path),
            )

    def test_new_session_refuses_existing_target(self, tmp_path):
        existing = tmp_path / "vorhanden.json"
        existing.write_text("{}", encoding="utf-8")
        with pytest.raises(FileExistsError):
            _run(PROFILES["wohnzimmer"], _scripted_client([[]]), existing, tmp_path, ["q"])
        assert existing.read_text(encoding="utf-8") == "{}"


class TestPaketBSessionIntegration:
    def test_missing_rew_metadata_is_reported_and_timing_stays_inconclusive(self, tmp_path):
        messages = []
        manifest = _run(
            PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), tmp_path / "m.json", tmp_path, ["", "q"],
            messages=messages,
        )
        fields = {(f["field"], f["problem"]) for f in manifest.entries[0].metadata_findings}
        assert ("sampleRate", "fehlend") in fields
        assert ("micCalPath", "fehlend") in fields
        assert any(m.startswith("METADATEN FEHLEND") for m in messages)
        assert manifest.timing_qc["status"] == "INCONCLUSIVE"

    def test_high_active_warns_and_state_is_inherited_into_all_notes(self, tmp_path):
        messages = []
        state = OperatingState("5cm_keil", "aktiv", "high active")
        manifest = _run(
            PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), tmp_path / "m.json", tmp_path, ["", "q"],
            messages=messages, operating_state=state,
        )
        assert any(m.startswith("WARNUNG: Dynamic EQ ist aktiv") for m in messages)
        assert manifest.operating_state == state.to_dict()
        assert "Dynamic EQ: high active" in manifest.entries[0].notes_text
        assert "Tuer-Zustand: 5cm_keil" in manifest.entries[0].notes_text


class TestPaketBCli:
    def test_non_dry_run_without_operating_state_aborts_before_any_measurement(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("builtins.input", lambda _: "")
        target = tmp_path / "neu.json"
        assert main(["--manifest", str(target), "--notes-dir", str(tmp_path / "n")]) == 2
        assert not target.exists()
        assert "keine Messung gestartet" in capsys.readouterr().err

    def test_existing_target_is_refused_by_cli(self, tmp_path):
        existing = tmp_path / "vorhanden.json"
        existing.write_text("{}", encoding="utf-8")
        with pytest.raises(SystemExit):
            main(["--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--manifest", str(existing), "--notes-dir", str(tmp_path / "n")])
        assert existing.read_text(encoding="utf-8") == "{}"

    def test_invalid_saxx_lpf_choice_is_rejected(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--saxx-lpf", "vielleicht"])

    def test_legacy_resume_dry_run_writes_only_separate_manifest(self, tmp_path, capsys):
        legacy_path = _legacy_manifest_file(tmp_path, dry_run=True)
        before = legacy_path.read_bytes()
        assert main(["--resume", str(legacy_path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")]) == 0
        assert legacy_path.read_bytes() == before
        out = capsys.readouterr().out
        assert "nur lesend geladen" in out
        continued = [p for p in tmp_path.glob("legacy_fortsetzung_*.json")]
        assert len(continued) == 1
        loaded = load_manifest(continued[0])
        assert not loaded.is_legacy and loaded.dry_run is True
        assert loaded.predecessor["path"] == str(legacy_path.resolve())

    def test_resume_of_current_manifest_rejects_conflicting_operating_state(self, tmp_path):
        path = tmp_path / "m.json"
        _run(
            PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"],
            operating_state=OperatingState("5cm_keil", "aus", "aus"),
        )
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--door-state", "andere_tuer", "--notes-dir", str(tmp_path / "n")])


def _v2_manifest_file(tmp_path, name="v2.json"):
    """Echte Version-2-Datei aus einer Session (ohne Eintraege) mit Betriebszustand."""
    path = tmp_path / name
    _run(
        PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"],
        operating_state=OperatingState("5cm_keil", "aus", "aus"),
    )
    return path


def _write_mutated(tmp_path, source, updates, name="mut.json"):
    data = json.loads(source.read_text(encoding="utf-8"))
    for key, value in updates.items():
        if value is _REMOVE:
            data.pop(key, None)
        else:
            data[key] = value
    target = tmp_path / name
    target.write_text(json.dumps(data), encoding="utf-8")
    return target


_REMOVE = object()


class TestSchemaValidation:
    @pytest.mark.parametrize(
        "updates",
        [
            {"operating_state": {"door_state": 5, "saxx_lpf": "aus", "dynamic_eq": "aus"}},
            {"operating_state": {"door_state": "x", "saxx_lpf": "vielleicht", "dynamic_eq": "aus"}},
            {"operating_state": {"door_state": "x", "saxx_lpf": "aus", "dynamic_eq": "aus", "extra": 1}},
            {"operating_state": {"door_state": "x", "saxx_lpf": "aus"}},
            {"operating_state": {"door_state": "", "saxx_lpf": "aus", "dynamic_eq": "aus"}},
            {"operating_state": ["x"]},
            {"timing_qc": {"status": "FERTIG", "reason": "x"}},
            {"timing_qc": {"status": "OK", "reason": "x", "extra": 1}},
            {"timing_qc": ["x"]},
            {"run_id": ""},
            {"run_id": 7},
            {"run_id": _REMOVE},
            {"nachtraege": _REMOVE},
            {"nachtraege": [1, "x"]},
            {"nachtraege": [{"source": "fremd", "target": "P01_L", "text": "x", "timestamp": "t"}]},
            {"nachtraege": [{"source": "nachtrag", "target": "P01_L", "text": "x"}]},
            {"predecessor": {"path": "x", "sha256": "nicht-hex"}},
            {"predecessor": {"path": "x"}},
            {"predecessor": "x"},
            {"block": 3, "use_aba": True, "port_state": None},
            {"block": 3, "use_aba": False, "port_state": "offen"},
            {"block": True},
            {"block": 99},
            {"block": "x"},
            {"profile": "smart453", "block": 1, "use_aba": False, "port_state": "stopfen_ein"},
            {"profile": "smart453", "use_aba": True},
            {"port_state": "unbekannt"},
            {"signal_path": "Funk"},
            {"created_at": 5},
            {"dry_run": "nein"},
            {"use_aba": "ja"},
            {"dry_run": _REMOVE},
            {"setup_notes": 5},
        ],
    )
    def test_invalid_version2_fields_are_read_errors(self, tmp_path, updates):
        source = _v2_manifest_file(tmp_path)
        bad = _write_mutated(tmp_path, source, updates)
        with pytest.raises(ManifestReadError):
            load_manifest(bad)
        with pytest.raises(SystemExit):
            main(["--resume", str(bad), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus",
                  "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])

    @pytest.mark.parametrize(
        "updates",
        [
            {"run_id": "abc"},
            {"operating_state": {"door_state": "x", "saxx_lpf": "aus", "dynamic_eq": "aus"}},
            {"timing_qc": {"status": "INCONCLUSIVE", "reason": "x"}},
            {"nachtraege": [{"source": "nachtrag", "target": "P01_L", "text": "x", "timestamp": "t"}]},
            {"block": 3, "use_aba": False, "port_state": "offen"},
            {"use_aba": True, "profile": "smart453"},
        ],
    )
    def test_legacy_with_version2_fields_or_contradictions_is_read_error(self, tmp_path, updates):
        legacy = _legacy_manifest_file(tmp_path)
        bad = _write_mutated(tmp_path, legacy, updates, name="legacy_mut.json")
        with pytest.raises(ManifestReadError):
            load_manifest(bad)

    @pytest.mark.parametrize(
        "entry_updates",
        [
            {"status": "kaputt"},
            {"position_id": 1},
            {"measurement_name": ""},
            {"qc_findings": "x"},
            {"metadata_findings": {"a": 1}},
            {"kef_snapshot": "text"},
            {"channel": 5},
            {"uuid": ["u1"]},
        ],
    )
    def test_invalid_entry_fields_are_read_errors_in_both_versions(self, tmp_path, entry_updates):
        legacy = _legacy_manifest_file(tmp_path)
        data = json.loads(legacy.read_text(encoding="utf-8"))
        data["entries"][0].update(entry_updates)
        bad = tmp_path / "entry_mut.json"
        bad.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(bad)

    def test_valid_version2_file_still_loads(self, tmp_path):
        loaded = load_manifest(_v2_manifest_file(tmp_path))
        assert not loaded.is_legacy
        assert loaded.operating_state == {"door_state": "5cm_keil", "saxx_lpf": "aus", "dynamic_eq": "aus"}

    def test_eof_in_operating_state_prompt_becomes_operating_state_error(self):
        def closed_stdin(_):
            raise EOFError

        with pytest.raises(OperatingStateError):
            prompt_operating_state(closed_stdin, lambda _: None)

    def test_closed_stdin_in_real_run_exits_2_without_session(self, tmp_path, monkeypatch):
        def closed(_):
            raise EOFError

        monkeypatch.setattr("builtins.input", closed)
        target = tmp_path / "eof.json"
        assert main(["--manifest", str(target), "--notes-dir", str(tmp_path / "n")]) == 2
        assert not target.exists()

    def test_closed_stdin_in_dry_run_exits_2_without_session(self, tmp_path, monkeypatch):
        def closed(_):
            raise EOFError

        monkeypatch.setattr("builtins.input", closed)
        target = tmp_path / "eof_dry.json"
        assert main(["--dry-run", "--manifest", str(target), "--notes-dir", str(tmp_path / "n")]) == 2
        assert not target.exists()


class TestPaketBCorrections:
    def test_v2_with_null_timing_qc_is_read_error_and_not_redetermined_on_resume(self, tmp_path):
        # Befund F: `timing_qc: null` in Version 2 wird nicht mehr akzeptiert und beim
        # --resume nicht stillschweigend neu bestimmt (vorher: Neubestimmung).
        path = tmp_path / "m.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["timing_qc"] = None
        path.write_text(json.dumps(data), encoding="utf-8")

        with pytest.raises(ManifestReadError):
            load_manifest(path)
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus",
                  "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])

    def test_v2_with_null_operating_state_loads_and_is_asked_again_on_resume(self, tmp_path):
        # Bewusste V2-Regel: operating_state null = unvollstaendige Session; beim --resume
        # wird der Betriebszustand verbindlich neu abgefragt.
        path = tmp_path / "m.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["operating_state"] = None
        path.write_text(json.dumps(data), encoding="utf-8")

        loaded = load_manifest(path)
        assert not loaded.is_legacy and loaded.operating_state is None

        resumed = _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"],
                       resume=loaded, operating_state=OperatingState("5cm_keil", "aus", "aus"))
        assert resumed.operating_state == {"door_state": "5cm_keil", "saxx_lpf": "aus", "dynamic_eq": "aus"}

    def test_v2_null_operating_state_on_cli_resume_without_answers_is_refused(self, tmp_path, monkeypatch, capsys):
        # Ohne Angaben und mit geschlossener Eingabe darf ein Resume mit null-Betriebszustand nicht starten.
        path = tmp_path / "m.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["dry_run"] = True
        data["operating_state"] = None
        path.write_text(json.dumps(data), encoding="utf-8")

        def closed(_):
            raise EOFError

        monkeypatch.setattr("builtins.input", closed)
        before = path.read_text(encoding="utf-8")
        assert main(["--resume", str(path), "--dry-run", "--notes-dir", str(tmp_path / "n")]) == 2
        assert path.read_text(encoding="utf-8") == before
        assert "keine Messung gestartet" in capsys.readouterr().err

    @pytest.mark.parametrize("missing_or_bad", ["float_1_0", "missing"])
    def test_v2_predecessor_manifest_version_must_be_integer_and_present(self, tmp_path, missing_or_bad):
        # Befund B: JSON 1.0 wurde wegen 1.0 == 1 stillschweigend akzeptiert; in Version 2 ist das Feld Pflicht.
        legacy = _legacy_manifest_file(tmp_path)
        predecessor = _predecessor_for(legacy)
        if missing_or_bad == "float_1_0":
            predecessor["manifest_version"] = 1.0
        else:
            predecessor.pop("manifest_version")
        source = _v2_manifest_file(tmp_path)
        bad = _write_mutated(tmp_path, source, {"predecessor": predecessor}, name="pred.json")
        with pytest.raises(ManifestReadError):
            load_manifest(bad)

    def test_v2_entries_is_mandatory(self, tmp_path):
        # Befund A: `entries` ist in Version 2 striktes Pflichtfeld.
        bad = _write_mutated(tmp_path, _v2_manifest_file(tmp_path), {"entries": _REMOVE}, name="noentries.json")
        with pytest.raises(ManifestReadError):
            load_manifest(bad)

    @pytest.mark.parametrize(
        "updates",
        [
            {"run_id": None},
            {"operating_state": None},
            {"timing_qc": None},
            {"predecessor": None},
            {"nachtraege": []},
        ],
    )
    def test_legacy_v2_only_fields_null_or_empty_are_rejected(self, tmp_path, updates):
        # Befund I: V2-only-Felder in Legacy werden auch bei null/leer zurueckgewiesen.
        bad = _write_mutated(tmp_path, _legacy_manifest_file(tmp_path), updates, name="legacy_null.json")
        with pytest.raises(ManifestReadError):
            load_manifest(bad)

    def test_legacy_block_without_companion_fields_is_not_a_contradiction(self, tmp_path):
        # Befund D: fehlende Block-Begleitfelder in Legacy sind kein Widerspruch.
        path = tmp_path / "legacy_block.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "block": 1, "entries": []}), encoding="utf-8")
        loaded = load_manifest(path)
        assert loaded.block == 1 and loaded.is_legacy

    @pytest.mark.parametrize(
        "bad_state",
        [
            ("5cm_keil", None, "aus"),
            ("5cm_keil", "aus", None),
            (None, "aus", "aus"),
            ("", "aus", "aus"),
            ("   ", "aus", "aus"),
            (5, "aus", "aus"),
            ("5cm_keil", "", "aus"),
            ("5cm_keil", "aus", ""),
            ("5cm_keil", "aus", "unbekannt"),
        ],
    )
    def test_operating_state_is_strict_at_function_level(self, bad_state):
        # Befunde E/H: direkte Konstruktion ohne CLI/Manifest wird ebenfalls streng geprueft.
        with pytest.raises(OperatingStateError):
            OperatingState(*bad_state)

    @pytest.mark.parametrize("bad_raw", [["sampleRate", 48000], "UMIK-1 90deg.txt", 5])
    def test_rew_metadata_wrong_input_type_is_rejected(self, bad_raw):
        # Befund C: Eingabetyp wird explizit geprueft.
        with pytest.raises(TypeError):
            check_rew_metadata(bad_raw)

    def test_rew_metadata_none_still_reports_missing_fields(self):
        assert {f.field for f in check_rew_metadata(None)} == {"sampleRate", "micCalPath"}

    @pytest.mark.parametrize("name", ["UMIK-2 90deg.txt", "umik-2_90.txt", "UMIK-10 90deg.txt"])
    def test_umik2_or_other_umik_does_not_pass_umik1_plausibility(self, name):
        # Befund K: UMIK-2 darf die UMIK-1-Pruefung nicht bestehen.
        findings = check_rew_metadata({"sampleRate": 48000.0, "micCalPath": name})
        assert [(f.field, f.problem) for f in findings] == [("micCalPath", "widerspruechlich")]

    @pytest.mark.parametrize(
        "finding",
        [
            "kein Objekt",
            {"field": "sampleRate", "problem": "fehlend"},
            {"field": "sampleRate", "problem": "fehlend", "message": "x", "extra": 1},
            {"field": 5, "problem": "fehlend", "message": "x"},
            {"field": "sampleRate", "problem": "kaputt", "message": "x"},
            {"field": "sampleRate", "problem": "fehlend", "message": None},
            {"field": "", "problem": "fehlend", "message": "x"},
        ],
    )
    def test_invalid_metadata_findings_items_are_read_errors(self, tmp_path, finding):
        # Befund L: jedes Element von metadata_findings wird strukturell validiert.
        path = tmp_path / "mf.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": [self._entry(metadata_findings=[finding])]}),
                        encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_resume_v2_stored_ok_without_proof_is_downgraded(self, tmp_path):
        path = tmp_path / "m.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["timing_qc"] = {"status": "OK", "reason": "von Hand eingetragen"}
        path.write_text(json.dumps(data), encoding="utf-8")

        messages = []
        resumed = _run(PROFILES["wohnzimmer"], _scripted_client([[]]), path, tmp_path, ["q"],
                       resume=load_manifest(path), messages=messages)
        assert resumed.timing_qc["status"] == "INCONCLUSIVE"
        assert any("neu bestimmt" in m for m in messages)

    @pytest.mark.parametrize("bad_version", ["2", 99, 1.5, True, None, [2]])
    def test_invalid_manifest_version_is_a_read_error(self, tmp_path, bad_version):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "manifest_version": bad_version, "entries": []}),
                        encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_invalid_manifest_version_in_cli_is_reported_as_read_error(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "manifest_version": "2", "entries": []}),
                        encoding="utf-8")
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus", "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])
        assert path.read_text(encoding="utf-8").count('"2"') == 1  # unveraendert

    @pytest.mark.parametrize(
        "content",
        [
            {"profile": "wohnzimmer", "entries": 5},
            {"profile": "wohnzimmer", "entries": [5]},
            {"profile": "wohnzimmer", "entries": ["x"]},
            {"profile": ["wohnzimmer"], "entries": []},
            {"profile": None, "entries": []},
        ],
    )
    def test_malformed_entries_or_profile_are_read_errors_in_cli(self, tmp_path, content):
        path = tmp_path / "kaputt.json"
        path.write_text(json.dumps(content), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)
        # CLI: klare Fehlermeldung ueber parser.error, kein Traceback (kein TypeError/AttributeError).
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--dry-run", "--notes-dir", str(tmp_path / "n")])

    @staticmethod
    def _entry(**overrides):
        base = {
            "measurement_name": "P01_L", "position_id": "P01", "channel": "L", "aba_state": None,
            "uuid": "u1", "detection_status": "ok", "qc_findings": [], "kef_snapshot": None,
            "smart453_preset": None, "notes_text": "x", "timestamp": "t1", "status": "completed",
        }
        base.update(overrides)
        return base

    @pytest.mark.parametrize("block_value", [99, "x", [1], True])
    def test_reproduced_invalid_block_is_read_error_not_traceback(self, tmp_path, block_value):
        path = tmp_path / "block.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "block": block_value, "entries": []}), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus",
                  "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])

    def test_block_inconsistent_with_use_aba_is_read_error(self, tmp_path):
        path = tmp_path / "block.json"
        # Block 1 ist eine L/R-Einzelmessung ohne ABA; use_aba=True widerspricht dem.
        path.write_text(json.dumps({"profile": "wohnzimmer", "block": 1, "use_aba": True,
                                    "port_state": "stopfen_ein", "entries": []}), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_reproduced_position_id_list_is_read_error_not_traceback(self, tmp_path):
        path = tmp_path / "pos.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": [self._entry(position_id=[])]}),
                        encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)
        with pytest.raises(SystemExit):
            main(["--resume", str(path), "--dry-run", "--door-state", "5cm_keil", "--saxx-lpf", "aus",
                  "--dynamic-eq", "aus", "--notes-dir", str(tmp_path / "n")])

    @pytest.mark.parametrize(
        "overrides",
        [
            {"measurement_name": None},
            {"measurement_name": ["P01_L"]},
            {"channel": ["L"]},
            {"aba_state": {"x": 1}},
            {"uuid": 42},
            {"detection_status": []},
            {"notes_text": None},
            {"qc_findings": "kaputt"},
            {"qc_findings": [5]},
            {"metadata_findings": {"a": 1}},
            {"kef_snapshot": "text"},
        ],
    )
    def test_invalid_entry_field_types_are_read_errors(self, tmp_path, overrides):
        path = tmp_path / "entry.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": [self._entry(**overrides)]}),
                        encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_valid_manifest_with_block_and_entries_still_loads(self, tmp_path):
        path = tmp_path / "ok.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "block": 1, "use_aba": False,
                                    "port_state": "stopfen_ein", "entries": [self._entry()]}),
                        encoding="utf-8")
        loaded = load_manifest(path)
        assert loaded.block == 1 and loaded.entries[0].position_id == "P01"

    def test_dry_run_without_operating_state_is_refused_without_session(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("builtins.input", lambda _: "")
        target = tmp_path / "dry.json"
        assert main(["--dry-run", "--manifest", str(target), "--notes-dir", str(tmp_path / "n")]) == 2
        assert not target.exists()
        assert "keine Messung gestartet" in capsys.readouterr().err


class TestIrWindowsQc:
    """Sofort-QC der REW-Fensterung (FDW/MTW), Allow-List wie import-rew."""

    def test_check_ok_only_for_proven_false(self):
        from spatial_analyzer.guided_session import check_ir_windows

        assert check_ir_windows({"add_fdw": False, "add_mtw": False}).severity == "ok"
        for flags in ({"add_fdw": True, "add_mtw": False}, {"add_fdw": False, "add_mtw": True},
                      {"add_fdw": None, "add_mtw": False}, {}):
            finding = check_ir_windows(flags)
            assert finding.severity == "warning" and finding.check == "ir_windows"
            assert "import-rew" in finding.message

    def _qc(self, ir_windows):
        from spatial_analyzer.guided_session import _detect_and_qc

        client = _FakeClient(
            measurements=[_meta("u1")],
            freq_responses={"u1": {"unit": "SPL", "freq_hz": [20.0, 40.0], "spl_db": [70.0, 70.0]}},
            impulse_responses={"u1": np.zeros(2000)},
            ir_windows={"u1": ir_windows},
        )
        messages = []
        _, findings, _, _ = _detect_and_qc(
            client=client, known_uuids=set(), qc_thresholds=QcThresholds(), dry_run=False,
            print_fn=messages.append,
        )
        return [f for f in findings if f.check == "ir_windows"], messages

    def test_session_warns_immediately_when_fdw_active(self):
        findings, messages = self._qc({"add_fdw": True, "add_mtw": False})
        assert len(findings) == 1 and findings[0].severity == "warning"
        assert any("ir_windows" in m and "WARNUNG" in m for m in messages)

    def test_session_ok_when_windows_plain(self):
        findings, _ = self._qc({"add_fdw": False, "add_mtw": False})
        assert [f.severity for f in findings] == ["ok"]

    def test_endpoint_missing_is_warning_not_crash(self):
        findings, _ = self._qc(RewApiError("HTTP 404"))
        assert findings[0].severity == "warning" and "nicht abrufbar" in findings[0].message


# ---------------------------------------------------------------------------
# Checkliste, Timing-Referenz, Stabilitaetstest (01.12.2026)
# ---------------------------------------------------------------------------

from spatial_analyzer.guided_session import (  # noqa: E402
    START_CHECKLIST,
    check_timing_reference,
    classify_timing_reference,
    evaluate_stability,
    ir_peak_time_s,
    print_start_checklist,
    run_stability_test,
)
from spatial_analyzer import guided_session as gs_module  # noqa: E402


class TestTimingReferenceCheck:
    @pytest.mark.parametrize("text", ["Akustische Referenz", "  akustische referenz "])
    def test_documented_german_acoustic_text_is_ok(self, text):
        assert classify_timing_reference(text) == "acoustic"
        assert check_timing_reference(text).severity == "ok"

    def test_documented_german_none_text_warns(self):
        finding = check_timing_reference("Keine Timing-Referenz")
        assert finding.severity == "warning" and "aktivieren" in finding.message

    def test_missing_text_has_own_message(self):
        finding = check_timing_reference(None)
        assert finding.severity == "warning" and "keinen timingReference-Wert" in finding.message

    @pytest.mark.parametrize("text", ["", "Acoustic reference", 5])
    def test_undocumented_text_is_never_ok(self, text):
        assert classify_timing_reference(text) == "unknown"
        finding = check_timing_reference(text)
        assert finding.severity == "warning" and "nicht belegt" in finding.message


class TestPeakTime:
    def test_peak_time_relative_to_t0(self):
        samples = np.zeros(100)
        samples[60] = -1.0
        assert ir_peak_time_s({"samples": samples, "start_time_s": -0.05, "sample_interval_s": 1e-3}) == pytest.approx(0.01)

    def test_empty_ir_raises(self):
        with pytest.raises(ValueError):
            ir_peak_time_s({"samples": [], "start_time_s": 0.0, "sample_interval_s": 1e-3})


class TestEvaluateStability:
    def test_small_spread_is_ok(self):
        assert evaluate_stability([0.0010, 0.00102, 0.00105], ["x"] * 3, [True] * 3).status == "ok"

    def test_large_spread_warns(self):
        result = evaluate_stability([0.0010, 0.0013, 0.0011], ["x"] * 3, [True] * 3)
        assert result.status == "warning" and "USB-Port" in result.message

    def test_without_confirmed_reference_not_assessable(self):
        # Ohne Referenz ist die Streuung trivial 0 - darf nicht als OK gelten.
        result = evaluate_stability([0.0, 0.0, 0.0], ["x"] * 3, [True, False, True])
        assert result.status == "nicht_beurteilbar"

    def test_too_few_measurements_not_assessable(self):
        assert evaluate_stability([0.001], ["x"], [True]).status == "nicht_beurteilbar"


class _StabilityClient:
    """Liefert nach jeder Bestaetigung genau eine neue Messung."""

    def __init__(self, peak_indices, texts, start_time_s=-0.1):
        self._peaks = list(peak_indices)
        self._texts = list(texts)
        self._start = start_time_s
        self._listed = 0
        self._calls = 0

    def list_measurements(self):
        result = [_meta(f"u{i}") for i in range(self._listed)]
        self._calls += 1
        if self._calls > 1:
            self._listed += 1
            result = [_meta(f"u{i}") for i in range(self._listed)]
        return result

    def get_impulse_response(self, uuid):
        i = int(uuid[1:])
        samples = np.zeros(48000)
        samples[self._peaks[i]] = 1.0
        return {
            "samples": samples,
            "start_time_s": self._start,
            "sample_interval_s": 1 / 48000,
            "timing_reference": self._texts[i],
        }


class TestRunStabilityTest:
    def test_stable_german_reference_is_ok(self):
        client = _StabilityClient([4800, 4801, 4802], ["Akustische Referenz"] * 3)
        out = []
        result = run_stability_test(client, input_fn=lambda _: "", print_fn=out.append)
        assert result.status == "ok"
        assert any("loeschen" in line for line in out)

    def test_unstable_reference_warns(self):
        client = _StabilityClient([4800, 4830, 4800], ["Akustische Referenz"] * 3)
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=lambda _: None).status == "warning"

    def test_unknown_text_asks_user_and_no_counts_as_not_assessable(self):
        client = _StabilityClient([4800] * 3, ["Acoustic reference"] * 3)
        answers = iter(["", "j", "", "n", "", "j"])
        result = run_stability_test(client, input_fn=lambda _: next(answers), print_fn=lambda _: None)
        assert result.status == "nicht_beurteilbar"

    def test_unknown_text_confirmed_by_user_is_assessed(self):
        client = _StabilityClient([4800, 4801, 4800], ["Acoustic reference"] * 3)
        answers = iter(["", "j"] * 3)
        result = run_stability_test(client, input_fn=lambda _: next(answers), print_fn=lambda _: None)
        assert result.status == "ok"

    def test_no_reference_is_not_assessable(self):
        client = _StabilityClient([4800] * 3, ["Keine Timing-Referenz"] * 3)
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=lambda _: None).status == "nicht_beurteilbar"

    def test_quit(self):
        client = _StabilityClient([4800] * 3, ["Akustische Referenz"] * 3)
        assert run_stability_test(client, input_fn=lambda _: "q", print_fn=lambda _: None).status == "abgebrochen"

    def test_api_unreachable_aborts(self):
        client = _FakeClient([], raise_on_list=RewApiError("weg"))
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=lambda _: None).status == "abgebrochen"

    def test_no_new_measurement_asks_again(self):
        client = _StabilityClient([4800, 4800, 4800, 4800], ["Akustische Referenz"] * 4)
        original = client.list_measurements
        state = {"first_confirm": True}

        def listing():
            if client._calls == 1 and state["first_confirm"]:
                state["first_confirm"] = False
                client._calls += 1
                return [_meta(f"u{i}") for i in range(client._listed)]  # nichts Neues
            return original()

        client.list_measurements = listing
        out = []
        result = run_stability_test(client, input_fn=lambda _: "", print_fn=out.append)
        assert result.status == "ok"
        assert any("keine eindeutige neue Messung" in line for line in out)


class TestStartChecklistAndCli:
    def test_checklist_mentions_key_points(self):
        out = []
        print_start_checklist(out.append)
        text = "\n".join(out)
        for word in ("Schutzgrenze", "EXCL", "100 %", "Timing Reference", "Stabilitaetstest", "Repetitions",
                     "Zeitbasis-Test", "Hochtoener", "Eingangs-Polynom", "Distortion Compensation"):
            assert word in text
        assert len(out) == len(START_CHECKLIST) + 1
        assert "1M-Sweep" not in text  # Eigener Variantenplan, kein Wechsel nach dem ersten Sweep.
        assert "Sweep-Laenge der Reihe beibehalten" in text

    def test_cli_stability_flag_runs_only_the_test(self, monkeypatch):
        calls = []

        def fake_run(client):
            calls.append(client)
            return gs_module.StabilityResult("warning", [], [], "x")

        monkeypatch.setattr(gs_module, "run_stability_test", fake_run)
        assert gs_module.main(["--stabilitaetstest"]) == 1
        assert len(calls) == 1


class TestStabilityReviewFixes:
    """Review PR #62."""

    @staticmethod
    def _two_lobe_ir(first_bigger, shift=0):
        # Zwei fast gleich hohe Keulen 0,25 ms auseinander; argmax springt je nach
        # winzigem Pegelunterschied, die Wellenform ist aber gleich verschoben.
        samples = np.zeros(48000)
        samples[4800 + shift] = 1.0 if first_bigger else 0.98
        samples[4812 + shift] = 0.98 if first_bigger else 1.0
        return {"samples": samples, "start_time_s": -0.1, "sample_interval_s": 1 / 48000}

    def test_lobe_jump_does_not_fake_instability(self):
        from spatial_analyzer.guided_session import relative_delay_s

        ref = self._two_lobe_ir(True)
        other = self._two_lobe_ir(False)
        assert abs(ir_peak_time_s(other) - ir_peak_time_s(ref)) > 1e-4  # argmax wuerde warnen
        assert abs(relative_delay_s(ref, other)) < 1e-5

    @pytest.mark.parametrize("shift", [-3, 0, 5, 40])
    def test_relative_delay_recovers_shift(self, shift):
        from spatial_analyzer.guided_session import relative_delay_s

        ref = self._two_lobe_ir(True)
        other = self._two_lobe_ir(True, shift)
        assert relative_delay_s(ref, other) == pytest.approx(shift / 48000, abs=1e-9)

    def test_relative_delay_accounts_for_start_time(self):
        from spatial_analyzer.guided_session import relative_delay_s

        ref = self._two_lobe_ir(True)
        other = dict(self._two_lobe_ir(True), start_time_s=-0.1 + 0.0005)
        assert relative_delay_s(ref, other) == pytest.approx(0.0005, abs=1e-9)

    @pytest.mark.parametrize("bad", [np.array([0.0, np.nan, 1.0]), np.zeros(10)])
    def test_nan_or_zero_ir_rejected(self, bad):
        with pytest.raises(ValueError):
            ir_peak_time_s({"samples": bad, "start_time_s": 0.0, "sample_interval_s": 1e-3})

    def test_lobe_jump_in_full_run_is_ok(self):
        client = _StabilityClient([4800] * 3, ["Akustische Referenz"] * 3)
        irs = [self._two_lobe_ir(True), self._two_lobe_ir(False), self._two_lobe_ir(True, 1)]
        client.get_impulse_response = lambda uuid: dict(irs[int(uuid[1:])], timing_reference="Akustische Referenz")
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=lambda _: None).status == "ok"

    def test_no_reference_stops_after_first_sweep(self):
        client = _StabilityClient([4800] * 3, ["Keine Timing-Referenz"] * 3)
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            return ""

        result = run_stability_test(client, input_fn=answer, print_fn=lambda _: None)
        assert result.status == "nicht_beurteilbar" and "neu starten" in result.message
        assert len(prompts) == 1

    @pytest.mark.parametrize("exc", [EOFError, KeyboardInterrupt])
    def test_eof_or_ctrl_c_aborts_cleanly(self, exc):
        client = _StabilityClient([4800] * 3, ["Akustische Referenz"] * 3)

        def boom(_):
            raise exc

        assert run_stability_test(client, input_fn=boom, print_fn=lambda _: None).status == "abgebrochen"

    def test_ir_error_then_retry(self):
        client = _StabilityClient([4800] * 4, ["Akustische Referenz"] * 4)
        original = client.get_impulse_response
        state = {"failed": False}

        def flaky(uuid):
            if not state["failed"]:
                state["failed"] = True
                raise RewApiError("kurz weg")
            return original(uuid)

        client.get_impulse_response = flaky
        out = []
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=out.append).status == "ok"
        assert any("nicht verwertbar" in line for line in out)

    def test_list_error_mid_loop_asks_again(self):
        client = _StabilityClient([4800] * 3, ["Akustische Referenz"] * 3)
        original = client.list_measurements
        state = {"n": 0}

        def listing():
            state["n"] += 1
            if state["n"] == 2:
                raise RewApiError("kurz weg")
            return original()

        client.list_measurements = listing
        out = []
        assert run_stability_test(client, input_fn=lambda _: "", print_fn=out.append).status == "ok"
        assert any("nicht erreichbar" in line for line in out)

    def test_multiple_new_measurements_are_rejected(self):
        listings = iter([[], [_meta("a"), _meta("b")], [_meta("a"), _meta("b"), _meta("c")],
                         [_meta("a"), _meta("b"), _meta("c"), _meta("d")], [_meta("a"), _meta("b"), _meta("c"), _meta("d"), _meta("e")]])
        ir = dict(self._two_lobe_ir(True), timing_reference="Akustische Referenz")

        class C:
            def list_measurements(self):
                return next(listings)

            def get_impulse_response(self, uuid):
                return ir

        out = []
        assert run_stability_test(C(), input_fn=lambda _: "", print_fn=out.append).status == "ok"
        assert any("multiple_found" in line for line in out)

    @pytest.mark.parametrize("flag", [["--dry-run"], ["--resume", "x.json"], ["--resume-latest", "."], ["--block", "1"], ["--aba"]])
    def test_cli_rejects_conflicting_flags(self, flag):
        with pytest.raises(SystemExit):
            gs_module.main(["--stabilitaetstest", *flag])

    @pytest.mark.parametrize("status,code", [("ok", 0), ("warning", 1), ("nicht_beurteilbar", 2), ("abgebrochen", 2)])
    def test_cli_exit_codes(self, monkeypatch, status, code):
        monkeypatch.setattr(gs_module, "run_stability_test", lambda client: gs_module.StabilityResult(status, [], [], "x"))
        assert gs_module.main(["--stabilitaetstest"]) == code

    def test_session_prints_checklist(self, tmp_path):
        client = _FakeClient([])
        out = []
        run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=False,
            client=client,
            manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "n",
            kef_host=None,
            dry_run=False,
            input_fn=lambda _: "q",
            print_fn=out.append,
        )
        assert any("Checkliste vor dem ersten Sweep" in line for line in out)


# ---------------------------------------------------------------------------
# REW-Version im Manifest (01.12.2026)
# ---------------------------------------------------------------------------

from spatial_analyzer.guided_session import record_rew_version  # noqa: E402


class _VersionClient(_FakeClient):
    def __init__(self, version="5.40 Beta 153 API 0.9.9", error=None):
        super().__init__([])
        self.version = version
        self.error = error

    def get_version(self):
        if self.error:
            raise self.error
        return self.version


def _empty_manifest():
    return SessionManifest(profile="wohnzimmer", dry_run=False, created_at="2026-12-01T00:00:00Z", run_id="r1",
                           timing_qc={"status": "INCONCLUSIVE", "reason": "x"})


class TestRewVersion:
    def test_first_version_is_recorded(self):
        manifest, out = _empty_manifest(), []
        assert record_rew_version(manifest, _VersionClient(), out.append) == "5.40 Beta 153 API 0.9.9"
        assert [v["version"] for v in manifest.rew_versions] == ["5.40 Beta 153 API 0.9.9"]
        assert any("REW-Version: 5.40 Beta 153" in line for line in out)

    def test_same_version_is_not_duplicated(self):
        manifest = _empty_manifest()
        record_rew_version(manifest, _VersionClient(), lambda _: None)
        record_rew_version(manifest, _VersionClient(), lambda _: None)
        assert len(manifest.rew_versions) == 1

    def test_changed_version_warns_and_appends(self):
        manifest, out = _empty_manifest(), []
        record_rew_version(manifest, _VersionClient("5.40 Beta 135 API 0.9.8"), lambda _: None)
        record_rew_version(manifest, _VersionClient(), out.append)
        assert len(manifest.rew_versions) == 2
        assert any("WARNUNG: REW-Version hat sich geaendert" in line for line in out)

    @pytest.mark.parametrize("client", [_VersionClient(error=RewApiError("weg")), _FakeClient([]), _VersionClient("  ")])
    def test_unavailable_version_is_only_a_hint(self, client):
        manifest, out = _empty_manifest(), []
        assert record_rew_version(manifest, client, out.append) is None
        assert manifest.rew_versions == []
        assert any("von Hand notieren" in line for line in out)

    def test_session_stores_version_and_roundtrips(self, tmp_path):
        path = tmp_path / "m.json"
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=False, client=_VersionClient(), manifest_path=path,
            notes_dir=tmp_path / "n", kef_host=None, dry_run=False, input_fn=lambda _: "q", print_fn=lambda _: None,
        )
        loaded = load_manifest(path)
        assert [v["version"] for v in loaded.rew_versions] == ["5.40 Beta 153 API 0.9.9"]

    def test_dry_run_does_not_query_version(self, tmp_path):
        client = _VersionClient(error=AssertionError("darf nicht abgefragt werden"))
        out = []
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=False, client=client, manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "n", kef_host=None, dry_run=True, input_fn=lambda _: "q", print_fn=out.append,
        )
        assert not any("REW-Version" in line for line in out)

    def test_v2_manifest_without_field_still_loads(self, tmp_path):
        path = tmp_path / "m.json"
        _empty_manifest().write(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["rew_versions"]
        path.write_text(json.dumps(data), encoding="utf-8")
        assert load_manifest(path).rew_versions == []

    @pytest.mark.parametrize(
        "value", [[{"version": "x"}], [{"version": "", "seen_at": "t"}], ["x"], [{"version": "x", "seen_at": "t", "y": 1}]]
    )
    def test_invalid_entries_rejected(self, tmp_path, value):
        path = tmp_path / "m.json"
        _empty_manifest().write(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["rew_versions"] = value
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_legacy_manifest_rejects_field(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": [], "rew_versions": []}), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_resume_in_place_with_new_version_warns_and_keeps_both(self, tmp_path):
        path = tmp_path / "m.json"
        kwargs = dict(use_aba=False, notes_dir=tmp_path / "n", kef_host=None, dry_run=False, input_fn=lambda _: "q")
        run_guided_session(PROFILES["wohnzimmer"], client=_VersionClient("5.40 Beta 135 API 0.9.8"),
                           manifest_path=path, print_fn=lambda _: None, **kwargs)
        out = []
        run_guided_session(PROFILES["wohnzimmer"], client=_VersionClient(), manifest_path=path,
                           resume_manifest=load_manifest(path), print_fn=out.append, **kwargs)
        assert [v["version"] for v in load_manifest(path).rew_versions] == [
            "5.40 Beta 135 API 0.9.8",
            "5.40 Beta 153 API 0.9.9",
        ]
        assert any("REW-Version hat sich geaendert" in line for line in out)

    def test_programming_errors_are_not_hidden(self):
        class Broken(_VersionClient):
            def get_version(self):
                raise KeyError("bug")

        with pytest.raises(KeyError):
            record_rew_version(_empty_manifest(), Broken(), lambda _: None)


# ---------------------------------------------------------------------------
# REW-Verzerrungseinstellungen (Provenienz, nur Ablage)
# ---------------------------------------------------------------------------

from spatial_analyzer.guided_session import record_rew_settings  # noqa: E402

_SETTINGS = {
    "figures": {"lowPass": 20000, "highPass": 20, "distortionUnit": "percent"},
    "input_polynomial": {"compensations": {"2": {"polyCoefficients": [1.0], "polyPhases": [0.0]}}},
    "output_polynomial": {"compensations": {"48000": {"polyCoefficients": [1.0], "polyPhases": [0.0]}}},
}


class _SettingsClient(_VersionClient):
    def __init__(self, settings=None, error=None):
        super().__init__()
        self.settings = copy.deepcopy(_SETTINGS if settings is None else settings)
        self.settings_error = error

    def get_distortion_settings(self):
        if self.settings_error:
            raise self.settings_error
        return self.settings


class TestRewSettings:
    def test_first_settings_are_recorded(self):
        manifest, out = _empty_manifest(), []
        assert record_rew_settings(manifest, _SettingsClient(), out.append) == _SETTINGS
        assert [e["settings"] for e in manifest.rew_settings] == [_SETTINGS]
        assert any("im Manifest gespeichert" in line for line in out)

    def test_same_settings_not_duplicated(self):
        manifest = _empty_manifest()
        record_rew_settings(manifest, _SettingsClient(), lambda _: None)
        record_rew_settings(manifest, _SettingsClient(), lambda _: None)
        assert len(manifest.rew_settings) == 1

    def test_changed_settings_warn_and_append(self):
        manifest, out = _empty_manifest(), []
        record_rew_settings(manifest, _SettingsClient(), lambda _: None)
        changed = {**_SETTINGS, "figures": {**_SETTINGS["figures"], "highPass": 40}}
        record_rew_settings(manifest, _SettingsClient(changed), out.append)
        assert len(manifest.rew_settings) == 2
        assert any("Verzerrungseinstellungen haben sich geaendert" in line for line in out)

    def test_transient_partial_failure_is_no_change(self):
        manifest, out = _empty_manifest(), []
        record_rew_settings(manifest, _SettingsClient(), lambda _: None)
        record_rew_settings(manifest, _SettingsClient({**_SETTINGS, "output_polynomial": None}), out.append)
        record_rew_settings(manifest, _SettingsClient(), out.append)
        assert len(manifest.rew_settings) == 1
        assert not any("geaendert" in line for line in out)
        assert any("nicht abrufbar: output_polynomial" in line for line in out)

    def test_block_gained_after_gap_is_added_without_warning(self):
        manifest, out = _empty_manifest(), []
        record_rew_settings(manifest, _SettingsClient({**_SETTINGS, "output_polynomial": None}), lambda _: None)
        record_rew_settings(manifest, _SettingsClient(), out.append)
        assert len(manifest.rew_settings) == 2
        assert manifest.rew_settings[-1]["settings"] == _SETTINGS
        assert not any("geaendert" in line for line in out)

    def test_change_in_one_block_warns_even_if_another_is_missing(self):
        manifest, out = _empty_manifest(), []
        record_rew_settings(manifest, _SettingsClient(), lambda _: None)
        changed = {**_SETTINGS, "figures": {**_SETTINGS["figures"], "highPass": 40}, "output_polynomial": None}
        record_rew_settings(manifest, _SettingsClient(changed), out.append)
        assert len(manifest.rew_settings) == 2
        assert any("geaendert" in line for line in out)

    def test_resume_over_two_sessions_keeps_both_on_change(self, tmp_path):
        path = tmp_path / "m.json"
        kwargs = dict(use_aba=False, notes_dir=tmp_path / "n", kef_host=None, dry_run=False, input_fn=lambda _: "q")
        run_guided_session(PROFILES["wohnzimmer"], client=_SettingsClient(), manifest_path=path,
                           print_fn=lambda _: None, **kwargs)
        changed = {**_SETTINGS, "figures": {**_SETTINGS["figures"], "highPass": 40}}
        out = []
        run_guided_session(PROFILES["wohnzimmer"], client=_SettingsClient(changed), manifest_path=path,
                           resume_manifest=load_manifest(path), print_fn=out.append, **kwargs)
        assert [e["settings"]["figures"]["highPass"] for e in load_manifest(path).rew_settings] == [20, 40]
        assert any("Verzerrungseinstellungen haben sich geaendert" in line for line in out)

    def test_partial_endpoint_failure_keeps_null_and_hints(self):
        manifest, out = _empty_manifest(), []
        partial = {**_SETTINGS, "output_polynomial": None}
        assert record_rew_settings(manifest, _SettingsClient(partial), out.append) == partial
        assert manifest.rew_settings[0]["settings"]["output_polynomial"] is None
        assert any("nicht abrufbar: output_polynomial" in line for line in out)

    @pytest.mark.parametrize(
        "client",
        [
            _SettingsClient(error=RewApiError("weg")),
            _VersionClient(),
            _SettingsClient({"figures": None, "input_polynomial": None, "output_polynomial": None}),
            _SettingsClient({"figures": {}}),
        ],
    )
    def test_unavailable_is_only_a_hint(self, client):
        manifest, out = _empty_manifest(), []
        assert record_rew_settings(manifest, client, out.append) is None
        assert manifest.rew_settings == []
        assert any("von Hand notieren" in line for line in out)

    def test_programming_errors_are_not_hidden(self):
        with pytest.raises(KeyError):
            record_rew_settings(_empty_manifest(), _SettingsClient(error=KeyError("bug")), lambda _: None)

    def test_session_stores_settings_and_roundtrips(self, tmp_path):
        path = tmp_path / "m.json"
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=False, client=_SettingsClient(), manifest_path=path,
            notes_dir=tmp_path / "n", kef_host=None, dry_run=False, input_fn=lambda _: "q", print_fn=lambda _: None,
        )
        assert [e["settings"] for e in load_manifest(path).rew_settings] == [_SETTINGS]

    def test_dry_run_does_not_query(self, tmp_path):
        client = _SettingsClient(error=AssertionError("darf nicht abgefragt werden"))
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=False, client=client, manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "n", kef_host=None, dry_run=True, input_fn=lambda _: "q", print_fn=lambda _: None,
        )

    def test_v2_manifest_without_field_still_loads(self, tmp_path):
        path = tmp_path / "m.json"
        _empty_manifest().write(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["rew_settings"]
        path.write_text(json.dumps(data), encoding="utf-8")
        assert load_manifest(path).rew_settings == []

    @pytest.mark.parametrize(
        "value",
        [
            [{"settings": _SETTINGS}],
            [{"settings": _SETTINGS, "seen_at": ""}],
            [{"settings": {"figures": None}, "seen_at": "t"}],
            [{"settings": {**_SETTINGS, "figures": "x"}, "seen_at": "t"}],
            [{"settings": _SETTINGS, "seen_at": "t", "y": 1}],
            ["x"],
        ],
    )
    def test_invalid_entries_rejected(self, tmp_path, value):
        path = tmp_path / "m.json"
        _empty_manifest().write(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["rew_settings"] = value
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    def test_legacy_manifest_rejects_field(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"profile": "wohnzimmer", "entries": [], "rew_settings": []}), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)


# ---------------------------------------------------------------------------
# Verwerfen nach der QC (Fable-Review 3, Befund 2)
# ---------------------------------------------------------------------------

from spatial_analyzer.guided_session import discard_reasons, prompt_keep_or_discard  # noqa: E402


@pytest.fixture(autouse=True)
def _keep_by_default(request, monkeypatch):
    """Bestehende Ablauf-Tests rechnen nicht mit der Rueckfrage: standardmaessig
    'uebernehmen'. Tests mit Marker real_discard_prompt nutzen die echte Abfrage."""
    if request.node.get_closest_marker("real_discard_prompt") is None:
        monkeypatch.setattr(gs_module, "prompt_keep_or_discard", lambda reasons, input_fn=input, print_fn=print: "keep")


class _QcClient(_VersionClient):
    """Liefert je Bestaetigung genau eine neue Messung mit gutem SNR und Metadaten."""

    def __init__(self, timing="Akustische Referenz", meta=None):
        super().__init__()
        self.timing = timing
        self.meta = {"sampleRate": 48000.0, "micCalPath": "7029991_90deg.txt"} if meta is None else meta
        self.count = 0
        self.calls = 0

    def list_measurements(self):
        self.calls += 1
        if self.calls > 1:
            self.count += 1
        return [RewMeasurementMeta(uuid=f"u{i}", title="", is_sweep=True, raw=dict(self.meta))
                for i in range(self.count)]

    def get_frequency_response(self, uuid):
        return {"unit": "SPL", "freq_hz": np.linspace(20, 200, 50), "spl_db": np.full(50, 70.0)}

    def get_impulse_response(self, uuid):
        samples = np.zeros(4000)
        samples[2000] = 1.0
        samples[:1000] = 1e-6
        return {"samples": samples, "start_time_s": -0.2, "sample_interval_s": 1e-4,
                "timing_reference": self.timing}


def _run_two_steps(tmp_path, client, answers):
    out = []
    manifest = run_guided_session(
        PROFILES["wohnzimmer"], use_aba=False, client=client, manifest_path=tmp_path / "m.json",
        notes_dir=tmp_path / "n", kef_host=None, dry_run=False,
        input_fn=lambda _: next(answers), print_fn=out.append,
    )
    return manifest, out


class TestDiscardAfterQc:
    def test_reasons_ignore_expected_clipping_and_unknown_timing_text(self):
        findings = [gs_module.QcFinding("warning", "clipping", "x"), gs_module.QcFinding("warning", "timing_reference", "y"),
                    gs_module.QcFinding("ok", "noise_floor", "z")]
        ok = gs_module.IdDetectionResult([_meta("u1")], "ok")
        assert discard_reasons(ok, findings, [], {"timing_kind": "unknown"}) == []

    def test_reasons_include_missing_uuid_noise_none_timing_and_metadata(self):
        findings = [gs_module.QcFinding("warning", "noise_floor", "SNR 12 dB"), gs_module.QcFinding("warning", "timing_reference", "keine")]
        meta = [gs_module.MetadataFinding("micCalPath", "fehlend", "fehlt")]
        none = gs_module.IdDetectionResult([], "none_found")
        reasons = discard_reasons(none, findings, meta, {"timing_kind": "none"})
        assert len(reasons) == 4

    @pytest.mark.real_discard_prompt
    def test_prompt_answers(self):
        answers = iter(["x", "w"])
        assert prompt_keep_or_discard(["r"], lambda _: next(answers), lambda _: None) == "discard"
        assert prompt_keep_or_discard(["r"], lambda _: "", lambda _: None) == "keep"

        def eof(_):
            raise EOFError

        # Keine Eingabe ist keine Freigabe: EOF pausiert die Session, statt zu uebernehmen.
        from spatial_analyzer.guided_session import SessionInterrupted

        with pytest.raises(SessionInterrupted):
            prompt_keep_or_discard(["r"], eof, lambda _: None)

    @pytest.mark.real_discard_prompt
    def test_clean_sweep_asks_nothing(self, tmp_path):
        manifest, out = _run_two_steps(tmp_path, _QcClient(), iter(["", "", "q"]))
        assert [e.measurement_name for e in manifest.entries] == ["P01_L", "P01_R"]
        assert not any("Auffaelligkeiten" in line for line in out)

    @pytest.mark.real_discard_prompt
    def test_discarded_sweep_is_not_logged_and_step_is_repeated(self, tmp_path):
        client = _QcClient(timing="Keine Timing-Referenz")
        # P01_L: Enter -> Rueckfrage w (verwerfen) -> Enter (neuer Sweep) -> Rueckfrage Enter (behalten) -> q
        manifest, out = _run_two_steps(tmp_path, client, iter(["", "w", "", "", "q"]))
        assert [(e.measurement_name, e.uuid) for e in manifest.entries] == [("P01_L", "u1")]
        assert any("Messung verworfen" in line for line in out)
        loaded = load_manifest(tmp_path / "m.json")
        assert [e.uuid for e in loaded.entries] == ["u1"]

    def test_missing_uuid_is_discarded_even_if_keep_would_be_chosen(self, tmp_path):
        # Autouse-Fixture antwortet "keep" - trotzdem kein Eintrag ohne UUID.
        client = _QcClient()
        client.list_measurements = lambda: []  # nie eine neue Messung
        manifest, out = _run_two_steps(tmp_path, client, iter(["", "q"]))
        assert manifest.entries == []
        assert any("keine eindeutige REW-Messung (none_found)" in line for line in out)
        assert load_manifest(tmp_path / "m.json").entries == []

    @pytest.mark.real_discard_prompt
    def test_english_timing_text_does_not_ask(self, tmp_path):
        manifest, out = _run_two_steps(tmp_path, _QcClient(timing="Acoustic reference"), iter(["", "q"]))
        assert [e.measurement_name for e in manifest.entries] == ["P01_L"]
        assert not any("Auffaelligkeiten" in line for line in out)

    @pytest.mark.real_discard_prompt
    def test_dry_run_never_asks(self, tmp_path):
        out = []
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=False, client=_QcClient(), manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "n", kef_host=None, dry_run=True, input_fn=lambda _: "q", print_fn=out.append,
        )
        assert not any("Auffaelligkeiten" in line for line in out)


class TestDiscardReviewFixes:
    """Review PR #68."""

    @pytest.mark.real_discard_prompt
    def test_discard_happens_before_notes_and_preset(self, tmp_path):
        client = _QcClient(timing="Keine Timing-Referenz")
        answers = iter(["", "w", "q"])
        manifest, _ = _run_two_steps(tmp_path, client, answers)
        assert manifest.entries == []
        assert not (tmp_path / "n" / "P01_L.txt").exists()

    @pytest.mark.real_discard_prompt
    def test_discard_then_skip_and_resume_offers_step_again(self, tmp_path):
        client = _QcClient(timing="Keine Timing-Referenz")
        manifest, _ = _run_two_steps(tmp_path, client, iter(["", "w", "s", "q"]))
        assert [(e.measurement_name, e.status) for e in manifest.entries] == [("P01_L", "skipped")]

    @pytest.mark.real_discard_prompt
    def test_metadata_finding_alone_triggers_prompt(self, tmp_path):
        client = _QcClient(meta={"sampleRate": 48000.0})  # Kalibrierung fehlt
        manifest, out = _run_two_steps(tmp_path, client, iter(["", "", "q"]))
        assert any("Metadaten micCalPath" in line for line in out)
        assert [e.measurement_name for e in manifest.entries] == ["P01_L"]

    def test_real_clipping_failure_is_not_silently_ignored(self):
        ok = gs_module.IdDetectionResult([_meta("u1")], "ok")
        findings = [gs_module.QcFinding("fail", "clipping", "echtes Clipping")]
        assert discard_reasons(ok, findings, [], {}) == ["clipping: echtes Clipping"]


class TestDriftRuleRev32:
    def test_drift_message_states_rev32_rule(self):
        freqs = np.linspace(20, 120, 50)
        finding = gs_module.check_aba_drift(np.zeros(50), np.full(50, 3.0), freqs, QcThresholds())
        assert finding.severity == "warning"
        assert "Rev. 32" in finding.message and "JEDER weiteren Position A2" in finding.message

    def test_drift_warning_does_not_offer_discard(self):
        ok = gs_module.IdDetectionResult([_meta("u1")], "ok")
        findings = [gs_module.QcFinding("warning", "aba_drift", "Drift")]
        assert discard_reasons(ok, findings, [], {}) == []


# ---------------------------------------------------------------------------
# Profil bassdiagnose (Messplan Sitzung 1, 05.12.2026)
# ---------------------------------------------------------------------------


class TestBassdiagnoseProfile:
    def test_plan_has_fourteen_steps_named_by_position(self):
        profile = PROFILES["bassdiagnose"]
        plan = build_plan(profile, use_aba=False)
        assert [s.position_id for s in plan] == ["BD-01", "BD-01L", "BD-01R", "BD-01K", "BD-01W", "BD-01ROH", "BD-01V", "BD-02", "BD-03", "BD-04", "BD-05", "BD-06", "BD-06B", "BD-07", "BD-08"]
        assert all(s.channel is None and s.aba_state is None for s in plan)
        assert [build_measurement_name(profile, s.position_id) for s in plan][0] == "BD-01"

    def test_every_step_has_a_hint_and_aba_is_rejected(self):
        profile = PROFILES["bassdiagnose"]
        assert all(profile.hint_for(pid) for pid in profile.position_ids)
        assert "Schutzgrenze" in profile.hint_for("BD-06")
        assert "Saxx stumm" in profile.hint_for("BD-01L")
        assert "ALLE EQs" in profile.hint_for("BD-01ROH") and "EQ1" in profile.hint_for("BD-06B")
        with pytest.raises(ValueError):
            build_plan(profile, use_aba=True)

    def test_dry_run_prints_hints_and_writes_fourteen_entries(self, tmp_path):
        printed: list[str] = []
        manifest = run_guided_session(
            PROFILES["bassdiagnose"],
            use_aba=False,
            client=_FakeClient(measurements=[]),
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            input_fn=lambda _: "",
            print_fn=printed.append,
        )
        assert [e.measurement_name for e in manifest.entries] == ["BD-01", "BD-01L", "BD-01R", "BD-01K", "BD-01W", "BD-01ROH", "BD-01V", "BD-02", "BD-03", "BD-04", "BD-05", "BD-06", "BD-06B", "BD-07", "BD-08"]
        assert any(p.startswith("Couch 2,8 m") for p in printed)
        assert load_manifest(tmp_path / "manifest.json").profile == "bassdiagnose"

    def test_other_profiles_have_no_hints(self):
        assert PROFILES["wohnzimmer"].hint_for("P01") is None

    def test_own_start_checklist_replaces_campaign_items(self, tmp_path):
        printed: list[str] = []
        run_guided_session(
            PROFILES["bassdiagnose"],
            use_aba=False,
            client=_FakeClient(measurements=[]),
            manifest_path=tmp_path / "manifest.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            input_fn=lambda _: "",
            print_fn=printed.append,
        )
        text = "\n".join(printed)
        assert "Flurtuer angelehnt" in text
        assert "PFLICHT seit raum_akustik" not in text

    def test_campaign_checklist_unchanged_without_items(self):
        out: list[str] = []
        print_start_checklist(out.append)
        assert "Startanleitung Abschnitt 5" in out[0]
        assert any("Zeitbasis-Test" in line for line in out)


# ---------------------------------------------------------------------------
# Messkette je Messung (Provenienz, 07.12.2026)
# ---------------------------------------------------------------------------

from spatial_analyzer.guided_session import (  # noqa: E402
    chain_changes,
    chain_notes_lines,
    extract_rew_provenance,
    read_rew_chain,
)

# Rohwerte wie am echten REW 5.40 Beta 154 (07.12.2026) gelesen.
_CHAIN = {
    "driver": {"driver": "Java"},
    "sample_rate": {"value": 48000.0, "unit": "Hz"},
    "java_input_device": {"device": "UMIK-1"},
    "java_output_device": {"device": "Lautsprecher"},
    "java_input_channel": {"channel": 2},
    "java_output_channel": {"channel": "L"},
    "java_ref": {"channel": "L"},
    "asio_device": None,
    "asio_input": None,
    "asio_output": None,
    "asio_ref_input": None,
    "input_cal": {"calDataAllInputs": {"calFilePath": "C:\\cal\\7029991_90deg.txt"}},
    "output_cal": {"calData": {"calFilePath": ""}},
    "sweep": {"startFrequency": 0, "endFrequency": 20000, "length": "256k", "fillSilenceWithDither": False},
    "level": {"value": -12.0, "unit": "dBFS"},
    "timing_reference": "Acoustic",
    "timing_offset": 0.0,
    "measure_protection": {"splLimitAbort": True, "dBSPLLimit": 90},
    "generator_protection": {"splLimitAbort": True, "dBSPLLimit": 90},
}


class _ChainClient:
    def __init__(self, chain=None, error=None):
        self.chain, self.error = chain, error

    def get_chain_settings(self):
        if self.error:
            raise self.error
        return self.chain


class TestRewChain:
    def test_read_returns_chain(self):
        assert read_rew_chain(_ChainClient(_CHAIN), lambda _: None) == _CHAIN

    def test_read_without_method_or_on_error_is_none_with_hint(self):
        out = []
        assert read_rew_chain(object(), out.append) is None
        assert read_rew_chain(_ChainClient(error=RewApiError("weg")), out.append) is None
        assert read_rew_chain(_ChainClient({k: None for k in _CHAIN}), out.append) is None
        assert sum("Messkette nicht abrufbar" in line for line in out) == 2

    def test_programming_errors_are_not_hidden(self):
        with pytest.raises(KeyError):
            read_rew_chain(_ChainClient(error=KeyError("bug")), lambda _: None)

    def test_provenance_picks_documented_fields_only(self):
        raw = {"micCalPath": "C:\\x\\7029991_90deg.txt", "soundcardCalPath": "No cal file",
               "timingReference": "Keine Timing-Referenz", "title": "egal", "notes": "lang"}
        assert extract_rew_provenance(raw) == {
            "micCalPath": "C:\\x\\7029991_90deg.txt", "soundcardCalPath": "No cal file",
            "timingReference": "Keine Timing-Referenz",
        }
        assert extract_rew_provenance({}) is None
        assert extract_rew_provenance(None) is None

    def test_changes_ignore_partial_failures_and_protection(self):
        changed = {**_CHAIN, "level": {"value": -6.0, "unit": "dBFS"}, "java_input_device": None,
                   "measure_protection": {"splLimitAbort": False, "dBSPLLimit": 100}}
        assert chain_changes(_CHAIN, changed) == ["level"]
        assert chain_changes(None, _CHAIN) == []
        assert chain_changes(_CHAIN, None) == []

    def test_notes_lines_show_chain_and_only_cal_file_names(self):
        prov = {"micCalPath": "C:\\Users\\X\\7029991_90deg.txt", "soundcardCalPath": "", "timingReference": "Akustische Referenz"}
        text = "\n".join(chain_notes_lines(_CHAIN, prov))
        assert "Treiber: Java, Samplerate: 48000 Hz" in text
        assert "Eingang: UMIK-1 Kanal 2; Ausgang: Lautsprecher Kanal L" in text and "Kanal L+R" not in text
        assert "Referenzkanal: L" in text
        assert "Sweep: 0-20000 Hz, Laenge 256k, Pegel -12 dBFS" in text
        assert "SPL-Schutz Messung: an, 90 dB" in text
        assert "Mic-Kal: 7029991_90deg.txt, Soundkarten-Kal: keine" in text
        assert "C:\\Users" not in text
        assert "Timing-Referenz (Messung): Akustische Referenz" in text

    def test_notes_lines_asio_and_missing(self):
        asio = {**_CHAIN, "driver": {"driver": "ASIO"}, "asio_device": {"device": "Focusrite"}}
        assert any("ASIO: Focusrite" in line for line in chain_notes_lines(asio, None))
        assert chain_notes_lines(None, None) == ["Messkette: nicht abrufbar - von Hand notieren"]


class TestRewChainInSession:
    @pytest.mark.parametrize("fault", ["L+R", "R", "x", "ref", "leer", "modus", "HTTP 400", "Timeout", "treiber"])
    def test_wrong_before_never_starts(self, tmp_path, fault):
        chain = java_chain()
        if fault in ("L+R", "R", "x"):
            chain["java_output_channel"]["channel"] = fault
        else:
            chain["java_output_channel"]["channel"] = "L"
            if fault == "ref":
                chain["java_ref"]["channel"] = "R"
            elif fault == "leer":
                chain["java_ref"] = {}
            elif fault == "modus":
                chain["timing_reference"] = "None"
            elif fault == "treiber":
                chain["driver"]["driver"] = "unbekannt"
            else:
                chain["nicht_abrufbar"] = ["java_output_channel" if fault == "HTTP 400" else "java_ref"]
        client = _scripted_client([[], ["u1"]])
        client.get_chain_settings = lambda: chain
        messages = []
        result = _run(PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path,
                      ["", "q"], block=1, messages=messages)
        assert not result.entries
        assert any("Noch nicht messen" in m for m in messages)

    @pytest.mark.parametrize("fault", ["output", "reference", "driver", "failed", "missing", "mode"])
    def test_wrong_after_requires_new_sweep(self, tmp_path, fault):
        after = java_chain("L")
        if fault == "output":
            after["java_output_channel"]["channel"] = "R"
        elif fault == "reference":
            after["java_ref"]["channel"] = "R"
        elif fault == "driver":
            after["driver"]["driver"] = "ASIO"
        elif fault == "failed":
            after["nicht_abrufbar"] = ["java_ref"]
        elif fault == "missing":
            del after["java_ref"]
        else:
            after["timing_reference"] = "None"
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        chains = itertools.chain([java_chain("L"), after, java_chain("L"), java_chain("L")],
                                 itertools.repeat(java_chain("R")))
        client.get_chain_settings = lambda: next(chains)
        messages = []
        saved = _run(PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path,
                     ["", "", "q"], block=1, messages=messages)
        assert [(e.uuid, e.discarded_attempts) for e in saved.entries] == [("u2", 1)]
        assert any("kann nicht uebernommen werden" in m for m in messages)

    def test_recheck_then_correct_change_is_quiet(self, tmp_path):
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        chains = iter(java_chain(ch) for ch in ["L+R", "L", "L", "R", "R", "L"])
        client.get_chain_settings = lambda: next(chains)
        messages = []
        path = tmp_path / "m.json"
        _run(PROFILES["wohnzimmer"], client, path, tmp_path,
             ["", "", "", "q"], block=1, messages=messages)
        entries = load_manifest(path).entries
        assert [(e.measurement_name, e.uuid, e.discarded_attempts) for e in entries] == [
            ("P01_L", "u1", 0), ("P01_R", "u2", 0)]
        assert [e.rew_channel_before["java_output_channel"]["channel"] for e in entries] == ["L", "R"]
        assert not any("GEAENDERT" in e.notes_text for e in entries)
        assert not any("Messkette gegenueber" in m for m in messages)

    def test_repeat_without_channel_change_is_quiet(self, tmp_path):
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        client.get_chain_settings = lambda: java_chain("L")
        messages = []
        session = _run(PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path,
                       ["", "", "q"], block=2, use_aba=True, messages=messages)
        assert [(e.aba_state, e.channel) for e in session.entries] == [("A1", "L"), ("B", "L")]
        assert not any("Noch nicht messen" in m or "Messkette gegenueber" in m for m in messages)

    def test_chain_stored_per_entry_change_warned_and_in_notes(self, tmp_path):
        path = tmp_path / "manifest.json"
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        changed = {**_CHAIN, "java_output_channel": {"channel": "R"}, "level": {"value": -6.0, "unit": "dBFS"}}
        # Je Schritt wird die Kette vor und nach dem Sweep gelesen (seit 09.12.2026);
        # die Aenderung liegt zwischen den Schritten, nicht waehrend eines Schritts.
        chains = itertools.chain([_CHAIN, _CHAIN], itertools.repeat(changed))
        client.get_chain_settings = lambda: next(chains)
        messages = []
        _run(PROFILES["wohnzimmer"], client, path, tmp_path, ["", "", "q"], messages=messages)
        assert not any("waehrend des Schritts" in m for m in messages)

        loaded = load_manifest(path)
        first, second = loaded.entries[0], loaded.entries[1]
        assert first.rew_chain == _CHAIN
        assert second.rew_chain["level"] == {"value": -6.0, "unit": "dBFS"}
        assert any("Messkette gegenueber der vorigen Messung geaendert: level" in m for m in messages)
        assert "Messkette (REW-API):" in first.notes_text
        assert "GEAENDERT seit voriger Messung: level" in second.notes_text
        assert "GEAENDERT" not in first.notes_text

    def test_client_without_chain_still_works(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), path, tmp_path, ["", "q"])
        entry = load_manifest(path).entries[0]
        assert entry.rew_chain is None
        assert "Messkette: nicht abrufbar" in entry.notes_text

    def test_validator_rejects_non_object_chain(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), path, tmp_path, ["", "q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["entries"][0]["rew_chain"] = "kaputt"
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)


def test_notes_lines_warn_on_windows_default_device():
    default = {**_CHAIN, "java_input_device": {"device": "Standardgerät"}}
    assert any("Windows-Standardgeraet" in line for line in chain_notes_lines(default, None))
    assert not any("Windows-Standardgeraet" in line for line in chain_notes_lines(_CHAIN, None))


def test_notes_lines_unknown_protection_and_sweep_fields_are_not_guessed():
    odd = {**_CHAIN, "measure_protection": {"renamed": True}, "sweep": {"foo": 1}, "driver": {"driver": "asio"},
           "asio_device": {"device": "RME"}}
    text = "\n".join(chain_notes_lines(odd, None))
    assert "SPL-Schutz Messung: unbekannt, Grenze unbekannt" in text
    assert "None-None" not in text
    assert "ASIO: RME" in text


class TestProvenienzErgaenzungen:
    """Wiederholungsstatus und Geraetedatei-Pruefsumme im Manifest (07.12.2026)."""

    def test_discarded_attempts_counted(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"], ["u1", "u2"], ["u1", "u2", "u3"]]),
             path, tmp_path, ["", "r", "", "q"])
        entries = load_manifest(path).entries
        assert [e.discarded_attempts for e in entries] == [0, 1]

    def test_multiple_repeats_and_skip(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"], ["u1", "u2"], ["u1", "u2", "u3"]]),
             path, tmp_path, ["r", "r", "", "s", "q"])
        entries = load_manifest(path).entries
        assert entries[0].discarded_attempts == 2
        assert entries[1].status == "skipped" and entries[1].discarded_attempts is None

    def test_old_manifest_without_field_loads(self, tmp_path):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), path, tmp_path, ["", "q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["entries"][0]["discarded_attempts"]
        path.write_text(json.dumps(data), encoding="utf-8")
        assert load_manifest(path).entries[0].discarded_attempts is None

    @pytest.mark.parametrize("value", [-1, True, "1", 1.5])
    def test_validator_rejects_bad_discarded_attempts(self, tmp_path, value):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), path, tmp_path, ["", "q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["entries"][0]["discarded_attempts"] = value
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)

    @pytest.mark.parametrize("sha", [None, "abc", "A" * 64])
    def test_validator_rejects_bad_capture_sha(self, tmp_path, sha):
        path = tmp_path / "manifest.json"
        _run(PROFILES["wohnzimmer"], _scripted_client([[], ["u1"]]), path, tmp_path, ["", "q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        capture = {"device": "saxx", "file": "x.datdsp", "lines": ["a"], "read_at": "t", "reason": "r"}
        data["device_captures"] = [capture]
        path.write_text(json.dumps(data), encoding="utf-8")
        assert len(load_manifest(path).device_captures) == 1  # ohne sha256 (alt) gueltig
        data["device_captures"] = [{**capture, "sha256": sha}]
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ManifestReadError):
            load_manifest(path)


class TestKanalkonfigurationRev49:
    """raum_akustik.md Rev. 49/49b (Issue #147)."""

    def _names(self, block):
        profile = PROFILES["wohnzimmer"]
        return [
            build_measurement_name(profile, s.position_id, s.channel, s.aba_state)
            for s in build_plan(profile, True, BLOCKS[block])
        ]

    def test_block3_order_at_p01_and_p02(self):
        names = self._names(3)
        assert names[:6] == ["ABA_A1_L_P01", "ABA_A1_R_P01", "ABA_B_L_P01", "ABA_B_R_P01", "ABA_B_LR_P01", "ABA_A2_L_P01"]
        assert names[6:10] == ["ABA_A1_L_P02", "ABA_B_L_P02", "ABA_B_R_P02", "ABA_A2_L_P02"]
        assert sum(n.startswith("ABA_A1_R_") for n in names) == 1
        assert sum(n.startswith("ABA_B_LR_") for n in names) == 1

    def test_block2_only_left_channel(self):
        names = self._names(2)
        assert all("_L_" in n for n in names) and not any("_R_" in n or "_LR_" in n for n in names)

    @pytest.mark.parametrize("case", ["skipped", "old", "before_b"])
    def test_resume_a1_right(self, tmp_path, case):
        path = tmp_path / "m.json"
        messages = []
        kwargs = dict(use_aba=True, block=3, port_state="offen", manifest_path=path,
                      notes_dir=tmp_path / "n", client=_FakeClient(measurements=[]),
                      kef_host=None, dry_run=True, input_fn=lambda _: "", print_fn=messages.append)
        profile = PROFILES["wohnzimmer"]
        paused = run_guided_session(profile, **kwargs)
        # Pause nach A1_L bzw. nach B_L, B_R und B_LR.
        paused.entries = paused.entries[:1 if case == "before_b" else 5]
        if case == "skipped":
            paused.entries[1].status = "skipped"
            paused.entries[1].notes_text = ""
        elif case == "old":
            del paused.entries[1]
        paused.write(path)
        messages.clear()
        run_guided_session(profile, resume_manifest=load_manifest(path), **kwargs)
        saved = load_manifest(path)
        warnings = [m for m in messages if "rechte Kontrolle ohne Saxx" in m]
        completed = [e.measurement_name for e in saved.entries if e.status == "completed"]
        assert "ABA_A2_L_P01" in completed and len(completed) == (30 if case == "before_b" else 29)
        if case == "before_b":
            assert "Fortsetzung bei: ABA_A1_R_P01" in messages
            assert completed[1] == "ABA_A1_R_P01"
            assert not warnings and not saved.resume_warnings
        else:
            assert "Fortsetzung bei: ABA_A2_L_P01" in messages
            assert "ABA_A1_R_P01" not in completed
            assert len(warnings) == 1 and "A1_R an P01 fehlt" in warnings[0]
            assert saved.resume_warnings == warnings
            assert sum(e.status == "skipped" for e in saved.entries) == (case == "skipped")

    def test_right_control_does_not_replace_left_drift_reference(self, tmp_path):
        ids = ["left", "right", "again"]
        client = _FakeClient(
            measurements=[],
            freq_responses={
                uid: {"unit": "SPL", "freq_hz": [20, 50, 100, 2000], "spl_db": [level] * 4}
                for uid, level in zip(ids, (70, 80, 70))
            },
            impulse_responses={uid: np.r_[np.zeros(5), 0.1, np.zeros(5)] for uid in ids},
        )
        lists = iter([[_meta(uid) for uid in ids[:n]] for n in range(4)])
        client.list_measurements = lambda: next(lists)
        # A1_L, A1_R, drei übersprungene B-Schritte, A2_L und Pause an P02.
        chains = iter(java_chain(ch) for ch in ("L", "L", "R", "R", "L", "R", "L+R", "L", "L", "L"))
        client.get_chain_settings = lambda: next(chains)
        inputs = iter(["", "", "s", "s", "s", "", "q"])
        messages = []
        result = run_guided_session(
            PROFILES["wohnzimmer"], use_aba=True, client=client, block=3, port_state="offen",
            manifest_path=tmp_path / "manifest.json", notes_dir=tmp_path / "notes",
            kef_host=None, dry_run=False, input_fn=lambda _: next(inputs), print_fn=messages.append,
        )
        a2 = next(e for e in result.entries if e.aba_state == "A2")
        assert [f["severity"] for f in a2.qc_findings if f["check"] == "aba_drift"] == ["ok"]
        assert any("REW-Laenge 256k" in text and "512k" in text for text in messages)

    def test_lr_only_in_state_b(self):
        profile = PROFILES["wohnzimmer"]
        with pytest.raises(ValueError):
            build_measurement_name(profile, "P01", "LR", "A1")
        with pytest.raises(ValueError):
            build_measurement_name(profile, "P01", "X", "B")

    def test_plan_without_block_unchanged(self):
        profile = PROFILES["wohnzimmer"]
        plan = build_plan(profile, use_aba=True)
        assert build_measurement_name(profile, plan[0].position_id, plan[0].channel, plan[0].aba_state) == "ABA_A1_P01"

    def test_block2_level_plan_in_dry_run(self, tmp_path):
        messages = []
        run_guided_session(
            PROFILES["wohnzimmer"], use_aba=True, client=None, dry_run=True,
            port_state="stopfen_ein", block=2, manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "notes", kef_host=None, input_fn=lambda _: "",
            print_fn=messages.append,
        )
        text = "\n".join(messages)
        assert "82 dB" not in text
        assert "P01 mit L+R in B" in text and "Reserve" in text and "Schutzgrenze" in text
        assert "Block 3 und Session 2 Teil b" in text

    def test_run_block3_prints_level_and_lr_hints(self, tmp_path):
        messages = []
        manifest = run_guided_session(
            PROFILES["wohnzimmer"],
            use_aba=True,
            client=_FakeClient(measurements=[]),
            manifest_path=tmp_path / "m.json",
            notes_dir=tmp_path / "notes",
            kef_host=None,
            dry_run=True,
            port_state="offen",
            block=3,
            input_fn=lambda _: "",
            print_fn=messages.append,
        )
        lr = [e for e in manifest.entries if e.measurement_name == "ABA_B_LR_P01"]
        assert len(lr) == 1 and lr[0].channel == "LR" and lr[0].aba_state == "B"
        assert any("L+R-Kontrollsweep" in m and "NICHT separat absenken" in m for m in messages)
        assert not any("-6 dB" in m for m in messages)  # Rev. 49c: keine Rueckfallregel
        assert any("Pegelfindung von Block 2" in m for m in messages)
        assert "Kanal: LR" in lr[0].notes_text
        assert any("A1_R: Saxx weiter stumm" in m for m in messages)
        assert manifest.entries[1].measurement_name == "ABA_A1_R_P01"

    def test_import_ignores_aba_entries_including_lr(self):
        """B_LR darf nie in Mittelung/EQ gelangen: rew_import ueberspringt A-B-A-Eintraege."""
        from spatial_analyzer.rew_import import (
            REFERENCE_SOURCE_POSITION,
            SUPPORTED_MANIFEST_VERSION,
            SUPPORTED_PROFILE,
            _select_entries,
        )

        pos = REFERENCE_SOURCE_POSITION
        entries = [
            {"measurement_name": f"{pos}_L", "position_id": pos, "channel": "L", "uuid": "u-l"},
            {"measurement_name": f"{pos}_R", "position_id": pos, "channel": "R", "uuid": "u-r"},
        ] + [
            {"measurement_name": f"ABA_{st}_{ch}_{pos}", "position_id": pos, "channel": ch, "aba_state": st, "uuid": f"a-{st}-{ch}"}
            for st, ch in (("A1", "L"), ("B", "L"), ("B", "R"), ("B", "LR"), ("A2", "L"))
        ]
        manifest = {
            "manifest_version": SUPPORTED_MANIFEST_VERSION,
            "profile": SUPPORTED_PROFILE,
            "dry_run": False,
            "entries": entries,
        }
        selected = _select_entries(manifest)
        assert {e["uuid"] for ch in selected.values() for e in ch.values()} == {"u-l", "u-r"}
