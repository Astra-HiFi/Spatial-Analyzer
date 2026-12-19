"""G1 (#233): Gegenproben ohne Verbindung zu REW."""
from types import SimpleNamespace

import pytest

from spatial_analyzer import rew_client as rc
from spatial_analyzer.rew_workspace import RewStepError, RewWorkspace, http_transport
from tests.test_rew_workspace import FakeRew, H, _testprofil

UID = "00000000-0000-4000-8000-000000000001"
TARGET = "/measurements/" + UID
PROCESS = "/measurements/process-measurements"


class Http:
    version = "5.40 Beta 154 API 0.9.9"

    def __init__(self):
        self.calls = []

    def request(self, method, url, allow_redirects, **kwargs):
        assert not allow_redirects
        self.calls.append((method, url))
        data = {"message": self.version} if url.endswith("/version") else []
        if url.endswith("/measurements"):
            data = {"1": {"uuid": UID}}
        return SimpleNamespace(status_code=200, content=b"json", json=lambda: data)


@pytest.fixture
def http(monkeypatch):
    fake = Http()
    monkeypatch.setattr(rc, "local_http_session", lambda: fake)
    return fake


@pytest.mark.parametrize("method,path,body", [
    ("POST", PROCESS, {"processName": "RMS average", "measurementUUIDs": [UID]}),
    ("PUT", TARGET, {"title": "T"}), ("DELETE", TARGET, None),
    ("POST", "/audio/samplerate", 48000), ("GET", "/version", {"command": "x"}),
    ("POST", "/measure/command", {"command": "Start"}),
])
def test_raw_transport_has_no_write_access(http, method, path, body):
    with pytest.raises(rc.RewApiError):
        http_transport(rc.DEFAULT_BASE_URL)(method, path, body)
    assert not http.calls


def test_reads_require_profile_and_version(http):
    client = rc.ReadOnlyRewClient()
    for path in ["/unknown", TARGET + "/rt60", TARGET + "/frequency-response?ppo=96"]:
        with pytest.raises(rc.RewApiError):
            client._request(path)
    assert all(url.endswith("/version") for _, url in http.calls)
    assert client._request("/application/errors") == []
    http.version = "andere Version"
    with pytest.raises(rc.RewApiError, match="Version"):
        client._request("/application/errors")
    assert sum(url.endswith("/application/errors") for _, url in http.calls) == 1


@pytest.mark.parametrize("method,path,body", [
    ("POST", TARGET + "/command", {"command": "Match target"}),
    ("POST", TARGET + "/eq/command", {"command": "Smooth"}),
    ("PUT", TARGET + "/command", {"command": "Smooth"}),
    ("POST", TARGET + "/command", {"command": "Delete"}),
    ("POST", TARGET + "/command", {"command": "Smooth", "parameters": {"measurementIndices": [1]}}),
    ("DELETE", TARGET + "2", None),
])
def test_wrong_combination_blocked(method, path, body):
    grant = rc._Release(rc._Level.S2, UID)
    with pytest.raises(rc.RewApiError):
        rc._permission(method, path, body, grant)
    assert rc._permission("POST", TARGET + "/command", {"command": "Smooth"}, grant) == "uuid:mcmd:Smooth"


@pytest.mark.parametrize("key,ids", [("measurementIndices", [1]), ("measurementUUIDs", ["1"]),
                                      ("measurementUUIDs", ["-1"]), ("measurementUUIDs", [1]),
                                      ("measurementUUIDs", ["../version"])])
def test_process_uuids_only(http, key, ids, monkeypatch):
    profile = _testprofil()
    profile.funktionen["uuid"]["kennungen"].append("path:GET /measurements")
    monkeypatch.setattr(rc, "load_profile", lambda _: profile)
    ws = RewWorkspace(http_transport(rc.DEFAULT_BASE_URL))
    monkeypatch.setattr(ws, "_sichern", lambda: None)
    with ws._sperre:
        with pytest.raises((ValueError, rc.RewApiError)):
            ws._schreibe(rc._Level.S1, "POST", PROCESS, {"processName": "RMS average", key: ids})
        assert not http.calls
        ws._schreibe(rc._Level.S1, "POST", PROCESS, {"processName": "RMS average", "measurementUUIDs": [UID]})
        assert http.calls[-1] == ("POST", rc.DEFAULT_BASE_URL + PROCESS)


