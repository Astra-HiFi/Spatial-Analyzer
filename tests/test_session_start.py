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
    result = json.loads(file.read_bytes())["antworten"]
    # b156, GET ohne Parameter, SHA-256 im Profil (LF) und je Rohantwort im Beleg.
    record = json.loads(file.with_name("rew_get_278_b156_20261221.json").read_bytes())
    result.update({r["pfad"]: r["antwort"] for r in record["abfragen"] if r["lauf"] == 1})
    result["/measurements"] = record["bestand_vorher"]
    return result


@pytest.fixture
def chain(answers):
    paths = dict(CHAIN_SETTINGS_PATHS, java_ref="/audio/java/ref-output-channel")
    result = {k: answers[path] for k, path in paths.items() if path in answers}
    # Gezielte Variation auf die Vorgabe von Block 1. Die Aufnahme selbst hat 0 Hz / 256k.
    result["sweep"] = {**result["sweep"], "startFrequency": 20, "length": "512k"}
    result.update(input_options=answers["/audio/input-options"],
                  java_mapping=answers["/audio/java/output-channel-mapping"],
                  max_measurements=answers["/measurements/max-measurements"], stock_count=0)
    return result


@pytest.fixture
def options(monkeypatch, tmp_path, chain):
    from spatial_analyzer import mic_calibration as mic
    monkeypatch.setattr(start, "windows_levels", lambda _: {"input": 52, "output": 41})
    calibration = mic.confirm(chain, None, tmp_path / "mic", lambda _: "OHNE", print, 90)
    replies = iter(["85 100", "JA"])
    return dict(route="USB", block=1, needed=10, mic=calibration, folder=tmp_path / "routes",
                before=None, ask=lambda _: next(replies), show=lambda _: None)


def test_channel_roles_against_recorded_java_lists():
    # GET ohne Parameter, b156. Quelle und SHA-256 in rew_sweep_fixture.py.
    path = Path(__file__).parents[1] / "docs/belege/rew_java_kanallisten_b156_20261221.json"
    record = json.loads(path.read_bytes())
    rows = record["abfragen"]
    assert all(row["methode"] == "GET" and row["http"] == 200 for row in rows)
    assert [row["antwort"] for row in rows if row["pfad"] == "/measurements"] == [{}, {}]
    values = {row["pfad"]: row["antwort"] for row in rows}
    assert values["/version"]["message"] == "5.40 Beta 156 API 0.9.9"
    outputs = values["/audio/java/output-channels"]
    refs = values["/audio/java/ref-output-channels"]
    assert set(outputs) == {"L", "R", "L+R"} and set(refs) == {"L", "R"}
    current = dict(driver=values["/audio/driver"], timing_reference=values["/measure/timing/reference"],
                   java_output_channel=values["/audio/java/output-channel"],
                   java_ref=values["/audio/java/ref-output-channel"])
    assert gs.java_channel_error(current, "LR") is None
    # Alle Kombinationen der gemeldeten Namen offline durchspielen.
    for output in outputs:
        for ref in refs:
            chain = dict(current, java_output_channel={"channel": output}, java_ref={"channel": ref})
            for role, expected in (("L", "L"), ("R", "R"), ("LR", "L+R")):
                valid = gs.java_channel_error(chain, role) is None
                assert valid == (output == expected and ref == "L")


def test_missing_chain_in_last_entry_keeps_previous_level_comparison():
    from tests.rew_sweep_fixture import sweep_fields

    left = SimpleNamespace(status="completed", channel="L", **sweep_fields("L"))
    gap = SimpleNamespace(status="completed", channel="R", rew_chain=None)
    manifest = SimpleNamespace(entries=[left, gap])
    right = sweep_fields("R")
    chain = right["rew_chain"]
    chain["level"]["value"] -= 1
    messages = []
    during, between, error = gs._sweep_changes(
        manifest, gs.SessionStep("P02", "R", None), chain,
        right["rew_channel_before"], chain, messages.append,
    )
    assert during == [] and error is None
    assert between == ["level"]
    assert any("letzten Messung mit gespeicherter Kette" in line and "level" in line for line in messages)
    assert gap.rew_chain is None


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
    assert "/measurements/max-measurements" not in calls
    calls.clear()
    start_chain = gs.read_rew_chain(client, start=True)
    assert start_chain["input_options"]["highPass"] is False
    assert start_chain["java_mapping"]["mapping"][1]["channelLabel"] == "R"
    assert start_chain["max_measurements"] == 100 and start_chain["stock_count"] == 0
    assert calls.count("/measurements") == 1
    assert not any("/asio/" in p for p in calls)
    answers["/measurements"] = {"1": {}}  # Fehlerinjektion: Eintrag ohne UUID
    assert "stock_count" in gs.read_rew_chain(client, start=True)["nicht_abrufbar"]


