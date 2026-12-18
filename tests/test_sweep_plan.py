from types import SimpleNamespace as NS
from spatial_analyzer import messkampagne as mk, guided_session as gs


def test_plan():
    p = gs.PROFILES["sweep-vorabtest"]
    assert [(s.position_id, s.channel) for s in gs.build_plan(p, False)] == [(f"V{i:02d}", "L") for i in range(1, 8)]
    assert gs._sweep_test_error("V01", None, None)


def test_jbl(monkeypatch):
    conf = dict(startFrequency=0, endFrequency=20000, length="256k", fillSilenceWithDither=False)
    ws = NS(lauf="test", version="test", protokoll=[], _lies=lambda _: conf)
    a = NS(timing="Acoustic", ausgang="JBL", eingang="Mic", berichtordner=None, schutz_db=81, messgrenze_db=112)
    calls = []
    reports = []

    def setup(ws, checks):
        i = len(calls)
        conf.update(startFrequency=15, endFrequency=2000 if i in (0, 6) else 20000,
                    length="1M" if i in (2, 4) else "512k")
        assert not checks[0].pruefe(dict(conf, startFrequency=0))
        return NS(bereit=checks[0].pruefe(conf))

    def measure(*args, **kw):
        calls.append(kw["kurzname"])
        return NS(titel="test", urteil="gut", gruende=[], werte={})

    monkeypatch.setattr(mk, "vorbereiten", setup)
    monkeypatch.setattr(mk, "messen", measure)
    monkeypatch.setattr(mk, "windows_checkliste", lambda ws: None)
    monkeypatch.setattr(mk, "_bericht_speichern", lambda data, folder: reports.append(data))
    points = [p for p in mk.sollzustand("JBL", "Mic", None, schutz_db=81, messgrenze_db=112) if p.pfad == "/measure/sweep/configuration"]
    assert mk._jbl_reihe(ws, a, points) == 0
    assert calls == [f"V{i:02d}_{v}" for i, v in enumerate("ABCBCBA", 1)]
    assert len(reports[0]["messungen"]) == 7
    assert reports[0]["schutz_db_spl"] == 81 and reports[0]["messgrenze_db_spl"] == 112
    monkeypatch.setattr(mk, "vorbereiten", lambda *args: NS(bereit=False))
    assert mk._jbl_reihe(ws, a, points) == 2 and len(calls) == 7