def test_self_issued_grant_never_reaches_http(http):
    with pytest.raises(rc.RewApiError, match="aktive Freigabe"):
        rc._send(http, rc.DEFAULT_BASE_URL, 1, "DELETE", TARGET, None, rc._Release(rc._Level.S2, UID))
    assert not http.calls


def test_s3_denied_even_with_explicit_level(http):
    with pytest.raises(rc.RewApiError, match="S3"):
        rc._send(http, rc.DEFAULT_BASE_URL, 1, "POST", "/measure/command",
                 {"command": "Start"}, rc._Release(rc._Level.S3))
    assert not http.calls


def test_workspace_protects_original_even_with_explicit_s2():
    fake = FakeRew()
    with RewWorkspace(fake, profil=_testprofil()) as ws:
        with pytest.raises(RewStepError):
            ws._schreibe(rc._Level.S2, "DELETE", "/measurements/fremd-1", None, ziel="fremd-1")
        own = ws.import_ir("Sonde", H, 48000)
        ws.loesche(own)
    assert ("DELETE", "/measurements/fremd-1") not in fake.aufrufe
    assert ("DELETE", "/measurements/" + own) in fake.aufrufe


def test_central_denial_prevents_real_http_write(http, monkeypatch):
    transport = http_transport(rc.DEFAULT_BASE_URL)
    ws = RewWorkspace(transport)
    monkeypatch.setattr(ws, "_sichern", lambda: None)
    with ws._sperre:
        ws._gesichert["/audio/samplerate"] = 44100
        ws._schreibe(rc._Level.S2, "POST", "/audio/samplerate", 48000)
        assert http.calls[-1][0] == "POST"
        http.calls.clear()
        monkeypatch.setattr(rc, "_permission", deny)
        with pytest.raises(rc.RewApiError, match="gesperrt"):
            ws._schreibe(rc._Level.S2, "POST", "/audio/samplerate", 48000)
        assert not http.calls


def deny(*args):
    raise rc.RewApiError("gesperrt")


@pytest.mark.parametrize("alias", ["selected-uuid", "process-result", "process-measurements"])
def test_reserved_endpoints_are_not_measurement_ids(http, alias):
    with pytest.raises(ValueError, match="UUID"):
        rc.ReadOnlyRewClient().get_measurement_meta(alias)
    assert not http.calls


def test_campaign_requires_unique_new_uuid():
    fake = FakeRew()
    # 'later' taucht ausserhalb jedes Messfensters auf: bleibt in REW und wird am Ende gemeldet.
    with pytest.raises(RewStepError, match="ohne eindeutige Zuordnung.*later"), RewWorkspace(fake) as ws:
        fake.messungen["2"] = {"uuid": "later", "title": "foreign"}
        with pytest.raises(RewStepError):
            ws.benenne_kampagnenmessung("later", "Pos1")
        ws.kampagnenbestand()
        with pytest.raises(RewStepError):
            ws.benenne_kampagnenmessung("later", "Pos1")
        ws.kampagnenbestand()
        fake.messungen["3"] = {"uuid": "new", "title": "sweep"}
        ws.benenne_kampagnenmessung("new", "Pos1")
        assert ("PUT", "/measurements/later") not in fake.aufrufe
        assert ("PUT", "/measurements/new") in fake.aufrufe

