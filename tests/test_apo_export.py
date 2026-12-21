"""Tests fuer apo_export.py (Issue #60; synthetische Daten)."""

import copy

import numpy as np
import pytest

from spatial_analyzer.apo_export import ApoExportError, build_apo_text, export_apo_txt
from spatial_analyzer.biquad_preview import PeakingFilter, response_complex
from spatial_analyzer.eq_solver import NoHarmResult, NoHarmStatus
from spatial_analyzer.filter_export import FilterExportError, is_device_released

from tests.test_filter_export import _kef_doc, _sub_doc


def _released(filters=None):
    doc = _kef_doc(filters)
    assert is_device_released(doc)  # Voraussetzung der Tests
    return doc


def _parse(text):
    """Liest Preamp und Filter je Kanal zurueck (wie ein APO-Leser)."""
    preamp, chan, out = None, None, {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        if line.startswith("Preamp:"):
            preamp = float(line.split()[1])
        elif line.startswith("Channel:"):
            chan = line.split()[1]
            out[chan] = []
        elif line.startswith("Filter"):
            t = line.split()
            code, fc, gain, q = t[3], float(t[5]), float(t[8]), float(t[11])
            typ = {"PK": "peq", "LS": "lowshelf", "HS": "highshelf"}[code]
            out[chan].append(PeakingFilter(typ, fc, gain, q))
    return preamp, out


def test_released_kef_export_has_expected_format_and_no_comments():
    text = build_apo_text(_released())
    lines = text.splitlines()
    assert lines[0] == "Preamp: 0.00 dB"  # reine Absenkung: kein Pegelplus
    assert lines[1] == "Channel: L"
    assert lines[2] == "Filter 1: ON PK Fc 100.00 Hz Gain -4.00 dB Q 1.000"
    assert "Channel: R" in lines
    assert not any(line.startswith("#") for line in lines)
    assert text.endswith("\n") and "\r" not in text


def _assert_no_clip(preamp, ch):
    grid = np.geomspace(5.0, 21000.0, 8000)
    for filters in ch.values():
        mag = 20 * np.log10(np.abs(response_complex(filters, 48000.0, grid)))
        assert preamp + float(mag.max()) <= 1e-9


def test_boost_filters_unreleased_preamp_only_as_comment():
    filters = [PeakingFilter("peq", 100.004, 3.004, 1.0004), PeakingFilter("peq", 60.0, 2.0, 0.7)]
    doc = _kef_doc(filters, no_harm=NoHarmResult(NoHarmStatus.SAFE, "x", 5))
    text = build_apo_text(doc, allow_unreleased=True)
    preamp, ch = _parse(text)
    # Issue #166: in der Sichtungsdatei ist nur 0 dB aktiv; der berechnete Wert steht als Kommentar.
    assert preamp == 0.0
    import re

    m = re.search(r"# berechneter Preamp \(nicht aktiv\): (-?\d+\.\d+) dB", text)
    assert m and float(m.group(1)) < 0
    _assert_no_clip(float(m.group(1)), ch)


def test_unreleased_is_refused_by_default():
    doc = _kef_doc(no_harm=NoHarmResult(NoHarmStatus.UNSAFE, "x", 5))
    assert not is_device_released(doc)
    with pytest.raises(ApoExportError, match="nicht freigegeben"):
        build_apo_text(doc)


def test_unreleased_with_flag_is_marked_in_header():
    doc = _kef_doc(no_harm=NoHarmResult(NoHarmStatus.INCONCLUSIVE, "x", 5))
    text = build_apo_text(doc, allow_unreleased=True)
    assert text.splitlines()[0].startswith("# NICHT FREIGEGEBEN")
    assert "do_no_harm=INCONCLUSIVE" in text


def test_subwoofer_target_never_exports():
    with pytest.raises(ApoExportError, match="nur fuer KEF"):
        build_apo_text(_sub_doc(), allow_unreleased=True)


def test_invalid_document_is_rejected():
    bad = copy.deepcopy(_released())
    bad["approval"]["do_no_harm"] = "UNSAFE"  # RELEASED bleibt gesetzt: Widerspruch
    with pytest.raises(FilterExportError):
        build_apo_text(bad)


def test_one_empty_channel_is_skipped_not_exported_as_empty_section():
    f = [PeakingFilter("peq", 100.0, -4.0, 1.0)]
    doc = _kef_doc(f, no_harm=NoHarmResult(NoHarmStatus.SAFE, "x", 5))
    doc["filters"]["eq_proposals_r"] = []
    text = build_apo_text(doc, allow_unreleased=True)
    assert "Channel: L" in text and "Channel: R" not in text


def test_no_filters_raises():
    doc = _kef_doc([], no_harm=NoHarmResult(NoHarmStatus.SAFE, "x", 5), intentional_flat=True)
    with pytest.raises(ApoExportError, match="Keine Filter"):
        build_apo_text(doc, allow_unreleased=True)


def test_file_written_utf8_lf_and_no_silent_overwrite(tmp_path):
    p = tmp_path / "x.txt"
    written = export_apo_txt(p, _released())
    assert written == p
    assert p.read_bytes() == build_apo_text(_released()).encode("utf-8") and b"\r" not in p.read_bytes()
    with pytest.raises(ApoExportError, match="existiert bereits"):
        export_apo_txt(p, _released())
    export_apo_txt(p, _released(), overwrite=True)


def test_cli_refuses_unreleased_and_writes_released(tmp_path, capsys):
    from spatial_analyzer.cli import main
    from spatial_analyzer.filter_export import write_filter_export

    ok, bad = tmp_path / "ok.json", tmp_path / "bad.json"
    write_filter_export(ok, _released())
    write_filter_export(bad, _kef_doc(no_harm=NoHarmResult(NoHarmStatus.UNSAFE, "x", 5)))
    out = tmp_path / "out.txt"
    assert main(["apo-export", str(bad), str(out)]) == 1
    assert not out.exists()
    capsys.readouterr()
    assert main(["apo-export", str(bad), str(out), "--allow-unreleased"]) == 0
    assert not out.exists() and (tmp_path / "out_NICHT_FREIGEGEBEN.txt").exists()
    printed = capsys.readouterr().out
    # Die CLI nennt den tatsaechlich geschriebenen Pfad, nicht den angefragten.
    assert f"geschrieben: {tmp_path / 'out_NICHT_FREIGEGEBEN.txt'}\n" in printed
    assert f"geschrieben: {out}\n" not in printed and "NICHT FREIGEGEBEN" in printed
    assert main(["apo-export", str(ok), str(out)]) == 1
    args = ["apo-export", str(ok), str(out), "--allow-unreleased"]
    assert main(args) == 1  # gesperrte Datei bereits vorhanden
    assert main(args + ["--overwrite"]) == 0
    text = (tmp_path / "out_NICHT_FREIGEGEBEN.txt").read_text(encoding="utf-8")
    assert "NICHT_FREIGEGEBEN" in text and ": OFF " in text and ": ON " not in text
    assert not out.exists()


def test_shelves_are_refused_failclosed():
    filters = [PeakingFilter("lowshelf", 60.0, -2.0, 0.7)]
    doc = _kef_doc(filters, no_harm=NoHarmResult(NoHarmStatus.SAFE, "x", 5))
    with pytest.raises(ApoExportError, match="Shelves"):
        build_apo_text(doc, allow_unreleased=True)


def test_unreleased_file_name_carries_marker(tmp_path):
    doc = _kef_doc(no_harm=NoHarmResult(NoHarmStatus.UNSAFE, "x", 5))
    written = export_apo_txt(tmp_path / "eq.txt", doc, allow_unreleased=True)
    assert written == tmp_path / "eq_NICHT_FREIGEGEBEN.txt"
    assert written.exists() and not (tmp_path / "eq.txt").exists()


def test_unreleased_file_is_inert_guard_line_and_filters_off():
    """Nicht freigegeben: Sperrzeile ohne '#' (KEFplayer lehnt unbekannte Zeilen ab) und alle Filter OFF."""
    from spatial_analyzer.apo_export import UNRELEASED_GUARD_LINE

    doc = _kef_doc(no_harm=NoHarmResult(NoHarmStatus.UNSAFE, "x", 5))
    lines = build_apo_text(doc, allow_unreleased=True).splitlines()
    first_active = next(line for line in lines if not line.startswith("#"))
    assert first_active == UNRELEASED_GUARD_LINE
    assert not first_active.lower().startswith(("preamp:", "channel:", "filter", "delay:"))
    filters = [line for line in lines if line.startswith("Filter")]
    assert filters and all(": OFF PK " in line for line in filters)
    released = build_apo_text(_released()).splitlines()
    assert UNRELEASED_GUARD_LINE not in released
    assert all(": ON PK " in line for line in released if line.startswith("Filter"))


def test_apo_file_is_readable_by_kefplayer_parser_format():
    """Format-Gegenprobe: jede Filterzeile hat genau die von KEFplayer `parse_apo` gelesene Form."""
    import re

    text = build_apo_text(_released())
    pat = re.compile(r"^Filter \d+: ON PK Fc \d+\.\d{2} Hz Gain -?\d+\.\d{2} dB Q \d+\.\d{3}$")
    assert all(pat.match(line) for line in text.splitlines() if line.startswith("Filter"))


# ---- Review PR #81: atomares Schreiben, Kantenfaelle, echte KEFplayer-Gegenprobe ----


@pytest.mark.parametrize("overwrite", [False, True])
def test_failed_write_keeps_existing_file_and_leaves_no_temp(tmp_path, monkeypatch, overwrite):
    import os as _os

    import spatial_analyzer.apo_export as apo

    p = tmp_path / "eq.txt"
    if overwrite:
        p.write_bytes(b"Preamp: -1.00 dB\n")
    good = p.read_bytes() if p.exists() else None

    def boom(*a, **k):
        raise OSError("Platte voll")

    monkeypatch.setattr(apo.os, "fsync", boom)
    with pytest.raises(OSError, match="Platte voll"):
        export_apo_txt(p, _released(), overwrite=overwrite)
    assert (p.read_bytes() if p.exists() else None) == good  # Ziel unveraendert bzw. nicht angelegt
    assert [x.name for x in tmp_path.iterdir()] == (["eq.txt"] if overwrite else [])
    monkeypatch.setattr(apo.os, "fsync", _os.fsync)
    monkeypatch.setattr(apo.os, "replace", boom)
    if overwrite:
        with pytest.raises(OSError):
            export_apo_txt(p, _released(), overwrite=True)
        assert p.read_bytes() == good and [x.name for x in tmp_path.iterdir()] == ["eq.txt"]


def test_no_overwrite_even_if_target_appears_after_check(tmp_path, monkeypatch):
    """Race: Ziel entsteht zwischen Vorpruefung und Schreiben -> Fehler, vorhandene Datei bleibt."""
    import spatial_analyzer.apo_export as apo

    p = tmp_path / "eq.txt"
    operation = "rename" if apo.os.name == "nt" else "link"
    install = getattr(apo.os, operation)

    def install_after_race(src, dst):
        p.write_bytes(b"fremd\n")
        return install(src, dst)

    monkeypatch.setattr(apo.os, operation, install_after_race)
    with pytest.raises(ApoExportError, match="existiert bereits"):
        export_apo_txt(p, _released())
    assert p.read_bytes() == b"fremd\n" and [x.name for x in tmp_path.iterdir()] == ["eq.txt"]


def _unreleased_doc():
    return _kef_doc(no_harm=NoHarmResult(NoHarmStatus.UNSAFE, "x", 5))


def test_marker_already_in_name_is_not_doubled(tmp_path):
    written = export_apo_txt(tmp_path / "eq_NICHT_FREIGEGEBEN.txt", _unreleased_doc(), allow_unreleased=True)
    assert written == tmp_path / "eq_NICHT_FREIGEGEBEN.txt"


def test_path_without_suffix_gets_marker(tmp_path):
    written = export_apo_txt(tmp_path / "eq", _unreleased_doc(), allow_unreleased=True)
    assert written == tmp_path / "eq_NICHT_FREIGEGEBEN" and written.exists()


def test_overwrite_unreleased_replaces_only_marked_file(tmp_path):
    released = export_apo_txt(tmp_path / "eq.txt", _released())
    before = released.read_bytes()
    first = export_apo_txt(tmp_path / "eq.txt", _unreleased_doc(), allow_unreleased=True)
    with pytest.raises(ApoExportError, match="existiert bereits"):
        export_apo_txt(tmp_path / "eq.txt", _unreleased_doc(), allow_unreleased=True)
    first.write_text("alt\n", encoding="utf-8")
    again = export_apo_txt(tmp_path / "eq.txt", _unreleased_doc(), allow_unreleased=True, overwrite=True)
    assert again == first and "NICHT_FREIGEGEBEN:" in again.read_text(encoding="utf-8")
    assert released.read_bytes() == before  # freigegebene Datei nie angetastet


def test_one_empty_channel_file_written(tmp_path):
    doc = _kef_doc(no_harm=NoHarmResult(NoHarmStatus.SAFE, "x", 5), eq_proposals_l=[])
    text = export_apo_txt(tmp_path / "r.txt", doc, allow_unreleased=True).read_text(encoding="utf-8")
    assert "Channel: R" in text and "Channel: L" not in text


def _kefplayer_parse_apo():
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "KEFplayer" / "kefplayer" / "dsp.py"
    if not path.is_file():
        pytest.skip("KEFplayer nicht neben dem Repo vorhanden")
    name = "_kefplayer_dsp_gegenprobe"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod  # dataclasses brauchen das Modul in sys.modules
        try:
            spec.loader.exec_module(mod)
        except Exception as exc:  # z. B. fehlende Abhaengigkeit
            del sys.modules[name]
            pytest.skip(f"KEFplayer dsp.py nicht ladbar: {exc}")
    return sys.modules[name].parse_apo


def test_real_kefplayer_parse_apo_rejects_unreleased_and_loads_released():
    parse_apo = _kefplayer_parse_apo()
    with pytest.raises(ValueError, match="nicht unterstuetzt"):
        parse_apo(build_apo_text(_unreleased_doc(), allow_unreleased=True))
    prof = parse_apo(build_apo_text(_released()))
    preamp, ch = _parse(build_apo_text(_released()))
    assert prof.preamp_db == pytest.approx(preamp)
    assert len(prof.channels[0].filters) == len(ch["L"]) and len(prof.channels[1].filters) == len(ch["R"])


def _active_gain_lines(text):
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
            and (ln.lower().startswith("preamp") and "0.00 dB" not in ln or " ON " in ln.upper())]


