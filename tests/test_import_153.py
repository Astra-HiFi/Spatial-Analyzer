"""#153: Pruefungen fuer jede importierte Messung (Zustand, Integritaet, Kalibrieridentitaet,
Zuordnung, IR-Abtastrate, Rauschabstand, Abdeckung) und Status je Messung."""

import json

import numpy as np
import pytest

from spatial_analyzer import cli
from spatial_analyzer.guided_session import KEF_EXPECTED_KEYS, write_integrity_sidecar
from spatial_analyzer.provenance import measurement_identity
from spatial_analyzer.rew_import import RewImportError, build_pipeline_input, import_from_manifest

from tests.rew_sweep_fixture import sweep_fields
from tests.test_rew_import import FakeRewClient, _lr_entries, _manifest

SERIAL = "7029991"


def _kef():
    return {k: (40 if k == "volume" else "aus") for k in KEF_EXPECTED_KEYS}


def _proven_entries():
    entries = _lr_entries()
    for e in entries:
        e.update(sweep_fields(e["channel"]))
        e["kef_snapshot"] = _kef()
        e["rew_write"] = "ok"
    return entries


@pytest.fixture
def cal_file(tmp_path):
    path = tmp_path / "7029991_90deg.txt"
    path.write_text('"Sens Factor =-1.627dB, SERNO: 7029991"\n10.0\t-5.4\n', encoding="utf-8")
    return path


def _client(cal_path):
    client = FakeRewClient()
    client.mic_cal_path = str(cal_path)
    return client


def _write(tmp_path, manifest):
    path = tmp_path / "session_manifest.json"
    payload = json.dumps(manifest).encode("utf-8")
    path.write_bytes(payload)
    write_integrity_sidecar(path, payload, manifest.get("run_id"), len(manifest["entries"]))
    return path


def _with_identity(manifest, client):
    """Wie eine Session-Aufnahme: Identitaetsblock aus denselben Daten (Sicherheitsregel 13.12.2026)."""
    for e in manifest["entries"]:
        prov = e.get("rew_provenance")
        if e.get("uuid") and not (isinstance(prov, dict) and "identitaet" in prov):
            try:
                ident = measurement_identity(None, client.get_impulse_response(e["uuid"]))
            except Exception:  # noqa: BLE001 - Testdaten ohne IR bleiben ohne Block
                continue
            e["rew_provenance"] = {**(prov or {}), "identitaet": ident}
    return manifest


def _import(tmp_path, manifest, client, serial=SERIAL):
    path = _write(tmp_path, _with_identity(manifest, client))
    return import_from_manifest(path, tmp_path / "out.json", client, expected_mic_serial=serial)


def _status(result):
    return {r["measurement_name"]: r["import_status"] for r in result["provenance"]["measurements"]}


def test_fully_proven_import_is_valid_without_warnings(tmp_path, cal_file):
    result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(cal_file))
    prov = result["provenance"]
    assert prov["metadata_warnings"] == []
    assert prov["import_status"] == "GUELTIG"
    assert set(_status(result).values()) == {"GUELTIG"}
    assert {r["cal_identitaet"] for r in prov["measurements"]} == {"BESTAETIGT"}
    assert {r["zuordnung"] for r in prov["measurements"]} == {"BESTAETIGT"}
    assert prov["manifest_integritaet"]["status"] == "UNVERAENDERT"


@pytest.mark.parametrize("bad", ["L", "L+R", "vertauscht", "alt", "unbekannt", "Referenz", "Modus", "vorher"])
def test_output_evidence_per_entry(tmp_path, cal_file, bad):
    entries = _proven_entries()
    for e in entries:
        chain = e["rew_chain"]
        if bad == "alt":
            del e["rew_channel_before"]
        elif bad == "Referenz":
            del chain["java_ref"]
        elif bad == "Modus":
            chain["timing_reference"] = "None"
        elif bad == "vorher":
            e["rew_channel_before"]["java_ref"]["channel"] = "R"
        else:
            value = {"L": "R", "R": "L"}[e["channel"]] if bad == "vertauscht" else bad
            for snapshot in (e["rew_channel_before"], chain):
                snapshot["java_output_channel"]["channel"] = value
    result = _import(tmp_path, _manifest(entries, run_id="r1"), _client(cal_file))
    assert result["provenance"]["import_status"] == "EINGESCHRAENKT"
    assert _status(result)["P01_R"] == "EINGESCHRAENKT"
    assert any("P01_R:" in w for w in result["provenance"]["metadata_warnings"])


