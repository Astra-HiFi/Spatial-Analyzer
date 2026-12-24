"""Stufe 4: Vorher/Nachher-Vergleich zweier Kampagnenberichte (synthetische Berichte)."""

import json
from pathlib import Path

import pytest

from spatial_analyzer import kampagne_vergleich as kv
from spatial_analyzer import messkampagne as mk

BEREICHE = ["Tiefbass", "Bass", "Grundton", "Mitten", "Höhen", "Brillanz"]
FENSTER = {"leftWindowType": "Tukey 0.25", "rightWindowType": "Tukey 0.25", "leftWindowWidthms": 125.0,
           "rightWindowWidthms": 500.0, "addFDW": False, "addMTW": False, "refTimems": 0.01}


def bericht(rel: dict[str, list[float]], *, art="wiederholbarkeit", kal=None, geraete=None, freq_step=0.366,
            beurteilbar=True, positionen=None, titel=None):
    bereiche = [{"bereich": n, "von_hz": 1.0, "bis_hz": 2.0, "relativpegel_db": rel[n],
                 "streuung_db": None if None in rel[n] else max(rel[n]) - min(rel[n])} for n in BEREICHE]
    dg = [{"uuid": f"u{i}", "glaettung": "None", "freqStep": freq_step, "ppo": None, "startFreq": freq_step,
           "ir_fenster": dict(FENSTER, refTimems=0.01 * i)} for i in range(len(rel["Bass"]))]
    if art == "positionen" and positionen is None and titel is None:
        positionen = [f"Pos{i + 1}" for i in range(len(dg))]
    for i, d in enumerate(dg):
        if positionen is not None:
            d["position"] = positionen[i]
        if titel is not None:
            d["titel"] = titel[i]
    b = {"lauf": "x", "kalibrierdatei": kal, "messungen": [],
         "auswertung": {"art": art, "beurteilbar": beurteilbar, "grund": "" if beurteilbar else "zu wenig",
                        "bereiche": bereiche, "datengrundlage": dg}}
    if geraete is not None:
        b["geraete"] = geraete
    return b


def gleich(wert=0.0, streu=0.2):
    return {n: [wert, wert + streu, wert + streu / 2] for n in BEREICHE}


def test_identitaet_keine_aenderung():
    a = bericht(gleich())
    v = kv.vergleiche(a, a)
    assert v.vergleichbar
    assert all(b["urteil"] == "keine belegte Änderung" and b["aenderung_db"] == 0 for b in v.bereiche)
    assert "VORLÄUFIG" in kv.seite(v)[0]


def test_positivkontrolle_bass_lauter():
    rel_b = gleich()
    rel_b["Bass"] = [x + 3.0 for x in rel_b["Bass"]]
    v = kv.vergleiche(bericht(gleich()), bericht(rel_b))
    urteile = {b["bereich"]: b["urteil"] for b in v.bereiche}
    assert urteile["Bass"] == "lauter"
    assert urteile["Grundton"] == "keine belegte Änderung"


def test_aenderung_unter_mindestschwelle_nicht_belegt():
    rel_b = gleich()
    rel_b["Höhen"] = [x - 0.9 for x in rel_b["Höhen"]]
    v = kv.vergleiche(bericht(gleich()), bericht(rel_b))
    assert {b["bereich"]: b["urteil"] for b in v.bereiche}["Höhen"] == "keine belegte Änderung"


def test_streuung_hebt_schwelle():
    a = gleich()
    a["Tiefbass"] = [0.0, 4.0, 2.0]
    b = gleich()
    b["Tiefbass"] = [3.5, 3.5, 3.5]  # +1.5 dB im Mittel, Streuung vorher 4 dB
    v = kv.vergleiche(bericht(a), bericht(b))
    t = next(x for x in v.bereiche if x["bereich"] == "Tiefbass")
    assert t["schwelle_db"] == 4.0 and t["urteil"] == "keine belegte Änderung"