def test_unreleased_view_file_has_no_active_preamp():
    """Issue #166: Sichtungsdatei aendert auch global keinen Pegel."""
    from spatial_analyzer.exporters import build_rew_generic_eq_text

    flt = [PeakingFilter(type="peq", fc=100.0, gain_db=6.0, q=2.0)]
    txt = build_rew_generic_eq_text(flt, preamp_db=-6.5, enabled=False)
    assert "Preamp: 0.00 dB" in txt and "# berechneter Preamp (nicht aktiv): -6.50 dB" in txt
    assert not _active_gain_lines(txt)
    assert "Preamp: -6.50 dB" in build_rew_generic_eq_text(flt, preamp_db=-6.5)


def test_cli_warns_about_stale_target_file(tmp_path, capsys):
    """Issue #166: alte Datei am Ziel wird ausdruecklich als nicht zu diesem Export gehoerig benannt."""
    from spatial_analyzer.cli import main

    target = tmp_path / "apo.txt"
    target.write_text("Preamp: -3.00 dB\n", encoding="utf-8")
    src = tmp_path / "missing.json"
    assert main(["apo-export", str(src), str(target)]) == 1
    out = capsys.readouterr().out
    assert "nicht moeglich" in out and "frueheren Export" in out and "NICHT zu diesem Export" in out
    fresh = tmp_path / "neu.txt"
    main(["apo-export", str(src), str(fresh)])
    assert "frueheren Export" not in capsys.readouterr().out
