import base64
import struct

import numpy as np
import pytest

from spatial_analyzer.rew_client import (
    ReadOnlyRewClient,
    RewApiError,
    decode_big_endian_float32,
    decode_frequency_response,
    decode_impulse_response,
)


def _b64(*values: float) -> str:
    return base64.b64encode(struct.pack(f">{len(values)}f", *values)).decode("ascii")


class TestDecodeBigEndianFloat32:
    def test_roundtrip(self):
        values = np.array([1.0, -2.5, 3.14159], dtype=np.float32)
        raw = struct.pack(">3f", *values)
        decoded = decode_big_endian_float32(raw)
        np.testing.assert_allclose(decoded, values, rtol=1e-6)

    def test_rejects_invalid_length(self):
        with pytest.raises(RewApiError):
            decode_big_endian_float32(b"\x00\x01\x02")

    def test_empty_bytes_gives_empty_array(self):
        result = decode_big_endian_float32(b"")
        assert result.size == 0


class TestReadOnlyRewClientGetOnly:
    def test_no_write_methods_exist(self):
        # Diese Klasse darf keine Methoden anbieten, die auf POST/PUT/DELETE
        # oder REW-Prozesskommandos hindeuten (siehe docs/SPECIFICATION.md
        # Abschnitt 2, "REW-API-Sicherheit").
        forbidden_substrings = ("post", "put", "delete", "trigger", "run_sweep", "start_sweep")
        client = ReadOnlyRewClient()
        public_methods = [m for m in dir(client) if not m.startswith("_")]
        for method_name in public_methods:
            lowered = method_name.lower()
            for forbidden in forbidden_substrings:
                assert forbidden not in lowered, (
                    f"Methode {method_name} enthaelt verbotenes Schluesselwort "
                    f"'{forbidden}' - Client muss strikt GET-only bleiben."
                )

    def test_require_uuid_rejects_empty_string(self):
        with pytest.raises(ValueError):
            ReadOnlyRewClient()._require_uuid("")

    @pytest.mark.parametrize("kennung", ["1", "0", "42", "-1", " 1", "1\n", "../x", "a/b", "a?b", None, 1, True])
    def test_require_uuid_rejects_index_and_path_characters(self, kennung):
        # Befund 19.12.: "1" wurde als Messungskennung akzeptiert.
        with pytest.raises(ValueError, match="UUID"):
            ReadOnlyRewClient()._require_uuid(kennung)

    def test_require_uuid_accepts_rew_uuid(self):
        ReadOnlyRewClient()._require_uuid("3f2504e0-4f89-11d3-9a0c-0305e82c3301")

    def test_require_uuid_accepts_nonempty_string(self):
        # sollte nicht werfen
        ReadOnlyRewClient()._require_uuid("abc-123")

    def test_request_method_is_hardcoded_to_get(self):
        import inspect

        source = inspect.getsource(ReadOnlyRewClient._request)
        assert "_ALLOWED_METHOD" in source
        from spatial_analyzer.rew_client import _ALLOWED_METHOD

        assert _ALLOWED_METHOD == "GET"


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, content=b""):
        self.status_code = status_code
        self._json_data = json_data
        self.content = content

    def json(self):
        return self._json_data