@pytest.mark.parametrize("ids", [[], ["1"], ["fremd-1", "fremd-1"], ["nonexistent"], [None], ["-1"]])
def test_read_only_process_inputs_must_be_unique_and_present(ids):
    fake = FakeRew()
    with RewWorkspace(fake) as ws:
        with pytest.raises(RewStepError, match="UUID"):
            ws.prozess(ids, "RMS average")
        assert ("POST", PROCESS) not in fake.aufrufe


def test_http_layer_rechecks_process_membership(http, monkeypatch):
    profile = _testprofil()
    profile.funktionen["uuid"]["kennungen"].append("path:GET /measurements")
    monkeypatch.setattr(rc, "load_profile", lambda _: profile)
    ws = RewWorkspace(http_transport(rc.DEFAULT_BASE_URL))
    monkeypatch.setattr(ws, "_sichern", lambda: None)
    with ws._sperre:
        body = {"processName": "RMS average", "measurementUUIDs": [UID[:-1] + "2"]}
        with pytest.raises(RewStepError, match="UUID"):
            ws._schreibe(rc._Level.S1, "POST", PROCESS, body)
        assert http.calls and all(method == "GET" for method, _ in http.calls)


def test_http_layer_checks_ownership_even_with_active_release(http):
    transport = rc._WorkspaceHttp(rc.DEFAULT_BASE_URL)
    ws = RewWorkspace(transport)
    with ws._sperre:
        grant = rc._Release(rc._Level.S2, UID, issuer=ws)
        ws._active_release = grant
        with pytest.raises(rc.RewApiError, match="eigene Messungs-UUID"):
            transport._call("DELETE", TARGET, None, grant)
        assert not http.calls

def test_discovery_uses_profile_checked_get(http):
    from spatial_analyzer.tool_discovery import discover_rew

    with pytest.raises(rc.RewApiError, match="doc.json"):
        discover_rew()
    # b156 belegt /doc.json. Vor dem Abruf wird die Version nochmals geprueft.
    assert http.calls == [("GET", rc.DEFAULT_BASE_URL + "/version")] * 2


def test_notes_use_one_transport_for_inventory_write_and_readback(monkeypatch):
    from spatial_analyzer.rew_notes_writer import RewNotesWriter

    profile = _testprofil()
    profile.funktionen["uuid"]["kennungen"].extend([
        "path:GET /measurements", "path:GET /measurements/{id}",
    ])
    monkeypatch.setattr(rc, "load_profile", lambda _: profile)
    data = {}
    calls = []

    def request(method, url, **kwargs):
        path = url.removeprefix(rc.DEFAULT_BASE_URL)
        if path == "/version":
            assert method == "GET"
            result = {"message": profile.version}
        else:
            calls.append((method, path))
            if path == "/measurements":
                result = data
            else:
                assert path == TARGET
                if method == "PUT":
                    data["1"].update(kwargs["json"])
                result = data["1"]
        return SimpleNamespace(status_code=200, json=lambda: result)

    fake = SimpleNamespace(request=request)
    monkeypatch.setattr(rc, "local_http_session", lambda: fake)
    writer = RewNotesWriter()
    monkeypatch.setattr(writer, "_sichere", lambda ids: None)
    assert writer._session is writer._reader._session is fake
    writer.begin_step()
    data["1"] = {"uuid": UID}
    assert writer.write_title_and_notes(UID, "T", "N").ok
    assert calls == [("GET", "/measurements"), ("GET", "/measurements"), ("PUT", TARGET), ("GET", TARGET)]


# --- Abnahme j-m (externe Befunde 19.12., umgesetzt von Opus) ---

class FakeRewLoeschtNicht(FakeRew):
    def __call__(self, method, path, body):
        if method == "DELETE":
            self.aufrufe.append((method, path))
            return None
        return super().__call__(method, path, body)


