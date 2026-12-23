"""#147/#278: nur lokale PCM-Quelle, keine Hardware. REW 5.40 Beta 156, API 0.9.9.

GET ohne Parameter wie tests.test_session_start.answers/chain, Pfade in den Belegen.
SHA-256 (LF) rew_messkampagne_b156_20261220.json 34f38fe096ee494e39aed79a5760af1e5b08fefac69686fea29292bc61eccad3
und rew_get_278_b156_20261221.json e9bb866cab455a8bec81f837a8ce062aa80c05ec0fac31e2797be0a3c143adc1.
Gezielte Varianten u. a. von /audio/input-options (invert), /measure/timing/offset
und der Folge der UUID-Mengen aus /measurements, keine neuen REW-Antwortformate.
Schlüssel aus dem Beleg zu GET /measurements nach Load und dem RMS-Ergebnis.
"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from spatial_analyzer import guided_session as gs, session_audio as sa
from tests.test_guided_session import _meta, _scripted_client
from tests.test_session_audio import Reihe
from tests import test_session_start as recorded

answers = recorded.answers
chain = recorded.chain


def _ids():
    path = Path(gs.__file__).parents[1] / "docs/belege/rew_rohdaten_b156_20261219.json"
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    assert sha256(raw).hexdigest() == "a596f1d800ce025ee1c499db1ab21ec93b188f989ed81f9674ffbe94c194ff34"
    doc = json.loads(raw)
    loaded = doc["sicherung_mdat"]["doppelladen"]["nach_load_1"]
    return [loaded["1"][1], loaded["2"][1], doc["rms_average"]["results"]["4"]["UUID"]]


@pytest.mark.parametrize("rest,audio,soll", [(14, True, 17), (14, False, 14), (0, True, 0)])
def test_fenster_plant_platz_fuer_referenzen(monkeypatch, rest, audio, soll):
    from spatial_analyzer import session_gui as gui

    monkeypatch.setattr(gui.preparation, "read", lambda url, **kw: kw["needed"])
    assert gui._read_setup(gs, None, 1, rest, None, False, audio) == soll


@pytest.mark.parametrize("block,fall,erwartet", [
    (1, "normal", 3), (2, "normal", 3), (3, "normal", 3), (4, "normal", 3),
    (1, "nein", 0), (3, "clipping", 0), (4, "fort_spl", 0), (2, "fort_laenge", 0),
    (1, "fort_kanal", 0), (2, "waehrend_1", 1), (1, "fehlt_2", 1), (2, "waehrend_3", 3),
    (3, "platz", 0), (4, "vor_plan", 3), (1, "keine_uuid", 1), (1, "zwei_uuid", 1),
    (1, "api_2", 1), (2, "rechts_3", 2), (1, "zu_frueh", 1), (1, "bestand", 0),
    (1, "timing", 0), (1, "kalibrierung", 0), (1, "wiederaufnahme", 1),
    (1, "meldungen", 1), (2, "bestand_ende", 3), (1, "fort_offen", 3),
    (1, "pause_2", 2), (2, "bestand_wechselt", 1),
    (1, "kette_neu", 3), (2, "offset_2", 2), (1, "bestand_vorher", 0), (1, "uuid_wieder_da", 3),
])
def test_referenzreihe(tmp_path, monkeypatch, chain, answers, block, fall, erwartet):
    # Die 512k-Kette ist eine Variation wie bei #278. Das kurze Signal prüft nur die Audioübergabe.
    from tests.test_o1 import FS, SW, REFS

    assert Path(gs.__file__).resolve().parents[1] == Path.cwd()
    monkeypatch.setattr(sa, "time", SimpleNamespace(sleep=lambda _: None, monotonic=time.monotonic))
    monkeypatch.setattr(sa, "sweep_liste", lambda: tmp_path / "fehlt.json", raising=False)
    monkeypatch.setattr(gs.session_start, "windows_levels", lambda _: {"input": 52, "output": 41})
    wav = tmp_path / "signal.wav"
    sf.write(wav, SW, FS, subtype="FLOAT")
    ids = _ids()
    path = tmp_path / f"B{block}_manifest.json"
    cal = tmp_path / "7029991_90deg.txt"
    cal.write_text('"Sens Factor =0dB, SERNO: 7029991"\n', encoding="ascii")
    chain["input_cal"]["calDataAllInputs"]["calFilePath"] = str(cal)
    chain["java_output_channel"] = {"channel": "L"}
    low, high = (20, 20000) if block in (1, 4) else (15, 2000)
    chain["sweep"].update(startFrequency=low, endFrequency=high)
    gs.mic.confirm(chain, None, tmp_path / "mic", lambda _: "JA", print, 90)
    profile = gs.PROFILES["wohnzimmer"]
    needed = len(gs.build_plan(profile, block in (2, 3), gs.BLOCKS[block]))
    known_at_plan = []
    original = gs._begin_measurement

    def begin(client, writer, known, *args):
        known_at_plan.append(known.copy())
        original(client, writer, known, *args)

    monkeypatch.setattr(gs, "_begin_measurement", begin)

    if fall == "uuid_wieder_da":
        detect = gs.detect_new_measurement

        def check_detection(known, stock):
            result = detect(known, stock)
            # Bereits vor dem Abruf von Frequenzgang und IR darf keine Referenz als neu gelten.
            assert result.status == "none_found", "Zurückgekehrte Referenz als Plansweep erkannt"
            return result

        monkeypatch.setattr(gs, "detect_new_measurement", check_detection)

    def run(case, use_audio=True):
        state = deepcopy(chain)
        current, prompts, log, planfragen = [], [], [], []
        if case == "fort_offen":
            current.append(gs.load_manifest(path).entries[0].uuid)
        client = _scripted_client([[]])
        if case == "clipping":
            state["measure_protection"]["clippingAbort"] = False
        if case == "fort_spl":
            state["measure_protection"]["splLimitAbort"] = False
        if case == "fort_laenge":
            state["sweep"]["length"] = "256k"
        if case == "fort_kanal":
            state["java_output_channel"] = {"channel": "R"}
        if case == "platz":
            state["max_measurements"] = needed + 2
        if case == "timing":
            state["java_ref"] = {"channel": "R"}

        def stock():
            if case == "bestand":
                raise gs.RewApiError("Bestand nicht erreichbar")
            if case == "bestand_ende" and len(current) == 3:
                raise gs.RewApiError("Bestand nach der dritten Referenz nicht lesbar")
            return [_meta(u) for u in current]

        def messages():
            if case == "meldungen" and prompts:
                raise gs.RewApiError("Meldungen nicht lesbar")
            return {key: answers["/application/" + key] for key in ("warnings", "errors")}

        def read():
            if case == "api_2" and source.index == 2:
                raise gs.RewApiError("Kette nicht erreichbar")
            count = len(current)
            if case == "bestand_wechselt" and count == 1:
                count += 1
            if case == "bestand_vorher" and source.index == 1 and not prompts:
                count += 1  # Beim strikten Abruf vor der Frage fehlt ein zuvor gezählter Eintrag.
            return deepcopy(dict(state, stock_count=count))

        class Source(Reihe):
            index = -1

            def start(self, cb):
                self.index += 1
                if case == "kalibrierung" and self.index == 1:
                    cal.write_text("geändert", encoding="utf8")
                if case == "zu_frueh" and self.index == 1:
                    current.append(ids[0])
                if case == "fehlt_2" and self.index == 2:
                    state["measure_protection"] = None
                if case == "rechts_3" and self.index == 3:
                    state["java_output_channel"] = {"channel": "R"}
                super().start(cb)

        source = Source(np.random.default_rng(42).normal(0, 0.001, 10 * FS), *REFS, *REFS)
        client.list_measurements = stock
        client.get_chain_settings = read
        client.get_rew_messages = messages
        audio = sa.AudioBeobachtung(path, wav, 0, quelle=lambda: source)
        prepare = audio.vorbereiten

        def prepare_then_change(*args, **kwargs):
            prepare(*args, **kwargs)
            if case == "vor_plan":
                state["measure_protection"]["clippingAbort"] = False
            if case == "kette_neu":
                # Gültige Einstellung, aber anders als beim bestätigten Referenzstart.
                state["input_options"]["invert"] = True
            if case == "fort_offen":
                state["java_output_channel"] = {"channel": "R"}

        audio.vorbereiten = prepare_then_change

        def ask(q):
            if "CSV" in q and case == "fort_offen":
                assert not prompts and source.index == -1
                return ""
            if q.startswith("Pegelplan, SPL-"):
                return "nein" if case == "nein" else "ja"
            if q.startswith("Pegelplan:"):
                return "85 100"  # nur Testwerte
            if "laut Pegelplan" in q:
                return "JA"
            if q.startswith("P01_L_"):
                prompts.append(q.split()[0])
                n = len(prompts)
                if case == "pause_2" and n == 2:
                    return "q"
                if case not in ("keine_uuid", "zu_frueh"):
                    current.append(ids[n-1])
                if case == "zwei_uuid":
                    current.append(ids[1])
                if (case, n) in {("waehrend_1", 1), ("wiederaufnahme", 1), ("waehrend_3", 3)}:
                    state["measure_protection"]["clippingAbort"] = False
                if case == "offset_2" and n == 2:
                    state["timing_offset"] = 1.0  # Nur der Rohvergleich erfasst diesen Wechsel.
                return ""
            if q == gs.PROMPT_TEXT:
                planfragen.append(q)
                if case == "uuid_wieder_da":
                    # Eine Referenz fehlt beim Wiederholen und erscheint erst nach der nächsten Frage.
                    if len(planfragen) == 1:
                        current.pop()
                        return "r"
                    if len(planfragen) == 2:
                        current.append(ids[-1])
                        return ""
                return "q"
            if "erneut prüfen" in q:
                return "q"
            pytest.fail(q)

        kwargs = {}
        if hasattr(gs, "_start_progress") and block in (1, 3):
            kwargs.update(progress_fn=lambda *args: None, window_start=True)
        gs.run_guided_session(
            profile, use_aba=block in (2, 3), block=block, client=client, dry_run=False,
            port_state="stopfen_ein" if block in (1, 2) else "offen", kef_host=None,
            manifest_path=path, notes_dir=tmp_path / "notes", audio=audio if use_audio else None,
            mic_cache=tmp_path / "mic", mic_angle=90, start_cache=tmp_path / "routes", start_reset=case == "kette_neu",
            input_fn=ask, print_fn=log.append, resume_manifest=gs.load_manifest(path) if path.exists() else None,
            **kwargs)
        if case == fall:
            assert prompts == [f"P01_L_{i+1}" for i in range(erwartet)], log[-6:]
        assert len(planfragen) == {"normal": 1, "fort_offen": 1, "uuid_wieder_da": 3}.get(case, 0), log[-6:]
        return gs.load_manifest(path), audio, prompts, log

    if fall.startswith("fort_"):
        previous, *_ = run("normal", False)
        assert known_at_plan == [set()] and previous.start_checks[-1]["status"] == "bestätigt"
        known_at_plan.clear()
        if fall == "fort_offen":
            _offener_auftrag(path, previous)
    manifest, audio, _, log = run(fall)
    if fall == "fort_offen":
        entry, = manifest.entries
        assert entry.audio["astra"]["urteil"] == "sauber"
        assert known_at_plan == [set(ids) | {entry.uuid}]
        assert entry.uuid not in ids and manifest.start_checks[-2]["capacity"]["needed"] == needed - 1 + 3
    elif fall == "uuid_wieder_da":
        assert not manifest.entries
        assert known_at_plan == [set(ids), set(ids[:-1]), set(ids)]
        assert any("keine neue Messung in REW erkannt" in line for line in log)
    else:
        assert not manifest.entries
        assert known_at_plan == ([set(ids)] if fall == "normal" else []), log[-6:]
    meta_path = audio.ordner / "referenzen.json"
    info = json.loads(meta_path.read_bytes())
    valid = fall in ("normal", "vor_plan", "fort_offen", "kette_neu", "uuid_wieder_da")
    if fall == "kette_neu":
        first, second = manifest.start_checks
        assert first["rew"]["invert"] is False and second["status"] == "offen"
        assert "Messkette seit Beginn geändert: invert" in second["grund"]
    if fall == "offset_2":
        assert any("P01_L_2: Messkette während der Referenz geändert" in line for line in log)
    if fall == "bestand_vorher":
        assert any("Bestand seit der Platzprüfung geändert" in line for line in log)
    assert info["gueltig"] is valid and (audio.live is not None) is valid
    assert all(r["gueltig"] is valid for r in info["referenzen"])
    if fall == "pause_2":
        assert [r["uuid"] for r in info["referenzen"]] == [ids[0], None, None]
    if valid:
        assert [r["uuid"] for r in info["referenzen"]] == ids
        assert all(r["rolle"] == "Referenz" for r in info["referenzen"])
        if fall != "fort_offen":
            assert manifest.start_checks[0]["capacity"]["needed"] == needed + 3
        if fall == "normal":
            assert manifest.start_checks[-1]["capacity"]["needed"] == needed
            assert not any("Pause vor dem Sweep" in line or "fehlgeschlagen" in line for line in log)
    if fall == "wiederaufnahme":
        old = {p: p.read_bytes() for p in audio.ordner.iterdir()}
        assert any(p.suffix == ".wav" for p in old)
        resumed, fresh, again, _ = run("normal")
        assert len(again) == 3 and fresh.gruppe != audio.gruppe and fresh.live is not None
        assert not resumed.entries and resumed.run_id == manifest.run_id
        assert all(p.read_bytes() == b for p, b in old.items())


def _offener_auftrag(path, m):
    # Vierter Schlüssel aus demselben b156-Beleg wie _ids, nur als bereits bekannte UUID.
    doc = json.loads((Path(gs.__file__).parents[1] / "docs/belege/rew_rohdaten_b156_20261219.json").read_bytes())
    raw = json.loads(doc["rms_average"]["ohne_ir"]["fr"]["ir_kurz"])
    prior = raw["message"].split("uuid ")[1].split()[0]
    audio = sa.AudioBeobachtung(path, path.with_suffix(".wav"), 0)
    audio.ordner.mkdir(parents=True)
    wav = audio.ordner / ("a" * 32 + ".wav")
    sf.write(wav, np.full(480, 0.1), 48000, subtype="PCM_24")
    data = dict(datei=wav.name, gruppe=audio.gruppe, sha256=sha256(wav.read_bytes()).hexdigest(),
                dauer_s=0.01, o1={"urteil": "nicht_beurteilbar"}, messung="P01_L", modus="beobachten")
    audio.position("P01", [data], lambda _: "s", lambda _: None)
    m.add(gs.SessionManifestEntry("P01_L", "P01", "L", None, prior, "ok", [], None, None, "", "heute", audio=data))
    m.write(path)
    csv = audio.root / "Astra" / data["auftrag"] / "A0_URTEILE_ASTRA.csv"
    csv.write_text(";".join(sa.SPALTEN) + "\n" + wav.name + ";sauber;;;;hoch;", encoding="utf-8")
