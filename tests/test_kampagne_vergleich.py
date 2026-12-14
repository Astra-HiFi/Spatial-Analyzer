"""Stufe 4: Vorher/Nachher-Vergleich zweier Kampagnenberichte (synthetische Berichte)."""

import json

from spatial_analyzer import kampagne_vergleich as kv

BEREICHE = ["Tiefbass", "Bass", "Grundton", "Mitten", "Höhen", "Brillanz"]
FENSTER = {"leftWindowType": "Tukey 0.25", "rightWindowType": "Tukey 0.25", "leftWindowWidthms": 125.0,
           "rightWindowWidthms": 500.0, "addFDW": False, "addMTW": False, "refTimems": 0.01}


def bericht(rel: dict[str, list[float]], *, art="wiederholbarkeit", kal=None, geraete=None, freq_step=0.366,
            beurteilbar=True):
    bereiche = [{"bereich": n, "von_hz": 1.0, "bis_hz": 2.0, "relativpegel_db": rel[n],
                 "streuung_db": None if None in rel[n] else max(rel[n]) - min(rel[n])} for n in BEREICHE]
    dg = [{"uuid": f"u{i}", "glaettung": "None", "freqStep": freq_step, "ppo": None, "startFreq": freq_step,
           "ir_fenster": dict(FENSTER, refTimems=0.01 * i)} for i in range(len(rel["Bass"]))]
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