def test_start_through_profile_and_transport(answers, monkeypatch):
    # Erst am HTTP-Transport ersetzen. Ein Ersatz von _request übersieht
    # Verwechslungen zwischen Messungs-UUIDs und Pfaden der Sammlung.
    from urllib.parse import urlsplit

    client = ReadOnlyRewClient()
    calls = []

    def request(method, url, **kwargs):
        path = urlsplit(url).path
        assert method == "GET" and not urlsplit(url).query
        calls.append(path)
        if path not in answers:
            raise gs.RewApiError("Nicht in der Aufnahme")
        return SimpleNamespace(status_code=200, json=lambda: answers[path])

    monkeypatch.setattr(client._session, "request", request)
    chain = gs.read_rew_chain(client, start=True)
    assert chain["max_measurements"] == 100
    assert chain["stock_count"] == 0
    assert not {"input_options", "java_mapping", "max_measurements", "stock_count"}.intersection(
        chain["nicht_abrufbar"])
    for path in ("/audio/input-options", "/audio/java/output-channel-mapping",
                 "/measurements/max-measurements"):
        assert calls.count(path) == 1
    with pytest.raises(ValueError):
        client.get_measurement_meta("max-measurements")


@pytest.mark.parametrize("fault", [None, "HTTP 400", "Timeout"])
def test_sweep_evidence_through_http(answers, monkeypatch, fault):
    from urllib.parse import urlsplit
    from requests import Timeout

    client = ReadOnlyRewClient()
    calls = []

    def request(method, url, **kwargs):
        path = urlsplit(url).path
        assert method == "GET" and not urlsplit(url).query
        calls.append(path)
        if fault == "Timeout" and path == "/audio/java/ref-output-channel":
            raise Timeout()
        if fault == "HTTP 400" and path == "/audio/java/output-channel":
            return SimpleNamespace(status_code=400)
        if path not in answers:
            raise gs.RewApiError("Nicht in der Aufnahme")
        return SimpleNamespace(status_code=200, json=lambda: answers[path])

    monkeypatch.setattr(client._session, "request", request)
    chain = gs.read_rew_chain(client)
    for endpoint in ("/audio/java/output-channel", "/audio/java/ref-output-channel",
                     "/measure/timing/reference"):
        assert calls.count(endpoint) == 1
    # Unveränderte GETs belegen L+R mit linker Referenz, niemals P01_L.
    assert gs.java_channel_error(chain, "L")
    assert bool(gs.java_channel_error(chain, "LR")) == bool(fault)
    if fault:
        key = "java_ref" if fault == "Timeout" else "java_output_channel"
        assert key in gs.chain_field_status(chain)["fehlend"]


def test_measurement_during_setup_never_gets_the_new_channel(monkeypatch):
    # Bestand auf Ebene der bereits dekodierten UUIDs variieren.
    client = ReadOnlyRewClient()
    known = {"alt"}
    monkeypatch.setattr(client, "measurement_ids", lambda: {"zu-früh"})
    gs._begin_measurement(client, None, known, True, pytest.fail)
    assert known == {"alt", "zu-früh"}
    measurements = [SimpleNamespace(uuid=u) for u in ("alt", "zu-früh")]
    assert gs.detect_new_measurement(known, measurements).status == "none_found"
    measurements.append(SimpleNamespace(uuid="neu"))
    result = gs.detect_new_measurement(known, measurements)
    assert result.status == "ok" and result.new_measurements[0].uuid == "neu"

    def unreadable():
        raise gs.RewApiError("Bestand fehlt")

    monkeypatch.setattr(client, "measurement_ids", unreadable)
    with pytest.raises(gs.SessionInterrupted):
        gs._begin_measurement(client, None, known, True, lambda _: None)