def test_nullvergleich_hebt_schwelle_und_entfernt_vorlaeufig():
    null_b = gleich()
    null_b["Bass"] = [x - 2.2 for x in null_b["Bass"]]
    nachher = gleich()
    nachher["Bass"] = [x + 2.0 for x in nachher["Bass"]]
    ohne = kv.vergleiche(bericht(gleich()), bericht(nachher))
    mit = kv.vergleiche(bericht(gleich()), bericht(nachher),
                        null=(bericht(gleich()), bericht(null_b), "n0 -> n1"))
    assert {b["bereich"]: b["urteil"] for b in ohne.bereiche}["Bass"] == "lauter"
    assert {b["bereich"]: b["urteil"] for b in mit.bereiche}["Bass"] == "keine belegte Änderung"
    assert "VORLÄUFIG" not in kv.seite(mit)[0]


def test_nicht_vergleichbar_kalibrierung_raster_art_geraete():
    basis = bericht(gleich(), geraete={"ausgang": "JBL"})
    for anders, wort in [(bericht(gleich(), kal="umik.txt", geraete={"ausgang": "JBL"}), "Kalibrierdatei"),
                         (bericht(gleich(), freq_step=0.7, geraete={"ausgang": "JBL"}), "Raster"),
                         (bericht(gleich(), art="positionen", geraete={"ausgang": "JBL"}), "Art"),
                         (bericht(gleich(), geraete={"ausgang": "KEF"}), "Geräte"),
                         (bericht(gleich(), beurteilbar=False), "keine beurteilbare")]:
        v = kv.vergleiche(basis, anders)
        assert not v.vergleichbar and v.bereiche == []
        assert any(wort in g for g in v.gruende), (wort, v.gruende)
        assert "NICHT vergleichbar" in "\n".join(kv.seite(v))


def test_nullvergleich_unpassend_sperrt():
    v = kv.vergleiche(bericht(gleich()), bericht(gleich()),
                      null=(bericht(gleich(), kal="umik.txt"), bericht(gleich(), kal="umik.txt"), "n"))
    assert not v.vergleichbar
    assert any("Nullvergleich" in g for g in v.gruende)


def test_geraete_fehlen_nur_hinweis():
    v = kv.vergleiche(bericht(gleich()), bericht(gleich(), geraete={"ausgang": "JBL"}))
    assert v.vergleichbar and any("Geräte" in h for h in v.hinweise)


