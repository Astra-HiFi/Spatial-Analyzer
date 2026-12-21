"""Tests fuer den Mosconi-SD4-Schreiber (nur synthetische Vorlagen, keine echten Geraetedateien)."""

import math

import pytest

from spatial_analyzer.adapters.mosconi_pico.sd4 import (
    PARAM_OFFSET,
    PROVEN_CHANNEL_SLOT,
    SD4_LINES,
    Sd4Error,
    export_peq_sd4,
    parse_sd4_text,
    patch_peq,
    read_sd4,
    write_sd4,
)


def _start(slot, band):
    return 9312 + 320 * slot + 32 * band


def _template():
    lines = ["0"] * SD4_LINES
    for i in range(64, 73):
        lines[i] = ""  # offline gespeicherte Dateien haben dort leere Zeilen
    for slot in range(12):
        for band in range(10):
            p = _start(slot, band) + PARAM_OFFSET
            lines[p] = "127"  # Band aus
            lines[p + 1], lines[p + 2] = "0", "2"
            lines[p + 9] = "251"
            for i in range(0, 20):  # Koeffizienten (neutral: nur Markierung, damit Unveraendertheit pruefbar ist)
                lines[_start(slot, band) + i] = str((slot * 7 + band + i) % 251)
    return lines


def _params(lines, slot, band):
    p = _start(slot, band) + PARAM_OFFSET
    return [int(x) if x != "" else 0 for x in lines[p:p + 12]]


def _decode(lines, slot, band):
    r = _params(lines, slot, band)
    g = r[7] * 256 + r[8]
    g = (g - 65536 if g >= 32768 else g) / 1024
    return r[0], r[3] * 256 + r[4], (r[5] * 256 + r[6]) / 1024, g


def test_peaking_matches_bytes_the_gui_accepted_in_test_T41():
    out, rep = patch_peq(_template(), {1: [{"fc_hz": 1000, "q": 1.0, "gain_db": -3.0}]})
    p = _params(out, 0, 0)
    assert (p[0], p[3], p[4], p[5], p[6], p[7], p[8]) == (134, 3, 232, 4, 0, 244, 0)  # wie T41-Eingabe
    assert rep.hardware_validated is False and rep.bands_written == 1 and rep.channels == {1: 1}


@pytest.mark.parametrize("typ,marker", [("peq", 134), ("lowshelf", 133), ("highshelf", 132)])
def test_markers_by_type(typ, marker):
    out, _ = patch_peq(_template(), {2: [{"type": typ, "fc_hz": 48, "q": 1.0, "gain_db": -6.0}]})
    assert _decode(out, 1, 0)[0] == marker


def test_roundtrip_values_and_signed_gain():
    bands = [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}, {"fc_hz": 250, "q": 2.0, "gain_db": 3.0},
             {"fc_hz": 8000, "q": 3.0, "gain_db": -12.0}, {"fc_hz": 16000, "q": 1.0, "gain_db": 0.5}]
    out, _ = patch_peq(_template(), {5: bands})
    for i, b in enumerate(bands):
        m, f, q, g = _decode(out, 6, i)
        assert (m, f, q) == (134, b["fc_hz"], b["q"]) and g == pytest.approx(b["gain_db"], abs=1 / 1024)