def test_driver_switch_does_not_bypass_channel_check(chain):
    manifest = SimpleNamespace(start_checks=[{"rew": {"driver": "Java"}}], entries=[])
    step = gs.SessionStep("P01", "L", None)
    chain["driver"]["driver"] = "ASIO"
    problem, evidence = gs._step_channel(manifest, chain, step)
    assert "Treiber" in problem and evidence is None
    # Unveränderter ASIO-Weg bleibt von Hand zu prüfen, ohne Java-Nachweis.
    manifest.start_checks = [{"driver": "ASIO"}]
    assert gs._step_channel(manifest, chain, step) == (None, None)


def test_preliminary_sweep_requires_left_reference(chain):
    _, end, length = gs._SWEEP_TEST["V01"]
    chain["sweep"].update(startFrequency=15, endFrequency=end, length=length)
    chain["java_output_channel"]["channel"] = "L"
    assert gs._sweep_test_error("V01", chain, None) is None
    chain["java_ref"]["channel"] = "R"
    assert "Referenz" in gs._sweep_test_error("V01", chain, None)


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
    "input_options", "java_mapping", "max_measurements", "stock_count",
    "driver", "level", "sample_rate", "timing_reference", "measure_protection", "sweep", "output_cal",
])
def test_missing_stops(chain, options, key):
    del chain[key]
    with pytest.raises(ValueError):
        start.check(chain, **options)
    assert not options["folder"].exists()


@pytest.mark.parametrize(("key", "part", "value"), [
    ("input_options", "highPass", 0), ("input_options", "invert", "false"),
    ("java_mapping", "mapping", []), ("sample_rate", "value", 44100), ("java_ref", "channel", "R"),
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
    ("input_options", "highPass", True), ("input_options", "invert", True),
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


@pytest.mark.parametrize("key,value", [
    ("max_measurements", True), ("max_measurements", {"value": 100}),
    ("max_measurements", 100.0), ("stock_count", -1), ("stock_count", False),
])
def test_unknown_capacity_stops(chain, options, key, value):
    chain[key] = value
    with pytest.raises(ValueError, match="Platzlimit"):
        start.check(chain, **{**options, "ask": pytest.fail})


def test_capacity_exact_then_short_and_resumed(chain, options):
    chain["stock_count"] = 90
    saved = start.check(chain, **options)
    assert saved["capacity"] == {"maximum": 100, "stock": 90, "needed": 10}
    assert "capacity" not in json.loads(start.cache_path(options["folder"], "USB").read_bytes())
    chain["stock_count"] = 91
    resume = {**options, "ask": pytest.fail, "before": saved}
    with pytest.raises(ValueError, match="9 freie Plätze, 10 benötigt"):
        start.check(chain, **resume)
    assert start.check(chain, **{**resume, "needed": 9})["capacity"]["stock"] == 91


@pytest.mark.parametrize("key,value", [
    ("index", 1), ("hardwareChannel", 1), ("hardwareChannel", True), ("channelLabel", "L"),
    ("channelLabel", "X"), ("index", 0),
])
def test_mapping_ambiguous(chain, options, key, value):
    chain["java_mapping"]["mapping"][1][key] = value
    with pytest.raises(ValueError, match="L/R"):
        start.check(chain, **{**options, "ask": pytest.fail})


def test_swapped_outputs_need_confirmation(chain, options):
    messages = []
    saved = start.check(chain, **{**options, "show": messages.append})
    assert any("L 1 → 1, R 2 → 2" in m for m in messages)
    left, right = chain["java_mapping"]["mapping"]
    left["hardwareChannel"], right["hardwareChannel"] = 2, 1
    with pytest.raises(ValueError, match="seit Beginn.*mapping"):
        start.check(chain, **{**options, "before": saved, "ask": pytest.fail})
    with pytest.raises(ValueError, match="nicht bestätigt"):
        start.check(chain, **{**options, "ask": lambda _: ""})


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
    required = ready.start_checks[-1]["capacity"]["needed"]
    assert required > 1
    chain["stock_count"] = 101 - required
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, [], resume=ready, **settings)
    assert "freie Plätze" in gs.load_manifest(path).start_checks[-1]["grund"]
    chain["stock_count"] = 0
    chain["level"]["value"] = -18
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, [], resume=ready, **settings)
    assert gs.load_manifest(path).start_checks[-1]["status"] == "offen"


