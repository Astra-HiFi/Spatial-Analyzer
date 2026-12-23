"""Fenster gegen die echte Sitzungssteuerung, ohne Netzwerk und ohne Schall."""
import json
import threading
import time

import pytest

from spatial_analyzer import guided_session as session
from spatial_analyzer import session_gui as gui
from spatial_analyzer.rew_client import pruefe_einzelinstanz


def arguments(path, block=1):
    return ["--gui", "--dry-run", "--block", str(block), "--manifest", str(path),
            "--notes-dir", str(path.parent / "notes"), "--door-state", "zu",
            "--saxx-lpf", "aus", "--dynamic-eq", "aus"]


def run_bridge(tokens, bridge):
    args = session.build_parser().parse_args(tokens)
    bridge.execute(session, args, tokens)
    events = []
    while not bridge.events.empty():
        events.append(bridge.events.get_nowait())
    assert events[-1] == ("exit", 0), events[-5:]
    return events


def test_each_gui_plan_is_the_session_plan(tmp_path):
    plans = gui.blocks(session)
    for number, block in plans.items():
        path = tmp_path / str(number) / "b.json"
        path.parent.mkdir()
        events = run_bridge(arguments(path, number), gui.Bridge())
        saved = [value[0] for kind, value in events if kind == "saved"]
        assert saved == list(block.names)
        assert [e.measurement_name for e in session.load_manifest(path).entries] == saved
        assert not any(kind == "api" for kind, _ in events)


def test_console_and_window_match(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "_now_iso", lambda: "2026-12-21T00:00:00+00:00")
    files = []
    for name in ["cli", "gui"]:
        folder = tmp_path / name
        folder.mkdir()
        path = folder / "test.json"
        tokens = arguments(path, 3)
        if name == "cli":
            assert session.main(tokens[1:]) == 0
        else:
            run_bridge(tokens, gui.Bridge())
        data = json.loads(path.read_text(encoding="utf8"))
        data.pop("run_id")
        files.append((data, {p.name: p.read_bytes() for p in (folder / "notes").glob("*.txt")}))
    assert files[0][1] and files[0] == files[1]


def test_pause_while_saving_then_console_then_window(tmp_path):
    path = tmp_path / "b.json"

    class StopAfterFirst(gui.Bridge):
        def send(self, kind, value):
            super().send(kind, value)
            if kind == "saved":
                assert len(session.load_manifest(path).entries) == 1
                self.pause.set()
                self.pause.set()

    events = run_bridge(arguments(path), StopAfterFirst())
    assert sum(kind == "paused" for kind, _ in events) == 1
    assert len(session.load_manifest(path).entries) == 1
    resume = ["--dry-run", "--resume", str(path), "--notes-dir", str(tmp_path / "notes")]
    assert session.main(resume) == 0
    run_bridge(["--gui", "--block", "1", *resume], gui.Bridge())
    entries = session.load_manifest(path).entries
    assert [e.measurement_name for e in entries] == list(gui.blocks(session)[1].names)


def test_no_feedback_to_later_question_or_to_session_notes(tmp_path):
    bridge = gui.Bridge()
    answers = []
    thread = threading.Thread(target=lambda: answers.extend([bridge.ask("first"), bridge.ask("second")]), daemon=True)
    thread.start()
    _, first = bridge.events.get(timeout=2)
    path = tmp_path / "B1_manifest.json"
    path.write_bytes(b"{}")
    gui.note(path, "P01_L", "Lkw")
    assert path.read_bytes() == b"{}" and "P01_L  Lkw" in path.with_suffix(".bemerkungen.txt").read_text()
    first.answer("r")
    first.answer("s")
    _, second = bridge.events.get(timeout=2)
    assert second.text == "second" and second.answers.empty()
    bridge.pause.set()
    thread.join(timeout=2)
    assert answers == ["r", "q"]


@pytest.mark.parametrize("prompt", [
    session.PROMPT_TEXT, session.KEEP_OR_DISCARD_PROMPT, session.SELECT_IN_REW_PROMPT,
    "Saxx-LPF (aus/aktiv): ", "Dynamic EQ (aus/high active): ", "Neue Frage",
])
def test_same_answers_in_both_languages(prompt):
    def raw(en):
        return [v for _, v in gui.options(session, prompt, en)]
    assert raw(True) == raw(False)
    if prompt == "Neue Frage":
        assert raw(False) == []
    if prompt == session.KEEP_OR_DISCARD_PROMPT:
        assert raw(False) == ["", "w"]


