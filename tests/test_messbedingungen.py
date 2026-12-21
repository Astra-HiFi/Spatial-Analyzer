"""Messbedingungen beim Messen und beim Import (Befunde #20, #24, #27, #32/#41, #34, #39; 09.12.2026)."""

from __future__ import annotations

import hashlib
import json
import itertools

import numpy as np
import pytest

from spatial_analyzer.guided_session import REQUIRED_COVERAGE_HZ, PROFILES, check_frequency_coverage
from spatial_analyzer.pipeline import MODE_BAND_HZ, REFERENCE_BAND_HZ
from spatial_analyzer.provenance import measurement_provenance
from spatial_analyzer.rew_import import IR_WINDOW_AFTER_S, RewImportError, _windowed_ir, build_pipeline_input
from tests.test_guided_session import _CHAIN, _run, _scripted_client
from tests.test_rew_import import FakeRewClient, _lr_entries, _manifest

FS = 48000.0


class TestFrequencyCoverage:  # Befund 20
    def test_required_band_matches_pipeline(self):
        assert REQUIRED_COVERAGE_HZ == (MODE_BAND_HZ[0], REFERENCE_BAND_HZ[1])

    def test_old_sweep_from_20_19_hz_is_reported(self):
        findings = check_frequency_coverage({"startFreq": 20.187378, "endFreq": 22059.793})
        assert [(f.field, f.problem) for f in findings] == [("Frequenzbereich", "widerspruechlich")]

    def test_full_range_is_fine(self):
        assert check_frequency_coverage({"startFreq": 4.0, "endFreq": 21752.0}) == []

    def test_band_limited_sweep_is_reported(self):
        assert check_frequency_coverage({"startFreq": 5.0, "endFreq": 500.0})

    @pytest.mark.parametrize("raw", [None, {}, {"startFreq": "x", "endFreq": 1}, {"startFreq": float("nan"), "endFreq": 1}])
    def test_not_checkable_gives_no_finding(self, raw):
        assert check_frequency_coverage(raw) == []

    def test_import_warns_on_insufficient_coverage(self):
        client = FakeRewClient()
        original = client.get_measurement_meta
        client.get_measurement_meta = lambda uuid: {**original(uuid), "startFreq": 20.19, "endFreq": 22000.0}
        result = build_pipeline_input(_manifest(_lr_entries()), client)
        assert any("Frequenzbereich" in w for w in result["provenance"]["metadata_warnings"])


def _ir(n_after_s: float, peak_offset_s: float = 0.0, before_s: float = 1.0) -> dict:
    t0 = int(before_s * FS)
    samples = np.full(t0 + int(n_after_s * FS), 1e-5)
    samples[t0 + int(peak_offset_s * FS)] = 1.0
    return {"samples": samples, "sample_interval_s": 1 / FS, "start_time_s": -before_s}


class TestWindowedIr:
    def test_short_tail_is_warned_not_silent(self):  # Befund 27
        warnings: list[str] = []
        _windowed_ir(_ir(1.0), "P01_L", warnings)
        assert warnings == [f"P01_L: Impulsantwort nach t=0 nur 1.00 s statt {IR_WINDOW_AFTER_S:g} s"]

    def test_full_tail_gives_no_warning(self):
        warnings: list[str] = []
        _windowed_ir(_ir(IR_WINDOW_AFTER_S + 0.5), "P01_L", warnings)
        assert warnings == []

    def test_peak_before_window_blocks(self):  # Befund 39
        with pytest.raises(RewImportError, match="Zeitbezug"):
            _windowed_ir(_ir(4.0, peak_offset_s=-0.8), "P01_L")

    def test_peak_after_window_blocks(self):
        with pytest.raises(RewImportError, match="Zeitbezug"):
            _windowed_ir(_ir(4.0, peak_offset_s=3.5), "P01_L")

    def test_peak_a_few_ms_after_t0_is_fine(self):  # akustische Timing-Referenz: Peak nach Laufzeit
        _windowed_ir(_ir(4.0, peak_offset_s=0.008), "P01_L")


class _WindowClient(FakeRewClient):
    def __init__(self, right_by_uuid):
        super().__init__()
        self.right_by_uuid = right_by_uuid

    def get_ir_windows(self, uuid):
        raw = {
            "leftWindowType": "Tukey 0.25", "leftWindowWidthms": 125.0,
            "rightWindowType": "Tukey 0.25", "rightWindowWidthms": self.right_by_uuid.get(uuid, 500.0),
            "refTimems": float(len(uuid)), "addFDW": False, "addMTW": False,
        }
        return {"add_fdw": False, "add_mtw": False, "raw": raw}