def test_missing_state_restricts_only_that_measurement(tmp_path, cal_file):
    entries = _proven_entries()
    del entries[5]["kef_snapshot"]  # P03_R
    result = _import(tmp_path, _manifest(entries, run_id="r1"), _client(cal_file))
    status = _status(result)
    assert status["P03_R"] == "EINGESCHRAENKT"
    assert [n for n, s in status.items() if s != "GUELTIG"] == ["P03_R"]
    assert result["provenance"]["import_status"] == "EINGESCHRAENKT"
    assert any("P03_R: Zustand nicht belegt (KEF" in w for w in result["provenance"]["metadata_warnings"])


def test_missing_chain_field_is_never_a_match(tmp_path, cal_file):
    entries = _proven_entries()
    del entries[2]["rew_chain"]["level"]
    result = _import(tmp_path, _manifest(entries, run_id="r1"), _client(cal_file))
    assert _status(result)["P02_L"] == "EINGESCHRAENKT"
    assert any("P02_L: Zustand nicht belegt (REW-Messkette: level" in w for w in result["provenance"]["metadata_warnings"])


def test_state_difference_between_positions_restricts_all(tmp_path, cal_file):
    entries = _proven_entries()
    for e in entries[4:]:
        e["rew_chain"]["input_cal"] = "andere.txt"
    result = _import(tmp_path, _manifest(entries, run_id="r1"), _client(cal_file))
    assert set(_status(result).values()) == {"EINGESCHRAENKT"}
    assert "Zustand zwischen den Messungen verschieden: REW input_cal" in result["provenance"]["metadata_warnings"]


def test_changed_manifest_restricts_position_import(tmp_path, cal_file):
    manifest = _manifest(_proven_entries(), run_id="r1")
    path = _write(tmp_path, manifest)
    manifest["entries"].pop()
    manifest["entries"].pop()  # P03 ganz entfernt: Import bleibt moeglich
    path.write_text(json.dumps(manifest), encoding="utf-8")
    result = import_from_manifest(path, tmp_path / "out.json", _client(cal_file), expected_mic_serial=SERIAL)
    assert result["provenance"]["manifest_integritaet"]["status"] == "VERAENDERT"
    assert set(_status(result).values()) == {"EINGESCHRAENKT"}


def test_missing_sidecar_is_not_provable(tmp_path, cal_file):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_manifest(_proven_entries(), run_id="r1")), encoding="utf-8")
    result = import_from_manifest(path, tmp_path / "out.json", _client(cal_file), expected_mic_serial=SERIAL)
    assert result["provenance"]["manifest_integritaet"]["status"] == "NICHT_NACHWEISBAR"
    assert result["provenance"]["import_status"] == "EINGESCHRAENKT"


class TestCalibrationIdentity:
    def test_foreign_serial_in_content_blocks(self, tmp_path):
        path = tmp_path / "7029991_90deg.txt"  # Name passt, Inhalt nicht
        path.write_text('"Sens Factor =-1.0dB, SERNO: 7031234"\n', encoding="utf-8")
        with pytest.raises(RewImportError, match="Dateiinhalt: Seriennummer 7031234"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(path))

    def test_foreign_serial_in_name_blocks_even_if_unreadable(self, tmp_path):
        with pytest.raises(RewImportError, match="Dateiname: Seriennummer 7031234"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(tmp_path / "fehlt" / "7031234_90deg.txt"))

    def test_name_only_is_not_verifiable(self, tmp_path):
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(tmp_path / "fehlt" / "7029991_90deg.txt"))
        rows = result["provenance"]["measurements"]
        assert {r["cal_identitaet"] for r in rows} == {"NICHT_VERIFIZIERBAR"}
        assert set(_status(result).values()) == {"EINGESCHRAENKT"}

    def test_unreadable_serial_blocks(self, tmp_path):
        with pytest.raises(RewImportError, match="weder aus Inhalt noch aus Namen"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(tmp_path / "umik1_90deg.txt"))

    def test_without_expected_serial_not_checked(self, tmp_path, cal_file):
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(cal_file), serial=None)
        assert {r["cal_identitaet"] for r in result["provenance"]["measurements"]} == {"NICHT_GEPRUEFT"}
        assert result["provenance"]["import_status"] == "EINGESCHRAENKT"

    @pytest.mark.parametrize("bad", ["123", "70299911", "abcdefg"])
    def test_invalid_expected_serial_rejected(self, tmp_path, cal_file, bad):
        with pytest.raises(RewImportError, match="Seriennummer"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(cal_file), serial=bad)

    def test_serial_with_dash_accepted(self, tmp_path, cal_file):
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(cal_file), serial="702-9991")
        assert result["provenance"]["import_status"] == "GUELTIG"