def test_sticky_error_and_deduplication():
    log = gui.Log()
    log.push("error", "nicht gespeichert")
    for i in range(10):
        log.push("info", str(i))
        log.push("info", str(i))
    assert len(log.rows) == 11
    assert [r[2] for r in log.visible()] == ["nicht gespeichert", "8", "9"]


@pytest.fixture(scope="module")
def interpreter():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def window(tmp_path, interpreter):
    import tkinter as tk
    root = tk.Toplevel(interpreter)
    root.attributes("-alpha", 0)
    root.maxsize(3000, 1800)
    tokens = arguments(tmp_path / "manifest.json", 3)
    args = session.build_parser().parse_args(tokens)
    w = gui.Window(root, session, args, tokens, tmp_path / "settings.json")
    yield w
    if w.bridge:
        w.bridge.pause.set()
        w.thread.join(timeout=3)
    root.after_cancel(w.timer)
    root.destroy()


def until(window, predicate, timeout=10):
    end = time.monotonic() + timeout
    while not predicate():
        window.root.update()
        time.sleep(0.01)
        assert time.monotonic() < end


def test_tk_dry_run_and_block_switch(window):
    w = window
    w.change("english", True)
    w.change("pro", True)
    w.launch(dry=True)
    until(w, lambda: w.bridge is None)
    assert w.block.finished and not w.failed
    assert w.block.count() == len(w.block.names) and w.block.dry
    assert not w.api
    manifest = w.block.path.read_bytes()
    w.select(4)
    assert w.block.count() == 0
    w.select(3)
    assert w.block.path.read_bytes() == manifest and w.block.finished
    assert json.loads(w.settings.read_text())["pro"] is True


def test_tk_switch_waits_for_saving(window, monkeypatch):
    w = window
    writing, release = threading.Event(), threading.Event()
    write = session.SessionManifest.write

    def controlled_write(self, path):
        if self.entries:
            writing.set()
            assert release.wait(timeout=5)
        return write(self, path)

    monkeypatch.setattr(session.SessionManifest, "write", controlled_write)
    w.launch(dry=True)
    until(w, writing.is_set)
    w.select(4)
    w.pause()
    assert w.number == 3 and not w.block.paused
    release.set()
    until(w, lambda: w.bridge is None)
    assert w.number == 4 and not w.block.saved
    w.select(3)
    assert w.block.paused and len(session.load_manifest(w.block.path).entries) == 1
    w.launch(resume=True)
    until(w, lambda: w.bridge is None)
    assert w.block.finished and w.block.count() == len(w.block.names)


@pytest.mark.parametrize("width,height", [(1280, 720), (1440, 900), (2560, 1440)])
def test_tk_controls_fit(window, width, height):
    w = window
    w.root.geometry(f"{width}x{height}")
    w.root.update()
    assert w.root.winfo_width() == width and w.root.winfo_height() == height
    w.args.dry_run = False
    for i in range(3):
        w.record("info", f"Test {i}")
    for english in (False, True):
        w.change("english", english)
        w.root.update()
        for row in [w.tabs, w.header, w.actions]:
            assert row.winfo_reqwidth() <= row.winfo_width() + 2, (row, width, row.winfo_reqwidth())
        assert w.center.winfo_reqheight() <= w.center.winfo_height()



def test_setup_pause_saves_the_operating_state(tmp_path):
    path = tmp_path / "test.json"
    events = []
    state = session.OperatingState(door_state="zu", saxx_lpf="aus", dynamic_eq="aus")
    session.run_guided_session(
        session.PROFILES["wohnzimmer"], client=None, use_aba=False, dry_run=True,
        manifest_path=path, notes_dir=tmp_path / "notes", kef_host=None,
        operating_state=state, ask_setup_notes=True, input_fn=lambda _: "q",
        print_fn=lambda _: None, progress_fn=lambda kind, value: events.append((kind, value)),
    )
    manifest = session.load_manifest(path)
    assert manifest.operating_state == state.to_dict() and manifest.setup_notes is None
    assert not manifest.entries and events[-1] == ("paused", str(path))


def test_volume_input_uses_shared_limits(tmp_path):
    answers = iter(["", "0", "101", "2.4", "42"] + [""] * 20)
    messages = []
    values = session._block_settings(session.PROFILES["wohnzimmer"], 1, None, tmp_path / "kef.json",
                                     lambda _: next(answers), messages.append)
    assert values[session._KEF_VOLUME] == "42"
    assert sum("1 bis 100" in msg for msg in messages) == 3