class TestWindowConsistency:  # Befund 32/41
    def test_same_windows_import(self):
        result = build_pipeline_input(_manifest(_lr_entries()), _WindowClient({}))
        assert result["positions"]

    def test_different_right_window_blocks(self):
        entries = _lr_entries()
        other = entries[-1]["uuid"]
        with pytest.raises(RewImportError, match="unterschiedlicher REW-IR-Fensterung"):
            build_pipeline_input(_manifest(entries), _WindowClient({other: 1000.0}))


class TestSoundcardCalHash:  # Befund 34
    def test_soundcard_cal_hash_when_file_readable(self, tmp_path):
        cal = tmp_path / "sc.cal"
        cal.write_bytes(b"10 0.0\n20 0.1\n")
        prov = measurement_provenance({"soundcardCalPath": str(cal)}, None)
        assert prov["soundcard_cal_sha256"] == hashlib.sha256(cal.read_bytes()).hexdigest()

    def test_not_applicable_gives_none(self):
        assert measurement_provenance({"soundcardCalPath": "Not applicable"}, None)["soundcard_cal_sha256"] is None


class TestChainDuringStep:  # Befund 24
    def test_change_between_before_and_after_sweep_is_reported(self, tmp_path):
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        changed = {**_CHAIN, "level": {"value": -6.0, "unit": "dBFS"}}
        # Schritt 1: vor dem Sweep _CHAIN, danach geaendert.
        chains = itertools.chain([_CHAIN], itertools.repeat(changed))
        client.get_chain_settings = lambda: next(chains)
        messages: list[str] = []
        # Eingaben: Sweep 1 bestaetigen (verworfen), Sweep 2 bestaetigen, Auffaelligkeit behalten, Pause.
        manifest = _run(PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path, ["", "", "", "q"], messages=messages)
        assert any("waehrend des Schritts geaendert (level)" in m for m in messages)
        # #147: Zustand waehrend des Sweeps unbestimmt -> nicht uebernommen, Wiederholung erzwungen.
        assert any("kann nicht uebernommen werden" in m for m in messages)
        assert any("REW-Messkette vor/nach dem Sweep verschieden (level)" in m for m in messages)
        first = manifest.entries[0]
        assert first.discarded_attempts == 1
        assert not any(f["check"] == "chain_during_step" for f in first.qc_findings)


class TestChainQueryFailure:  # #147 Nachtrag: ausgefallene/unvollstaendige Abfrage sperrt
    @pytest.mark.parametrize(
        "before, fragment",
        [
            (None, "Noch nicht messen. REW-Messkette nicht abrufbar"),
            ({**_CHAIN, "level": None}, "REW-Messkette vor dem Sweep unvollstaendig (fehlt: level)"),
            ({**_CHAIN, "nicht_abrufbar": ["sample_rate"]}, "unvollstaendig (fehlt: sample_rate)"),
        ],
        ids=["ausgefallen", "pegel-leer", "abruf-gescheitert"],
    )
    def test_failed_or_incomplete_chain_forces_repeat(self, tmp_path, before, fragment):
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        chains = itertools.chain([before], itertools.repeat(_CHAIN))

        def getter():
            value = next(chains)
            if value is None:
                raise OSError("REW antwortet nicht")
            return value

        client.get_chain_settings = getter
        # Totalausfall wird bereits vor einem Sweep erkannt. Erneut prüfen,
        # dann erst messen. Bei anderen Lücken bleibt der Verwerfungsweg aktiv.
        messages: list[str] = []
        manifest = _run(PROFILES["wohnzimmer"], client, tmp_path / "m.json", tmp_path, ["", "", "", "q"], messages=messages)
        assert any(fragment in m for m in messages), messages
        assert manifest.entries[0].discarded_attempts == (0 if before is None else 1)
        assert manifest.entries[0].uuid == ("u1" if before is None else "u2")

    def test_asio_fields_are_not_applicable_for_java(self):
        from spatial_analyzer.guided_session import chain_field_status

        st = chain_field_status(_CHAIN)
        assert st["fehlend"] == []
        assert "asio_device" in st["nicht_anwendbar"] and "asio_device" not in st["ungeprueft"]

    def test_java_fields_required_for_java_driver(self):
        from spatial_analyzer.guided_session import chain_field_status

        assert chain_field_status({**_CHAIN, "java_output_channel": None})["fehlend"] == ["java_output_channel"]