class TestAssignment:
    def _renamed(self, cal_file, uuid, title):
        client = _client(cal_file)
        original = client.get_measurement_meta

        def meta(u):
            data = original(u)
            if u == uuid:
                data["title"] = title
            return data

        client.get_measurement_meta = meta
        return client

    def test_title_contradiction_blocks_when_session_set_title(self, tmp_path, cal_file):
        with pytest.raises(RewImportError, match="Zuordnung zum Manifest widerspruechlich"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), self._renamed(cal_file, "P03-R", "P02_R"))

    def test_title_unverifiable_without_session_write(self, tmp_path, cal_file):
        entries = _proven_entries()
        entries[5]["rew_write"] = "aus"
        result = _import(tmp_path, _manifest(entries, run_id="r1"), self._renamed(cal_file, "P03-R", "Messung 7"))
        assert _status(result)["P03_R"] == "EINGESCHRAENKT"
        assert [n for n, s in _status(result).items() if s != "GUELTIG"] == ["P03_R"]


class TestDataQuality:
    def test_ir_rate_must_match_declared_rate(self, tmp_path, cal_file):
        client = _client(cal_file)
        original = client.get_impulse_response

        def ir(uuid):
            data = original(uuid)
            if uuid == "P02-L":
                data["samples"] = data["samples"][::16]
                data["sample_interval_s"] = 16.0 / 48000.0
                data["start_time_s"] = -1.0
            return data

        client.get_impulse_response = ir
        with pytest.raises(RewImportError, match="P02_L: Abtastrate der Impulsantwort \\(3000 Hz\\)"):
            _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)

    def test_broadband_noise_restricts_measurement(self, tmp_path, cal_file):
        client = _client(cal_file)
        original = client.get_impulse_response

        def ir(uuid):
            data = original(uuid)
            if uuid == "P02-R":
                data["samples"] = data["samples"] + np.random.default_rng(1).normal(0, 0.3, data["samples"].size)  # ca. 10 dB unter dem Peak
            return data

        client.get_impulse_response = ir
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
        assert [n for n, s in _status(result).items() if s != "GUELTIG"] == ["P02_R"]
        assert any("P02_R: Pre-Trigger-SNR" in w for w in result["provenance"]["metadata_warnings"])

    def test_low_rew_snr_restricts_measurement(self, tmp_path, cal_file):
        client = _client(cal_file)
        original = client.get_measurement_meta
        client.get_measurement_meta = lambda u: {**original(u), **({"signalToNoisedB": 15.0} if u == "P01-L" else {})}
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
        assert [n for n, s in _status(result).items() if s != "GUELTIG"] == ["P01_L"]
        assert any("Definition von REW nicht belegt" in w for w in result["provenance"]["metadata_warnings"])

    def test_coverage_from_data(self, tmp_path, cal_file):
        client = _client(cal_file)
        original = client.get_frequency_response

        def fr(uuid):
            data = original(uuid)
            if uuid == "P03-L":
                keep = data["freq_hz"] <= 1000.0
                data = {**data, "freq_hz": data["freq_hz"][keep], "spl_db": data["spl_db"][keep],
                        "phase_deg": data["phase_deg"][keep]}
            return data

        client.get_frequency_response = fr
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
        assert [n for n, s in _status(result).items() if s != "GUELTIG"] == ["P03_L"]
        assert any("P03_L: Frequenzgang deckt" in w for w in result["provenance"]["metadata_warnings"])