@pytest.fixture
def calibrated(chain, tmp_path):
    # Gezielte Variation der Aufnahme wie in test_mic_calibration.
    path = tmp_path / "7029991_90deg.txt"
    path.write_text('"Sens Factor =0dB, SERNO: 7029991"\n', encoding="ascii")
    chain["input_cal"]["calDataAllInputs"]["calFilePath"] = str(path)
    return path


def test_display_is_read_only_and_requires_actual_calibration(chain, tmp_path, monkeypatch):
    from spatial_analyzer import session_preparation as prep
    monkeypatch.setattr(start, "windows_levels", lambda _: {})
    opts = dict(block=1, needed=3, folder=tmp_path / "empty")
    absent = prep.compare(chain, **opts)
    assert not absent.ready and "Mikrofondatei" in absent.problem
    path = tmp_path / "7029991_90deg.txt"
    chain["input_cal"]["calDataAllInputs"]["calFilePath"] = str(path)
    assert not prep.compare(chain, **opts).ready
    path.write_text("test", encoding="ascii")
    preview = prep.compare(chain, **opts)
    assert preview.ready and preview.values["file"].status == "pending"
    assert preview.values["protection"].status == "pending"
    assert preview.values["input"].status == "unknown"
    assert not opts["folder"].exists()
    path.unlink()
    assert not prep.compare(chain, **opts).ready


@pytest.mark.parametrize("field", ["driver", "input_cal", "java_mapping", "sample_rate", "sweep",
                                  "timing_reference", "measure_protection", "level", "stock_count"])
def test_display_rejects_unavailable_even_if_value_present(chain, calibrated, field, tmp_path, monkeypatch):
    from spatial_analyzer import session_preparation as prep
    monkeypatch.setattr(start, "windows_levels", lambda _: {})
    chain["nicht_abrufbar"] = [field]
    assert not prep.compare(chain, block=1, needed=1, folder=tmp_path).ready


def test_preview_and_last_read_follow_confirmation(chain, calibrated, monkeypatch):
    from spatial_analyzer import session_preparation as prep, mic_calibration as mic
    monkeypatch.setattr(start, "windows_levels", lambda _: {"input": 52, "output": 41})
    record = mic.confirm(chain, None, calibrated.parent / "newmic", lambda _: "JA", print, 90)
    replies = iter(["85 100", "JA"])
    opts = dict(block=1, needed=2, folder=calibrated.parent / "routes")
    saved = start.check(chain, **opts, route="USB", mic=record, before=None,
                        ask=lambda _: next(replies), show=lambda _: None)
    opts["before"] = saved
    shown = prep.compare(chain, **opts)
    assert shown.ready and all(shown.values[k].status == "ok" for k in ("chain", "file", "protection", "capacity"))
    prep.verify(chain, saved, 1, 2)
    monkeypatch.setattr(start, "windows_levels", lambda _: {"input": 65})
    shown = prep.compare(chain, **opts)
    assert shown.ready and shown.values["input"].status == "warning"
    assert shown.values["output"].status == "unknown"
    assert not prep.compare(chain, **{**opts, "block": 2}).ready
    chain["measure_protection"]["clippingAbort"] = False
    assert not prep.compare(chain, **opts).ready
    with pytest.raises(ValueError):
        prep.verify(chain, saved, 1, 2)
    chain["measure_protection"]["clippingAbort"] = True
    calibrated.write_text("changed", encoding="ascii")
    shown = prep.compare(chain, **opts)
    assert not shown.ready and shown.values["file"].status == "error"
    with pytest.raises(ValueError, match="geändert"):
        prep.verify(chain, saved, 1, 2)


def test_final_read_in_session_prevents_drift_before_prompt(chain, calibrated, tmp_path, monkeypatch):
    from copy import deepcopy
    monkeypatch.setattr(start, "windows_levels", lambda _: {})
    path = tmp_path / "m.json"
    client = _scripted_client([[]])
    changed = deepcopy(chain)
    changed["measure_protection"]["clippingAbort"] = False
    reads = iter([chain, changed])
    client.get_chain_settings = lambda: next(reads)
    events = []
    _run(gs.PROFILES["wohnzimmer"], client, path, tmp_path, ["JA", "85 100", "JA"],
         block=1, mic_cache=tmp_path / "mic", mic_angle=90, start_cache=tmp_path / "routes", window_start=True,
         progress_fn=lambda kind, data: events.append(kind))
    report = gs.load_manifest(path)
    assert "paused" in events and "startup" not in events and not report.entries
    assert report.start_checks[-1]["status"] == "offen"
    assert "Clipping" in report.start_checks[-1]["grund"]