def test_a2_instruction_does_not_remove_drift_fallback():
    plan = session.build_plan(session.PROFILES["wohnzimmer"], True, session.BLOCKS[3])
    for step in plan:
        if step.aba_state == "A2":
            hint = session.aba_channel_hint(step)
            if step.position_id in ("P01", "P04"):
                assert "Saxx stumm" in hint and "überspringen" not in hint
            else:
                assert "überspringen" in hint and "Drift" in hint
    assert not any("82 dB" in line for line in session.BLOCKS[2].start_notes)


def test_dry_window_rejects_live_requests(window):
    window.launch()
    assert window.bridge is None and window.log.pinned
    window.launch(test=True)
    assert window.bridge is None


def test_error_before_manifest_is_never_reported_as_saved(window, monkeypatch):
    def fail(*args):
        raise PermissionError("example permission error")
    monkeypatch.setattr(session.SessionManifest, "write", fail)
    window.launch(dry=True)
    until(window, lambda: window.bridge is None)
    assert window.failed and "example permission error" in window.reason
    assert not window.block.paused and not window.block.finished and not window.block.saved


@pytest.mark.parametrize("prompt", [
    session.PROMPT_TEXT, session.KEEP_OR_DISCARD_PROMPT,
    session.SELECT_IN_REW_PROMPT, "Freitext", "Dynamic EQ (aus/high active): ",
])
def test_pause_pending_question_does_not_assume_acceptance(prompt):
    bridge = gui.Bridge()
    answers = []
    thread = threading.Thread(target=lambda: answers.append(bridge.ask(prompt)), daemon=True)
    thread.start()
    _, question = bridge.events.get(timeout=2)
    bridge.pause.set()
    thread.join(timeout=2)
    question.answer("")
    assert answers == ["q"]


def test_close_during_initial_question_never_claims_a_save(window, monkeypatch):
    w = window
    w.args.door_state = None
    w.launch(dry=True)
    until(w, lambda: w.pending is not None)
    closed = []
    with monkeypatch.context() as m:
        m.setattr(w.root, "destroy", lambda: closed.append(True))
        w.close()
        until(w, lambda: bool(closed))
    assert w.cancelled and not w.block.paused and not w.block.finished
    assert not w.block.path.exists()


def test_close_waits_for_manifest_write(window, monkeypatch):
    w = window
    writing, release = threading.Event(), threading.Event()
    save = session.SessionManifest.write

    def controlled(self, target):
        if self.entries:
            writing.set()
            assert release.wait(5)
        return save(self, target)

    monkeypatch.setattr(session.SessionManifest, "write", controlled)
    w.launch(dry=True)
    until(w, writing.is_set)
    closed = []
    with monkeypatch.context() as m:
        m.setattr(w.root, "destroy", lambda: closed.append(True))
        w.close()
        assert not closed
        release.set()
        until(w, lambda: bool(closed))
    assert w.block.paused and len(session.load_manifest(w.block.path).entries) == 1
    assert json.loads(w.settings.read_text())["open"] == str(w.block.path)


def test_bridge_rejects_different_block_on_resume(tmp_path):
    path = tmp_path / "B1.json"
    run_bridge(arguments(path), gui.Bridge())
    original = path.read_bytes()
    tokens = ["--gui", "--dry-run", "--block", "2", "--resume", str(path)]
    bridge = gui.Bridge()
    bridge.execute(session, session.build_parser().parse_args(tokens), tokens)
    events = []
    while not bridge.events.empty():
        events.append(bridge.events.get_nowait())
    assert events[-1] == ("exit", 2)
    assert any(kind == "error" and "Manifest passt nicht" in text for kind, text in events)
    assert path.read_bytes() == original


def _comparison():
    # Nur ein Anzeigezustand. Der HTTP-Weg ist in test_session_start abgedeckt.
    return gui.preparation.Comparison({
        "chain": gui.preparation.Value("-20 dBFS", "ok"),
        "sample_rate": gui.preparation.Value("48000 Hz", "ok"),
    }, port="4735", limit=81, signature="chain-a")


def _complete_setup(w, result):
    # Nur Darstellungszustand des Fensters, kein HTTP-Ersatz und kein Gerätebeleg.
    w.checks.observe(result.signature)
    for _, rows in w.overview.groups():
        for item in rows:
            key = item.row.key
            if item.action == "auto":
                result.values.setdefault(key, gui.preparation.Value("read", "ok"))
            elif item.action != "test":
                w.checks.edit(w.number, key, {"volume": 30, "temperature": 22, "spl": 63}.get(key, True))
    w.checks.result = session.StabilityResult("ok", [0, 0, 0], [], "", [47, 42, 40])


def test_dry_setup_never_schedules_a_read(window, monkeypatch):
    w = window
    attempts = []
    monkeypatch.setattr(gui, "_read_setup", lambda *args: attempts.append(args))
    w.change("pro", True)
    w.select(4)
    w.refresh()
    assert w.request is None and not attempts
    assert not w.can_prepare()