def test_l_eigentum_bleibt_bei_fehlgeschlagener_loeschung():
    fake = FakeRewLoeschtNicht()
    with pytest.raises(RewStepError, match="noch vorhanden"):
        with RewWorkspace(fake, profil=_testprofil(), warte_s=0) as ws:
            u = ws.import_ir("Sonde", H, 48000)
            with pytest.raises(RewStepError, match="noch vorhanden"):
                ws.loesche(u)
            assert u in ws.eigene and u in ws._quellen
    # __exit__ versucht die weiter eigene Messung erneut zu loeschen und meldet das Scheitern.
    assert sum(1 for m, p in fake.aufrufe if m == "DELETE" and p == f"/measurements/{u}") == 2


class FakeRewZweiErgebnisse(FakeRew):
    def __call__(self, method, path, body):
        if path == "/measurements/process-measurements":
            self.aufrufe.append((method, path))
            for _ in range(2):
                self.n += 1
                self.messungen[str(self.n)] = {"uuid": f"u{self.n}", "title": body["processName"]}
            self.result = {"processName": f"{body['processName']} ID 17", "message": "Completed",
                           "results": {str(self.n - 1): {}, str(self.n): {}}}
            return {"message": "Started ID 17"}
        return super().__call__(method, path, body)


def test_j_mehrdeutiges_ergebnis_wird_gemeldet_und_nicht_geloescht():
    fake = FakeRewZweiErgebnisse()
    with pytest.raises(RewStepError, match="ohne eindeutige Zuordnung"):
        with RewWorkspace(fake, profil=_testprofil(), warte_s=0) as ws:
            with pytest.raises(RewStepError, match="nicht eindeutig"):
                ws.prozess(["fremd-1"], "RMS average")
            assert set(ws.unklar) == {"u2", "u3"}
            assert not (set(ws.unklar) & set(ws.eigene))
    assert {m["uuid"] for m in fake.messungen.values()} == {"fremd-1", "u2", "u3"}
    assert not any(m == "DELETE" for m, _ in fake.aufrufe)


def test_j_mehrere_neue_messungen_in_neue_messung():
    fake = FakeRew()
    with pytest.raises(RewStepError, match="ohne eindeutige Zuordnung"):
        with RewWorkspace(fake, profil=_testprofil(), warte_s=0) as ws:
            vorher = ws._bestand()
            fake.messungen["7"] = {"uuid": "x7", "title": "a"}
            fake.messungen["8"] = {"uuid": "x8", "title": "b"}
            with pytest.raises(RewStepError, match="2 neue Messungen"):
                ws._neue_messung(vorher, "probe")
            assert set(ws.unklar) == {"x7", "x8"}


def test_m_kampagnenmessung_am_ende_geprueft():
    fake = FakeRew()
    with pytest.raises(RewStepError, match="Kampagnenmessungen veraendert"):
        with RewWorkspace(fake, profil=_testprofil(), warte_s=0) as ws:
            ws.kampagnenbestand()
            fake.messungen["3"] = {"uuid": "neu", "title": "sweep"}
            ws.benenne_kampagnenmessung("neu", "Pos1")
            fake.messungen["3"]["title"] = "vom Nutzer umbenannt"
    fake2 = FakeRew()
    with RewWorkspace(fake2, profil=_testprofil(), warte_s=0) as ws:
        ws.kampagnenbestand()
        fake2.messungen["3"] = {"uuid": "neu", "title": "sweep"}
        ws.benenne_kampagnenmessung("neu", "Pos1")


@pytest.mark.parametrize("wert, erlaubt", [("1/6", True), ("Var", True), ("1/7", False), (6, False), ("", False)])
def test_k_smoothing_wert_auf_positivliste(wert, erlaubt):
    fake = FakeRew()
    with RewWorkspace(fake, profil=_testprofil(), warte_s=0) as ws:
        u = ws.import_ir("Sonde", H, 48000)
        if erlaubt:
            ws.messungsbefehl(u, "Smooth", {"smoothing": wert})
        else:
            with pytest.raises(rc.RewApiError):
                ws.messungsbefehl(u, "Smooth", {"smoothing": wert})
            assert ("POST", f"/measurements/{u}/command") not in fake.aufrufe