class TestReadOnlyRewClientWithMockedTransport:
    """Testet die fachliche Logik (UUID-Pflicht, JSON-Parsing, Fehlerpfade)
    ohne eine echte REW-Instanz zu benoetigen."""

    def test_list_measurements_parses_uuid_and_sweep_flag(self, monkeypatch):
        client = ReadOnlyRewClient()
        fake_data = [
            {"uuid": "u1", "title": "Sofa L", "hasImpulseResponse": True},
            {"id": "u2", "title": "Sofa R", "hasImpulseResponse": False},
            {"title": "ohne id"},
        ]

        def fake_request(path, raw=False):
            assert path == "/measurements"
            return fake_data

        monkeypatch.setattr(client, "_request", fake_request)
        result = client.list_measurements()
        assert [m.uuid for m in result] == ["u1", "u2"]
        assert result[0].is_sweep is True
        assert result[1].is_sweep is False

    def test_list_measurements_supports_rew_540_dict_format(self, monkeypatch):
        client = ReadOnlyRewClient()
        fake_data = {
            "1": {"uuid": "u1", "title": "Sofa L", "hasImpulseResponse": True},
            "2": {"uuid": "u2", "title": "Sofa R", "hasImpulseResponse": False},
            "3": {"title": "ohne uuid"},
        }
        monkeypatch.setattr(client, "_request", lambda path, raw=False: fake_data)
        result = client.list_measurements()
        # Dict-Schluessel (Index) wird nie als UUID verwendet.
        assert [m.uuid for m in result] == ["u1", "u2"]
        assert result[0].is_sweep is True
        assert result[1].title == "Sofa R"

    def test_get_ir_windows_uses_uuid_path_and_decodes(self, monkeypatch):
        client = ReadOnlyRewClient()
        calls = []

        def fake_request(path, raw=False):
            calls.append((path, raw))
            return {"addFDW": False, "addMTW": True}

        monkeypatch.setattr(client, "_request", fake_request)
        out = client.get_ir_windows("u1")
        assert calls == [("/measurements/u1/ir-windows", False)]
        assert out["add_fdw"] is False and out["add_mtw"] is True

    def test_get_ir_windows_requires_uuid(self):
        with pytest.raises(ValueError):
            ReadOnlyRewClient().get_ir_windows("")

    def test_list_measurements_supports_wrapped_dict_and_empty(self, monkeypatch):
        client = ReadOnlyRewClient()
        payloads = iter([{"measurements": {"1": {"uuid": "u9"}}}, {}, []])
        monkeypatch.setattr(client, "_request", lambda path, raw=False: next(payloads))
        assert [m.uuid for m in client.list_measurements()] == ["u9"]
        assert client.list_measurements() == []
        assert client.list_measurements() == []

    def test_get_measurement_meta_requires_uuid(self):
        client = ReadOnlyRewClient()
        with pytest.raises(ValueError):
            client.get_measurement_meta("")

    def test_get_frequency_response_requests_unsmoothed_and_decodes(self, monkeypatch):
        # Struktur wie am echten REW V5.20.13 beobachtet (28.11.2026), Werte gekuerzt.
        client = ReadOnlyRewClient()
        seen_paths = []
        payload = {
            "unit": "SPL",
            "smoothing": "None",
            "startFreq": 20.0,
            "freqStep": 0.5,
            "magnitude": _b64(53.81, 53.89, 53.97),
            "phase": _b64(134.9, 137.2, 139.7),
        }

        def fake_request(path, raw=False):
            seen_paths.append(path)
            return payload

        monkeypatch.setattr(client, "_request", fake_request)
        result = client.get_frequency_response("uuid-xyz")
        assert seen_paths == ["/measurements/uuid-xyz/frequency-response?smoothing=None"]
        np.testing.assert_allclose(result["freq_hz"], [20.0, 20.5, 21.0])
        np.testing.assert_allclose(result["spl_db"], [53.81, 53.89, 53.97], rtol=1e-6)
        np.testing.assert_allclose(result["phase_deg"], [134.9, 137.2, 139.7], rtol=1e-6)
        assert result["smoothing"] == "None"

    def test_decode_frequency_response_log_spacing(self):
        result = decode_frequency_response(
            {"startFreq": 20.0, "ppo": 2, "magnitude": _b64(1.0, 2.0, 3.0)}
        )
        np.testing.assert_allclose(result["freq_hz"], [20.0, 20.0 * 2**0.5, 40.0])
        assert result["phase_deg"] is None

    @pytest.mark.parametrize(
        "payload",
        [
            {"startFreq": 20.0, "magnitude": "AAAA"},  # weder ppo noch freqStep
            {"startFreq": 20.0, "ppo": 96},  # magnitude fehlt
            {"startFreq": 20.0, "ppo": 96, "magnitude": "nicht base64!"},
            {"startFreq": 20.0, "ppo": 96, "magnitude": _b64(1.0, 2.0), "phase": _b64(1.0)},
            {"startFreq": 0.0, "ppo": 96, "magnitude": _b64(1.0)},
            {"ppo": 96, "magnitude": _b64(1.0)},
            [],
        ],
    )
    def test_decode_frequency_response_rejects_invalid(self, payload):
        with pytest.raises(RewApiError):
            decode_frequency_response(payload)

    def test_get_impulse_response_decodes_json_base64(self, monkeypatch):
        # REW liefert die IR als JSON mit Base64-Feld `data`, nicht als rohe Bytes.
        client = ReadOnlyRewClient()
        payload = {
            "unit": "percent",
            "startTime": -0.01,
            "sampleInterval": 1 / 44100,
            "sampleRate": 44100.0,
            "timingReference": "Keine Timing-Referenz",
            "data": _b64(1.0, -2.0),
        }

        def fake_request(path, raw=False):
            assert raw is False
            assert path == "/measurements/uuid-xyz/impulse-response?normalised=true"
            return payload

        monkeypatch.setattr(client, "_request", fake_request)
        result = client.get_impulse_response("uuid-xyz")
        np.testing.assert_allclose(result["samples"], [1.0, -2.0])
        assert result["sample_interval_s"] == pytest.approx(1 / 44100)
        assert result["start_time_s"] == -0.01
        assert result["sample_rate_hz"] == 44100.0
        assert result["timing_reference"] == "Keine Timing-Referenz"
        np.testing.assert_allclose(client.get_impulse_response_raw("uuid-xyz"), [1.0, -2.0])

    def test_decode_impulse_response_rejects_invalid(self):
        with pytest.raises(RewApiError):
            decode_impulse_response({"startTime": 0.0, "sampleInterval": 0.0, "data": _b64(1.0)})
        with pytest.raises(RewApiError):
            decode_impulse_response({"startTime": 0.0, "sampleInterval": 1e-5})

    def test_invalid_json_raises_rew_api_error(self, monkeypatch):
        client = ReadOnlyRewClient()

        class _BadJsonResponse:
            status_code = 200
            content = b"kein json"

            def json(self):
                raise ValueError("kein JSON")

        class _Session:
            def request(self, method, url, timeout, allow_redirects):
                assert allow_redirects is False
                return _BadJsonResponse()

        monkeypatch.setattr(client, "_session", _Session())
        with pytest.raises(RewApiError, match="kein gueltiges JSON"):
            client.get_version()

    @pytest.mark.parametrize("rate", [True, float("nan"), float("inf"), 0.0, "44100"])
    def test_decode_impulse_response_rejects_invalid_sample_rate(self, rate):
        with pytest.raises(RewApiError):
            decode_impulse_response(
                {"startTime": 0.0, "sampleInterval": 1e-5, "sampleRate": rate, "data": _b64(1.0)}
            )

    def test_non_200_status_raises_rew_api_error(self, monkeypatch):

        client = ReadOnlyRewClient()

        class _Session:
            def request(self, method, url, timeout, allow_redirects):
                assert allow_redirects is False
                assert method == "GET"
                return _FakeResponse(status_code=404)

        monkeypatch.setattr(client, "_session", _Session())
        with pytest.raises(RewApiError, match="HTTP 404"):
            client.get_version()

    def test_network_exception_is_wrapped_as_rew_api_error(self, monkeypatch):
        import requests

        client = ReadOnlyRewClient()

        class _Session:
            def request(self, method, url, timeout, allow_redirects):
                assert allow_redirects is False
                raise requests.ConnectionError("boom")

        monkeypatch.setattr(client, "_session", _Session())
        with pytest.raises(RewApiError, match="boom"):
            client.get_version()