def test_cli_passes_mic_serial(tmp_path, cal_file, monkeypatch, capsys):
    client = _client(cal_file)
    monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: client)
    path = _write(tmp_path, _manifest(_proven_entries(), run_id="r1"))
    assert cli.main(["import-rew", str(path), str(tmp_path / "x.json"), "--mic-seriennummer", "702-9991"]) == 0
    assert "nicht gegen die Mikrofon-Seriennummer" not in capsys.readouterr().out
    bad = tmp_path / "7031234_90deg.txt"
    bad.write_text('"SERNO: 7031234"\n', encoding="utf-8")
    client.mic_cal_path = str(bad)
    assert cli.main(["import-rew", str(path), str(tmp_path / "y.json"), "--mic-seriennummer", "7029991"]) == 1


def test_build_without_path_reports_integrity_unprovable(cal_file):
    result = build_pipeline_input(_manifest(_proven_entries(), run_id="r1"), _client(cal_file), expected_mic_serial=SERIAL)
    assert result["provenance"]["manifest_integritaet"]["status"] == "NICHT_NACHWEISBAR"


def test_readable_cal_without_serno_is_not_verifiable(tmp_path):
    path = tmp_path / "7029991_90deg.txt"
    path.write_text("10.0\t-5.4\n", encoding="utf-8")
    result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(path))
    assert {r["cal_identitaet"] for r in result["provenance"]["measurements"]} == {"NICHT_VERIFIZIERBAR"}


def test_relative_cal_path_is_not_read(tmp_path, cal_file, monkeypatch):
    monkeypatch.chdir(cal_file.parent)
    result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), _client(cal_file.name))
    assert {r["cal_identitaet"] for r in result["provenance"]["measurements"]} == {"NICHT_VERIFIZIERBAR"}


def test_hum_is_not_labelled_broadband(tmp_path, cal_file):
    client = _client(cal_file)
    original = client.get_impulse_response

    def ir(uuid):
        data = original(uuid)
        if uuid == "P02-L":
            t = np.arange(data["samples"].size) * data["sample_interval_s"]
            data["samples"] = data["samples"] + 0.3 * np.sin(2 * np.pi * 50.0 * t)
        return data

    client.get_impulse_response = ir
    result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
    hits = [w for w in result["provenance"]["metadata_warnings"] if w.startswith("P02_L:")]
    assert hits and all("nicht nach schmal-/breitbandig getrennt" in w for w in hits)
    assert not any("breitbandig," in w for w in hits)


def test_short_reference_ir_restricts_its_row(tmp_path, cal_file):
    client = _client(cal_file)
    original = client.get_impulse_response

    def ir(uuid):
        data = original(uuid)
        if uuid == "P01-R":
            data["samples"] = data["samples"][: int(2.0 * 48000)]  # nur 1 s nach t=0
        return data

    client.get_impulse_response = ir
    result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
    assert [n for n, s in _status(result).items() if s != "GUELTIG"] == ["P01_R"]


def test_duplicate_uuid_blocks(tmp_path, cal_file):
    entries = _proven_entries()
    entries[3]["uuid"] = entries[2]["uuid"]
    with pytest.raises(RewImportError, match="bereits fuer"):
        _import(tmp_path, _manifest(entries, run_id="r1"), _client(cal_file))


def test_nan_frequency_is_not_coverage(tmp_path, cal_file):
    client = _client(cal_file)
    original = client.get_frequency_response

    def fr(uuid):
        data = original(uuid)
        if uuid == "P02-R":
            data["freq_hz"] = data["freq_hz"].copy()
            data["freq_hz"][-1] = np.nan
        return data

    client.get_frequency_response = fr
    try:
        result = _import(tmp_path, _manifest(_proven_entries(), run_id="r1"), client)
    except RewImportError:
        return  # spaeter gesperrt ist ebenfalls zulaessig
    assert any("P02_R: Frequenzgang deckt" in w for w in result["provenance"]["metadata_warnings"])


def test_cli_prints_import_status(tmp_path, cal_file, monkeypatch, capsys):
    monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: _client(cal_file))
    path = _write(tmp_path, _manifest(_proven_entries(), run_id="r1"))
    assert cli.main(["import-rew", str(path), str(tmp_path / "x.json")]) == 0
    out = capsys.readouterr().out
    assert "Importstatus: EINGESCHRAENKT (6 von 6 Messungen eingeschraenkt)" in out