def test_window_start_preserves_checks_across_pause_and_stops_on_changed_volume(chain, calibrated, tmp_path, monkeypatch):
    from spatial_analyzer import session_preparation as prep
    monkeypatch.setattr(start, "windows_levels", lambda _: {})
    path = tmp_path / "block.json"
    folder = tmp_path / "routes"
    comparison = prep.compare(chain, block=1, needed=10, folder=folder)
    checks = dict(signature=comparison.signature, manual={"volume": 37, "temperature": 22.1},
                  test={"peak_times_s": [0,0,0], "signal_to_noise_db": [40,45,41]})
    client = _scripted_client([[]])
    client.get_chain_settings = lambda: chain
    kwargs = dict(block=1, mic_cache=tmp_path / "mic", mic_angle=90, start_cache=folder,
                  window_start=True, window_checks=checks, progress_fn=lambda *a: None,
                  ask_device_settings=True)
    profile = gs.PROFILES["wohnzimmer"]
    device = [""] * (1 + len(set(profile.settings_fields) - set(gs._KEF_SUB)))
    _run(profile, client, path, tmp_path, [*device, "JA", "85 100", "JA", "q"], **kwargs)
    first = gs.load_manifest(path)
    assert first.start_checks[-1]["selbstpruefung"] == checks["manual"]
    assert first.start_checks[-1]["testmessung"] == checks["test"]
    device[1] = "38"
    _run(profile, client, path, tmp_path, device, resume=first, **kwargs)
    resumed = gs.load_manifest(path)
    assert resumed.start_checks[-1]["status"] == "offen" and not resumed.entries
    assert "Lautstärke" in resumed.start_checks[-1]["grund"]
    assert resumed.start_checks[0] == first.start_checks[0]


def test_setup_reads_only_recorded_gets(answers, monkeypatch, tmp_path):
    from urllib.parse import urlsplit
    from spatial_analyzer import session_preparation as prep, rew_client, rew_sperre
    from requests import Session

    monkeypatch.setattr(rew_sperre, "_pfad", lambda: tmp_path / "lock")
    calls = []

    def request(self, method, url, **kwargs):
        parsed = urlsplit(url)
        assert method == "GET" and not parsed.query
        if parsed.port != 4735 or parsed.path not in answers:
            raise gs.RewApiError("Nicht in der Aufnahme")
        calls.append(parsed.path)
        data = answers[parsed.path]
        return SimpleNamespace(status_code=200, text=json.dumps(data), json=lambda: data)

    monkeypatch.setattr(Session, "request", request)
    for url in (None, rew_client.DEFAULT_BASE_URL):
        result = prep.read(url, block=1, needed=5, folder=tmp_path)
        assert not result.ready and result.port == "4735"
        assert result.values["sweep"].status == "error"
        assert result.values["capacity"].actual == "100"
    assert calls.count("/measurements") == 2
    assert not start.cache_path(tmp_path, "USB").exists()


@pytest.mark.parametrize("length,status", [("256k", "error"), (None, "unknown"), ("512k", "ok")])
@pytest.mark.parametrize("block", [1, 2, 3, 4])
def test_setup_length_and_band_are_independent(chain, calibrated, block, length, status, tmp_path, monkeypatch):
    from spatial_analyzer import session_preparation as prep

    monkeypatch.setattr(start, "windows_levels", lambda _: {})
    opts = dict(block=block, needed=1, folder=tmp_path)
    low, high = (20, 20000) if block in (1, 4) else (15, 2000)
    chain["sweep"].update(startFrequency=low, endFrequency=high, length=length)
    result = prep.compare(chain, **opts)
    assert result.values["sweep_length"] == prep.Value(length or "", status)
    assert result.values["sweep"] == prep.Value(f"{low}–{high} Hz", "ok")
    assert result.ready == (length == "512k")
    chain["sweep"].update(startFrequency=0, length="512k")
    result = prep.compare(chain, **opts)
    assert result.values["sweep_length"].status == "ok"
    assert not result.ready and result.values["sweep"].status == "error"
    chain["nicht_abrufbar"] = ["sweep"]
    result = prep.compare(chain, **opts)
    assert not result.ready
    for name in ("sweep", "sweep_length"):
        assert result.values[name] == prep.Value("", "unknown")


