"""Spatial Messabend – Tk-Bedienung des vorhandenen Ablaufs (docs/SPECIFICATION.md Abschnitt 3.I).

Die Oberfläche bleibt im Hauptthread. Der einzige Arbeitsthread besitzt die
Sitzung und REW. Eine Antwort gehört immer zu genau einer offenen Frage.
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import tempfile
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import monotonic
from types import ModuleType
from typing import Any, Callable, NoReturn

from . import rew_window, session_preparation as preparation, session_start
from .atomic_io import atomic_write_text
from .session_audio import REFERENZEN
from .session_overview import ACCENT, BG, CARD, ERROR, LINE, MUTED, TEXT, WARN, Overview


REFRESH_SECONDS = 3
STALE_SECONDS = 12


def _read_setup(session: ModuleType, base_url: str | None, block: int, needed: int,
                resume_path: Path | None, reset: bool, audio: bool = False) -> preparation.Comparison:
    before = None
    route = "USB"
    if resume_path:
        manifest = session.load_manifest(str(resume_path))
        if (manifest.block != block or manifest.profile != "wohnzimmer" or manifest.dry_run
                or manifest.is_legacy):
            raise ValueError("Manifest passt nicht mehr zum gewählten Block.")
        completed = {e.measurement_name for e in manifest.entries if e.status == "completed"}
        if completed and (reset or not manifest.mic_calibration):
            raise ValueError("Keine neue Messkette während der Reihe. Altmanifest in der Konsole fortsetzen.")
        route = manifest.signal_path or route
        needed = sum(name not in completed for name in blocks(session)[block].names)
        if not (reset and not manifest.entries):
            before = session_start.last_report(manifest.start_checks)
    if audio and needed:
        needed += len(REFERENZEN)
    return preparation.read(base_url, block=block, needed=needed, before=before, reset=reset,
                            route=route, folder=session_start.default_folder())


@dataclass
class Question:
    text: str
    answers: queue.Queue[str] = field(default_factory=lambda: queue.Queue(1))
    submitted: bool = False

    def answer(self, value: str) -> None:
        if not self.submitted:
            self.submitted = True
            self.answers.put_nowait(value)


class Bridge:
    def __init__(self) -> None:
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.pause = threading.Event()

    def ask(self, prompt: str) -> str:
        question = Question(prompt)
        self.send("ask", question)
        while not self.pause.is_set():
            try:
                return question.answers.get(timeout=0.05)
            except queue.Empty:
                continue
        return "q"

    def show(self, text: str) -> None:
        self.send("message", str(text))

    def send(self, kind: str, value: Any) -> None:
        if kind == "step" and self.pause.is_set():
            # Auch der Trockenlauf ohne Aktionsfrage nutzt die zentrale Pause.
            raise EOFError
        self.events.put((kind, value))

    def execute(self, session: ModuleType, args: argparse.Namespace, tokens: list[str]) -> None:
        code = 2
        try:
            class WindowParser(argparse.ArgumentParser):
                def error(self, message: str) -> NoReturn:
                    raise ValueError(message)

            code = session._run(WindowParser(), args, tokens, self.ask, self.show, self.send)
        except (Exception, SystemExit) as exc:
            self.send("error", f"{type(exc).__name__} – {exc}")
        finally:
            self.send("exit", code)


@dataclass
class Block:
    names: tuple[str, ...]
    path: Path | None = None
    saved: dict[str, str] = field(default_factory=dict)
    current: str = ""
    dry: bool = False
    paused: bool = False
    finished: bool = False
    flagged: set[str] = field(default_factory=set)
    port: str = ""

    def count(self) -> int:
        return sum(n in self.saved for n in self.names)


def blocks(session: ModuleType) -> dict[int, Block]:
    profile = session.PROFILES["wohnzimmer"]
    result = {}
    for number, spec in session.BLOCKS.items():
        steps = session.build_plan(profile, spec.use_aba, spec)
        result[number] = Block(tuple(
            session.build_measurement_name(profile, s.position_id, s.channel, s.aba_state) for s in steps
        ))
    return result


def note(path: Path, measurement: str, text: str) -> None:
    if text.strip():
        with path.with_suffix(".bemerkungen.txt").open("a", encoding="utf8", newline="\n") as stream:
            stream.write(f"{datetime.now().isoformat(timespec='seconds')}  {measurement}  {text.strip()}\n")


@dataclass
class Log:
    rows: list[tuple[str, str, str]] = field(default_factory=list)
    pinned: tuple[str, str, str] | None = None

    def push(self, kind: str, text: str) -> None:
        row = (datetime.now().strftime("%H:%M:%S"), kind, text)
        if self.rows and self.rows[-1][1:] == row[1:]:
            self.rows.pop()
        self.rows.append(row)
        if kind == "error":
            self.pinned = row

    def visible(self) -> list[tuple[str, str, str]]:
        if self.pinned and self.pinned not in self.rows[-3:]:
            return [self.pinned, *self.rows[-2:]]
        return self.rows[-3:]


def options(session: ModuleType, prompt: str, english: bool) -> list[tuple[str, str]]:
    """Nur eindeutig bekannte Fragen abbilden. Sonst Originaltext und Eingabefeld."""
    def t(de: str, en: str) -> str:
        return en if english else de

    if prompt == session.PROMPT_TEXT:
        return [(t("Sweep fertig", "Sweep complete"), ""), (t("Wiederholen", "Repeat"), "r"),
                (t("Überspringen", "Skip"), "s")]
    if prompt == session.KEEP_OR_DISCARD_PROMPT:
        return [(t("Übernehmen", "Keep"), ""), (t("Verwerfen und wiederholen", "Discard and repeat"), "w")]
    if prompt == session.SELECT_IN_REW_PROMPT:
        return [(t("In REW ausgewählt", "Selected in REW"), ""), (t("Verwerfen", "Discard"), "w")]
    if prompt in ("Saxx-LPF (aus/aktiv): ", "Dynamic EQ (aus/high active): "):
        return [(t("Aus", "Off"), "aus"), (t("Aktiv", "Active"), "aktiv") if prompt.startswith("Saxx")
                else ("High active", "high active")]
    if prompt == "Mikrofonausrichtung bestätigen [0/90], sonst Pause > ":
        return [("0°", "0"), ("90°", "90")]
    if prompt.startswith("Ist das deine Messkette laut Pegelplan?"):
        return [(t("Messkette bestätigt", "Confirm signal chain"), "JA")]
    if prompt.startswith("Sweep ") and "in REW fertig?" in prompt:
        return [(t("Sweep fertig", "Sweep complete"), "")]
    if "Am Gerät geprüft? Enter = ja" in prompt:
        return [(t("Am Gerät geprüft", "Checked on device"), "")]
    return []


def _read_settings(path: Path) -> dict:
    try:
        settings = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


class Window:
    def __init__(self, root: Any, session: ModuleType, args: argparse.Namespace, tokens: list[str],
                 settings: Path) -> None:
        import tkinter as tk
        from tkinter import font

        self.tk, self.root, self.session = tk, root, session
        self.args, self.tokens, self.settings = args, tokens, settings
        prefs = _read_settings(settings)
        self.english = prefs.get("language") == "en"
        self.pro = prefs.get("pro") is True
        self.zoom = prefs.get("zoom") if prefs.get("zoom") in range(70, 161, 10) else None
        self.blocks = blocks(session)
        self.number = args.block or (2 if args.dry_run else 1)
        self.log = Log()
        self.offline = args.dry_run
        self.side_by_side = False
        self.window_unavailable = False
        self.overview = Overview(self, args.raumordner or settings.parent)
        self.checks = self.overview.checks
        self.last_port = ""
        self.reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Spatial-Start")
        self.request: Future | None = None
        self.setup: preparation.Comparison | None = None
        self.generation = self.request_id = 0
        self.request_at = self.refresh_at = self.valid_until = 0.0
        self.last_read = self.read_error = ""
        self.waiting: tuple[bool, bool, bool, str | None] | None = None
        root.bind("<Destroy>", self.shutdown_reader, add="+")
        self.thread: threading.Thread | None = None
        self.bridge: Bridge | None = None
        self.pending: Question | None = None
        self.switch_to: int | None = None
        self.closing = False
        self.cancelled = False
        self.preview = False
        self.stability = False
        self.failed = False
        self.phase = 0
        self.reason = ""
        self.start_check = ""
        self.instruction = ""
        self.api = ""
        self.fonts = [font.Font(root=root, family="Segoe UI", weight=w) for w in
                      ("normal", "bold", "bold", "normal")]
        self.zoom_fonts = [font.Font(root=root, family="Segoe UI", weight=f["weight"]) for f in self.fonts]
        self.width, self.height = 1440, 900
        root.configure(bg=BG)
        root.minsize(960, 600)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.tabs = self.frame(root)
        self.header = self.frame(root)
        self.footer = self.frame(root, side="bottom", color=CARD)
        self.actions = self.frame(root, side="bottom")
        self.viewport = self.frame(root, fill="both", expand=True)
        self.center = self.frame(self.viewport, fill="both", expand=True)
        self.canvas = None
        self.scroll_page = None
        self.resize()
        root.bind("<Configure>", self.configure)
        self.initial_resume = args.resume or (session.latest_manifest(args.resume_latest) if args.resume_latest else None)
        recent = prefs.get("open")
        self.recent = Path(recent) if isinstance(recent, str) and Path(recent).is_file() else None
        if self.initial_resume:
            self.resume(Path(self.initial_resume))
        elif args.resume_latest:
            self.record("error", self.t("Kein Manifest im gewählten Ordner.", "No manifest in selected folder."))
        self.render()
        self.timer = self.root.after(40, self.poll)

    @property
    def block(self) -> Block:
        return self.blocks[self.number]

    def t(self, de: str, en: str) -> str:
        return en if self.english else de

    def frame(self, parent, *, side="top", color=BG, fill="x", expand=False):
        frame = self.tk.Frame(parent, bg=color)
        frame.pack(side=side, fill=fill, expand=expand)
        return frame

    def label(self, parent, text, *, size=0, color=TEXT, side="top", **kw):
        fonts = self.body_fonts if str(parent).startswith(str(self.center)) else self.fonts
        label = self.tk.Label(parent, text=text, bg=parent["bg"], fg=color, font=fonts[size],
                              anchor="w", justify="left", **kw)
        label.pack(side=side, padx=8, pady=2, fill="x")
        return label

    def button(self, parent, text: str, action: Callable[[], None], *, primary=False, right=False,
               enabled=True, expand=False):
        btn = self.tk.Button(parent, text=text, command=action, font=self.fonts[1 if primary else 3],
                             fg=BG if primary else TEXT, bg=ACCENT if primary else "#2a3240",
                             activebackground=TEXT, activeforeground=BG, bd=0, relief="flat", padx=11, pady=7,
                             disabledforeground=MUTED, state="normal" if enabled else "disabled",
                             highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT)
        btn.pack(side="right" if right else "left", fill="both" if expand else "y", expand=expand, padx=3, pady=5)
        return btn

    def configure(self, event):
        if event.widget == self.root and (event.width, event.height) != (self.width, self.height):
            self.width, self.height = event.width, event.height
            self.resize()

    def resize(self):
        # Reiter und Aktionen bleiben auch bei maximalem Zoom vollständig erreichbar.
        scale = min(self.width / 1440, self.height / 900)
        if self.manual_zoom:
            scale = min(scale, self.manual_zoom)
        for f, large, px in zip(self.fonts, self.zoom_fonts, (18, 20, 32, 16)):
            f.configure(size=-max(11, round(px * scale)))
            if self.manual_zoom:
                large.configure(size=-round(px * self.manual_zoom))

    @property
    def body_fonts(self):
        return self.zoom_fonts if self.manual_zoom else self.fonts

    @property
    def manual_zoom(self):
        return self.zoom / 100 if self.zoom and not self.side_by_side else None

    def resize_center(self, event=None):
        canvas = self.canvas
        if canvas is None or not self.manual_zoom:
            return
        width = max(canvas.winfo_width(), round(1440 * self.manual_zoom))
        # Tk berechnet die Höhe erst nach dem Umbruch der Tabellenzeilen.
        height = max(canvas.winfo_height(), self.center.winfo_reqheight())
        canvas.itemconfigure(self.content, width=width)
        canvas.configure(scrollregion=(0, 0, width, height))

    def setup_center(self):
        """Nur die Mitte darf bei manuellem Zoom scrollen. Position beim Abgleich behalten."""
        if bool(self.manual_zoom) == (self.canvas is not None):
            return
        for child in self.viewport.winfo_children():
            child.destroy()
        if not self.manual_zoom:
            self.canvas = None
            self.center = self.frame(self.viewport, fill="both", expand=True)
            return
        canvas = self.canvas = self.tk.Canvas(self.viewport, bg=BG, highlightthickness=0)
        x = self.tk.Scrollbar(self.viewport, orient="horizontal", command=canvas.xview)
        y = self.tk.Scrollbar(self.viewport, command=canvas.yview)
        x.pack(side="bottom", fill="x")
        y.pack(side="right", fill="y")
        canvas.configure(xscrollcommand=x.set, yscrollcommand=y.set)
        canvas.pack(fill="both", expand=True)
        self.center = self.tk.Frame(canvas, bg=BG)
        self.content = canvas.create_window(0, 0, anchor="nw", window=self.center)
        canvas.bind("<Configure>", self.resize_center)
        self.center.bind("<Configure>", self.resize_center)

    def save(self):
        try:
            self.settings.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.settings, json.dumps(dict(
                language="en" if self.english else "de", pro=self.pro,
                zoom=self.zoom, open=str(self.recent) if self.recent else None,
            )))
        except OSError as exc:
            self.record("error", str(exc))

    def change(self, key: str, value):
        setattr(self, key, value)
        self.resize()
        self.save()
        self.render()

    def record(self, kind: str, message: str):
        if message.strip():
            self.log.push(kind, message)
            self.messages()

    def messages(self):
        for child in self.footer.winfo_children():
            child.destroy()
        words = {"info": ("Info", TEXT), "warning": (self.t("Hinweis", "Notice"), WARN),
                 "error": (self.t("Fehler", "Error"), ERROR)}
        for tm, kind, line in self.log.visible():
            word, color = words[kind]
            label = self.label(self.footer, f"{tm}    {word}    {' '.join(line.split())}", color=color, size=3)
            label.bind("<Button-1>", lambda _: self.protocol())

    def protocol(self):
        top = self.tk.Toplevel(self.root)
        top.title(self.t("Protokoll", "Log"))
        box = self.tk.Text(top, bg=CARD, fg=TEXT, font=self.fonts[0], wrap="word")
        box.pack(fill="both", expand=True)
        for tm, kind, line in self.log.rows:
            box.insert("end", f"{tm}  {kind}  {line}\n")
        box.config(state="disabled")
        box.see("end")
        if self.log.pinned:
            def acknowledge():
                self.log.pinned = None
                self.messages()
                top.destroy()
            self.button(top, self.t("Fehler gelesen", "Acknowledge error"), acknowledge)

    def remark(self):
        from tkinter.simpledialog import askstring

        path, name = self.block.path, self.block.current
        if not path:
            return
        value = askstring(self.t("Bemerkung", "Note"), name or self.t("Aufbau", "Setup"), parent=self.root)
        if value:
            try:
                note(path, name, value)
                self.record("info", self.t("Bemerkung gespeichert", "Note saved"))
            except OSError as exc:
                self.record("error", str(exc))

    def select(self, number: int):
        if number not in self.blocks or number == self.number:
            return
        if self.bridge:
            self.switch_to = number
            self.pause()
            return
        self.select_evening(number)
        self.reset_view()
        self.render()

    def select_evening(self, number: int):
        if (number <= 2) != (self.number <= 2):
            self.checks.invalidate()
        self.number = number

    def shutdown_reader(self, event):
        if event.widget == self.root:
            self.reader.shutdown(wait=False, cancel_futures=True)

    def reset_setup(self):
        # Ein alter Abruf darf auch nach B1 → B2 → B1 nicht mehr übernommen werden.
        self.generation += 1
        self.refresh_at = self.valid_until = 0.0
        self.setup = self.waiting = None
        self.last_read = self.read_error = ""

    def live_setup(self):
        return not (self.offline or self.args.dry_run or self.bridge or self.block.finished
                    or (self.block.paused and self.block.dry) or self.closing)

    def prepared_port(self) -> str | None:
        if (self.live_setup() and not self.waiting and self.setup and self.setup.ready
                and monotonic() < self.valid_until and not self.read_error):
            return self.setup.port or None
        return None

    def can_prepare(self):
        return self.prepared_port() is not None

    def ready(self):
        return self.can_prepare() and not self.overview.pending()

    def refresh(self):
        now = monotonic()
        redraw = False
        if self.request and self.request.done():
            done, self.request = self.request, None
            if self.request_id == self.generation and self.live_setup():
                self.refresh_at = now + REFRESH_SECONDS
                try:
                    result = done.result()
                    if now >= self.request_at + STALE_SECONDS:
                        raise TimeoutError(self.t("Abruf zu langsam", "Read timed out"))
                    self.setup = result
                    if self.last_port and result.port != self.last_port:
                        self.checks.invalidate()
                    self.last_port = result.port
                    self.checks.observe(result.signature)
                    self.api = result.port
                    self.last_read = datetime.now().strftime("%H:%M:%S")
                    self.valid_until = self.request_at + STALE_SECONDS
                    self.read_error = ""
                except Exception as exc:
                    self.checks.invalidate()
                    self.api = ""
                    self.read_error = str(exc) or type(exc).__name__
                redraw = True
            if self.waiting:
                dry, test, resume, previous_port = self.waiting
                self.waiting = None
                current_port = self.prepared_port()
                if previous_port and current_port and current_port != previous_port:
                    self.record("warning", self.t(
                        f"REW-Port von {previous_port} auf {current_port} gewechselt. Bitte erneut vorbereiten.",
                        f"REW port changed from {previous_port} to {current_port}. Please start setup again."))
                else:
                    self.launch(dry=dry, test=test, resume=resume)
                return True
        if self.live_setup():
            if self.setup and not self.read_error and now >= self.valid_until:
                self.checks.invalidate()
                self.api = ""
                self.read_error = self.t("Keine aktuelle Antwort", "No recent response")
                redraw = True
            if not self.request and not self.waiting and now >= self.refresh_at:
                self.request_id, self.request_at = self.generation, now
                self.request = self.reader.submit(
                    _read_setup, self.session, self.args.base_url, self.number, len(self.block.names),
                    self.block.path if self.block.paused else None, self.args.kette_neu,
                    self.args.audio_sweep is not None)
        return redraw

    def reset_view(self):
        self.overview.freeze()
        self.reset_setup()
        self.phase = 3 if self.block.finished else 0
        self.failed = self.stability = self.cancelled = False
        self.reason = self.api = self.start_check = self.instruction = ""
        self.pending = None

    def window_port(self):
        if self.offline or self.args.dry_run or self.waiting or self.window_unavailable:
            return None
        if self.bridge and (self.preview or not self.pending or self.phase == 1 or self.stability):
            return None
        if not self.bridge and self.block.dry and (self.block.paused or self.block.finished):
            return None
        if self.block.finished:
            api = self.block.port
        elif not self.bridge and (self.read_error or monotonic() >= self.valid_until):
            return None
        else:
            api = self.api
        port = rew_window.local_port(api)
        if self.args.base_url and rew_window.local_port(self.args.base_url) != port:
            return None
        return port

    def focus_window(self, to_rew: bool):
        """Nur vor der Aufforderung oder nach der Erkennung, nie beim Neuzeichnen."""
        if (self.offline or self.args.dry_run or self.preview or self.window_unavailable
                or self.closing or self.stability or not self.bridge or self.bridge.pause.is_set()):
            return
        port = rew_window.local_port(self.api)
        if not port or (self.args.base_url and rew_window.local_port(self.args.base_url) != port):
            return
        try:
            if rew_window.focus(self.root, port, to_rew):
                return
        except (OSError, AttributeError, self.tk.TclError):
            pass
        self.record("warning", self.t(
            "Fensterwechsel nicht möglich. Bitte mit Alt+Tab wechseln und REW-Dialoge prüfen.",
            "Cannot switch windows. Use Alt+Tab and check for REW dialogs."))

    def toggle_rew(self):
        port = self.window_port()
        if not port:
            return
        show = not self.side_by_side
        if show:
            self.root.minsize(480, 530)
        try:
            moved = rew_window.show(self.root, port, show)
        except (OSError, AttributeError, self.tk.TclError):
            moved = False
        self.side_by_side = show and moved
        if not self.side_by_side:
            self.root.minsize(960, 600)
            if not show or moved:
                self.root.state("zoomed")
        if not moved:
            self.window_unavailable = True
            self.record("warning", self.t(
                "REW-Fenster nicht eindeutig erreichbar. Bitte manuell mit Alt+Tab wechseln.",
                "Cannot identify or move the REW window. Switch manually with Alt+Tab."))
        self.render()

    def pause(self):
        if self.bridge:
            self.bridge.pause.set()
            self.pending = None
            self.reason = self.t("Pause nach diesem Schritt …", "Pausing after this step …")
            self.render()

    def close(self):
        if self.bridge:
            self.closing = True
            self.pause()
        else:
            self.root.destroy()

    def choose_manifest(self):
        from tkinter.filedialog import askopenfilename

        path = askopenfilename(parent=self.root, filetypes=[("Manifest", "*.json")])
        if path:
            self.resume(Path(path))

    def resume(self, path: Path):
        try:
            manifest = self.session.load_manifest(str(path))
            if manifest.profile != "wohnzimmer" or manifest.block not in self.blocks or manifest.is_legacy:
                raise ValueError(self.t("Dieses Profil bitte in der Konsole fortsetzen.",
                                        "Please resume this profile in the console."))
            if manifest.dry_run and not self.args.dry_run:
                raise ValueError(self.t("Trockenlauf nur mit --dry-run fortsetzen.",
                                        "Resume a dry run only with --dry-run."))
            if self.args.dry_run and not manifest.dry_run:
                raise ValueError(self.t("Im Trockenlauf keine echte Sitzung öffnen.",
                                        "Cannot open a live session in dry-run mode."))
            if self.bridge:
                return
            self.select_evening(manifest.block)
            self.checks.answers.pop(self.number, None)
            self.preview = manifest.dry_run
            self.block.path = path
            self.block.saved.clear()
            self.block.flagged.clear()
            self.block.finished = False
            self.block.paused = True
            self.block.current = ""
            self.block.dry = manifest.dry_run
            for item in manifest.entries:
                if self.block.saved.get(item.measurement_name) != "completed":
                    self.block.saved[item.measurement_name] = item.status
                if self.session.saved_findings(item):
                    self.block.flagged.add(item.measurement_name)
            self.reset_view()
            self.initial_resume = None
            self.render()
        except (OSError, ValueError, KeyError) as exc:
            self.record("error", str(exc))

    def launch(self, *, dry=False, test=False, resume=False):
        if self.bridge or self.waiting:
            return
        if self.args.dry_run and not dry and not (resume and self.block.dry):
            self.record("error", self.t("Nur Trockenlauf erlaubt.", "Dry run only."))
            return
        needs_setup = not (dry or (resume and self.block.dry))
        port = self.prepared_port() if needs_setup else None
        if needs_setup and not port:
            self.render()
            return
        if needs_setup and not test and not self.ready():
            self.record("warning", self.t("Bitte offene Prüfpunkte bearbeiten.", "Complete the pending checks."))
            self.render()
            return
        if self.request:
            # Kein Parallelzugriff, auch nicht während eines Wechsels zum Stabilitätstest.
            self.waiting = (dry, test, resume, port)
            return
        from tkinter.filedialog import askdirectory

        args = copy(self.args)
        args.gui, args.block, args.resume_latest, args.resume = True, self.number, None, None
        args.dry_run, args.stabilitaetstest = dry, test
        if needs_setup and not test:
            try:
                args.window_checks = self.checks.report(self.number, self.setup.signature if self.setup else "")
            except ValueError as exc:
                self.record("error", str(exc))
                return
        # Nur diesen Start an den angezeigten Port binden. _run prüft ihn erneut.
        # Beim nächsten Abruf bleibt die automatische Suche der Vorbereitung aktiv.
        if port and args.base_url is None:
            args.base_url = f"http://127.0.0.1:{port}"
        if test:
            self.checks.result = None
            args.block = None
            args.aba = False
        elif resume:
            args.resume = str(self.block.path)
            args.dry_run = self.block.dry
        else:
            explicit = any(t == "--manifest" or t.startswith("--manifest=") for t in self.tokens)
            if dry and not (explicit and self.args.dry_run):
                folder = Path(tempfile.mkdtemp(prefix="spatial_dry_"))
            elif not explicit:
                # Der native Ordnerdialog betreibt unter Windows eine eigene Ereignisschleife.
                self.waiting = (dry, test, resume, port)
                try:
                    chosen = askdirectory(parent=self.root, title=self.t("Messdaten-Ordner", "Measurement folder"))
                finally:
                    self.waiting = None
                if not chosen:
                    return
                if not self.ready() or self.prepared_port() != port:
                    self.record("warning", self.t("REW erneut prüfen und nochmals starten.",
                                                  "Check REW and start again."))
                    return
                folder = Path(chosen)
            else:
                folder = Path(args.manifest).parent
            if not explicit or (dry and not self.args.dry_run):
                args.manifest = str(folder / f"B{self.number}_manifest.json")
            if not any(t == "--notes-dir" or t.startswith("--notes-dir=") for t in self.tokens) or (dry and not self.args.dry_run):
                args.notes_dir = str(folder / f"notes_B{self.number}")
            if Path(args.manifest).exists():
                self.record("error", self.t("Manifest vorhanden. Bitte Fortsetzen wählen.",
                                              "Manifest exists. Please select Resume."))
                return
            self.blocks[self.number] = Block(blocks(self.session)[self.number].names,
                                             path=Path(args.manifest), dry=dry)
        self.reset_view()
        self.preview = args.dry_run
        self.stability = test
        if not test:
            self.block.paused = self.block.finished = False
        self.bridge = Bridge()
        self.thread = threading.Thread(target=self.bridge.execute, args=(self.session, args, self.tokens),
                                       name="Spatial-Session")
        self.thread.start()
        self.render()

    def answer(self, question: Question, value: str):
        if self.pending is not question or self.bridge is None:
            return
        self.pending = None
        question.answer(value)
        self.render()

    def poll(self):
        changed = False
        focus_rew = None
        while self.bridge:
            try:
                kind, value = self.bridge.events.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == "exit":
                if self.thread:
                    self.thread.join()
                self.thread = None
                self.bridge = None
                self.reset_setup()
                self.api = ""
                self.pending = None
                if self.cancelled:
                    self.record("info", self.t("Vorbereitung beendet. Keine Messung gespeichert.",
                                               "Setup stopped. No measurement saved."))
                elif not self.block.paused and not self.stability and value == 0:
                    self.block.finished = True
                    self.phase = 3
                    if self.recent == self.block.path:
                        self.recent = None
                        self.save()
                elif value and not self.failed:
                    self.failed = True
                    self.reason = self.log.rows[-1][2] if self.log.rows else self.t("Abgebrochen", "Stopped")
                    self.record("error", self.reason)
                if self.closing and not self.failed:
                    self.root.destroy()
                    return
                self.closing = False
                destination, self.switch_to = self.switch_to, None
                if destination and not self.failed:
                    self.select(destination)
            elif kind == "message":
                level = "error" if value.startswith(("STOPP", "Abbruch:", "Pause vor dem Sweep:")) else "warning"
                self.record(level, value)
                if level == "error":
                    self.reason = value
            elif kind == "api":
                self.api = value
                if not self.stability:
                    self.block.port = value
            elif kind == "foreground":
                focus_rew = value == "rew"
            elif kind == "plan":
                names, path, number = value
                self.block.names, self.block.path = names, Path(path)
                self.block.saved.clear()
                self.block.flagged.clear()
            elif kind == "step":
                self.block.current = value
                self.phase = 1 if self.preview else 0
                self.reason = ""
            elif kind == "instruction":
                self.instruction = value
            elif kind == "startup":
                self.start_check = value["status"]
            elif kind == "stability":
                self.checks.result = value
            elif kind == "quality":
                self.phase = 2
                self.reason = "\n".join(value)
                if value:
                    self.block.flagged.add(self.block.current)
                else:
                    self.block.flagged.discard(self.block.current)
            elif kind == "saved":
                name, status = value
                self.block.saved[name] = status
                if status == "skipped":
                    self.block.flagged.discard(name)
            elif kind == "flagged":
                self.block.flagged.add(value)
            elif kind == "cancelled":
                self.cancelled = True
            elif kind == "paused":
                self.block.path = Path(value)
                self.block.paused = True
                self.recent = self.block.path
                self.save()
            elif kind == "ask" and not self.bridge.pause.is_set():
                self.pending = value
                if value.text == self.session.PROMPT_TEXT:
                    self.phase = 1
                    focus_rew = not self.pro
                if value.text == self.session.SELECT_IN_REW_PROMPT:
                    focus_rew = True
                if value.text in (self.session.KEEP_OR_DISCARD_PROMPT, self.session.SELECT_IN_REW_PROMPT):
                    self.phase = 2
                self.record("info", value.text)
            elif kind == "error":
                self.reason, self.failed = value, True
                self.record("error", value)
        if self.refresh() or changed or self.overview.tick():
            self.render()
        if focus_rew is not None and (focus_rew or not self.pro):
            self.focus_window(focus_rew)
        self.timer = self.root.after(40, self.poll)

    def render(self):
        t, block = self.t, self.block
        entry = getattr(self, "entry", None)
        draft = entry.get() if entry is not None and entry.winfo_exists() and self.pending else ""
        self.setup_center()
        page = (self.number, self.phase, self.block.current, self.block.paused, self.pending)
        offset = self.canvas.yview()[0] if self.canvas and self.scroll_page == page else 0
        self.scroll_page = page if self.canvas else None
        for parent in (self.tabs, self.header, self.center, self.actions):
            for child in parent.winfo_children():
                child.destroy()
        self.root.title(t("Spatial Messabend", "Spatial Measure"))
        self.button(self.tabs, "◀", lambda: self.select(self.number - 1), enabled=self.number > 1)
        for number, state in self.blocks.items():
            spec = self.session.BLOCKS[number]
            desc = "KEF + Saxx" if spec.use_aba else "KEF"
            desc += t(" · offen", " · open") if spec.port_state == "offen" else t(" · Stopfen", " · plugs")
            count = f"{state.count()} / {len(state.names)}"
            status = t("Pause", "Paused") if state.paused else t("Fertig", "Done") if state.finished else count
            if state.dry:
                status = t("Test ", "Test ") + status
            self.button(self.tabs, f"Block {number}    {status}\n{desc}", lambda n=number: self.select(n),
                        expand=True, primary=number == self.number)
        self.button(self.tabs, "▶", lambda: self.select(self.number + 1), enabled=self.number < len(self.blocks))
        self.label(self.header, "REW  " + (self.api.split(":")[-1] if self.api else "○"), side="left", size=1)
        steps = t("Vorbereiten|Messen|Prüfen|Abschluss", "Prepare|Measure|Check|Finish").split("|")
        for i, word in enumerate(steps):
            if self.side_by_side and self.phase != i:
                continue
            self.label(self.header, f"{i+1}  {word}", size=3, color=ACCENT if self.phase == i else MUTED, side="left")
        self.button(self.header, "DE" if self.english else "EN",
                    lambda: self.change("english", not self.english), right=True)
        caption = t("REW ausblenden", "Hide REW") if self.side_by_side else t("REW einblenden", "Show REW")
        self.button(self.header, caption, self.toggle_rew, right=True,
                    enabled=sys.platform == "win32" and bool(self.window_port()))
        if self.zoom and not self.side_by_side:
            self.button(self.header, t("Automatisch", "Auto"), lambda: self.change("zoom", None), right=True)
        if not self.side_by_side:
            self.button(self.header, "+", lambda: self.change("zoom", min(160, (self.zoom or 100) + 10)), right=True)
            self.label(self.header, f"{self.zoom or 100} %", size=3, side="right")
            self.button(self.header, "−", lambda: self.change("zoom", max(70, (self.zoom or 100) - 10)), right=True)
        utility = self.header if self.side_by_side else self.actions
        self.button(utility, t("Protokoll", "Log"), self.protocol, right=True)
        if self.bridge:
            self.button(self.actions, t("Unterbrechen", "Pause"), self.pause, right=True,
                        enabled=not self.bridge.pause.is_set())
        else:
            self.button(self.actions, t("Beenden", "Exit"), self.close, right=True)
        if block.path and not self.stability:
            self.button(utility, t("Bemerkung", "Note"), self.remark, right=True)
        if not self.bridge and not block.finished:
            self.prepare()
        else:
            self.running(draft)
        self.messages()
        if self.canvas:
            self.center.update_idletasks()
            self.resize_center()
            self.canvas.yview_moveto(offset)

    def comparison(self):
        t, block = self.t, self.block
        if self.offline or self.args.dry_run or (block.paused and block.dry):
            subtitle = t("Trockenlauf · keine REW-Verbindung, keine Messung.",
                         "Dry run · no REW connection or measurement.")
        elif self.read_error:
            subtitle = t("Veraltet", "Stale") if self.last_read else t("REW nicht erreichbar", "REW unavailable")
            subtitle += f"  {self.last_read}   ·   {self.read_error}"
        else:
            subtitle = t("Wird laufend aktualisiert", "Refreshing automatically")
            subtitle += "   ·   " + (self.last_read or t("Warte auf REW …", "Waiting for REW …"))
        self.label(self.center, subtitle, size=3, color=WARN if self.read_error else MUTED,
                   wraplength=int(self.width * .93))
        groups = self.overview.groups()
        if self.side_by_side:
            other = sum(v.required for _, rows in groups[:2] for v in rows)
            self.label(self.center, t(f"Raum und Geräte · {other} offen", f"Room and devices · {other} pending"), size=3)
        if self.setup and not self.read_error:
            message = self.setup.problem
            if any(v.status == "warning" for v in self.setup.values.values()):
                message = t("Windows abweichend · Messen trotzdem möglich. ",
                            "Windows differs · Measurement possible. ") + message
            if message:
                self.label(self.center, message, size=3, color=WARN, wraplength=int(self.width * .93))
        self.overview.table(groups)

    def fit_text(self, cell, text, font=None):
        room = cell.winfo_width() - 8
        font = font or self.fonts[3]
        if font.measure(text) > room:
            left, right = 0, len(text)
            while right - left > 1:
                mid = (left + right) // 2
                if font.measure(text[:mid] + "…") <= room:
                    left = mid
                else:
                    right = mid
            text = text[:left] + "…"
        if cell["text"] != text:
            cell.configure(text=text)

    def prepare(self):
        t, block = self.t, self.block
        title = t("Abgleich Soll / Ist", "Setup check")
        if block.paused:
            title = t("Unterbrochen · Manifest gespeichert", "Paused · manifest saved")
        bar = self.frame(self.center)
        self.label(bar, title, size=1, side="left")
        groups = self.overview.groups()
        done = sum(v.value.status == "ok" for _, rows in groups for v in rows)
        text = (t("Erledigtes ausblenden", "Hide completed") if self.overview.show_all
                else t(f"Alles einblenden ({done})", f"Show all ({done})"))
        self.button(bar, text, self.overview.toggle, right=True)
        if self.failed or (block.paused and self.reason and self.log.pinned):
            self.label(self.center, self.reason, color=ERROR, wraplength=int(self.width * .92))
        if self.stability and self.log.rows:
            result = next((text for _, _, text in reversed(self.log.rows) if text.startswith("Stabilitaetstest: ")), None)
            if result:
                self.label(self.center, result, wraplength=int(self.width * .92))
        controls = self.frame(self.center, side="bottom")
        self.button(controls, "REW Pro   " + (t("Ja", "Yes") if self.pro else t("Nein / unbekannt", "No / unknown")),
                    lambda: self.change("pro", not self.pro))
        self.label(controls, t("Sweep von Hand in REW starten. Automatik gesperrt.",
                               "Start sweeps in REW. Automatic start disabled."), side="left", size=3)
        pending = len(self.overview.pending())
        self.label(controls, t(f"{pending} offen", f"{pending} pending"), side="right", size=3)
        if not self.args.stabilitaetstest and (self.initial_resume or (self.recent and self.recent != block.path)):
            path = Path(str(self.initial_resume or self.recent))
            self.button(self.frame(self.center), t("Sitzung öffnen   ", "Open session   ") + path.name,
                        lambda: self.resume(path))
        if block.paused and block.path:
            name = next((n for n in block.names if block.saved.get(n) != "completed"), "–")
            remaining = sum(block.saved.get(n) != "completed" for n in block.names)
            self.label(self.center, f"{block.path.name}   ·   {remaining} " +
                       t("offen", "left") + "    ·    " + t("Nächster Schritt ", "Next step ") + name)
            if not block.dry:
                self.label(self.center, t("REW mit Save all sichern. Für die Fortsetzung den Bestand behalten.",
                                          "Use Save all in REW. Keep the measurements for resume."), color=WARN)
            self.button(self.actions, t("Fortsetzen", "Resume"), lambda: self.launch(resume=True),
                        primary=True, enabled=block.dry or self.ready())
        elif not self.args.dry_run and not self.args.stabilitaetstest:
            self.button(self.actions, t("Vorbereiten", "Prepare"), self.launch, primary=True,
                        enabled=self.ready())
        if not block.paused and not self.args.stabilitaetstest and not self.side_by_side:
            self.button(self.actions, t("Trockenlauf", "Dry run"), lambda: self.launch(dry=True), primary=self.args.dry_run)
        if not self.args.dry_run:
            self.button(self.actions, t("Stabilitätstest", "Stability test"), lambda: self.launch(test=True),
                        primary=self.args.stabilitaetstest, enabled=self.can_prepare())
        if not self.args.stabilitaetstest:
            self.button(self.actions, t("Manifest öffnen", "Open manifest"), self.choose_manifest)
        self.comparison()

    def running(self, draft: str):
        t, block = self.t, self.block
        if not self.stability and not self.side_by_side:
            left = self.frame(self.center, side="left", color=CARD, fill="y")
            self.label(left, f"{block.count()} / {len(block.names)}   ·   {len(block.names) - block.count()} "
                       + t("offen", "left"), size=1)
            self.overview.map(left)
            items = self.tk.Listbox(left, width=29, font=self.body_fonts[3], bg=CARD, fg=TEXT, relief="flat",
                                    bd=0, highlightthickness=0, selectbackground=LINE, selectforeground=ACCENT)
            items.pack(fill="both", expand=True, padx=10, pady=6)
            for i, name in enumerate(block.names):
                mark = {"skipped": "–", "completed": "•"}.get(block.saved.get(name, ""), "○")
                if name in block.flagged:
                    mark = "!"
                items.insert("end", f"{mark}    {name}")
                if name == block.current:
                    items.selection_set(i)
                    items.see(i)
        panel = self.frame(self.center, fill="both", expand=True)
        if not self.stability and (self.preview or block.dry):
            self.label(panel, t("Trockenlauf · keine Messung", "Dry run · no measurement"), color=WARN)
        if block.finished:
            self.label(panel, t("Abschluss", "Finish"), size=2)
            for text, names in [(t("Fehlend", "Missing"), [n for n in block.names if n not in block.saved]),
                                (t("Übersprungen", "Skipped"), [n for n in block.names if block.saved.get(n) == "skipped"]),
                                (t("Auffällig", "Flagged"), sorted(block.flagged))]:
                self.label(panel, text + "    " + (", ".join(names) or "–"), wraplength=int(self.width * .6))
            if not block.dry:
                self.label(panel, t("Jetzt in REW mit Save all sichern.", "Use Save all in REW now."), color=WARN)
            if block.path:
                self.label(panel, str(block.path), size=3, color=MUTED, wraplength=int(self.width * .6))
            if self.number < len(self.blocks):
                self.button(self.actions, t("Nächster Block", "Next block"), lambda: self.select(self.number + 1), primary=True)
            self.button(self.actions, t("Zur Vorbereitung", "Setup"), self.new_run)
            return
        self.label(panel, t("Stabilitätstest", "Stability test") if self.stability else
                   (block.current or t("Vorbereitung", "Preparation")), size=2)
        if self.phase == 1 and self.instruction:
            self.label(panel, self.instruction, wraplength=int(self.width * .63), color=ACCENT)
        if self.start_check:
            self.label(panel, t("Startprüfung   ", "Startup check   ") + self.start_check, size=3)
        if self.reason:
            self.label(panel, self.reason, color=WARN, wraplength=int(self.width * .63))
        question = self.pending
        if question is None:
            self.label(panel, t("Sitzung läuft …", "Session running …"), color=MUTED)
            return
        prompts = {
            self.session.PROMPT_TEXT: t("Nur einen in REW abgeschlossenen Sweep bestätigen.",
                                        "Confirm only after finishing the sweep in REW."),
            self.session.KEEP_OR_DISCARD_PROMPT: t("Auffälligkeiten prüfen. Messung übernehmen?",
                                                    "Review the findings. Keep this measurement?"),
            self.session.SELECT_IN_REW_PROMPT: t("Die zugehörige Messung in REW auswählen.",
                                                  "Select the corresponding measurement in REW."),
            "Tuer-/Raumzustand, z. B. 5cm_keil: ": t("Türstellung und Raumzustand eingeben.",
                                                      "Enter door position and room conditions."),
            "Saxx-LPF (aus/aktiv): ": t("Saxx-Tiefpass", "Saxx low-pass filter"),
            "Dynamic EQ (aus/high active): ": "Dynamic EQ",
        }
        self.label(panel, prompts.get(question.text, question.text), size=1, wraplength=int(self.width * .63))
        choices = options(self.session, question.text, self.english)
        if choices:
            for i, (label, reply) in enumerate(choices):
                self.button(self.actions, label, lambda v=reply: self.answer(question, v), primary=i == 0)
        else:
            self.entry = self.tk.Entry(panel, bg=CARD, fg=TEXT, insertbackground=TEXT, font=self.body_fonts[1], relief="solid")
            self.entry.pack(fill="x", padx=12, pady=10, ipady=8)
            self.entry.insert(0, draft)
            self.entry.focus_set()
            self.entry.bind("<Return>", lambda _: self.answer(question, self.entry.get()))
            self.button(self.actions, t("Eingabe bestätigen", "Confirm input"),
                        lambda: self.answer(question, self.entry.get()), primary=True)
        context = self.tk.Text(panel, bg=BG, fg=MUTED, relief="flat", font=self.body_fonts[3], wrap="word")
        context.pack(fill="both", expand=True, padx=12, pady=8)
        context.insert("end", "\n".join(row[2] for row in self.log.rows[-16:-1]))
        context.config(state="disabled")
        context.see("end")

    def new_run(self):
        self.checks.answers.pop(self.number, None)
        self.blocks[self.number] = blocks(self.session)[self.number]
        self.reset_view()
        self.render()


def run_window(session: ModuleType, args: argparse.Namespace, tokens: list[str]) -> int:
    import tkinter as tk

    root = tk.Tk()
    root.geometry(f"{min(1440, root.winfo_screenwidth())}x{min(900, root.winfo_screenheight())}")
    if root.tk.call("tk", "windowingsystem") == "win32":
        root.state("zoomed")
    Window(root, session, args, tokens, Path.home() / "Documents" / "Spatial-Kampagnen" / "Fenster.json")
    root.mainloop()
    return 0