class TestDecodeIrWindows:
    REAL_540 = {  # REW 5.40 Beta 135, API 0.9.8, 29.11.2026
        "leftWindowType": "Tukey 0.25", "rightWindowType": "Rectangular",
        "leftWindowWidthms": 500.0, "rightWindowWidthms": 500.0,
        "refTimems": 0.0, "addFDW": False, "addMTW": False,
    }

    def test_real_format(self):
        from spatial_analyzer.rew_client import decode_ir_windows
        out = decode_ir_windows(self.REAL_540)
        assert out["add_fdw"] is False and out["add_mtw"] is False
        assert out["raw"] == self.REAL_540

    @pytest.mark.parametrize("value", ["false", 0, None])
    def test_non_bool_flags_become_unknown(self, value):
        from spatial_analyzer.rew_client import decode_ir_windows
        out = decode_ir_windows({**self.REAL_540, "addFDW": value})
        assert out["add_fdw"] is None

    def test_missing_flags_become_unknown(self):
        from spatial_analyzer.rew_client import decode_ir_windows
        out = decode_ir_windows({})
        assert out["add_fdw"] is None and out["add_mtw"] is None

    def test_non_object_rejected(self):
        from spatial_analyzer.rew_client import RewApiError, decode_ir_windows
        with pytest.raises(RewApiError):
            decode_ir_windows([])


