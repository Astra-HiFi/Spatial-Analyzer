"""#278: Aufnahme GET b156 ohne Parameter, gezielte Änderungen nach dem Einlesen.

Quelle und Herkunft im Beleg. Kein Live-Nachweis für geänderte Werte oder ASIO.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from spatial_analyzer import guided_session as gs, session_start as start
from spatial_analyzer.rew_client import ReadOnlyRewClient, CHAIN_SETTINGS_PATHS
from tests.test_guided_session import _run, _scripted_client


@pytest.fixture
def answers():
    file = Path(__file__).parents[1] / "docs/belege/rew_messkampagne_b156_20261220.json"
    return json.loads(file.read_bytes())["antworten"]


@pytest.fixture
def chain(answers):
    paths = dict(CHAIN_SETTINGS_PATHS, java_ref="/audio/java/ref-output-channel")
    result = {k: answers[path] for k, path in paths.items() if path in answers}
    # Gezielte Variation auf die Vorgabe von Block 1. Die Aufnahme selbst hat 0 Hz / 256k.
    result["sweep"] = {**result["sweep"], "startFrequency": 20, "length": "512k"}
    return result


@pytest.fixture
def options(monkeypatch, tmp_path, chain):
    from spatial_analyzer import mic_calibration as mic
    monkeypatch.setattr(start, "windows_levels", lambda _: {"input": 52, "output": 41})
    calibration = mic.confirm(chain, None, tmp_path / "mic", lambda _: "OHNE", print, 90)
    replies = iter(["85 100", "JA"])
    return dict(route="USB", block=1, mic=calibration, folder=tmp_path / "routes",
                before=None, ask=lambda _: next(replies), show=lambda _: None)


def test_driver_filter(answers, monkeypatch):
    client = ReadOnlyRewClient()
    calls = []

    def get(path):
        calls.append(path)
        if path not in answers:
            raise gs.RewApiError("Nicht in der Aufnahme")
        return answers[path]

    monkeypatch.setattr(client, "_request", get)
    chain = gs.read_rew_chain(client)
    assert calls[0] == "/audio/driver"
    assert not any("/asio/" in p for p in calls)
    assert chain["java_ref"] == {"channel": "L"}
    assert chain["driver"] == {"driver": "Java"}


def test_unchanged_and_routes(chain, options):
    saved = start.check(chain, **options)
    assert saved["rew"]["mic"]["orientation_deg"] == 90
    assert start.check(chain, **{**options, "ask": pytest.fail}) == saved
    assert start.check(chain, **{**options, "before": saved, "ask": pytest.fail}) == saved
    assert start.cache_path(options["folder"], "USB").is_file()
    assert not start.cache_path(options["folder"], "APO").exists()
    with pytest.raises(ValueError, match="Grenzen"):
        start.check(chain, **{**options, "route": "APO", "ask": lambda _: ""})


@pytest.mark.parametrize("key", [
    "java_input_device", "java_output_device", "java_input_channel", "java_output_channel", "java_ref",
    "driver", "level", "sample_rate", "timing_reference", "measure_protection", "sweep", "output_cal",
])
def test_missing_stops(chain, options, key):
    del chain[key]
    with pytest.raises(ValueError):
        start.check(chain, **options)
    assert not options["folder"].exists()


@pytest.mark.parametrize(("key", "part", "value"), [
    ("sample_rate", "value", 44100), ("java_ref", "channel", "R"),
    ("sweep", "startFrequency", 0), ("sweep", "endFrequency", 2000),
    ("sweep", "length", "256k"), ("measure_protection", "splLimitAbort", False),
    ("measure_protection", "clippingAbort", False), ("measure_protection", "dBSPLLimit", 86),
    ("level", "value", float("nan")),
])
def test_profile_and_protection_cannot_be_confirmed_away(chain, options, key, part, value):
    chain[key][part] = value
    with pytest.raises(ValueError):
        start.check(chain, **options)


@pytest.mark.parametrize(("key", "part", "value"), [
    ("java_input_device", "device", "anderer Eingang"),
    ("java_output_device", "device", "anderer Ausgang"),
    ("java_input_channel", "channel", 1), ("level", "value", -18),
    ("output_cal", "calData", {"calFilePath": "abweichend"}),
])
def test_change_requires_confirmation_and_cannot_replace_resume(chain, options, key, part, value):
    first = start.check(chain, **options)
    chain[key][part] = value
    with pytest.raises(ValueError, match="seit Beginn"):
        start.check(chain, **{**options, "before": first, "ask": pytest.fail})
    with pytest.raises(ValueError, match="nicht bestätigt"):
        start.check(chain, **{**options, "ask": lambda _: ""})
    second = start.check(chain, **{**options, "ask": lambda _: "JA"})
    assert first["rew"] != second["rew"]


def test_other_band_and_timing(chain, options):
    chain["sweep"].update(startFrequency=15, endFrequency=2000)
    options["block"] = 3
    start.check(chain, **options)
    chain["timing_reference"] = "None"
    with pytest.raises(ValueError, match="Timing"):
        start.check(chain, **options)


def test_windows_change_is_only_a_warning(chain, options, monkeypatch):
    start.check(chain, **options)
    messages = []
    monkeypatch.setattr(start, "windows_levels", lambda _: {"input": 100})
    result = start.check(chain, **{**options, "ask": pytest.fail, "show": messages.append})
    assert result["windows"] == {"input": 100}
    assert any("52" in s and "100" in s for s in messages)
    assert any("Ausgang nicht geprüft" in s for s in messages)


def test_asio_not_verified(chain, options):
    # Nur die Verzweigung nach der Treiberwahl. Keine simulierte ASIO-Antwort.
    chain["driver"]["driver"] = "ASIO"
    result = start.check(chain, **{**options, "ask": pytest.fail})
    assert result["status"] == "nicht geprüft"
    assert not options["folder"].exists()


def test_plan_rejects_no_reserve(chain, options):
    with pytest.raises(ValueError, match="Pegelplan"):
        start.check(chain, **{**options, "ask": lambda _: "85 85"})
    assert not options["folder"].exists()


def test_bass_block_uses_same_chain(chain, options):
    first = start.check(chain, **options)
    chain["sweep"].update(startFrequency=15, endFrequency=2000)
    chain["java_output_channel"]["channel"] = "L"
    assert start.check(chain, **{**options, "ask": pytest.fail, "block": 2}) == first


def test_volume_exact_active_endpoint(monkeypatch):
    monkeypatch.setattr(start, "sys", SimpleNamespace(platform="win32"))
    endpoint = SimpleNamespace(GetMasterVolumeLevelScalar=lambda: 0.52, GetMute=lambda: False)
    device = SimpleNamespace(FriendlyName="Test", EndpointVolume=endpoint)
    def devices(flow, state):
        assert state == 1
        return [device] if flow == 1 else [device, device]
    monkeypatch.setattr(start, "import_module", lambda _: SimpleNamespace(
        AudioUtilities=SimpleNamespace(GetAllDevices=devices)))
    assert start.windows_levels({"input": "EXCL: Test", "output": "Test"}) == {"input": 52}
    assert start.windows_levels({"input": "Tes", "output": "Test"}) == {}
    monkeypatch.setattr(start, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(start, "import_module", pytest.fail)
    assert start.windows_levels({}) == {}


def test_session_pauses_then_rechecks(tmp_path, chain, options):
    path = tmp_path / "m.json"
    client = _scripted_client([[]])
    client.get_chain_settings = lambda: chain
    settings = dict(block=1, mic_cache=tmp_path / "mic", start_cache=options["folder"])
    chain["sweep"]["length"] = "256k"
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, [], **settings)
    paused = gs.load_manifest(path)
    assert not paused.entries and paused.start_checks[-1]["status"] == "offen"
    chain["sweep"]["length"] = "512k"
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, ["85 100", "JA", "q"],
         resume=paused, **settings)
    ready = gs.load_manifest(path)
    assert ready.start_checks[-1]["status"] == "bestätigt"
    chain["level"]["value"] = -18
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, [], resume=ready, **settings)
    assert gs.load_manifest(path).start_checks[-1]["status"] == "offen"