def test_bericht_und_vergleich_nutzen_nur_den_projektordner(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    ziel = tmp_path / "Desktop" / "HiFi-Projekt" / "Spatial-Kampagnen"
    alt = tmp_path / "Documents" / "Spatial-Kampagnen"
    alt.mkdir(parents=True)
    for tag in ("01", "02"):
        (alt / f"kampagne_202612{tag}.json").write_text("Altbestand", encoding="utf-8")

    pfade = []
    for tag in ("03", "04"):
        daten = bericht(gleich())
        daten["lauf"] = f"202612{tag}"
        name = f"kampagne_{daten['lauf']}.json"
        pfade.append(ziel / name)
        assert mk._bericht_speichern(daten, None) == str(ziel / name)
        assert kv.letzte_berichte() == pfade
        assert kv.main([]) == (2 if tag == "03" else 0)

    ausgabe = capsys.readouterr().out
    assert "vorher:  kampagne_20261203.json" in ausgabe
    assert "nachher: kampagne_20261204.json" in ausgabe
    assert sorted(p.read_text(encoding="utf-8") for p in alt.iterdir()) == ["Altbestand"] * 2


def test_berichtordner_explizit_auch_im_altbestand(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    alt = tmp_path / "Documents" / "Spatial-Kampagnen" / "JBL-Vorabtest"
    pfade = []
    for tag in ("01", "02"):
        daten = bericht(gleich())
        daten["lauf"] = f"202612{tag}"
        pfad = mk._bericht_speichern(daten, str(alt))
        assert pfad == str(alt / f"kampagne_202612{tag}.json")
        pfade.append(pfad)
    assert kv.main(["--ordner", str(alt)]) == 0
    assert kv.main(pfade) == 0
    assert not (tmp_path / "Desktop").exists()


def test_main_letzte_zwei_berichte(tmp_path, capsys):
    for name in ("kampagne_20261213-231618.json", "kampagne_20261214-065747.json"):
        (tmp_path / name).write_text(json.dumps(bericht(gleich())), encoding="utf-8")
    assert kv.main(["--ordner", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "vorher:  kampagne_20261213-231618.json" in out and "nachher: kampagne_20261214-065747.json" in out


def test_main_zu_wenig_berichte(tmp_path):
    assert kv.main(["--ordner", str(tmp_path)]) == 2


def test_als_json_ohne_nan():
    rel = gleich()
    rel["Brillanz"] = [None, 1.0, 1.0]
    v = kv.vergleiche(bericht(gleich()), bericht(rel))
    assert {b["bereich"]: b["urteil"] for b in v.bereiche}["Brillanz"] == "keine Daten"
    json.dumps(kv.als_json(v), allow_nan=False)


def test_nullvergleich_mit_luecke_fail_closed():
    null_b = gleich()
    null_b["Bass"] = [None, 1.0, 1.0]
    nachher = gleich()
    nachher["Bass"] = [x + 2.0 for x in nachher["Bass"]]
    v = kv.vergleiche(bericht(gleich()), bericht(nachher), null=(bericht(gleich()), bericht(null_b), "n"))
    assert {b["bereich"]: b["urteil"] for b in v.bereiche}["Bass"] == "keine Daten"


def test_bereichsgrenzen_oder_fehlender_bereich_sperren():
    anders = bericht(gleich())
    anders["auswertung"]["bereiche"][0]["von_hz"] = 5.0
    kurz = bericht(gleich())
    kurz["auswertung"]["bereiche"].pop()
    bezug = bericht(gleich())
    bezug["auswertung"]["bezug_hz"] = [400.0, 2000.0]
    for b in (anders, kurz, bezug):
        v = kv.vergleiche(bericht(gleich()), b)
        assert not v.vergleichbar and any("Frequenzbereiche" in g for g in v.gruende)


def test_bezugsband_alt_gleich_neu():
    neu = bericht(gleich())
    neu["auswertung"]["bezug_hz"] = list(kv.BEZUG_HZ)
    assert kv.vergleiche(bericht(gleich()), neu).vergleichbar


# --- #251: Positionsidentitaet statt nur Anzahl (Befund Astra 18.12.) ---

def _pos(positionen=None, titel=None):
    return bericht(gleich(), art="positionen", positionen=positionen, titel=titel)


def test_gleiche_positionen_vergleichbar():
    assert kv.vergleiche(_pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])).vergleichbar


def test_gleiche_anzahl_andere_positionen_nicht_vergleichbar():
    v = kv.vergleiche(_pos(["Pos1", "Pos2", "Pos4"]), _pos(["Pos1", "Pos3", "Pos4"]))
    assert not v.vergleichbar
    assert any("Verschiedene Positionen" in g for g in v.gruende)


def test_doppelte_position_nicht_vergleichbar():
    v = kv.vergleiche(_pos(["Pos1", "Pos1", "Pos2"]), _pos(["Pos1", "Pos2", "Pos3"]))
    assert not v.vergleichbar and any("nicht fuer jede" in g for g in v.gruende)


def test_fehlende_position_fail_closed():
    v = kv.vergleiche(_pos(titel=["ohne", "Kennung", "hier"]), _pos(["Pos1", "Pos2", "Pos3"]))
    assert not v.vergleichbar and any("nicht fuer jede" in g for g in v.gruende)


def test_alter_bericht_position_aus_titel():
    alt = _pos(titel=[f"[SPATIAL 2026-12-14] Pos{i} V1 gut" for i in (1, 2, 3)])
    v = kv.vergleiche(alt, _pos(["Pos1", "Pos2", "Pos3"]))
    assert v.vergleichbar and any("REW-Titel" in h for h in v.hinweise)
    alt_falsch = _pos(titel=[f"[SPATIAL 2026-12-14] Pos{i} V1 gut" for i in (1, 2, 4)])
    assert not kv.vergleiche(alt_falsch, _pos(["Pos1", "Pos2", "Pos3"])).vergleichbar


def test_pos1_nicht_als_pos10_erkannt():
    alt = _pos(titel=[f"[SPATIAL x] Pos{i}0 V1 gut" for i in (1, 2, 3)])
    assert not kv.vergleiche(alt, _pos(["Pos1", "Pos2", "Pos3"])).vergleichbar


def test_nullvergleich_mit_anderen_positionen_unbrauchbar():
    a, b = _pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])
    n = _pos(["Pos2", "Pos3", "Pos4"])
    v = kv.vergleiche(a, b, null=(n, n, "null"))
    assert not v.vergleichbar and any("Nullvergleich" in g for g in v.gruende)