def test_late_setup_response_never_unlocks_another_block(window, monkeypatch):
    w = window
    w.args.dry_run = w.offline = False
    began, proceed = threading.Event(), threading.Event()
    calls = []

    def read(session, url, block, needed, path, reset, audio):
        calls.append((block, needed))
        if len(calls) == 1:
            began.set()
            assert proceed.wait(4)
            return _comparison()
        return gui.preparation.Comparison(problem="test")

    monkeypatch.setattr(gui, "_read_setup", read)
    w.refresh()
    try:
        assert began.wait(2)
        w.select(2)
        w.select(3)
        assert not w.can_prepare() and not w.api
    finally:
        proceed.set()
    until(w, lambda: w.setup is not None)
    assert calls == [(3, len(w.block.names))] * 2
    assert w.setup.problem == "test" and not w.can_prepare()


def test_stale_and_failed_read_disable_button_until_recovery(window, monkeypatch):
    w = window
    w.args.dry_run = w.offline = False
    good = _comparison()
    _complete_setup(w, good)
    response = iter([good, TimeoutError("REW offline"), good])

    def read(*args):
        result = next(response)
        if isinstance(result, Exception):
            raise result
        return result

    def start_button():
        return next(c for c in w.actions.winfo_children() if c["text"] == "Vorbereiten")

    monkeypatch.setattr(gui, "_read_setup", read)
    until(w, w.can_prepare)
    assert str(start_button()["state"]) == "normal" and w.api == "4735"
    w.valid_until = 0
    until(w, lambda: w.read_error)
    assert str(start_button()["state"]) == "disabled" and not w.api
    assert not any("✓" in c["text"] for tbl in w.tables for c in tbl.winfo_children())
    w.refresh_at = 0
    until(w, lambda: "REW offline" in w.read_error)
    w.launch()
    assert not w.bridge and not w.can_prepare()
    w.refresh_at = 0
    until(w, w.can_prepare)
    assert str(start_button()["state"]) == "disabled" and not w.checks.current(w.number)
    _complete_setup(w, good)
    w.render()
    assert str(start_button()["state"]) == "normal"


def test_dry_launch_waits_for_pending_reader(window, monkeypatch):
    w = window
    w.args.dry_run = w.offline = False
    started, release = threading.Event(), threading.Event()
    calls = []

    def read(*args):
        started.set()
        assert release.wait(4)
        return _comparison()

    def execute(bridge, session, args, tokens):
        calls.append((args.dry_run, release.is_set()))
        bridge.send("exit", 0)

    monkeypatch.setattr(gui, "_read_setup", read)
    monkeypatch.setattr(gui.Bridge, "execute", execute)
    w.refresh()
    try:
        assert started.wait(2)
        w.launch(dry=True)
        w.launch(dry=True)
        assert not w.bridge and not calls
    finally:
        release.set()
    until(w, lambda: w.block.finished)
    assert calls == [(True, True)] and w.request is None


@pytest.mark.parametrize("english", [False, True])
def test_length_row_and_corrected_reading(window, monkeypatch, english):
    w = window
    w.overview.show_all = True
    w.root.geometry("1280x720")
    w.change("english", english)
    w.root.update()
    bad, good = _comparison(), _comparison()
    bad.problem = "REW 512k"
    bad.values["sweep_length"] = gui.preparation.Value("256k", "error")
    good.values["sweep_length"] = gui.preparation.Value("512k", "ok")
    results = iter((bad, good))
    monkeypatch.setattr(gui, "_read_setup", lambda *args: next(results))
    w.args.dry_run = w.offline = False
    until(w, lambda: w.setup is bad)
    w.root.update()

    def length_row():
        label = "Sweep length" if english else "Sweep-Länge"
        table = next(t for t in w.tables if any(c["text"] == label for c in t.winfo_children()))
        heading = next(c for c in table.winfo_children() if c["text"] == label)
        row = int(heading.grid_info()["row"])
        return [table.grid_slaves(row=row, column=i)[0]["text"] for i in range(4)]

    assert length_row()[1:3] == ["512k", "✗ 256k"]
    assert not w.can_prepare()
    assert w.center.winfo_reqheight() <= w.center.winfo_height()
    w.refresh_at = 0
    until(w, w.can_prepare)
    w.root.update()
    assert length_row()[1:] == ["512k", "✓ 512k", ""]


