"""Tests fuer den eng begrenzten REW-Schreibzugriff (nur title/notes)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from spatial_analyzer.guided_session import PROFILES, load_manifest, run_guided_session
from spatial_analyzer.rew_client import RewApiError
from spatial_analyzer.rew_notes_writer import RewNotesWriter
from tests.test_guided_session import _scripted_client


UID = "00000000-0000-4000-8000-000000000001"


class _Resp:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


class _Session:
    def __init__(self, status_code=200):
        self.calls = []
        self._status = status_code

    def request(self, **kwargs):
        if kwargs["method"] == "GET":
            assert kwargs["url"].endswith("/version")
            return SimpleNamespace(status_code=200, json=lambda: {"message": "5.40 Beta 154 API 0.9.9"})
        self.calls.append(kwargs)
        return _Resp(self._status, "boom")


class _Reader:
    def __init__(self, meta=None, error=None):
        self._meta = meta or {}
        self._error = error

    ids = ()

    def measurement_ids(self):
        return set(self.ids)

    def get_measurement_meta(self, uuid):
        if self._error:
            raise self._error
        return self._meta


def _test_writer(reader, session):
    reader._session = session
    class WriterOhneDateizugriff(RewNotesWriter):
        def _sichere(self, ids):
            assert ids == reader.measurement_ids()

    return WriterOhneDateizugriff(reader=reader)


def _new(writer, uuid):
    writer.begin_step()
    writer._reader.ids = (uuid,)


class TestRewNotesWriter:
    @pytest.mark.parametrize("before, after", [
        (None, (UID,)), ((UID,), (UID,)), ((), (UID, "another")), (("old",), (UID,)),
    ])
    def test_no_put_without_unique_new_measurement(self, before, after):
        session = _Session()
        reader = _Reader()
        writer = _test_writer(reader=reader, session=session)
        if before is not None:
            reader.ids = before
            writer.begin_step()
        reader.ids = after
        assert not writer.write_title_and_notes(UID, "T", "N").ok
        assert not session.calls

    def test_distinct_writer_transport_is_rejected(self):
        reader = _Reader()
        reader._session = _Session()
        other = _Session()
        with pytest.raises(RewApiError, match="Getrennte Sessions"):
            RewNotesWriter(reader=reader, session=other)
        assert not other.calls

    def test_session_change_after_baseline_blocks_put(self):
        reader, session = _Reader(), _Session()
        writer = _test_writer(reader, session)
        _new(writer, UID)
        reader._session = _Session()
        assert not writer.write_title_and_notes(UID, "T", "N").ok
        assert not session.calls and not reader._session.calls

    def test_default_writer_binds_to_reader_session(self, monkeypatch):
        from spatial_analyzer import rew_client

        session = _Session()
        monkeypatch.setattr(rew_client, "local_http_session", lambda: session)
        writer = RewNotesWriter()
        assert writer._session is writer._reader._session is session

    def test_put_only_title_and_notes_by_uuid_and_verify(self):
        session = _Session()
        writer = _test_writer(reader=_Reader({"title": "BD-01", "notes": "a\r\nb"}), session=session)
        _new(writer, UID)
        result = writer.write_title_and_notes(UID, "BD-01", "a\nb")
        assert result.ok and result.status_text() == "ok"
        assert len(session.calls) == 1
        call = session.calls[0]
        assert call["method"] == "PUT"
        assert call["url"] == "http://localhost:4735/measurements/00000000-0000-4000-8000-000000000001"
        assert call["json"] == {"title": "BD-01", "notes": "a\nb"}
        assert not writer.write_title_and_notes(UID, "T", "N").ok
        assert len(session.calls) == 1

    def test_readback_mismatch_is_failure(self):
        writer = _test_writer(reader=_Reader({"title": "BD-01", "notes": "anders"}), session=_Session())
        _new(writer, UID)
        result = writer.write_title_and_notes(UID, "BD-01", "text")
        assert not result.ok and "weichen" in result.message

    def test_http_error_is_failure(self):
        writer = _test_writer(reader=_Reader({"title": "x", "notes": "y"}), session=_Session(status_code=500))
        _new(writer, UID)
        result = writer.write_title_and_notes(UID, "x", "y")
        assert not result.ok and "HTTP 500" in result.message

    def test_readback_error_is_failure(self):
        writer = _test_writer(reader=_Reader(error=RewApiError("weg")), session=_Session())
        _new(writer, UID)
        assert not writer.write_title_and_notes(UID, "x", "y").ok

    def test_empty_uuid_never_sends(self):
        session = _Session()
        writer = _test_writer(reader=_Reader(), session=session)
        assert not writer.write_title_and_notes("", "x", "y").ok
        assert session.calls == []

    def test_other_fields_rejected(self):
        writer = _test_writer(reader=_Reader(), session=_Session())
        with pytest.raises(ValueError):
            writer._put(UID, {"title": "x", "micCalPath": "c"})


class _RecordingWriter:
    def __init__(self, ok=True):
        self.calls = []
        self._ok = ok

    def write_title_and_notes(self, uuid, title, notes):
        from spatial_analyzer.rew_notes_writer import RewWriteResult

        self.calls.append((uuid, title, notes))
        return RewWriteResult(self._ok, "" if self._ok else "kaputt")


def _bd_session(tmp_path, writer, inputs, responses, **kwargs):
    """`inputs`: Antworten auf Aktions- und Messnotiz-Fragen; die
    Uebernehmen/Verwerfen-Frage (fehlende Fake-Metadaten) wird mit Enter beantwortet."""
    it = iter(inputs)

    def answer(prompt):
        if "verwerfen" in prompt:
            return ""
        return next(it)

    return run_guided_session(
        PROFILES["bassdiagnose"],
        use_aba=False,
        client=_scripted_client(responses, uuids=tuple(f"u{i}" for i in range(16))),
        manifest_path=tmp_path / "manifest.json",
        notes_dir=tmp_path / "notes",
        kef_host=None,
        dry_run=False,
        input_fn=answer,
        print_fn=lambda _: None,
        rew_writer=writer,
        **kwargs,
    )


class TestSessionWritesToRew:
    def test_each_measurement_gets_name_and_full_notes_in_rew(self, tmp_path):
        writer = _RecordingWriter()
        # Start: u0 vorhanden; je Schritt kommt eine neue UUID dazu.
        responses = [["u0"]] + [["u0"] + [f"u{i}" for i in range(1, n + 1)] for n in range(1, 16)]
        # BD-01 .. BD-05 (11 Schritte): Enter; BD-06: Enter + Pegel; BD-06B: Enter; BD-07/08: Enter + Messnotiz.
        inputs = [""] * 11 + ["", "-18 dBFS", "", "", "KEF LP 80 Hz", "", "Saxx LP 85 Hz"]
        manifest = _bd_session(tmp_path, writer, inputs, responses)

        names = ["BD-01", "BD-01L", "BD-01R", "BD-01K", "BD-01W", "BD-01ROH", "BD-01V", "BD-02", "BD-03", "BD-04",
                 "BD-05", "BD-06", "BD-06B", "BD-07", "BD-08"]
        assert [c[1] for c in writer.calls] == names
        assert [c[0] for c in writer.calls] == [f"u{i}" for i in range(1, 16)]
        assert "Beschreibung: Rohzustand Hoerplatz" in writer.calls[5][2]
        notes_bd07 = writer.calls[13][2]
        assert "Messung: BD-07" in notes_bd07
        assert "Beschreibung: Saxx Nahfeld wie BD-06" in notes_bd07
        assert "Messnotiz: KEF LP 80 Hz" in notes_bd07
        assert "Zeit: " in notes_bd07 and "QC: " in notes_bd07
        assert all(e.rew_write == "ok" for e in manifest.entries)
        assert load_manifest(tmp_path / "manifest.json").entries[0].rew_write == "ok"

    def test_failure_is_recorded_and_sidecar_remains(self, tmp_path):
        writer = _RecordingWriter(ok=False)
        manifest = _bd_session(tmp_path, writer, ["", "q"], [["u0"], ["u0", "u1"]])
        assert manifest.entries[0].rew_write == "fehler: kaputt"
        assert (tmp_path / "notes" / "BD-01.txt").read_text(encoding="utf-8").startswith("Messung: BD-01")

    def test_no_detection_means_no_write(self, tmp_path):
        writer = _RecordingWriter()
        manifest = _bd_session(tmp_path, writer, ["", "q"], [["u0"]])
        assert writer.calls == []
        # Seit 09.12.2026: ohne eindeutige UUID wird die Messung verworfen, kein Manifest-Eintrag.
        assert manifest.entries == []


class TestDeviceSettings:
    def test_kef_and_saxx_settings_land_in_every_rew_note_and_manifest(self, tmp_path):
        writer = _RecordingWriter()
        fields = PROFILES["bassdiagnose"].settings_fields
        values = [f"wert{i}" for i in range(len(fields))]
        values[fields.index("KEF Desk EQ")] = ""  # leer -> sichtbar "nicht angegeben"
        manifest = _bd_session(
            tmp_path, writer, values + ["", "q"], [["u0"], ["u0", "u1"]], ask_device_settings=True
        )
        notes = writer.calls[0][2]
        assert "Geraete-Einstellungen (Sessionbeginn):" in notes
        assert "  KEF Sub-Out Lowpass: wert2" in notes
        assert "  KEF Desk EQ: nicht angegeben" in notes
        loaded = load_manifest(tmp_path / "manifest.json")
        assert loaded.device_settings == manifest.device_settings
        assert loaded.device_settings["KEF Highpass"] == "wert1"

    def test_resume_only_confirms_settings(self, tmp_path):
        writer = _RecordingWriter()
        fields = PROFILES["bassdiagnose"].settings_fields
        _bd_session(tmp_path, writer, ["x"] * len(fields) + ["", "q"], [["u0"], ["u0", "u1"]],
                    ask_device_settings=True)
        resume = load_manifest(tmp_path / "manifest.json")
        prompts = []
        it = iter(["", "q"])

        def answer(prompt):
            prompts.append(prompt)
            return next(it)
        run_guided_session(
            PROFILES["bassdiagnose"], use_aba=False,
            client=_scripted_client([["u0", "u1"]], uuids=("u0", "u1")),
            manifest_path=tmp_path / "manifest.json", notes_dir=tmp_path / "notes", kef_host=None,
            dry_run=False, input_fn=answer, print_fn=lambda _: None,
            resume_manifest=resume, rew_writer=writer, ask_device_settings=True,
        )
        assert prompts[0].startswith("Noch genau so?")
        assert not any(p.strip().startswith("KEF Highpass") for p in prompts)


class TestRewNotesWriterLocalOnly:
    def test_rejects_remote_base_url(self):
        with pytest.raises(RewApiError):
            RewNotesWriter(base_url="http://example.com:4735", reader=_Reader(), session=_Session())

    def test_put_disables_redirects(self):
        session = _Session()
        writer = _test_writer(reader=_Reader({"title": "T", "notes": "N"}), session=session)
        _new(writer, UID)
        writer.write_title_and_notes(UID, "T", "N")
        assert session.calls[0]["allow_redirects"] is False

    def test_default_session_ignores_environment_proxies(self):
        writer = RewNotesWriter()
        assert writer._session.trust_env is False