def _abweichung(chain, fault):
    if fault in ("splLimitAbort", "clippingAbort"):
        chain["measure_protection"][fault] = False
    elif fault == "grenze":
        chain["measure_protection"]["dBSPLLimit"] += 1
    elif fault == "laenge":
        chain["sweep"]["length"] = "256k"
    elif fault == "band":
        chain["sweep"]["startFrequency"] = 10
    elif fault == "pegel":
        chain["level"]["value"] += 3
    elif fault == "einheit":
        chain["level"]["unit"] = "dB"
    elif fault == "fehlt":
        chain["measure_protection"] = None
    elif fault == "ausfall":
        # Auch ein zurückgebliebener Wert ist dann kein Nachweis.
        chain["nicht_abrufbar"] = ["level"]
    else:
        assert fault is None


@pytest.mark.parametrize("fault", [
    None, "splLimitAbort", "clippingAbort", "grenze", "fehlt", "ausfall", "pegel", "einheit", "laenge", "band",
])
@pytest.mark.parametrize("when", ["kanal", "wiederholung", "naechster", "nachher", "2b-vorher", "2b-nachher"])
def test_protection_each_attempt(tmp_path, chain, options, fault, when):
    from copy import deepcopy
    from spatial_analyzer.mic_calibration import NO_CAL
    from tests.test_guided_session import _meta

    # Gleiche GET-Vorlage wie beim Starttest. Die bewusst falschen Zustände
    # werden erst nach der Bestätigung eingespielt. Soll steht im Startbericht.
    eq = when.startswith("2b")
    if eq:
        chain["sweep"].update(startFrequency=15, endFrequency=2000)
    chain["java_output_channel"] = {"channel": "L"}
    first, changed = deepcopy(chain), deepcopy(chain)
    after = when.endswith("nachher")
    if when == "kanal":
        first["java_output_channel"]["channel"] = "L+R"
    if when == "naechster":
        changed["java_output_channel"]["channel"] = "R"
    _abweichung(changed, fault)
    readings = [first, first, changed] if when == "naechster" else [first, changed]
    # Nach einer Übernahme oder Verwerfung Pause bei der nächsten Frage.
    following = deepcopy(chain)
    if not eq and not fault:
        following["java_output_channel"]["channel"] = "R"
    if after:
        readings.append(following)
    client = _scripted_client([[]])
    measurement = _meta("u1")
    measurement.raw["micCalPath"] = NO_CAL
    requests = []
    recorded = []
    client.list_measurements = lambda: recorded.copy()
    client.get_chain_settings = lambda: readings.pop(0)

    def reply(prompt):
        if "Pegelplan:" in prompt:
            return "85 100"
        if "laut Pegelplan" in prompt:
            return "JA"
        if "erneut prüfen" in prompt or prompt == gs.KEEP_OR_DISCARD_PROMPT:
            return ""
        assert prompt == gs.PROMPT_TEXT, prompt
        requests.append(prompt)
        if len(requests) == 1:
            if after or when == "naechster":
                recorded.append(measurement)
                return ""
            if when != "kanal":
                return "r"
        return "q"

    path = tmp_path / "m.json"
    messages = []
    settings = dict(port_state="offen", signal_path="APO") if eq else dict(block=1)
    gs.run_guided_session(
        gs.PROFILES["session2b" if eq else "wohnzimmer"], use_aba=False, client=client,
        manifest_path=path, notes_dir=tmp_path / "notes", kef_host=None, dry_run=False,
        input_fn=reply, print_fn=messages.append, mic_cache=tmp_path / "mic",
        start_cache=options["folder"], **settings,
    )
    result = gs.load_manifest(path)
    assert not readings
    if after:
        assert len(result.entries) == (0 if fault else 1)
        assert any("Messung verworfen" in s for s in messages) == bool(fault)
    else:
        assert len(requests) == int(when != "kanal") + int(not fault)
        assert any("Pause vor dem Sweep" in s for s in messages) == bool(fault)
        assert len(result.entries) == int(when == "naechster")
    if not fault:
        assert not any("WARNUNG vor dem Sweep" in s for s in messages)