@pytest.mark.parametrize("port,explicit", [("4735", None), ("4736", None), ("4799", "http://localhost:4799")])
def test_session_checks_the_port_shown_in_setup(window, monkeypatch, port, explicit):
    from spatial_analyzer import rew_client

    w = window
    w.args.dry_run = w.offline = False
    w.args.base_url = explicit
    w.setup = _comparison()
    w.setup.port = port
    _complete_setup(w, w.setup)
    w.valid_until = time.monotonic() + 10
    calls = []

    def other_instance(host, ports=(), **kwargs):
        calls.append(tuple(ports))
        if not ports:
            # Der alte Startweg hätte die andere Instanz als neues Ziel übernommen.
            raise rew_client.RewApiError("Ziel neu gesucht")
        return "http://127.0.0.1:" + ("4735" if port != "4735" else "4736")

    # conftest schaltet die Portsuche für CLI-Tests aus. Nur den Suchtreffer simulieren.
    monkeypatch.setattr(rew_client, "pruefe_einzelinstanz", pruefe_einzelinstanz)
    monkeypatch.setattr(session, "find_rew_base_url", other_instance)
    monkeypatch.setattr(rew_client, "find_rew_base_url", other_instance)
    monkeypatch.setattr(gui, "_read_setup", lambda *args: _comparison())
    w.launch()
    until(w, lambda: w.failed)
    assert len(calls) == 1 and calls[0][:1] == (int(port),)
    assert "gewaehlten Port" in w.reason
    assert w.args.base_url == explicit
    assert not w.block.path.exists()


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("port", ["4735", "4736"])
def test_pending_start_does_not_follow_a_port_change(window, monkeypatch, tmp_path, port, resume):
    from concurrent.futures import Future

    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    _complete_setup(w, w.setup)
    w.last_port = "4735"
    if resume:
        w.block.paused = True
        w.block.dry = False
        w.block.path = tmp_path / "pause.json"
    w.api = w.setup.port
    w.valid_until = time.monotonic() + 10
    w.request = Future()
    w.request_id, w.request_at = w.generation, time.monotonic()
    calls = []

    def execute(bridge, session, args, tokens):
        calls.append((args.base_url, args.resume))
        bridge.send("exit", 0)

    monkeypatch.setattr(gui.Bridge, "execute", execute)
    monkeypatch.setattr(gui, "_read_setup", lambda *args: _comparison())
    w.launch(resume=resume)
    assert w.waiting and not w.bridge
    result = _comparison()
    _complete_setup(w, result)
    result.port = port
    w.request.set_result(result)
    w.refresh()
    if port != "4735":
        assert w.api == port and not w.bridge and not calls and not w.waiting
        assert "4735" in w.log.rows[-1][2] and "4736" in w.log.rows[-1][2]
        assert not w.ready()
        _complete_setup(w, result)
        w.launch(resume=resume)
    until(w, lambda: w.block.finished)
    expected_path = str(tmp_path / "pause.json") if resume else None
    assert calls == [(f"http://127.0.0.1:{port}", expected_path)]
    assert w.args.base_url is None


def test_unknown_port_blocks_setup(window):
    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    w.valid_until = time.monotonic() + 10
    assert w.can_prepare()
    w.setup.port = ""
    assert not w.can_prepare()


def _item(w, key):
    return next(i for _, rows in w.overview.groups() for i in rows if i.row.key == key)


def test_manual_check_remains_local_can_be_withdrawn_and_resets_on_new_evening(window):
    w = window
    w.overview.interact(_item(w, "ports"))
    w.overview.interact(_item(w, "door"))
    assert _item(w, "ports").value.status == "ok"
    w.select(4)
    assert _item(w, "ports").required and not _item(w, "door").required
    w.change("english", True)
    w.overview.interact(_item(w, "door"))
    assert _item(w, "door").required
    w.select(2)
    w.select(3)
    assert _item(w, "ports").required


@pytest.mark.parametrize("limit", [None, 63, 62])
def test_spl_must_still_fit_current_limit(window, limit):
    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    w.valid_until = time.monotonic() + 60
    _complete_setup(w, w.setup)
    assert w.ready()
    w.setup.limit = limit
    assert _item(w, "spl").required and not w.ready()
    assert _item(w, "spl").value.status != "ok"


def test_rejected_edit_reopens_previously_valid_check(window):
    w = window
    w.checks.edit(w.number, "temperature", 20)
    w.overview.interact(_item(w, "temperature"))
    dialog = w.overview.dialog
    entry = next(c for c in dialog.winfo_children() if c.winfo_class() == "Entry")
    entry.delete(0, "end")
    entry.insert(0, "31")
    next(c for p in dialog.winfo_children() for c in p.winfo_children()
         if c.winfo_class() == "Button" and c["text"] == "Übernehmen").invoke()
    w.overview.dismiss()
    assert _item(w, "temperature").required


