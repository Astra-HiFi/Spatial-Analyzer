"""Tk-Ansicht der Wohnzimmer-Vorbereitung (docs/SPECIFICATION.md, #284). Kein Gerätezugriff."""
from __future__ import annotations

from time import monotonic
from tkinter import font

from . import session_checklist as checks, session_guide as guide

BG, CARD, LINE, TEXT, MUTED = "#14181f", "#1d232d", "#323b49", "#eef2f6", "#a3afbd"
ACCENT, WARN, ERROR = "#6fd3e3", "#f2c14e", "#ff8078"


class Overview:
    def __init__(self, window, folder):
        self.w = window
        self.checks = checks.Checklist(folder)
        self.show_all = False
        self.hold = {}
        self.lock_until = 0
        self.dialog = None
        self.invalidated = False
        self.cell_font = font.Font(root=window.root, family="Segoe UI", size=-12)
        self.title_font = font.Font(root=window.root, family="Segoe UI", weight="bold", size=-12)
        self.probe = font.Font(root=window.root, family="Segoe UI", weight="bold", size=-12)

    def groups(self):
        w = self.w
        setup = w.setup if not w.read_error else None
        block = w.number
        needed = sum(w.block.saved.get(n) != "completed" for n in w.block.names)
        rows = guide.groups(w.t, block, w.session.BLOCKS[block], w.session.WOHNZIMMER_SWEEP_LAENGE,
                            needed, setup.limit if setup else None,
                            self.checks.room.low if self.checks.room else None,
                            w.session.STABILITY_MAX_SPREAD_S)
        return guide.review(rows, self.checks, block, setup, w.t)

    def pending(self):
        return [check for _, group in self.groups() for check in group if check.required]

    def freeze(self):
        """Beim Wechsel nie eine Bestätigung einem anderen Block zuordnen."""
        self.hold.clear()
        self.lock_until = 0
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None

    def tick(self):
        now = monotonic()
        if self.dialog is not None or not self.hold or now < min(self.hold.values()):
            return False
        self.hold = {k: until for k, until in self.hold.items() if until > now}
        self.lock_until = now + 0.5
        return True

    def changed(self, key):
        if not self.show_all:
            self.hold[key] = monotonic() + 1.5
        self.w.render()

    def toggle(self):
        self.show_all = not self.show_all
        self.hold.clear()
        self.lock_until = monotonic() + 0.5
        self.w.render()

    def interact(self, item):
        w = self.w
        if monotonic() < self.lock_until or w.waiting or w.bridge or self.dialog is not None:
            return
        key = item.row.key
        if item.action == "manual":
            self.checks.edit(w.number, key, True if item.required else None)
            self.changed(key)
        elif item.action == "number":
            self.number(item)
        elif item.action == "geometry":
            self.geometry(item)
        else:
            self.help(item)

    def popup(self, item):
        w = self.w
        top = self.dialog = w.tk.Toplevel(w.root, bg=BG, padx=16, pady=12)
        top.transient(w.root)
        top.title(item.row.name)
        top.resizable(False, False)
        w.label(top, item.row.name + "   ·   " + item.row.target, size=1)
        w.label(top, item.row.help, wraplength=min(660, int(w.width * .65)), size=3)
        top.protocol("WM_DELETE_WINDOW", self.dismiss)
        top.bind("<Escape>", lambda _: self.dismiss())
        top.grab_set()
        return top

    def dismiss(self):
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None
        if self.invalidated:
            self.invalidated = False
            self.w.render()

    def reject(self, key):
        # Auch nach Abbrechen einer fehlerhaften Korrektur bleibt der Punkt offen.
        self.checks.edit(self.w.number, key, None)
        self.invalidated = True

    def help(self, item):
        if self.dialog is not None:
            return
        w = self.w
        top = self.popup(item)
        if item.value.actual:
            w.label(top, w.t("Ist   ", "Actual   ") + item.value.actual, color=MUTED, wraplength=550)
        if item.row.key in ("marks", "distances"):
            self.map(top)
            if not self.checks.room:
                w.label(top, w.t("Kein Raumprofil. Koordinaten im Messplan festhalten.",
                                 "No room profile. Record coordinates in the measurement plan."), size=3)
        w.button(w.frame(top), w.t("Schließen", "Close"), self.dismiss, primary=True, right=True)

    def number(self, item):
        w = self.w
        key = item.row.key
        top = self.popup(item)
        entry = w.tk.Entry(top, font=w.fonts[1], bg=CARD, fg=TEXT, insertbackground=TEXT)
        entry.pack(fill="x", padx=8, pady=8)
        entry.insert(0, str(self.checks.current(w.number).get(key, "")))
        entry.select_range(0, "end")
        entry.focus_set()
        error = w.label(top, "", size=3, color=ERROR)
        block, reference = w.number, self.checks.reference

        def submit(clear=False):
            if w.number != block or reference != self.checks.reference:
                error.configure(text=w.t("Aufbau geändert. Bitte neu öffnen.", "Setup changed. Reopen this dialog."))
                return
            limit = w.setup.limit if w.setup and not w.read_error else None
            try:
                value = None if clear else checks.valid_input(key, entry.get(), limit)
            except ValueError:
                self.reject(key)
                message = w.t("Zulässig   ", "Allowed   ") + item.row.target
                if key == "spl" and not limit:
                    message = w.t("Erst die Schutzgrenze in REW prüfen.", "Check the REW protection limit first.")
                error.configure(text=message)
                entry.configure(fg=ERROR)
                return
            self.checks.edit(block, key, value)
            self.dismiss()
            self.changed(key)

        bar = w.frame(top)
        w.button(bar, w.t("Zurücksetzen", "Clear"), lambda: submit(True))
        w.button(bar, w.t("Übernehmen", "Apply"), submit, primary=True, right=True)
        entry.bind("<Return>", lambda _: submit())

    def geometry(self, item):
        w, c = self.w, self.checks
        if c.load_error:
            w.record("error", w.t("Raumprofil prüfen · ", "Check room profile · ") + c.load_error)
            return
        top = self.popup(item)
        equal = w.tk.IntVar(top, -1 if c.equal is None else int(c.equal))
        w.label(top, w.t("Rechter Hochtöner mit gleichem Wandabstand und gleicher Höhe wie links?",
                         "Right tweeter at the same wall distance and height as the left?"), size=3)
        options = w.frame(top)
        table = w.frame(top)
        entries = {}
        for j, title in enumerate(("cm", w.t("Wand", "Wall"), w.t("Fenster", "Window"), w.t("Höhe", "Height"))):
            w.tk.Label(table, text=title, bg=BG, fg=MUTED, font=w.fonts[3]).grid(row=0, column=j, padx=8)
        required = checks.fields(w.number, False)
        for i, point in enumerate([*required, *checks.DERIVED], 1):
            w.tk.Label(table, text=point, bg=BG, fg=TEXT if point in required else MUTED,
                       font=w.fonts[3]).grid(row=i, column=0, sticky="w", padx=8)
            for j, axis in enumerate("xyh", 1):
                if axis not in required.get(point, "xyh"):
                    continue
                key = f"{point}.{axis}"
                entry = w.tk.Entry(table, bg=CARD, fg=TEXT, width=10, relief="flat",
                                   font=w.fonts[3], insertbackground=TEXT)
                entry.insert(0, c.raw.get(key, ""))
                entry.grid(row=i, column=j, padx=4, pady=2)
                entries[key] = entry

        def align():
            for key in ("HR.x", "HR.h"):
                entries[key].configure(state="normal" if equal.get() == 0 else "disabled",
                                       disabledbackground=BG, disabledforeground=BG)
        for v, name in ((1, w.t("Ja", "Yes")), (0, w.t("Nein", "No"))):
            w.tk.Radiobutton(options, text=name, variable=equal, value=v, command=align, bg=BG,
                             fg=TEXT, selectcolor=CARD, font=w.fonts[3]).pack(side="left")
        align()
        error = w.label(top, "", color=ERROR, size=3)

        def submit():
            if equal.get() == -1:
                error.configure(text=w.t("Hochtöner prüfen.", "Check the tweeters."))
                return
            raw = {key: field.get() if str(field["state"]) == "normal" else ""
                   for key, field in entries.items()}
            try:
                c.save_positions(w.number, raw, bool(equal.get()))
            except (OSError, ValueError) as exc:
                self.reject("distances")
                error.configure(text=str(exc), wraplength=530)
                return
            self.dismiss()
            self.changed("distances")

        bar = w.frame(top)
        w.button(bar, w.t("Abbrechen", "Cancel"), self.dismiss)
        w.button(bar, w.t("Speichern", "Save"), submit, primary=True, right=True)

    def map(self, parent):
        w = self.w
        room = self.checks.room
        points = self.checks.current(w.number).get("distances")
        if not room or not isinstance(points, dict):
            return
        width, height = 238, 185
        chart = w.tk.Canvas(parent, bg=BG, width=width, height=height, highlightthickness=0)
        chart.pack(padx=6, pady=6)
        chart.create_rectangle(18, 14, width - 18, height - 14, outline=LINE)
        for name, point in points.items():
            x = 18 + (width - 36) * point["x"] / room.bounds["x"]
            y = height - 14 - (height - 28) * point["y"] / room.bounds["y"]
            names = [n for n in w.block.names if name in n]
            done = names and all(n in w.block.saved for n in names)
            color = ACCENT if name in w.block.current else MUTED if done else TEXT
            chart.create_text(x, y, text=name, font=w.fonts[3], fill=color)

    def table(self, groups):
        w = self.w
        groups = [(title, [item for item in rows if self.show_all or item.value.status != "ok"
                          or item.row.key in self.hold]) for title, rows in groups]
        # Die Reiter und Aktionen behalten ihren Platz, auch wenn ganze Gruppen verschwinden.
        columns = [(0, 1), (2, 4), (3,)]
        if w.side_by_side:
            columns = [(2, 4), (3,)]
        columns = [col for col in columns if any(groups[i][1] for i in col)]
        panel = w.frame(w.center, fill="both", expand=True)
        self.columns = columns
        self.lines = max((1 + sum(len(groups[i][1]) + 1 for i in col if groups[i][1])
                          for col in columns), default=1)
        if w.manual_zoom:
            for font_ in (self.cell_font, self.title_font):
                font_.configure(size=-round(15 * w.manual_zoom))
        else:
            panel.bind("<Configure>", self.resize)
        w.tables = []
        for j, col in enumerate(columns):
            table = w.tk.Frame(panel, bg=LINE, padx=1, pady=1)
            table.compact = False
            table.grid(row=0, column=j, sticky="new", padx=4, pady=2)
            panel.columnconfigure(j, weight=1, uniform="columns")
            w.tables.append(table)
            headers = (w.t("Prüfpunkt", "Check"), w.t("Soll", "Target"),
                       w.t("Ist", "Actual"), w.t("Was tun", "Action"))
            for k, title in enumerate(headers):
                table.columnconfigure(k, weight=(26, 24, 26, 24)[k], uniform="cells")
                cell = w.tk.Label(table, text=title, font=self.title_font, bg=CARD, fg=TEXT,
                                  width=1, anchor="w", padx=4, pady=1, bd=0)
                cell.grid(row=0, column=k, sticky="nsew")
            index = 1
            for i in col:
                name, rows = groups[i]
                if not rows:
                    continue
                w.tk.Label(table, text=name, font=self.title_font, bg=BG, fg=TEXT, anchor="w",
                           bd=0, padx=5, pady=1).grid(row=index, column=0, columnspan=4, sticky="ew", pady=(1, 0))
                for item in rows:
                    index += 1
                    self.row(table, index, item)
                index += 1

    def resize(self, event):
        self.reflow(event.widget.winfo_width(), event.widget.winfo_height())

    def reflow(self, width, height):
        if not self.columns:
            return
        limit = min(23, max(10, int(width / len(self.columns) / 35)))
        compact = height < self.lines * 16 + 7
        while limit > 9:
            self.probe.configure(size=-limit)
            if (self.probe.metrics("linespace") + (1 if compact else 3)) * self.lines <= height - 7:
                break
            limit -= 1
        for table in self.w.tables:
            if table.compact != compact:
                table.compact = compact
                for cell in table.winfo_children():
                    cell.configure(pady=0 if compact else 1)
        if self.cell_font["size"] != -limit:
            self.cell_font.configure(size=-limit)
            self.title_font.configure(size=-limit)

    def row(self, table, index, item):
        w = self.w
        row, value = item.row, item.value
        status = value.status
        symbol = {"ok": "✓", "error": "✗", "warning": "✗"}.get(status, "○")
        button = item.action not in ("auto", "test")
        text = value.actual or {
            "manual": w.t("Stimmt", "Checked"), "geometry": w.t("Erfassen", "Enter"),
            "number": w.t("Eingeben", "Enter"), "test": w.t("Ausstehend", "Waiting"),
        }.get(item.action, "—")
        action = w.t("So geht’s", "How to") if button else row.help if status != "ok" else ""
        parts = (row.name, value.target or row.target, f"{symbol} {text}", action)
        for k, part in enumerate(parts):
            clickable = button and k in (2, 3)
            color = ERROR if k == 2 and symbol == "✗" else MUTED if k == 2 and symbol == "○" else TEXT
            attrs = dict(text=part, anchor="w", font=self.cell_font, bg=CARD if clickable else BG,
                         fg=color, bd=0, width=1, padx=4, pady=1, highlightthickness=0)
            if clickable:
                callback = self.interact if k == 2 else self.help
                # Windows-Knöpfe fügen selbst bei pady=0 schriftabhängige Abstände ein.
                cell = w.tk.Label(table, **attrs, cursor="hand2", takefocus=True)
                for event in ("<ButtonRelease-1>", "<Return>", "<space>"):
                    cell.bind(event, lambda e, fn=callback: fn(item))
                cell.bind("<FocusIn>", lambda e: e.widget.configure(bg=LINE))
                cell.bind("<FocusOut>", lambda e: e.widget.configure(bg=CARD))
            else:
                cell = w.tk.Label(table, **attrs)
                cell.bind("<Button-1>", lambda e: w.record("info", "   ·   ".join(parts)))
            cell.grid(row=index, column=k, sticky="nsew", padx=(int(k > 0), 0), pady=(1, 0))
            if part:
                cell.bind("<Configure>", lambda e, raw=part: w.fit_text(e.widget, raw, self.cell_font))