class TestIdentityRevalidation:
    """Sicherheitsregel 13.12.2026: REW-UUIDs sind nur sitzungsgebundene Zugriffsschluessel."""

    def test_identity_confirmed_when_same_data(self, tmp_path, cal_file):
        manifest = _manifest(_proven_entries())
        result = _import(tmp_path, manifest, _client(cal_file))
        assert {r["identitaet"] for r in result["provenance"]["measurements"]} == {"BESTAETIGT"}

    def test_other_data_behind_uuid_blocks_import(self, tmp_path, cal_file):
        """Neue Sitzung: dieselbe UUID zeigt auf andere IR-Daten -> Sperre, keine Ersatzzuordnung."""
        client = _client(cal_file)
        manifest = _with_identity(_manifest(_proven_entries()), client)
        first = manifest["entries"][0]
        first["rew_provenance"]["identitaet"]["ir_sha256"] = "0" * 64
        with pytest.raises(RewImportError, match="andere IR-Daten"):
            import_from_manifest(_write(tmp_path, manifest), tmp_path / "out.json", client, expected_mic_serial=SERIAL)

    def test_manifest_without_identity_warns(self, tmp_path, cal_file):
        manifest = _manifest(_proven_entries())
        result = import_from_manifest(_write(tmp_path, manifest), tmp_path / "out.json", _client(cal_file),
                                      expected_mic_serial=SERIAL)
        assert {r["identitaet"] for r in result["provenance"]["measurements"]} == {"NICHT_REVALIDIERBAR"}
        assert any("nicht revalidierbar" in w for w in result["provenance"]["metadata_warnings"])


@pytest.mark.parametrize("ident", ["fehlend", "leer", "abweichend", "falscher Typ", "korrekt"])
def test_import_matches_metadata_uuid(tmp_path, cal_file, ident, monkeypatch):
    # #153: Richtiger Titel, gültige Kalibrierung und passende IR schließen
    # eine widersprüchliche GET-Antwort zur abgefragten UUID nicht aus.
    client = _client(cal_file)
    original = client.get_measurement_meta

    def get(uuid):
        data = original(uuid)
        if uuid == "P03-R":
            if ident == "fehlend":
                del data["uuid"]
            elif ident == "abweichend":
                data["uuid"] = "P03-L"
            elif ident == "leer":
                data["uuid"] = " "
            elif ident == "falscher Typ":
                data["uuid"] = 123
        return data

    monkeypatch.setattr(client, "get_measurement_meta", get)
    manifest = _manifest(_proven_entries(), run_id="r1")
    if ident in ("abweichend", "falscher Typ"):
        with pytest.raises(RewImportError, match="P03_R.*UUID"):
            _import(tmp_path, manifest, client)
        assert not (tmp_path / "out.json").exists()
        return
    result = _import(tmp_path, manifest, client)
    status = "GUELTIG" if ident == "korrekt" else "EINGESCHRAENKT"
    assert result["provenance"]["import_status"] == status
    names = [k for k, value in _status(result).items() if value != "GUELTIG"]
    assert names == ([] if ident == "korrekt" else ["P03_R"])
    if names:
        row = next(r for r in result["provenance"]["measurements"] if r["measurement_name"] == "P03_R")
        assert row["zuordnung"] == "NICHT_VERIFIZIERBAR"
        assert any("UUID" in reason for reason in row["import_gruende"])


@pytest.mark.parametrize("unit", [None, "", "dBFS", "s", "SPL"])
def test_import_requires_spl_before_resampling(tmp_path, cal_file, unit, monkeypatch):
    # REW 5.40 b156: docs/belege/rew_rohdaten_b156_20261219.json, fr.meta_none.
    # Nur die Einheit der letzten Messung ändern. Die Kurve selbst bleibt plausibel.
    client = _client(cal_file)
    original = client.get_frequency_response

    def get(uuid):
        data = original(uuid)
        if uuid == "P03-R":
            if unit is None:
                del data["unit"]
            else:
                data["unit"] = unit
        return data

    monkeypatch.setattr(client, "get_frequency_response", get)
    manifest = _manifest(_proven_entries(), run_id="r1")
    if unit == "SPL":
        assert _import(tmp_path, manifest, client)["provenance"]["import_status"] == "GUELTIG"
        return
    with pytest.raises(RewImportError, match="P03_R.*SPL"):
        _import(tmp_path, manifest, client)
    assert not (tmp_path / "out.json").exists()