def test_reopen_keeps_findings_and_retries_skipped_step(window, tmp_path):
    path = tmp_path / "saved.json"
    run_bridge(arguments(path, 1), gui.Bridge())
    manifest = session.load_manifest(path)
    first, second, third, last = manifest.entries[:4]
    first.qc_findings = [dict(severity="warning", check="pretrigger_noise", message="Prüfen")]
    second.qc_findings = [dict(severity="warning", check="clipping", message="Nicht prüfbar")]
    third.metadata_findings = [dict(field="sampleRate", problem="fehlend", message="Fehlt")]
    last.status = "skipped"
    manifest.write(path)
    w = window
    w.resume(path)
    flagged = {first.measurement_name, third.measurement_name}
    assert w.block.flagged == flagged
    assert w.block.saved[last.measurement_name] == "skipped"
    w.launch(resume=True)
    until(w, lambda: w.bridge is None)
    assert w.block.finished and w.block.flagged == flagged
    assert w.block.saved[last.measurement_name] == "completed"


def test_number_dialog_rejects_bad_value_and_supports_comma(window):
    w = window
    w.overview.interact(_item(w, "temperature"))
    dialog = w.overview.dialog
    entry = next(c for c in dialog.winfo_children() if c.winfo_class() == "Entry")
    submit = next(c for p in dialog.winfo_children() for c in p.winfo_children()
                  if c.winfo_class() == "Button" and c["text"] == "Übernehmen")
    entry.insert(0, "30,1")
    submit.invoke()
    assert entry.cget("fg") == gui.ERROR and _item(w, "temperature").required
    entry.delete(0, "end")
    entry.insert(0, "21,5")
    submit.invoke()
    assert w.checks.current(w.number)["temperature"] == 21.5
    assert w.overview.dialog is None


def test_stability_and_noise_cannot_be_self_confirmed_or_reused_on_device_change(window):
    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    w.valid_until = time.monotonic() + 60
    _complete_setup(w, w.setup)
    assert w.ready()
    w.checks.result.signal_to_noise_db[1] = 39.9
    assert _item(w, "snr").value.status == "error" and not w.ready()
    w.launch()
    assert not w.bridge
    w.checks.result.signal_to_noise_db[1] = None
    assert _item(w, "snr").value.status == "unknown" and not w.ready()
    w.checks.result = session.evaluate_stability([0, .0001, 0], [""]*3, [True]*3)
    w.checks.result.signal_to_noise_db = [40]*3
    assert _item(w, "stability").value.status == "error"
    assert _item(w, "snr").value.status == "ok" and not w.ready()
    _complete_setup(w, w.setup)
    w.checks.observe("changed")
    assert not w.ready() and not w.checks.current(w.number) and w.checks.result is None


def test_window_checks_reach_worker_and_are_independent_of_language(window, monkeypatch):
    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    w.valid_until = time.monotonic() + 60
    _complete_setup(w, w.setup)
    reference = w.checks.report(w.number, w.setup.signature)
    w.change("english", True)
    received = []

    def run(bridge, session, args, tokens):
        received.append((args.base_url, args.window_checks))
        bridge.send("exit", 0)

    monkeypatch.setattr(gui.Bridge, "execute", run)
    w.launch()
    w.checks.invalidate()
    until(w, lambda: w.bridge is None)
    assert received == [("http://127.0.0.1:4735", reference)]
    assert reference["manual"]["volume"] == 30
    assert reference["test"]["signal_to_noise_db"][-1] == 40


def test_stability_test_uses_displayed_port_and_returns_real_result(window, monkeypatch):
    w = window
    w.args.dry_run = w.offline = False
    w.setup = _comparison()
    w.checks.observe(w.setup.signature)
    w.valid_until = time.monotonic() + 60
    calls = []
    result = session.evaluate_stability([0, .00005, 0], [""]*3, [True]*3)
    result.signal_to_noise_db = [41, 44, 43]

    def run(bridge, session, args, tokens):
        calls.append((args.base_url, args.stabilitaetstest, args.block))
        bridge.send("stability", result)
        bridge.send("exit", 0)

    monkeypatch.setattr(gui, "_read_setup", lambda *a: _comparison())
    monkeypatch.setattr(gui.Bridge, "execute", run)
    w.launch(test=True)
    until(w, lambda: w.bridge is None)
    assert calls == [("http://127.0.0.1:4735", True, None)]
    assert _item(w, "snr").value.actual == "41 dB"
    assert not w.block.finished