class TestGetVersion:
    def test_reads_message(self, monkeypatch):
        client = ReadOnlyRewClient()
        calls = []

        def fake(path, raw=False):
            calls.append(path)
            return {"message": " 5.40 Beta 135 API 0.9.8 "}

        monkeypatch.setattr(client, "_request", fake)
        assert client.get_version() == "5.40 Beta 135 API 0.9.8"
        assert calls == ["/version"]

    @pytest.mark.parametrize("data", [{}, {"message": ""}, {"message": 5}, ["x"], None])
    def test_missing_message_raises(self, monkeypatch, data):
        client = ReadOnlyRewClient()
        monkeypatch.setattr(client, "_request", lambda path, raw=False: data)
        with pytest.raises(RewApiError):
            client.get_version()


class TestGetDistortionSettings:
    def test_reads_three_endpoints_get_only(self, monkeypatch):
        client = ReadOnlyRewClient()
        calls = []

        def fake(path, raw=False):
            calls.append(path)
            return {"path": path}

        monkeypatch.setattr(client, "_request", fake)
        result = client.get_distortion_settings()
        assert calls == [
            "/rta/distortion-configuration",
            "/audio/input-distortion-compensation-polynomial",
            "/audio/output-distortion-compensation-polynomial",
        ]
        assert set(result) == {"figures", "input_polynomial", "output_polynomial"}
        assert result["figures"] == {"path": "/rta/distortion-configuration"}

    def test_failed_endpoint_becomes_none_not_error(self, monkeypatch):
        client = ReadOnlyRewClient()

        def fake(path, raw=False):
            if "output" in path:
                raise RewApiError("HTTP 404")
            return ["kein", "dict"] if "input" in path else {"ok": 1}

        monkeypatch.setattr(client, "_request", fake)
        assert client.get_distortion_settings() == {
            "figures": {"ok": 1},
            "input_polynomial": None,
            "output_polynomial": None,
        }


def _patch_port_finder_session(monkeypatch, fake_get):
    """Ersetzt die lokale Session des Portfinders durch eine Attrappe mit fake_get."""
    from spatial_analyzer import rew_client

    class _Session:
        def request(self, method, url, timeout, allow_redirects):
            assert method == "GET"
            assert allow_redirects is False
            return fake_get(url, timeout)

        def close(self):
            pass

    monkeypatch.setattr(rew_client, "local_http_session", _Session)


class TestFindRewBaseUrl:
    def test_skips_busy_ports_and_requires_unique_rew(self, monkeypatch):
        import requests as _requests

        from spatial_analyzer import rew_client

        class _R:
            def __init__(self, code, text):
                self.status_code, self.text = code, text

        def fake_get(url, timeout):
            if ":4735/" in url:
                raise _requests.ConnectionError("belegt")
            if ":4736/" in url:
                return _R(200, "API eines fremden Dienstes")
            return _R(200, '{"message": "5.40 Beta 154 API 0.9.9"}')

        _patch_port_finder_session(monkeypatch, fake_get)
        assert rew_client.find_rew_base_url(ports=(4735, 4736, 4737)) == "http://localhost:4737"
        with pytest.raises(RewApiError, match="Mehrere"):
            rew_client.find_rew_base_url(ports=(4737, 4738))

    def test_none_when_nothing_answers(self, monkeypatch):
        import requests as _requests

        from spatial_analyzer import rew_client

        def fake_get(url, timeout):
            raise _requests.ConnectionError("aus")

        _patch_port_finder_session(monkeypatch, fake_get)
        assert rew_client.find_rew_base_url() is None


