"""Befund G1 (Freigabepruefung 17.12.2026): keine Freigabe ohne zuverlaessige Phasenabtastung.

Abnahmefaelle aus Abnahme.md: B/C/D/E muessen gesperrt sein, F (Grenzwert exakt 0,01) und
H (feine Phase, gueltiger Import) bleiben freigegeben, G (Import fehlt) bleibt gesperrt.
Wirkung wird an echten Ausgabedateien geprueft, nicht nur am Gate-Status.
"""
import json

import numpy as np
import pytest

from tests.release_fixture import valid_provenance

from spatial_analyzer.eq_solver import NoHarmStatus
from spatial_analyzer.exporters import BLOCKED_PROFILE_KEY
from spatial_analyzer.pipeline import run_pipeline


def _data(fraction, coarse, import_status="GUELTIG", with_fraction=True):
    f = np.arange(15.0, 15.0 + 0.5 * 8000, 0.5)
    spl = 75 + 6 * np.exp(-0.5 * (np.log2(f / 700) / 0.55) ** 2)
    phase = ((-360 * f * 0.4 + 180) % 360 - 180) if coarse else np.zeros_like(f)
    positions = []
    for pid in ("P01", "P02", "P03"):
        ch = {"freq_hz": f.tolist(), "spl_db": spl.tolist(), "phase_deg": phase.tolist()}
        if with_fraction:
            ch["source_coarse_phase_fraction"] = fraction
        positions.append({"id": pid, "l": dict(ch), "r": dict(ch)})
    data = {"positions": positions}
    if import_status is not None:
        data["provenance"] = dict(valid_provenance(positions), import_status=import_status)
    return data


def _run(tmp_path, data):
    path = tmp_path / "in.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "out"
    report = run_pipeline(path, out)
    profile = json.loads((out / "kefplayer_profile.json").read_text(encoding="utf-8"))
    rew_l = (out / "rew_eq_L.txt").read_text(encoding="utf-8")
    return report, profile, rew_l


@pytest.mark.parametrize("fraction, with_fraction", [
    (1.0, True),        # B/C: Quelle 100 % grob
    (0.010001, True),   # C/F: knapp ueber der Grenze
    (-0.1, True),       # E: ungueltiger Anteil
    (1.1, True),        # E: ungueltiger Anteil
    (None, False),      # D: Quelle unbekannt (grobes Raster ohne Angabe)
])
def test_unreliable_phase_is_never_released(tmp_path, fraction, with_fraction):
    report, profile, rew_l = _run(tmp_path, _data(fraction, coarse=True, with_fraction=with_fraction))
    assert report.eq_proposals_l, "ohne Filtervorschlaege waere der Nachweis wertlos"
    assert report.do_no_harm.status is NoHarmStatus.INCONCLUSIVE
    assert not report.do_no_harm.is_released
    assert BLOCKED_PROFILE_KEY in profile
    assert all(": OFF " in ln for ln in rew_l.splitlines() if ln.startswith("Filter"))
    assert any("NICHT FREIGEGEBEN" in n and "G1" in n for n in report.notes)
    assert not [n for n in report.notes if n.startswith("Do-No-Harm-Check bestanden (SAFE)")]


@pytest.mark.parametrize("fraction", [0.0, 0.01])  # H Positivkontrolle, F Grenze exakt
def test_reliable_phase_with_valid_import_stays_released(tmp_path, fraction):
    report, profile, rew_l = _run(tmp_path, _data(fraction, coarse=False))
    assert report.eq_proposals_l
    assert report.do_no_harm.status is NoHarmStatus.SAFE
    assert report.do_no_harm.is_released
    assert BLOCKED_PROFILE_KEY not in profile
    assert ": OFF " not in rew_l


def test_missing_import_status_still_blocks(tmp_path):  # G
    report, profile, _ = _run(tmp_path, _data(1.0, coarse=True, import_status=None))
    assert not report.do_no_harm.is_released
    assert BLOCKED_PROFILE_KEY in profile
