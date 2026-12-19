"""G2 h: Konkurrenz, Abbruch und Freigabe ohne Verbindung zum Messgeraet."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from spatial_analyzer import rew_sperre
from spatial_analyzer.rew_client import RewApiError
from spatial_analyzer.rew_workspace import EQ_PFADE, RewWorkspace
from tests.test_rew_notes_writer import UID, _new, _Reader, _Session, _test_writer
from tests.test_rew_workspace import FakeRew


def test_zweiter_prozess_gesperrt_und_nach_freigabe_erlaubt():
    code = """
import sys
from pathlib import Path
from spatial_analyzer import rew_sperre
rew_sperre._pfad = lambda: Path(sys.argv[1])
try:
    with rew_sperre.Schreibsperre():
        print('frei')
except rew_sperre.RewApiError:
    print('belegt')
"""

    def probe():
        return subprocess.check_output(
            [sys.executable, "-c", code, str(rew_sperre._pfad())], text=True, timeout=15
        ).strip()

    with rew_sperre.Schreibsperre():
        assert probe() == "belegt"
    assert probe() == "frei"


def test_workspace_sperrt_notes_und_zweiten_workspace_bis_nach_ruecklesen():
    session = _Session()
    writer = _test_writer(_Reader({"title": "x", "notes": "y"}), session)
    _new(writer, UID)
    rew = FakeRew()
    versuche = []

    def transport(m, p, v):
        if m == "GET" and p == "/version":
            versuche.append(writer.write_title_and_notes(UID, "x", "y"))
        return rew(m, p, v)

    def konkurrenz():
        fremd = FakeRew()
        with pytest.raises(RewApiError, match="Schreibsperre"):
            with RewWorkspace(fremd):
                pytest.fail("zweiter Workspace aktiv")
        assert not fremd.aufrufe

    with RewWorkspace(transport) as ws, ThreadPoolExecutor(1) as pool:
        pool.submit(konkurrenz).result()
        with pytest.raises(RewApiError, match="Schreibsperre"):
            pool.submit(ws._sperre.pruefe).result()
        ws.setze("/eq/match-target-settings", {"startFrequency": 41}, "eq_einstellungen")
    # Start und Ende sowie Versionskontrolle vor Setzen und jedem EQ-Ruecksetzen.
    assert len(versuche) == 2 + 1 + len(EQ_PFADE)
    assert all(not r.ok and "Schreibsperre" in r.message for r in versuche)
    assert not session.calls
    assert rew.settings["/eq/match-target-settings"] == {"startFrequency": 20}
    writer._reader.ids = ()
    _new(writer, UID)
    assert writer.write_title_and_notes(UID, "x", "y").ok


def test_notes_haelt_sperre_beim_ruecklesen():
    class Reader(_Reader):
        def get_measurement_meta(self, uuid):
            with pytest.raises(RewApiError, match="Schreibsperre"):
                with RewWorkspace(FakeRew()):
                    pytest.fail("Workspace waehrend Notes aktiv")
            return super().get_measurement_meta(uuid)

    writer = _test_writer(Reader({"title": "x", "notes": "y"}), _Session())
    _new(writer, UID)
    assert writer.write_title_and_notes(UID, "x", "y").ok


@pytest.mark.parametrize("abbruch", [1, 2])
def test_abbruch_beim_start_oder_abschluss_gibt_sperre_frei(abbruch):
    rew = FakeRew()
    anzahl = 0

    def transport(m, p, v):
        nonlocal anzahl
        if p == "/version":
            anzahl += 1
            if anzahl == abbruch:
                raise KeyboardInterrupt
        return rew(m, p, v)

    with pytest.raises(KeyboardInterrupt):
        with RewWorkspace(transport):
            pass
    with RewWorkspace(FakeRew()):
        pass