class TestLocalOnlyTransport:
    """REW laeuft lokal: keine fremden Hosts, keine Proxys, keine Weiterleitungen."""

    @pytest.mark.parametrize(
        "url",
        ["http://localhost:4735", "http://localhost:4737/", "http://127.0.0.1:4735", "http://[::1]:4735"],
    )
    def test_accepts_loopback(self, url):
        from spatial_analyzer.rew_client import require_local_base_url

        assert require_local_base_url(url) == url.rstrip("/")

    @pytest.mark.parametrize(
        "url",
        [
            "http://example.com:4735",
            "http://192.168.1.10:4735",
            "https://localhost:4735",
            "http://localhost",
            "http://user:pw@localhost:4735",
            "http://localhost:4735/api",
            "http://localhost.example.com:4735",
            "http://localhost:99999",
            "localhost:4735",
        ],
    )
    def test_rejects_non_local(self, url):
        from spatial_analyzer.rew_client import RewApiError, require_local_base_url

        with pytest.raises(RewApiError):
            require_local_base_url(url)

    def test_client_rejects_remote_base_url(self):
        from spatial_analyzer.rew_client import RewApiError

        with pytest.raises(RewApiError):
            ReadOnlyRewClient(base_url="http://example.com:4735")

    def test_client_session_ignores_environment_proxies(self):
        assert ReadOnlyRewClient()._session.trust_env is False

    def test_request_disables_redirects(self, monkeypatch):
        calls = []

        class _Session:
            def request(self, **kwargs):
                calls.append(kwargs)
                return _FakeResponse(json_data={"message": "5.40 API 0.9.9"})

        client = ReadOnlyRewClient()
        monkeypatch.setattr(client, "_session", _Session())
        client.get_version()
        assert calls[0]["allow_redirects"] is False

    def test_redirect_response_is_an_error(self, monkeypatch):
        from spatial_analyzer.rew_client import RewApiError

        class _Session:
            def request(self, **kwargs):
                return _FakeResponse(status_code=302)

        client = ReadOnlyRewClient()
        monkeypatch.setattr(client, "_session", _Session())
        with pytest.raises(RewApiError):
            client.get_version()

    def test_port_finder_uses_local_session_without_redirects(self, monkeypatch):
        from spatial_analyzer import rew_client

        seen = []

        class _Resp:
            status_code = 200
            text = '{"message": "5.40 Beta 156 API 0.9.9"}'

        class _Session:
            trust_env = True

            def request(self, method, url, **kwargs):
                assert method == "GET"
                seen.append((url, kwargs))
                return _Resp()

            def close(self):
                pass

        fake = _Session()

        def _factory():
            fake.trust_env = False
            return fake

        monkeypatch.setattr(rew_client, "local_http_session", _factory)
        assert rew_client.find_rew_base_url(ports=(4737,)) == "http://localhost:4737"
        assert seen == [("http://localhost:4737/version", {"timeout": 1.0, "allow_redirects": False})]
        assert fake.trust_env is False

    def test_port_finder_rejects_remote_host(self):
        from spatial_analyzer.rew_client import RewApiError, find_rew_base_url

        with pytest.raises(RewApiError):
            find_rew_base_url(host="example.com", ports=(4735,))