# --- #251 Nachtrag: gemischte und leere Grundlage (Befund Astra 19.12.) ---

def test_gemischte_grundlage_gesperrt():
    # Pos3 explizit mit irrefuehrendem Titel "Pos1", die anderen nur mit Titel -> frueher Pos1/Pos2/...
    gemischt = _pos(titel=["[SPATIAL x] Pos1", "[SPATIAL x] Pos2", "[SPATIAL x] Pos3"])
    gemischt["auswertung"]["datengrundlage"][0]["position"] = "Pos3"
    v = kv.vergleiche(gemischt, _pos(["Pos1", "Pos2", "Pos3"]))
    assert not v.vergleichbar
    assert any("gemischt" in h for h in v.hinweise)


def test_leere_grundlage_gesperrt():
    assert kv._positionen({"datengrundlage": []})[0] is None
    assert kv._positionen({})[0] is None
    assert kv._positionen({"datengrundlage": ["Pos1"]})[0] is None


@pytest.mark.parametrize("grundlage", [["Pos1"], [None], None, [], "Pos1", [{"ir_fenster": "x"}]])
def test_nicht_auswertbare_grundlage_ueber_vergleiche_gesperrt(grundlage):
    # Befund Astra 19.12.: _grundlage lief vor _positionen und brach mit AttributeError/TypeError ab.
    a, b = _pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])
    a["auswertung"]["datengrundlage"] = grundlage
    v = kv.vergleiche(a, b)
    assert not v.vergleichbar
    assert any("nicht auswertbar" in g for g in v.gruende)


def _fenster_setzen(bericht, wert):
    for d in bericht["auswertung"]["datengrundlage"]:
        d["ir_fenster"] = wert


@pytest.mark.parametrize("wa, wb", [
    (False, []), (None, 0), ("", {}), ({}, {}),
    ({k: v for k, v in FENSTER.items() if k != "addFDW"},) * 2,
    (dict(FENSTER, leftWindowType=None),) * 2,
])
def test_beidseitig_ungueltige_fenster_gesperrt(wa, wb):
    # Befund Astra 19.12. (2): beidseitig ungueltige Fenster galten nach "or {}" als gleich.
    a, b = _pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])
    _fenster_setzen(a, wa)
    _fenster_setzen(b, wb)
    v = kv.vergleiche(a, b)
    assert not v.vergleichbar
    assert any("nicht auswertbar" in g and "IR-Fenster" in g for g in v.gruende)


def test_gueltiges_paar_bleibt_vergleichbar():
    assert kv.vergleiche(_pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])).vergleichbar


@pytest.mark.parametrize("feld, wert", [
    ("leftWindowType", False), ("rightWindowType", "  "),
    ("leftWindowWidthms", []), ("rightWindowWidthms", True),
    ("leftWindowWidthms", "125"), ("rightWindowWidthms", float("inf")),
    ("leftWindowWidthms", float("nan")), ("rightWindowWidthms", 10**400),
    ("addFDW", "false"), ("addMTW", 0),
])
def test_identisch_falsche_fenstertypen_sperren(feld, wert):
    a, b = _pos(["Pos1", "Pos2", "Pos3"]), _pos(["Pos1", "Pos2", "Pos3"])
    for bericht in (a, b):
        _fenster_setzen(bericht, dict(FENSTER, **{feld: wert}))
    v = kv.vergleiche(a, b)
    assert not v.vergleichbar and not v.bereiche
    assert any(feld in grund for grund in v.gruende)

