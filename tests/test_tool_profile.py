import pytest

from spatial_analyzer.tool_profile import (
    REW_PROFIL,
    ToolProfileError,
    load_profile,
    validate_profile,
)

V = "5.40 Beta 154 API 0.9.9"


def test_rew_profil_laedt_und_ist_gueltig():
    p = load_profile(REW_PROFIL)
    assert p.werkzeug == "REW"
    assert p.version == V
    assert "match_target" in p.funktionen


def test_belegte_funktion_erlaubt():
    e = load_profile(REW_PROFIL).require("match_target", V)
    assert "Glaettungszustand" in e["datengrundlage"]


@pytest.mark.parametrize("funktion", ["fr_abruf_mit_ppo", "vector_average_gefenstert", "align_spl", "rt60"])
def test_gesperrte_funktion_abgelehnt(funktion):
    with pytest.raises(ToolProfileError, match="gesperrt"):
        load_profile(REW_PROFIL).require(funktion, V)


def test_unbelegte_funktion_abgelehnt():
    with pytest.raises(ToolProfileError, match="unbelegt"):
        load_profile(REW_PROFIL).require("excess_phase_version", V)


def test_minimalphase_belegt_mit_pflichtparametern():
    e = load_profile(REW_PROFIL).require("minimum_phase_version", V)
    assert "replicate data" in e["zugriff"] and "false" in e["pflichtzustand"]


def test_andere_version_macht_alles_unbelegt():
    p = load_profile(REW_PROFIL)
    assert p.status("match_target", "5.40 Beta 155 API 0.9.9") == "unbelegt"
    with pytest.raises(ToolProfileError, match="Version"):
        p.require("match_target", "5.40 Beta 155 API 0.9.9")


def test_unbekannte_funktion():
    with pytest.raises(ToolProfileError, match="nicht im Profil"):
        load_profile(REW_PROFIL).require("waterfall", V)


def test_belegt_ohne_beleg_ist_ungueltig():
    data = {"werkzeug": "X", "version": "1", "stand": "d", "funktionen": {
        "f": {"status": "belegt", "zugriff": "-", "datengrundlage": "-", "pflichtzustand": "-",
              "fallen": [], "beleg": "-"}}}
    assert any("ohne Beleg" in f for f in validate_profile(data))


def test_ungueltiger_status():
    data = {"werkzeug": "X", "version": "1", "stand": "d", "funktionen": {
        "f": {"status": "vielleicht", "zugriff": "-", "datengrundlage": "-", "pflichtzustand": "-",
              "fallen": [], "beleg": "x"}}}
    assert any("ungueltig" in f for f in validate_profile(data))
