"""Tests für scripts/check_live_beleg.py (M4, Regel E2)."""

import importlib.util
from pathlib import Path

_PFAD = Path(__file__).resolve().parents[1] / "scripts" / "check_live_beleg.py"
_spec = importlib.util.spec_from_file_location("check_live_beleg", _PFAD)
assert _spec and _spec.loader
clb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clb)

BELEG = "docs/belege/rew_rohdaten_b156_20261219.json"


def _da(*pfade):
    return lambda p: p in pfade


def test_ohne_rew_aenderung_kein_beleg_noetig():
    ok, _ = clb.pruefe(["docs/X.md", "spatial_analyzer/gate.py"], "", _da())
    assert ok


def test_rew_aenderung_ohne_beleg_rot():
    ok, msg = clb.pruefe(["spatial_analyzer/rew_workspace.py"], "Fix.", _da())
    assert not ok and "rew_workspace.py" in msg


def test_profil_und_windowspfad_zaehlen():
    assert clb.rew_dateien(["spatial_analyzer\\tool_profiles\\rew_5_40_b156.json",
                            "spatial_analyzer/tool_profiles/rew_5_40_b156_schnittstelle.json"])


def test_ausgefuellte_pr_vorlage_erfuellt_ci():
    vorlage = (_PFAD.parents[1] / ".github/pull_request_template.md").read_text(encoding="utf-8")
    body = vorlage.replace("docs/belege/<datei>.json", BELEG)
    ok, msg = clb.pruefe(["spatial_analyzer/rew_konventionen.py"], body, _da(BELEG))
    assert ok, msg


def test_vorhandener_beleg_gruen():
    ok, _ = clb.pruefe(["spatial_analyzer/rew_client.py"], f"Text\nLive-Beleg: {BELEG}\n", _da(BELEG))
    assert ok


def test_beleg_in_backticks_gruen():
    ok, _ = clb.pruefe(["spatial_analyzer/rew_client.py"], f"Live-Beleg: `{BELEG}`", _da(BELEG))
    assert ok


def test_fehlende_belegdatei_rot():
    ok, msg = clb.pruefe(["spatial_analyzer/rew_client.py"], f"Live-Beleg: {BELEG}", _da())
    assert not ok and "nicht im PR-Stand" in msg


def test_entfaellt_mit_begruendung_gruen():
    ok, _ = clb.pruefe(["spatial_analyzer/messkampagne.py"],
                       "Live-Beleg: entfällt – nur Umbenennung, REW-Aufrufe unverändert", _da())
    assert ok


def test_entfaellt_ohne_begruendung_rot():
    ok, _ = clb.pruefe(["spatial_analyzer/messkampagne.py"], "Live-Beleg: entfällt – ja", _da())
    assert not ok


def test_beleg_ausserhalb_belege_ordner_zaehlt_nicht():
    ok, _ = clb.pruefe(["spatial_analyzer/rew_client.py"], "Live-Beleg: tests/x.json", _da("tests/x.json"))
    assert not ok