@pytest.mark.parametrize("key,raw", [
    ("temperature", "14.99"), ("temperature", "30.1"), ("volume", "100.1"), ("volume", "1.2"),
    ("volume", "0"), ("volume", "nan"), ("spl", "81"), ("spl", "1e1"),
])
def test_invalid_numeric_inputs(key, raw):
    from spatial_analyzer.session_checklist import valid_input
    with pytest.raises(ValueError):
        valid_input(key, raw, 81)


def test_local_positions_do_not_store_confirmations_or_overwrite_on_error(tmp_path):
    from spatial_analyzer.session_checklist import Checklist

    offsets = dict(P02=[0, -40], P03=[0, 40], P05=[-50, 0], P06=[-50, -40], P07=[-50, 40])
    profile = dict(dimensions_cm=[500, 800, 300], offsets_cm=offsets, low_height_cm=35)
    (tmp_path / "Raum.json").write_text(json.dumps(profile), encoding="utf8")
    c = Checklist(tmp_path)
    raw = {"P01.x": "250", "P01.y": "400", "P01.h": "100", "P04.x": "220", "P04.y": "350",
           "HL.x": "80", "HL.y": "120", "HL.h": "95", "HR.y": "380"}
    c.save_positions(1, raw, True)
    positions = c.current(1)["distances"]
    assert positions["P07"]["x"] == 200 and positions["P07"]["y"] == 440
    assert positions["P07"]["quelle"] == "berechnet" and positions["HR"]["h"] == 95
    assert positions["P04"]["h"] == 100 and "P08" not in positions
    c.save_positions(1, {"P02.x": "190"}, True)
    assert c.current(1)["distances"]["P02"]["quelle"] == "überschrieben"
    for block, data in [(1, {"P01.x": "500"}), (1, {"P01.y": "12"}), (2, {}), (3, {})]:
        with pytest.raises(ValueError):
            c.save_positions(block, data, True)
    other = Checklist(tmp_path)
    assert not other.current(1) and other.raw["P02.x"] == "190" and other.raw["P01.y"] == "400"
    other.save_positions(3, {"P08.x": "12", "P08.y": "98", "P09.x": "325", "P09.y": "712"}, True)
    assert other.current(3)["distances"]["P09"]["h"] == 35


def test_rew_controls_are_local_and_cannot_move_a_window_during_sweep(window, monkeypatch):
    w = window
    calls = []

    def show(root, port, visible):
        calls.append((port, visible))
        return True

    monkeypatch.setattr(gui.rew_window, "show", show)
    w.api = "4735"
    w.valid_until = time.monotonic() + 30
    w.toggle_rew()
    assert not calls
    w.args.dry_run = w.offline = False
    w.toggle_rew()
    assert calls == [(4735, True)] and w.side_by_side
    assert len(w.tables) == 2
    w.bridge = gui.Bridge()
    try:
        w.pending = gui.Question(session.PROMPT_TEXT)
        w.phase = 1
        w.toggle_rew()
        assert calls == [(4735, True)]
    finally:
        w.bridge = None


def test_unavailable_port_lookup_leaves_manual_control(window, monkeypatch):
    def denied(*args):
        raise PermissionError("process information unavailable")
    monkeypatch.setattr(gui.rew_window, "show", denied)
    window.api = "4735"
    window.args.dry_run = window.offline = False
    window.valid_until = time.monotonic() + 30
    window.toggle_rew()
    assert not window.side_by_side and window.window_port() is None
    assert "Alt+Tab" in window.log.rows[-1][2]


def test_manual_sweep_focus_stays_bound_to_port_and_does_not_repeat(window, monkeypatch):
    w = window
    calls = []
    monkeypatch.setattr(gui.rew_window, "focus",
                        lambda root, port, to_rew: calls.append((port, to_rew)) or True)
    w.args.dry_run = w.offline = False
    w.bridge = bridge = gui.Bridge()
    try:
        bridge.send("api", "http://127.0.0.1:4735")
        bridge.send("ask", gui.Question(session.PROMPT_TEXT))
        until(w, lambda: w.pending is not None)
        w.render()
        w.toggle_rew()
        assert calls == [(4735, True)]
        session._quality_progress(bridge.send, session.IdDetectionResult([], "ok"), [])
        until(w, lambda: w.phase == 2)
        assert calls[-1] == (4735, False)
        session._quality_progress(bridge.send, session.IdDetectionResult([], "none_found"), ["offen"])
        until(w, lambda: w.reason == "offen")
        assert calls[-1] == (4735, True)
        w.args.base_url = "http://127.0.0.1:4736"
        w.focus_window(True)
        w.args.base_url = None
        w.pause()
        w.focus_window(True)
        assert len(calls) == 3
    finally:
        w.bridge = None