class TestGetChainSettings:
    def test_reads_all_chain_endpoints_get_only(self, monkeypatch):
        from spatial_analyzer.rew_client import CHAIN_SETTINGS_PATHS

        client = ReadOnlyRewClient()
        calls = []

        def fake(path, raw=False):
            calls.append(path)
            return {"path": path}

        monkeypatch.setattr(client, "_request", fake)
        result = client.get_chain_settings()
        assert calls == list(CHAIN_SETTINGS_PATHS.values())
        assert set(result) == set(CHAIN_SETTINGS_PATHS) | {"nicht_abrufbar"}
        assert result["nicht_abrufbar"] == []
        assert "/measure/protection-options" in calls and "/audio/java/input-channel" in calls

    def test_failed_endpoint_becomes_none_scalars_are_kept(self, monkeypatch):
        client = ReadOnlyRewClient()

        def fake(path, raw=False):
            if "/asio/" in path:
                raise RewApiError("HTTP 400")
            if path == "/measure/timing/reference":
                return "None"
            if path == "/measure/timing/offset":
                return 0.0
            return {"ok": 1}

        monkeypatch.setattr(client, "_request", fake)
        result = client.get_chain_settings()
        assert result["nicht_abrufbar_gruende"]["asio_device"] == "HTTP 400"
        assert result["asio_device"] is None and result["asio_ref_input"] is None
        assert result["timing_reference"] == "None"
        assert result["timing_offset"] == 0.0
        assert result["driver"] == {"ok": 1}


# --- Glaettung immer pruefen (Nutzervorgabe 19.12.2026) ---------------------

def _gd_payload(**over):
    p = {"unit": "s", "smoothing": "None", "startFreq": 5.859375,
         "freqStep": 0.3662109, "magnitude": _b64(0.01, 0.01, 0.0101)}
    p.update(over)
    return p


def test_get_group_delay_fordert_ungeglaettet_an_und_dekodiert(monkeypatch):
    client = ReadOnlyRewClient()
    seen = []

    def fake(path, raw=False):
        seen.append(path)
        return _gd_payload()

    monkeypatch.setattr(client, "_request", fake)
    u = "12345678-1234-1234-1234-123456789abc"
    r = client.get_group_delay(u)
    assert seen == [f"/measurements/{u}/group-delay?smoothing=None"]
    np.testing.assert_allclose(r["group_delay_s"], [0.01, 0.01, 0.0101], rtol=1e-6)
    np.testing.assert_allclose(r["freq_hz"][1] - r["freq_hz"][0], 0.3662109, rtol=1e-6)


@pytest.mark.parametrize("over", [
    {"smoothing": "1/6"},                                   # REW hat geglaettet
    {"smoothing": None},                                    # Feld fehlt
    {"freqStep": None, "ppo": 96},                          # log. Raster = geglaettet
    {"ppo": 96},                                            # beides gemeldet
    {"unit": "ms"},                                         # falsche Einheit
    {"phase": _b64(1.0, 2.0, 3.0)},                         # unerwartetes Feld
])
def test_get_group_delay_lehnt_geglaettet_oder_fremd_ab(monkeypatch, over):
    client = ReadOnlyRewClient()
    monkeypatch.setattr(client, "_request", lambda path, raw=False: _gd_payload(**over))
    with pytest.raises(RewApiError):
        client.get_group_delay("12345678-1234-1234-1234-123456789abc")


@pytest.mark.parametrize("over", [
    {"smoothing": "Psy"}, {"smoothing": None}, {"freqStep": None, "ppo": 48},
])
def test_get_frequency_response_lehnt_geglaettete_antwort_ab(monkeypatch, over):
    client = ReadOnlyRewClient()
    p = {"unit": "SPL", "smoothing": "None", "startFreq": 20.0, "freqStep": 0.5,
         "magnitude": _b64(1.0, 2.0)}
    p.update(over)
    monkeypatch.setattr(client, "_request", lambda path, raw=False: {k: v for k, v in p.items() if v is not None})
    with pytest.raises(RewApiError, match="Glaettung|Raster"):
        client.get_frequency_response("12345678-1234-1234-1234-123456789abc")

def test_chain_profile_denial_is_visible_without_raw_error(monkeypatch):
    client = ReadOnlyRewClient()

    def blocked(path):
        raise RewApiError(f"REW: {path} ohne Profilfreigabe")

    monkeypatch.setattr(client, "_request", blocked)
    result = client.get_chain_settings()
    assert result["driver"] is None
    assert "driver" in result["nicht_abrufbar"]
    assert result["nicht_abrufbar_gruende"]["driver"] == "Profilfreigabe fehlt"
    assert set(result["nicht_abrufbar_gruende"]) == set(result["nicht_abrufbar"])