def test_unused_bands_of_given_channel_are_switched_off_with_zero_gain():
    t = _template()
    t[_start(0, 5) + PARAM_OFFSET] = "134"
    t[_start(0, 5) + PARAM_OFFSET + 7], t[_start(0, 5) + PARAM_OFFSET + 8] = "12", "0"  # alter aktiver Filter
    out, _ = patch_peq(t, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    m, _, _, g = _decode(out, 0, 5)
    assert m == 127 and g == 0.0


def test_only_parameter_bytes_of_target_bands_change():
    t = _template()
    out, _ = patch_peq(t, {6: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    changed = [i for i in range(SD4_LINES) if out[i] != t[i]]
    allowed = set()
    for band in range(10):
        allowed |= set(range(_start(7, band) + PARAM_OFFSET, _start(7, band) + PARAM_OFFSET + 12))
    assert changed and set(changed) <= allowed  # keine Koeffizienten, kein anderer Slot, keine Kopfzeilen
    for band in range(10):
        s = _start(7, band)
        assert out[s:s + 20] == t[s:s + 20]


def test_bytes_not_understood_stay_as_in_template():
    t = _template()
    out, _ = patch_peq(t, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    p = _start(0, 0) + PARAM_OFFSET
    assert (out[p + 1], out[p + 2], out[p + 9]) == (t[p + 1], t[p + 2], t[p + 9])


def test_input_template_is_not_mutated():
    t = _template()
    before = list(t)
    patch_peq(t, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    assert t == before


def test_proven_channels_only():
    assert PROVEN_CHANNEL_SLOT == {1: 0, 2: 1, 3: 2, 4: 3, 5: 6, 6: 7, 7: 8, 8: 9, 9: 10, 10: 11}
    band = [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]
    for ch in (0, 11, -1, True, "1", 1.0):
        with pytest.raises(Sd4Error):
            patch_peq(_template(), {ch: band})


@pytest.mark.parametrize("band", [
    {"fc_hz": 10, "q": 1.0, "gain_db": 0.0}, {"fc_hz": 30000, "q": 1.0, "gain_db": 0.0},
    {"fc_hz": 100, "q": 0.1, "gain_db": 0.0}, {"fc_hz": 100, "q": 50, "gain_db": 0.0},
    {"fc_hz": 100, "q": 1.0, "gain_db": 13.0}, {"fc_hz": 100, "q": 1.0, "gain_db": -13.0},
    {"fc_hz": math.nan, "q": 1.0, "gain_db": 0.0}, {"fc_hz": math.inf, "q": 1.0, "gain_db": 0.0},
    {"fc_hz": True, "q": 1.0, "gain_db": 0.0}, {"fc_hz": "100", "q": 1.0, "gain_db": 0.0},
    {"fc_hz": 100, "q": 1.0}, {"fc_hz": 100, "q": 1.0, "gain_db": 0.0, "extra": 1},
    {"type": "lowpass", "fc_hz": 100, "q": 1.0, "gain_db": 0.0}, "x", None,
])
def test_invalid_band_is_rejected(band):
    with pytest.raises(Sd4Error):
        patch_peq(_template(), {1: [band]})


def test_too_many_bands_and_bad_container():
    band = {"fc_hz": 100, "q": 1.0, "gain_db": 0.0}
    with pytest.raises(Sd4Error):
        patch_peq(_template(), {1: [band] * 11})
    for bad in ({}, None, [], {1: None}, {1: "x"}):
        with pytest.raises(Sd4Error):
            patch_peq(_template(), bad)
    patch_peq(_template(), {1: [band] * 10})  # genau 10 ist erlaubt


def test_template_must_match_raster():
    t = _template()
    t[_start(0, 3) + PARAM_OFFSET] = "55"
    with pytest.raises(Sd4Error, match="Vorlage passt nicht zum Raster"):
        patch_peq(t, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": 0.0}]})
    t2 = _template()
    t2[_start(0, 0) + PARAM_OFFSET] = ""
    with pytest.raises(Sd4Error):
        patch_peq(t2, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": 0.0}]})
    with pytest.raises(Sd4Error, match="65536"):
        patch_peq(["0"] * 10, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": 0.0}]})


@pytest.mark.parametrize("text", ["", "1\r\n" * 10, ("1\r\n" * SD4_LINES).replace("1", "256", 1), ("1\r\n" * SD4_LINES).replace("1", "-1", 1),
                                  ("1\r\n" * SD4_LINES).replace("1", "x", 1), ("1\n" * SD4_LINES)])
def test_parse_rejects_invalid_text(text):
    with pytest.raises(Sd4Error):
        parse_sd4_text(text)


def test_files_crlf_no_overwrite_and_never_the_template(tmp_path):
    t = tmp_path / "vorlage.SD4"
    write_sd4(t, _template())
    assert t.read_bytes().endswith(b"\r\n") and t.read_bytes().count(b"\r\n") == SD4_LINES
    assert read_sd4(t) == _template()
    out = tmp_path / "neu.SD4"
    rep = export_peq_sd4(t, out, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    assert rep.hardware_validated is False and out.exists()
    with pytest.raises(Sd4Error, match="existiert bereits"):
        export_peq_sd4(t, out, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    export_peq_sd4(t, out, {1: [{"fc_hz": 200, "q": 1.0, "gain_db": -3.0}]}, overwrite=True)
    with pytest.raises(Sd4Error, match="Vorlage"):
        export_peq_sd4(t, t, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]}, overwrite=True)
    assert read_sd4(t) == _template()  # Original unveraendert


def test_failed_export_leaves_no_file(tmp_path):
    t = tmp_path / "vorlage.SD4"
    write_sd4(t, _template())
    out = tmp_path / "neu.SD4"
    with pytest.raises(Sd4Error):
        export_peq_sd4(t, out, {11: [{"fc_hz": 100, "q": 1.0, "gain_db": 0.0}]})
    assert not out.exists()


def test_cli_writes_copy_and_refuses_unproven_channel(tmp_path, capsys):
    import json

    from spatial_analyzer.cli import main

    t = tmp_path / "vorlage.SD4"
    write_sd4(t, _template())
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps({"peq": {"1": [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]}}), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"peq": {"11": [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]}}), encoding="utf-8")
    out = tmp_path / "out.SD4"
    assert main(["mosconi-sd4", str(t), str(out), str(bad)]) == 1 and not out.exists()
    assert main(["mosconi-sd4", str(t), str(out), str(ok)]) == 0 and out.exists()
    assert "Hinweis" in capsys.readouterr().out
    assert main(["mosconi-sd4", str(t), str(out), str(ok)]) == 1  # kein stilles Ueberschreiben
    assert read_sd4(t) == _template()


def test_fractional_frequency_is_rounded_half_up_and_reported():
    t = _template()
    out, rep = patch_peq(t, {1: [{"fc_hz": 31.5, "q": 1.0, "gain_db": -3.0}, {"fc_hz": 32.5, "q": 1.0, "gain_db": -3.0}]})
    assert _decode(out, 0, 0)[1] == 32 and _decode(out, 0, 1)[1] == 33  # nicht beide 32 (Banker-Rundung)
    assert sum("ganze Hz" in a for a in rep.adjustments) == 2


def test_integer_values_need_no_adjustment_and_shelf_is_flagged():
    _, rep = patch_peq(_template(), {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]})
    assert rep.adjustments == ()
    _, rep2 = patch_peq(_template(), {1: [{"type": "lowshelf", "fc_hz": 48, "q": 1.0, "gain_db": -6.0}]})
    assert any("Shelf" in a for a in rep2.adjustments)


def test_cli_rejects_ambiguous_channel_keys(tmp_path):
    import json

    from spatial_analyzer.cli import main

    t = tmp_path / "v.SD4"
    write_sd4(t, _template())
    band = [{"fc_hz": 100, "q": 1.0, "gain_db": 0.0}]
    for keys in ({"1": band, "01": band}, {" 1": band}, {"+1": band}, {"1_0": band}):
        j = tmp_path / "k.json"
        j.write_text(json.dumps({"peq": keys}), encoding="utf-8")
        out = tmp_path / "o.SD4"
        assert main(["mosconi-sd4", str(t), str(out), str(j)]) == 1 and not out.exists()


def test_failed_write_keeps_existing_file_and_leaves_no_temp(tmp_path, monkeypatch):
    t = tmp_path / "v.SD4"
    write_sd4(t, _template())
    out = tmp_path / "out.SD4"
    write_sd4(out, _template())
    good = out.read_bytes()
    import os as _os

    def boom(*a, **k):
        raise OSError("Platte voll")

    monkeypatch.setattr(_os, "replace", boom)
    with pytest.raises(OSError):
        export_peq_sd4(t, out, {1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]}, overwrite=True)
    assert out.read_bytes() == good  # alte gute Datei unveraendert
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".sd4_")]


@pytest.mark.parametrize("ch,slot", [(1, 0), (2, 1), (3, 2), (4, 3), (5, 6), (6, 7), (7, 8), (8, 9), (9, 10), (10, 11)])
def test_each_proven_channel_writes_into_its_slot_only(ch, slot):
    t = _template()
    out, _ = patch_peq(t, {ch: [{"fc_hz": 200 * (slot + 1), "q": 1.0, "gain_db": -3.0}]})
    assert _decode(out, slot, 0)[:2] == (134, 200 * (slot + 1))  # wie im GUI-Foto T42: Band 1 = 200*(Slot+1) Hz
    other = [i for i in range(SD4_LINES) if out[i] != t[i] and not any(
        _start(slot, b) + PARAM_OFFSET <= i < _start(slot, b) + PARAM_OFFSET + 12 for b in range(10))]
    assert other == []


# --- Delay, Level, Phase, Hoch-/Tiefpass (T44, T44b, T45, T46) ---------------------------------

from spatial_analyzer.adapters.mosconi_pico.sd4 import export_sd4, patch_channel_params  # noqa: E402


def _ints(lines, a, n):
    return [int(x) if x != "" else 0 for x in lines[a:a + n]]


@pytest.mark.parametrize("ch,slot", sorted(PROVEN_CHANNEL_SLOT.items()))
def test_delay_level_phase_land_in_the_proven_slot(ch, slot):
    out, notes = patch_channel_params(_template(), {ch: {"delay_ms": 0.5 * ch, "level_db": -0.5 * ch, "phase_deg": 180}})
    assert _ints(out, 1408 + 2 * slot, 2) == [(96 * ch) >> 8, (96 * ch) & 255]  # 0,5*ch ms * 192
    assert int(out[1280 + slot]) == 24 + ch  # (24 - w) * 0,5 = -0,5*ch
    assert (int(out[1392 + slot // 8]) >> (slot % 8)) & 1 == 1
    assert notes == ()


def test_phase_pattern_of_test_T45_gives_the_bytes_the_gui_accepted():
    out, _ = patch_channel_params(_template(), {ch: {"phase_deg": 180} for ch in (2, 3, 5, 8, 9)})
    assert (int(out[1392]), int(out[1393])) == (70, 6)


def test_phase_zero_clears_only_its_own_bit():
    base = _template()
    base[1392] = "255"
    out, _ = patch_channel_params(base, {2: {"phase_deg": 0}})
    assert int(out[1392]) == 255 - 2


def test_filter_blocks_of_test_T46():
    out, notes = patch_channel_params(_template(), {3: {
        "highpass": {"type": "linkwitz", "slope_db": 12, "fc_hz": 300},
        "lowpass": {"type": "butterworth", "slope_db": 12, "fc_hz": 5200}}})
    assert _ints(out, 2304 + 20, 8) == [168, 1, 44, 0, 0, 170, 20, 80]  # Slot 2; Bytes 3/4 unveraendert
    assert notes == ()


def test_filter_off_writes_type_only_and_unproven_type_is_reported():
    base = _template()
    base[2304 + 1], base[2304 + 2] = "24", "156"
    out, notes = patch_channel_params(base, {1: {"highpass": {"slope_db": 0}}})
    assert int(out[2304]) == 162 and out[2305:2307] == ["24", "156"] and notes == ()
    # Review 03.12.2026: auch "aus" mit nicht belegtem Typ-Byte (160 = aus/Linkwitz) wird gemeldet.
    out, notes = patch_channel_params(base, {1: {"highpass": {"type": "linkwitz", "slope_db": 0}}})
    assert int(out[2304]) == 160 and any("Typ-Byte 160" in n for n in notes)
    out, notes = patch_channel_params(base, {1: {"highpass": {"type": "bessel", "slope_db": 12, "fc_hz": 80}}})
    assert int(out[2304]) == 169 and any("nicht einzeln" in n for n in notes)


def test_only_requested_fields_change():
    base = _template()
    out, _ = patch_channel_params(base, {1: {"delay_ms": 2.0}})
    assert [i for i in range(SD4_LINES) if out[i] != base[i]] == [1408, 1409]


@pytest.mark.parametrize("spec", [
    {"delay_ms": 5.1}, {"delay_ms": -0.1}, {"delay_ms": True}, {"level_db": 0.5}, {"level_db": -13},
    {"phase_deg": 90}, {"phase_deg": True}, {"nope": 1}, {}, {"highpass": {"slope_db": 30, "fc_hz": 80}},
    {"highpass": {"type": "elliptic", "slope_db": 12, "fc_hz": 80}}, {"highpass": {"slope_db": 12}},
    {"lowpass": {"slope_db": 12, "fc_hz": 10}}, {"highpass": "x"},
])
def test_invalid_channel_params_are_rejected(spec):
    with pytest.raises(Sd4Error):
        patch_channel_params(_template(), {1: spec})


def test_channel_params_only_for_proven_channels():
    for ch in (0, 11, True, "1"):
        with pytest.raises(Sd4Error):
            patch_channel_params(_template(), {ch: {"delay_ms": 1.0}})


def test_rounding_is_reported():
    _, notes = patch_channel_params(_template(), {1: {"delay_ms": 1.003, "level_db": -1.25}})
    assert len(notes) == 2


def test_export_sd4_combines_peq_and_channel_params(tmp_path):
    t, o = tmp_path / "v.SD4", tmp_path / "o.SD4"
    write_sd4(t, _template())
    rep = export_sd4(t, o, peq={1: [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0}]}, channels={1: {"delay_ms": 1.0}})
    out = read_sd4(o)
    assert rep.hardware_validated is False and rep.bands_written == 1
    assert _decode(out, 0, 0) == (134, 100, 1.0, -3.0) and out[1408:1410] == ["0", "192"]
    with pytest.raises(Sd4Error):
        export_sd4(t, tmp_path / "x.SD4")
    assert read_sd4(t) == _template()


def test_cli_accepts_channels_only_json(tmp_path):
    import json

    from spatial_analyzer.cli import main

    t, j, o = tmp_path / "v.SD4", tmp_path / "c.json", tmp_path / "o.SD4"
    write_sd4(t, _template())
    j.write_text(json.dumps({"channels": {"1": {"delay_ms": 1.0, "phase_deg": 180}}}), encoding="utf-8")
    assert main(["mosconi-sd4", str(t), str(o), str(j)]) == 0
    assert read_sd4(o)[1409] == "192" and read_sd4(o)[1392] == "1"
    j.write_text(json.dumps({"channels": {"1": {"delay_ms": 99}}}), encoding="utf-8")
    assert main(["mosconi-sd4", str(t), str(tmp_path / "p.SD4"), str(j)]) == 1


@pytest.mark.parametrize("typ,slope,byte", [("butterworth", 6, 166), ("bessel", 6, 165), ("butterworth", 18, 174),
                                            ("chebyshev", 24, 179), ("chebyshev", 6, 167), ("chebyshev", 18, 175)])
def test_filter_bytes_the_gui_displayed_in_test_T49(typ, slope, byte):
    out, notes = patch_channel_params(_template(), {1: {"highpass": {"type": typ, "slope_db": slope, "fc_hz": 100}}})
    assert int(out[2304]) == byte and notes == ()


def test_filter_combination_not_individually_seen_is_flagged():
    _, notes = patch_channel_params(_template(), {1: {"lowpass": {"type": "chebyshev", "slope_db": 12, "fc_hz": 500}}})
    assert any("nicht einzeln" in n for n in notes)


# ---- Review PR #81 ----


@pytest.mark.parametrize("typ,byte,flagged", [("bessel", 161, True), ("chebyshev", 163, True), ("butterworth", 162, False)])
def test_filter_off_type_byte_reported_unless_proven(typ, byte, flagged):
    out, notes = patch_channel_params(_template(), {1: {"highpass": {"type": typ, "slope_db": 0}}})
    assert int(out[2304]) == byte
    assert any(f"Typ-Byte {byte}" in n for n in notes) is flagged


def test_bands_identical_after_quantisation_are_reported():
    _, rep = patch_peq(_template(), {1: [{"fc_hz": 100.0, "q": 2.0, "gain_db": -3.0},
                                        {"fc_hz": 100.04, "q": 2.0, "gain_db": -3.0}]})
    assert any("identisch mit Band 1" in n for n in rep.adjustments)
    _, rep = patch_peq(_template(), {1: [{"fc_hz": 100.0, "q": 2.0, "gain_db": -3.0},
                                        {"fc_hz": 101.0, "q": 2.0, "gain_db": -3.0}]})
    assert not any("identisch" in n for n in rep.adjustments)


def test_sd4_race_preserves_new_file(tmp_path, monkeypatch):
    import os

    target = tmp_path / "new.SD4"
    operation = "rename" if os.name == "nt" else "link"
    install = getattr(os, operation)

    def concurrent_create(src, dst):
        target.write_bytes(b"other")
        return install(src, dst)

    monkeypatch.setattr(os, operation, concurrent_create)
    with pytest.raises(Sd4Error, match="existiert bereits"):
        write_sd4(target, _template())
    assert target.read_bytes() == b"other"
    assert list(tmp_path.iterdir()) == [target]


def test_windows_sd4_does_not_require_hardlinks(tmp_path, monkeypatch):
    import os

    if os.name != "nt":
        pytest.skip("nur Windows")
    def refuse(*args):
        raise PermissionError("no hardlinks")

    monkeypatch.setattr(os, "link", refuse)
    target = tmp_path / "test.SD4"
    write_sd4(target, _template())
    assert read_sd4(target) == _template()