def test_completed_block_does_not_use_last_port_of_another_block(window):
    w = window
    w.args.dry_run = w.offline = False
    w.block.finished = True
    w.block.port = "http://127.0.0.1:4735"
    w.last_port = "4736"
    assert w.window_port() == 4735
    w.block.port = ""
    assert w.window_port() is None


def test_manual_zoom_scrolls_only_center_and_does_not_clip_buttons(window):
    w = window
    w.root.geometry("1280x720")
    w.root.update()
    w.change("zoom", 160)
    w.root.update()
    assert w.canvas and w.canvas.yview()[1] < 1
    assert w.overview.cell_font["size"] == -24
    for bar in (w.actions, w.header, w.tabs):
        assert bar.winfo_reqwidth() <= bar.winfo_width() + 2
    w.canvas.yview_moveto(1)
    w.render()
    w.root.update()
    assert w.canvas.yview()[0] > 0
    w.change("zoom", None)
    w.root.update()
    assert w.canvas is None and w.center.winfo_reqheight() <= w.center.winfo_height()


@pytest.mark.parametrize("width,height", [(1280,720), (1440,900), (2560,1440)])
def test_tables_and_last_action_fit_real_window(window, width, height):
    w = window
    w.root.geometry(f"{width}x{height}")
    for i in range(3):
        w.record("info", str(i))
    w.args.dry_run = False
    w.overview.show_all = True
    w.root.update()
    for side in (False, True):
        w.side_by_side = side
        w.root.minsize(480,530)
        w.root.geometry(f"{width // 2 if side else width}x{height}")
        w.root.update()
        w.render()
        w.root.update()
        for table in w.tables:
            assert table.winfo_reqheight() <= table.master.winfo_height() - 4
        for bar in (w.actions, w.header, w.tabs):
            assert bar.winfo_reqwidth() <= bar.winfo_width() + 2


def _mode_manifest(path, dry):
    session.SessionManifest(profile="wohnzimmer", dry_run=dry, block=1, created_at="t0",
                            port_state="stopfen_ein", signal_path="USB", setup_notes="Erhalten",
                            timing_qc=session.determine_timing_qc(legacy=False).to_dict(), run_id="modus").write(path)
    (path.parent / "notes").mkdir()
    (path.parent / "notes" / "P01_L.txt").write_text("Erhalten", encoding="utf-8")


def _state(folder):
    import hashlib
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("dry", [True, False])
def test_window_rejects_mode_change_before_selecting_block(window, tmp_path, monkeypatch, dry):
    path = tmp_path / "B1_manifest.json"
    _mode_manifest(path, not dry)
    before = _state(tmp_path)
    window.args.dry_run = window.offline = dry
    number = window.number
    errors = []
    monkeypatch.setattr(window, "record", lambda kind, value: errors.append((kind, value)))
    monkeypatch.setattr(gui.preparation, "read", lambda *a, **kw: pytest.fail("REW"))
    window.resume(path)
    assert errors and errors[-1][0] == "error" and "Trockenlauf" in errors[-1][1]
    assert window.number == number and not window.block.paused and not window.bridge
    assert _state(tmp_path) == before


@pytest.mark.parametrize("dry", [True, False])
@pytest.mark.parametrize("option", ["--resume", "--resume-latest"])
def test_gui_rejects_mode_change_before_port_probe(tmp_path, monkeypatch, dry, option):
    from unittest.mock import Mock

    path = tmp_path / "B1_manifest.json"
    _mode_manifest(path, not dry)
    before = _state(tmp_path)
    denied = Mock(side_effect=AssertionError("Kein Fenster oder REW-Zugriff"))
    monkeypatch.setattr(gui, "run_window", denied)
    monkeypatch.setattr(session, "find_rew_base_url", denied)
    monkeypatch.setattr(session, "ReadOnlyRewClient", denied)
    tokens = ["--gui", "--block", "1", option, str(path if option == "--resume" else tmp_path)]
    if dry:
        tokens.append("--dry-run")
    with pytest.raises(SystemExit) as exc:
        session.main(tokens)
    assert exc.value.code == 2
    # Auch die Sitzungsbrücke selbst muss einen nachträglichen Dateitausch abfangen.
    bridge = gui.Bridge()
    bridge.execute(session, session.build_parser().parse_args(tokens), tokens)
    events = []
    while not bridge.events.empty():
        events.append(bridge.events.get_nowait())
    assert events[-1] == ("exit", 2)
    assert any(kind == "error" and "Trockenlauf" in value for kind, value in events)
    denied.assert_not_called()
    assert _state(tmp_path) == before