# --- #147: Zustandsnachweis je Sweep (KEF vorher/nachher), Fortsetzung, Begleitdatei ---


def _kef_factory(states):
    """Fake-KEF: liefert nacheinander die Zustaende aus `states` (None = Abfrage faellt aus)."""
    seq = iter(states)

    class _Mode:
        def __init__(self, s):
            for k, v in s.items():
                setattr(self, k, v)

    class _Speaker:
        def __init__(self, s):
            self.s = s

        async def get_mode(self):
            if self.s is None:
                raise OSError("KEF nicht erreichbar")
            return _Mode(self.s)

        async def get_volume(self):
            return self.s["volume"]

    def factory(_host):
        return _Speaker(next(seq))

    return factory


_KEF_A = {"volume": 0.4, "desk_mode": "0dB", "wall_mode": "0dB", "phase_correction": True,
          "high_pass": "90Hz", "sub_polarity": "+", "bass_extension": "Standard"}


def _run_kef(tmp_path, states, inputs, messages):
    from spatial_analyzer.guided_session import run_guided_session

    client = _scripted_client([[], ["u1"], ["u1", "u2"], ["u1", "u2", "u3"]])
    it = iter(inputs)
    return run_guided_session(
        PROFILES["wohnzimmer"], use_aba=False, client=client, manifest_path=tmp_path / "m.json",
        notes_dir=tmp_path / "notes", kef_host="192.0.2.1", kef_client_factory=_kef_factory(states),
        dry_run=False, input_fn=lambda _: next(it), print_fn=messages.append,
    )


class TestKefStateDuringSweep:
    def test_kef_change_between_before_and_after_forces_repeat(self, tmp_path):
        changed = {**_KEF_A, "volume": 0.5}
        messages: list[str] = []
        # Versuch 1: vorher A, nachher geaendert -> verworfen; Versuch 2: vorher/nachher gleich.
        manifest = _run_kef(tmp_path, [_KEF_A, changed, changed, changed], ["", "", "", "q"], messages)
        assert any("KEF-Zustand vor/nach dem Sweep verschieden (volume)" in m for m in messages)
        assert manifest.entries[0].discarded_attempts == 1
        assert manifest.entries[0].kef_snapshot["volume"] == 0.5

    def test_failed_kef_query_forces_repeat(self, tmp_path):
        messages: list[str] = []
        manifest = _run_kef(tmp_path, [_KEF_A, None, _KEF_A, _KEF_A], ["", "", "", "q"], messages)
        assert any("KEF-Zustand vor oder nach dem Sweep nicht abrufbar" in m for m in messages)
        assert manifest.entries[0].discarded_attempts == 1
        assert manifest.entries[0].kef_snapshot == _KEF_A


class TestResumeAndIntegrity:
    def test_resume_is_recorded_and_sidecar_tracks_every_write(self, tmp_path):
        from spatial_analyzer.guided_session import integrity_sidecar_path, load_manifest
        from spatial_analyzer.rew_import import manifest_integrity

        path = tmp_path / "m.json"
        client = _scripted_client([[], ["u1"], ["u1", "u2"]])
        _run(PROFILES["wohnzimmer"], client, path, tmp_path, ["", "", "q"])
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["resume_events"] == []
        assert integrity_sidecar_path(path).exists()
        assert manifest_integrity(path, data)["status"] == "UNVERAENDERT"

        resumed = load_manifest(path)
        client2 = _scripted_client([["u1", "u2"], ["u1", "u2", "u3"]], uuids=("u1", "u2", "u3"))
        _run(PROFILES["wohnzimmer"], client2, path, tmp_path, ["q"], resume=resumed)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert len(data["resume_events"]) == 1
        # Die Begleitdatei folgt jedem Speichern, auch nach der Fortsetzung.
        assert manifest_integrity(path, data)["status"] == "UNVERAENDERT"


def test_v2_manifest_without_resume_events_gets_unknown_marker(tmp_path):
    from spatial_analyzer.guided_session import RESUME_EVENTS_UNKNOWN, load_manifest

    path = tmp_path / "m.json"
    client = _scripted_client([[], ["u1"], ["u1", "u2"]])
    _run(PROFILES["wohnzimmer"], client, path, tmp_path, ["", "", "q"])
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["resume_events"]  # Stand vor #147
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_manifest(path).resume_events == [RESUME_EVENTS_UNKNOWN]


def test_empty_chain_value_counts_as_missing():
    from spatial_analyzer.guided_session import chain_field_status

    assert chain_field_status({**_CHAIN, "sweep": {}})["fehlend"] == ["sweep"]
