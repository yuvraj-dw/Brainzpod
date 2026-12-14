#!/usr/bin/env python3
"""BrainzPod - single desktop app.

Tabs:
  Download    run ``sync.py song|album`` without touching a console
  Playlists   run the non-interactive Last.fm station commands
  Library     prune the canonical library, archive, and restore
  Settings    edit config.json (unknown keys and secrets preserved)
  Log         shared read-only output from every tab

Only Tkinter/ttk from the standard library is used. Importing this module has
no side effects; ``run_app()`` opens the window.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
SYNC_SCRIPT = PROJECT_DIR / "sync.py"

# ---------------------------------------------------------------------------
# Palette / fonts
# ---------------------------------------------------------------------------
BG = "#1c1e22"
PANEL = "#24272d"
PANEL_HI = "#2d3138"
FIELD_BG = "#1a1c20"
FG = "#d9dbe0"
MUTED = "#98a0ab"
ACCENT = "#58a6ff"
ACCENT_BG = "#1f6feb"
ACCENT_BG_HI = "#2f81f7"
SELECT_BG = "#2f5f9e"
LOG_BG = "#15171a"
BORDER = "#34383f"
OK_COLOR = "#7ee787"
WARN_COLOR = "#e3b341"
ERR_COLOR = "#ff7b72"

UI_FONT = ("Segoe UI", 9)
UI_FONT_H1 = ("Segoe UI", 14, "bold")
UI_FONT_H2 = ("Segoe UI", 10, "bold")
UI_FONT_MINI = ("Segoe UI", 8)
MONO_FONT = ("Consolas", 9)

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")

LOG_MAX_LINES = 6000
LOG_TRIM_LINES = 2000

STATIONS = [
    ("Weekly", "--weekly"),
    ("Mix", "--mix"),
    ("Neighbours", "--neighbours"),
    ("Recommendations", "--recommendations"),
    ("Library rotation", "--library"),
    ("Obsessions", "--obsessions"),
]

PREVIEW_TRACK_LIMIT = 30
MAX_LISTED_LINES = 12


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _fmt_mb(num_bytes):
    try:
        return f"{float(num_bytes) / (1024 * 1024):.1f} MB"
    except (TypeError, ValueError):
        return "0.0 MB"


def _short_json(obj, limit=320):
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        text = repr(obj)
    return text if len(text) <= limit else text[:limit] + " ..."


def _display_arg(arg):
    text = str(arg)
    if " " in text or "\t" in text:
        return f'"{text}"'
    return text


def _read_config_silent():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_config_atomic(data):
    tmp = CONFIG_PATH.with_suffix(CONFIG_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def _parse_bad_words(text):
    words = []
    seen = set()
    for chunk in re.split(r"[,\n]+", text or ""):
        word = chunk.strip()
        if not word:
            continue
        key = word.lower()
        if key in seen:
            continue
        seen.add(key)
        words.append(word)
    return words


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------
def apply_theme(root):
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    root.configure(bg=BG)

    style.configure(".", background=BG, foreground=FG, font=UI_FONT,
                    borderwidth=0)
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=PANEL)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Card.TLabel", background=PANEL, foreground=FG)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("CardMuted.TLabel", background=PANEL, foreground=MUTED)
    style.configure("H1.TLabel", background=BG, foreground=FG, font=UI_FONT_H1)
    style.configure("H2.TLabel", background=BG, foreground=MUTED,
                    font=UI_FONT_H2)
    style.configure("CardTitle.TLabel", background=PANEL, foreground=FG,
                    font=UI_FONT_H2)

    style.configure("TButton", background=PANEL_HI, foreground=FG,
                    padding=(10, 6), borderwidth=1, relief="flat")
    style.map(
        "TButton",
        background=[("disabled", PANEL), ("pressed", "#3a3f47"),
                    ("active", "#383d45")],
        foreground=[("disabled", "#6b7280"), ("active", FG)],
    )
    style.configure("Accent.TButton", background=ACCENT_BG,
                    foreground="#ffffff", padding=(10, 6), borderwidth=1,
                    relief="flat")
    style.map(
        "Accent.TButton",
        background=[("disabled", "#2b4a72"), ("pressed", "#1a5fc9"),
                    ("active", ACCENT_BG_HI)],
        foreground=[("disabled", "#9db4cd"), ("active", "#ffffff")],
    )
    style.configure("Mini.TButton", background=PANEL_HI, foreground=MUTED,
                    padding=(6, 2), borderwidth=1, relief="flat",
                    font=UI_FONT_MINI)
    style.map("Mini.TButton",
              background=[("active", "#383d45"), ("pressed", "#3a3f47")],
              foreground=[("active", FG)])

    style.configure("TCheckbutton", background=BG, foreground=FG)
    style.map("TCheckbutton", background=[("active", BG)],
              foreground=[("disabled", MUTED)])
    style.configure("Card.TCheckbutton", background=PANEL, foreground=FG)
    style.map("Card.TCheckbutton", background=[("active", PANEL)],
              foreground=[("disabled", MUTED)])
    style.configure("Album.TCheckbutton", background=PANEL, foreground=FG,
                    padding=(8, 4, 8, 4))
    style.map(
        "Album.TCheckbutton",
        background=[("active", PANEL_HI), ("selected", PANEL)],
        foreground=[("disabled", MUTED), ("active", "#ffffff")],
    )

    style.configure("TEntry", fieldbackground=FIELD_BG, foreground=FG,
                    insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER,
                    darkcolor=BORDER, padding=(6, 5))
    style.map("TEntry", fieldbackground=[("focus", "#1f2126")],
              bordercolor=[("focus", ACCENT)])
    style.configure("TSpinbox", fieldbackground=FIELD_BG, foreground=FG,
                    insertcolor=FG, arrowcolor=MUTED, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=(6, 4))
    style.map("TSpinbox", fieldbackground=[("focus", "#1f2126")],
              bordercolor=[("focus", ACCENT)])

    style.configure("TSeparator", background=BORDER)
    style.configure("Vertical.TScrollbar", background=PANEL_HI,
                    troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    width=11, arrowsize=11)
    style.map("Vertical.TScrollbar", background=[("active", "#3a3f47")])
    style.configure("Horizontal.TScrollbar", background=PANEL_HI,
                    troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    width=11, arrowsize=11)

    style.configure("TNotebook", background=BG, borderwidth=0,
                    bordercolor=BG, lightcolor=BG, darkcolor=BG,
                    tabmargins=(4, 6, 4, 0))
    style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                    padding=(16, 7), borderwidth=0)
    style.map(
        "TNotebook.Tab",
        background=[("selected", BG), ("active", PANEL_HI)],
        foreground=[("selected", FG), ("active", FG)],
        expand=[("selected", (0, 0, 0, 0))],
    )
    return style


# ---------------------------------------------------------------------------
# Library tab
# ---------------------------------------------------------------------------
class LibraryManagerFrame(ttk.Frame):
    """Album checklist + playlist selection + prune/restore, embedded."""

    CHUNK = 60

    def __init__(self, master, app):
        super().__init__(master, padding=(16, 12))
        self.app = app
        self.core = None
        self.sync = None
        self.load_error = None
        self.lib = {"tracks": {}}
        self.playlists = {}
        self.album_items = []
        self.playlist_items = []
        self.album_rows = []
        self._playlist_files = []
        self._album_generation = 0
        self._create_index = 0
        self._pending_checked = set()
        self._filter_job = None
        self.run_buttons = []

        self.path_var = tk.StringVar(value="Library: (loading)")
        self.summary_var = tk.StringVar(value="Nothing previewed yet.")

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self._build()
        self._bind_wheel()

    # -- construction ---------------------------------------------------
    def _build(self):
        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(header, textvariable=self.path_var,
                  style="Muted.TLabel").pack(side="left")

        body = ttk.Frame(self)
        body.grid(row=1, column=0, sticky="nsew", pady=(8, 8))
        body.columnconfigure(0, weight=3, minsize=470)
        body.columnconfigure(1, weight=2, minsize=330)
        body.rowconfigure(0, weight=1)
        self._build_album_pane(body)
        self._build_action_pane(body)

        strip = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
        strip.grid(row=2, column=0, sticky="ew")
        strip.columnconfigure(0, weight=1)
        summary = ttk.Label(strip, textvariable=self.summary_var,
                            style="Card.TLabel", justify="left")
        summary.grid(row=0, column=0, sticky="w")
        ttk.Button(strip, text="Open Log", style="Mini.TButton",
                   command=self.app.show_log).grid(row=0, column=1,
                                                   sticky="e", padx=(8, 0))
        strip.bind("<Configure>", lambda e: summary.configure(
            wraplength=max(e.width - 130, 320)))

    def _build_album_pane(self, parent):
        pane = ttk.Frame(parent, style="Card.TFrame")
        pane.grid(row=0, column=0, sticky="nsew", padx=(0, 12))

        head = ttk.Frame(pane, style="Card.TFrame")
        head.pack(fill="x", padx=12, pady=(10, 6))
        ttk.Label(head, text="Albums", style="CardTitle.TLabel").pack(
            side="left")
        self.album_count_label = ttk.Label(head, text="0 selected",
                                           style="CardMuted.TLabel")
        self.album_count_label.pack(side="right")

        search_row = ttk.Frame(pane, style="Card.TFrame")
        search_row.pack(fill="x", padx=12, pady=(0, 8))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_change)
        ttk.Entry(search_row, textvariable=self.search_var).pack(
            side="left", fill="x", expand=True)
        ttk.Button(search_row, text="All", style="Mini.TButton",
                   command=lambda: self._set_all_visible(True)).pack(
            side="left", padx=(6, 0))
        ttk.Button(search_row, text="None", style="Mini.TButton",
                   command=lambda: self._set_all_visible(False)).pack(
            side="left", padx=(4, 0))

        list_wrap = ttk.Frame(pane, style="Card.TFrame")
        list_wrap.pack(fill="both", expand=True, padx=(6, 4), pady=(0, 6))
        self.canvas = tk.Canvas(list_wrap, bg=PANEL, highlightthickness=0,
                                bd=0, yscrollincrement=16, takefocus=1)
        album_vsb = ttk.Scrollbar(list_wrap, orient="vertical",
                                  command=self.canvas.yview,
                                  style="Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=album_vsb.set)
        album_vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.album_inner = tk.Frame(self.canvas, bg=PANEL)
        self._album_window = self.canvas.create_window(
            (0, 0), window=self.album_inner, anchor="nw")
        self.album_inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def _build_action_pane(self, parent):
        pane = ttk.Frame(parent, style="Card.TFrame")
        pane.grid(row=0, column=1, sticky="nsew")

        head = ttk.Frame(pane, style="Card.TFrame")
        head.pack(fill="x", padx=12, pady=(10, 2))
        ttk.Label(head, text="Playlists", style="CardTitle.TLabel").pack(
            side="left")
        self.playlist_count_label = ttk.Label(head, text="0 selected",
                                              style="CardMuted.TLabel")
        self.playlist_count_label.pack(side="right")

        ttk.Label(
            pane,
            text="Kept playlists keep every track they reference. "
                 "Ctrl/Shift-click for more than one.",
            style="CardMuted.TLabel", wraplength=330, justify="left",
        ).pack(fill="x", padx=12)

        pl_wrap = ttk.Frame(pane, style="Card.TFrame")
        pl_wrap.pack(fill="x", padx=8, pady=(6, 8))
        self.playlist_list = tk.Listbox(
            pl_wrap, selectmode="extended", height=6, bg=FIELD_BG, fg=FG,
            selectbackground=SELECT_BG, selectforeground="#ffffff",
            activestyle="none", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT, bd=0,
            exportselection=False, font=UI_FONT,
        )
        pl_vsb = ttk.Scrollbar(pl_wrap, orient="vertical",
                               command=self.playlist_list.yview,
                               style="Vertical.TScrollbar")
        self.playlist_list.configure(yscrollcommand=pl_vsb.set)
        pl_vsb.pack(side="right", fill="y")
        self.playlist_list.pack(side="left", fill="both", expand=True)
        self.playlist_list.bind("<<ListboxSelect>>",
                                self._on_playlist_select)

        self.itunes_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            pane, text="Keep iTunes clean (update iTunes after prune)",
            variable=self.itunes_var, style="Card.TCheckbutton",
        ).pack(anchor="w", padx=12, pady=(0, 8))

        btns = ttk.Frame(pane, style="Card.TFrame")
        btns.pack(fill="x", padx=12)
        btns.columnconfigure(0, weight=1)
        btns.columnconfigure(1, weight=1)
        self.btn_refresh = ttk.Button(btns, text="Refresh",
                                      command=self.refresh)
        self.btn_preview = ttk.Button(btns, text="Preview",
                                      command=self.preview)
        self.btn_prune = ttk.Button(btns, text="Prune (archive)",
                                    command=self.prune,
                                    style="Accent.TButton")
        self.btn_restore = ttk.Button(btns, text="Restore archive\u2026",
                                      command=self.restore)
        self.btn_refresh.grid(row=0, column=0, sticky="ew", padx=(0, 4),
                              pady=(0, 6))
        self.btn_preview.grid(row=0, column=1, sticky="ew", padx=(4, 0),
                              pady=(0, 6))
        self.btn_prune.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.btn_restore.grid(row=1, column=1, sticky="ew", padx=(4, 0))
        self.run_buttons = [self.btn_refresh, self.btn_preview, self.btn_prune,
                            self.btn_restore]

        ttk.Label(
            pane,
            text="Preview is a dry run. Prune moves non-kept tracks into "
                 "a timestamped archive and reports to the Log tab.",
            style="CardMuted.TLabel", wraplength=330, justify="left",
        ).pack(fill="x", padx=12, pady=(8, 10))

    def _bind_wheel(self):
        try:
            self.winfo_toplevel().bind_all("<MouseWheel>",
                                           self._on_mousewheel, add="+")
        except tk.TclError:
            pass

    # -- scrolling ------------------------------------------------------
    def _on_inner_configure(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event):
        try:
            self.canvas.itemconfigure(self._album_window, width=event.width)
        except tk.TclError:
            pass

    def _on_mousewheel(self, event):
        if not self.winfo_exists():
            return None
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return None
        if widget is None:
            return None
        path = str(widget)
        inner_path = str(self.album_inner)
        if not (path == inner_path or path.startswith(inner_path + ".")
                or path == str(self.canvas)):
            return None
        try:
            self.canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")
        except tk.TclError:
            return None
        return "break"

    # -- core availability ---------------------------------------------
    def _ensure_core(self):
        if self.core is not None:
            return True
        try:
            import library_manager as core
            import sync
        except Exception as exc:
            self.load_error = exc
            self.path_var.set("Library: unavailable")
            self.summary_var.set(
                f"Library manager unavailable: {type(exc).__name__}: {exc}")
            for button in self.run_buttons:
                try:
                    button.configure(state="disabled")
                except tk.TclError:
                    pass
            self.app.log(f"Library manager unavailable: {exc}", "err")
            return False
        self.core = core
        self.sync = sync
        return True

    # -- catalogs -------------------------------------------------------
    def refresh(self, announce=True):
        if self.app.busy or not self.winfo_exists():
            return
        if not self._ensure_core():
            return
        checked = set(self.get_keep_album_texts())
        selected = set(self.get_selected_playlists())

        try:
            lib, playlists = self.core.load_state()
            album_items = self.core.album_catalog(lib)
            playlist_items = self.core.playlist_catalog(playlists, lib)
        except Exception as exc:
            self.summary_var.set(f"Could not load the library: {exc}")
            self.app._fail("Could not load the library", exc)
            return

        self.lib = lib
        self.playlists = playlists
        self.album_items = album_items
        self.playlist_items = playlist_items
        self.path_var.set(f"Library: {self.sync.MUSIC_DIR}")

        self._rebuild_album_rows(checked)
        self._rebuild_playlists(selected)

        if announce:
            self.app.log(
                f'Loaded {len(album_items)} '
                f'album{"" if len(album_items) == 1 else "s"}, '
                f'{len(playlist_items)} '
                f'playlist{"" if len(playlist_items) == 1 else "s"}, '
                f'{len(lib.get("tracks", {}))} tracks.', "muted")

    def _rebuild_album_rows(self, checked):
        self._album_generation += 1
        for row in self.album_rows:
            try:
                row["widget"].destroy()
            except Exception:
                pass
        self.album_rows = []
        self._create_index = 0
        self._pending_checked = set(checked or ())
        try:
            self.canvas.yview_moveto(0)
        except tk.TclError:
            pass
        self._update_album_count()
        self.after_idle(self._create_album_chunk)

    def _create_album_chunk(self):
        gen = self._album_generation
        if gen != self._album_generation or not self.winfo_exists():
            return

        total = len(self.album_items)
        end = min(self._create_index + self.CHUNK, total)
        query = self.search_var.get().strip().lower()
        new_rows = []

        for item in self.album_items[self._create_index:end]:
            text = self._album_selection(item)
            label = (f'{item["artist"] or "Unknown artist"} '
                     f'\u2014 {item["album"] or "Unknown album"} '
                     f'({item["count"]})')
            var = tk.BooleanVar(value=text in self._pending_checked)
            widget = ttk.Checkbutton(
                self.album_inner, text=label, variable=var,
                style="Album.TCheckbutton", command=self._update_album_count,
            )
            row = {
                "text": text,
                "var": var,
                "visible": False,
                "widget": widget,
                "search": f'{item["artist"]} {item["album"]}'.lower(),
            }
            self.album_rows.append(row)
            new_rows.append(row)

        self._create_index = end
        for row in new_rows:
            if not query or query in row["search"]:
                row["widget"].pack(fill="x")
                row["visible"] = True
        self._update_album_count()

        if end < total:
            try:
                self.after(1, self._create_album_chunk)
            except tk.TclError:
                pass

    def _album_selection(self, item):
        sep = getattr(self.core, "ALBUM_SEP", "|")
        return f'{item["artist"]}{sep}{item["album"]}'

    def _row_matches(self, row, query):
        return not query or query in row["search"]

    def _on_search_change(self, *_args):
        if self._filter_job is not None:
            try:
                self.after_cancel(self._filter_job)
            except tk.TclError:
                pass
        self._filter_job = self.after(120, self._apply_filter)

    def _apply_filter(self):
        self._filter_job = None
        query = self.search_var.get().strip().lower()
        try:
            for row in self.album_rows:
                row["widget"].pack_forget()
                row["visible"] = False
            for row in self.album_rows:
                if self._row_matches(row, query):
                    row["widget"].pack(fill="x")
                    row["visible"] = True
            self.canvas.yview_moveto(0)
        except tk.TclError:
            return
        self._update_album_count()

    def _set_all_visible(self, value):
        query = self.search_var.get().strip().lower()
        for row in self.album_rows:
            if self._row_matches(row, query):
                row["var"].set(bool(value))
        self._update_album_count()

    def _update_album_count(self):
        checked = sum(1 for row in self.album_rows if row["var"].get())
        total = len(self.album_items)
        shown = sum(1 for row in self.album_rows if row["visible"])
        text = f"{checked} selected"
        if shown != total:
            text += f" \u00b7 {shown} shown"
        try:
            self.album_count_label.configure(text=text)
        except tk.TclError:
            pass

    def get_keep_album_texts(self):
        return [row["text"] for row in self.album_rows if row["var"].get()]

    def _rebuild_playlists(self, selected_files):
        try:
            self.playlist_list.delete(0, "end")
        except tk.TclError:
            return
        self._playlist_files = []
        for item in self.playlist_items:
            self.playlist_list.insert(
                "end", f'{item["name"]} ({item["mapped"]}/{item["count"]})')
            self._playlist_files.append(item["filename"])
        first = None
        for index, filename in enumerate(self._playlist_files):
            if filename in selected_files:
                self.playlist_list.selection_set(index)
                if first is None:
                    first = index
        if first is not None:
            self.playlist_list.see(first)
        self._update_playlist_count()

    def _on_playlist_select(self, _event=None):
        self._update_playlist_count()

    def _update_playlist_count(self):
        try:
            count = len(self.playlist_list.curselection())
        except tk.TclError:
            count = 0
        try:
            self.playlist_count_label.configure(text=f"{count} selected")
        except tk.TclError:
            pass

    def get_selected_playlists(self):
        try:
            indexes = self.playlist_list.curselection()
        except tk.TclError:
            return []
        return [self._playlist_files[i] for i in indexes
                if i < len(self._playlist_files)]

    # -- preview --------------------------------------------------------
    def preview(self):
        if self.app.busy or not self._ensure_core():
            return
        albums = self.get_keep_album_texts()
        playlists = self.get_selected_playlists()
        if not albums and not playlists:
            messagebox.showinfo(
                "Nothing selected",
                "Tick at least one album or playlist to keep, then preview "
                "again.", parent=self.winfo_toplevel())
            return

        self.configure(cursor="watch")
        try:
            lib, playlist_state = self.core.load_state()
            plan = self.core.plan_prune(lib, playlist_state, albums, playlists)
        except Exception as exc:
            self.configure(cursor="")
            self.summary_var.set(f"Preview failed: {exc}")
            self.app._fail("Preview failed", exc)
            return
        self.configure(cursor="")

        self._log_plan(plan, playlist_state)
        self.summary_var.set(
            f'Preview: keep {len(plan["kept"])} tracks \u00b7 move '
            f'{len(plan["moved"])} files '
            f'({_fmt_mb(plan["moved_bytes"])}) \u00b7 '
            f'{len(plan["missing"])} missing \u00b7 nothing changed.')
        self.app.log("Preview only \u2014 nothing was written.", "muted")

    def _log_plan(self, plan, playlist_state):
        log = self.app.log
        selected_albums = len(plan["keep_album_texts"])
        log()
        log("LIBRARY PREVIEW \u00b7 nothing has been changed", "head")
        log(f'Kept tracks:       {len(plan["kept"])}')
        log(f'Move to archive:   {len(plan["moved"])} files '
            f'({_fmt_mb(plan["moved_bytes"])})')
        log(f'Missing files:     {len(plan["missing"])}')
        log(f'Matched albums:    {len(plan["matched_albums"])} of '
            f'{selected_albums} selected')
        log(f'Kept playlists:    {len(plan["kept_playlists"])} of '
            f'{len(playlist_state)}')

        if plan["matched_albums"]:
            log("Albums kept:", "muted")
            for line in plan["matched_albums"][:MAX_LISTED_LINES]:
                log(f"  \u2022 {line}")
            extra = len(plan["matched_albums"]) - MAX_LISTED_LINES
            if extra > 0:
                log(f"  \u2026 {extra} more", "muted")
        if plan["kept_playlists"]:
            log("Playlists kept:", "muted")
            for filename in plan["kept_playlists"][:MAX_LISTED_LINES]:
                data = playlist_state.get(filename, {})
                log(f'  \u2022 {data.get("name", filename)} [{filename}]')
            extra = len(plan["kept_playlists"]) - MAX_LISTED_LINES
            if extra > 0:
                log(f"  \u2026 {extra} more", "muted")
        if plan["warnings"]:
            log(f'Warnings ({len(plan["warnings"])}):', "warn")
            for warning in plan["warnings"][:20]:
                log(f"  ! {warning}", "warn")
            extra = len(plan["warnings"]) - 20
            if extra > 0:
                log(f"  \u2026 {extra} more", "muted")
        if plan["moved"]:
            shown = min(len(plan["moved"]), PREVIEW_TRACK_LIMIT)
            log(f"First {shown} of {len(plan['moved'])} tracks to move:",
                "muted")
            for item in plan["moved"][:PREVIEW_TRACK_LIMIT]:
                log(f'  {item["artist"] or "?"} \u2014 '
                    f'{item["title"] or item["path"]}')
            extra = len(plan["moved"]) - PREVIEW_TRACK_LIMIT
            if extra > 0:
                log(f"  \u2026 {extra} more", "muted")
        if plan["missing"]:
            log(f'Missing files ({len(plan["missing"])}):', "warn")
            for item in plan["missing"][:10]:
                log(f'  {item["artist"] or "?"} \u2014 '
                    f'{item["title"] or item["path"]}', "warn")
            extra = len(plan["missing"]) - 10
            if extra > 0:
                log(f"  \u2026 {extra} more", "muted")

    # -- prune ----------------------------------------------------------
    def prune(self):
        if self.app.busy or not self._ensure_core():
            return
        albums = self.get_keep_album_texts()
        playlists = self.get_selected_playlists()
        if not albums and not playlists:
            messagebox.showinfo(
                "Nothing selected",
                "Tick at least one album or playlist to keep before pruning.",
                parent=self.winfo_toplevel())
            return
        itunes = bool(self.itunes_var.get())

        self.configure(cursor="watch")
        try:
            lib, playlist_state = self.core.load_state()
            plan = self.core.plan_prune(lib, playlist_state, albums, playlists)
        except Exception as exc:
            self.configure(cursor="")
            self.summary_var.set(f"Cannot prune: {exc}")
            self.app._fail("Cannot prune", exc)
            return
        self.configure(cursor="")

        retiring = max(len(playlist_state) - len(plan["kept_playlists"]), 0)
        summary_text = (
            f'Keep {len(plan["kept"])} tracks.\n'
            f'Move {len(plan["moved"])} files '
            f'({_fmt_mb(plan["moved_bytes"])}) into a new archive folder.\n'
            f'Mark {len(plan["missing"])} missing file(s) as gone.\n'
            f'Retire {retiring} playlist(s) that are not kept.\n'
            f'iTunes cleanup: {"on" if itunes else "off"}.\n\n'
            "Files are archived, not deleted \u2014 Restore archive can undo "
            "this.\n\nProceed?"
        )
        try:
            proceed = messagebox.askyesno(
                "Prune library", summary_text, parent=self.winfo_toplevel(),
                icon="warning", default="no")
        except tk.TclError:
            return
        if not proceed:
            self.app.log("Prune cancelled.", "muted")
            self.summary_var.set("Prune cancelled.")
            return

        self.app.run_task(
            "Pruning library\u2026",
            lambda: self.core.execute_prune(lib, playlist_state, plan,
                                            itunes=itunes),
            self._after_prune,
        )

    def _after_prune(self, status, payload):
        if status != "ok":
            self.summary_var.set("Prune failed.")
            self.app._fail("Prune failed", payload)
            return
        report = payload or {}
        archive = report.get("archive", "?")
        log = self.app.log
        log()
        log("LIBRARY PRUNE COMPLETE", "head")
        log(f"Archive: {archive}", "ok")
        log(f'Kept {len(report.get("kept", []))} \u00b7 '
            f'Moved {len(report.get("moved", []))} \u00b7 '
            f'Missing {len(report.get("missing", []))}')
        log(f'Kept albums: {len(report.get("keep_albums") or [])} \u00b7 '
            f'Kept playlists: {len(report.get("keep_playlists") or [])}')

        keep_albums = report.get("keep_albums") or []
        if keep_albums:
            for line in keep_albums[:MAX_LISTED_LINES]:
                log(f"  \u2022 {line}")
            if len(keep_albums) > MAX_LISTED_LINES:
                log(f"  \u2026 {len(keep_albums) - MAX_LISTED_LINES} more",
                    "muted")

        warnings = report.get("warnings") or []
        if warnings:
            log(f"Warnings ({len(warnings)}):", "warn")
            for warning in warnings[:20]:
                log(f"  ! {warning}", "warn")
            if len(warnings) > 20:
                log(f"  \u2026 {len(warnings) - 20} more", "muted")

        itunes = report.get("itunes")
        if itunes is None:
            log("iTunes: not touched.", "muted")
        elif isinstance(itunes, dict) and itunes.get("error"):
            log(f'iTunes error: {itunes["error"]}', "warn")
        else:
            log(f"iTunes: {_short_json(itunes)}", "ok")

        self.summary_var.set(
            f'Pruned. Archived {len(report.get("moved", []))} files to '
            f'{archive}. Kept {len(report.get("kept", []))} tracks.')
        self.refresh(announce=False)
        self.app.log("Catalogs refreshed.", "muted")

    # -- restore --------------------------------------------------------
    def restore(self):
        if self.app.busy or not self._ensure_core():
            return
        try:
            path = filedialog.askdirectory(
                parent=self.winfo_toplevel(),
                title="Choose a BrainzPod archive folder",
                initialdir=self.sync.MUSIC_DIR,
                mustexist=True,
            )
        except Exception as exc:
            self.app._fail("Could not open the folder picker", exc)
            return
        if not path:
            return

        itunes = bool(self.itunes_var.get())
        try:
            proceed = messagebox.askyesno(
                "Restore archive",
                f"Restore archived tracks from:\n{path}\n\n"
                "Playlist backups are copied beside the current playlists.\n"
                f'iTunes cleanup: {"on" if itunes else "off"}.\n\nProceed?',
                parent=self.winfo_toplevel(), icon="warning", default="no")
        except tk.TclError:
            return
        if not proceed:
            self.app.log("Restore cancelled.", "muted")
            self.summary_var.set("Restore cancelled.")
            return

        self.app.run_task(
            "Restoring archive\u2026",
            lambda: self.core.restore_archive(path, itunes=itunes),
            self._after_restore,
        )

    def _after_restore(self, status, payload):
        if status != "ok":
            self.summary_var.set("Restore failed.")
            self.app._fail("Restore failed", payload)
            return
        result = payload or {}
        restored = result.get("restored", 0)
        skipped = result.get("skipped", 0)
        log = self.app.log
        log()
        log("LIBRARY RESTORE COMPLETE", "head")
        log(f"Restored {restored} \u00b7 Skipped {skipped}", "ok")
        itunes = result.get("itunes")
        if itunes is None:
            log("iTunes: not touched.", "muted")
        elif isinstance(itunes, dict) and itunes.get("error"):
            log(f'iTunes error: {itunes["error"]}', "warn")
        else:
            log(f"iTunes: {_short_json(itunes)}", "ok")
        self.summary_var.set(
            f"Restored {restored} tracks ({skipped} skipped).")
        self.refresh(announce=False)
        self.app.log("Catalogs refreshed.", "muted")


# ---------------------------------------------------------------------------
# Download tab
# ---------------------------------------------------------------------------
class DownloadTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(16, 14))
        self.app = app
        self.run_buttons = []
        self.song_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.skip_lyrics = tk.BooleanVar(value=False)
        self._build()

    def _build(self):
        ttk.Label(self, text="Download music",
                  style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            self,
            text="Adds a song or album to the BrainzPod library through "
                 "sync.py. Output streams to the Log tab.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))

        card = ttk.Frame(self, style="Card.TFrame", padding=16)
        card.pack(fill="x")
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="Song", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 10))
        song_entry = ttk.Entry(card, textvariable=self.song_var)
        song_entry.grid(row=0, column=1, sticky="ew", padx=(12, 12),
                        pady=(0, 10))
        self.btn_song = ttk.Button(card, text="Download song",
                                   style="Accent.TButton",
                                   command=self.download_song)
        self.btn_song.grid(row=0, column=2, sticky="e", pady=(0, 10))

        ttk.Label(card, text="Album", style="CardTitle.TLabel").grid(
            row=1, column=0, sticky="w")
        album_entry = ttk.Entry(card, textvariable=self.album_var)
        album_entry.grid(row=1, column=1, sticky="ew", padx=(12, 12))
        self.btn_album = ttk.Button(card, text="Download album",
                                    command=self.download_album)
        self.btn_album.grid(row=1, column=2, sticky="e")

        ttk.Checkbutton(
            card, text="Skip lyrics (--no-lyrics)",
            variable=self.skip_lyrics, style="Card.TCheckbutton",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(12, 0))

        ttk.Label(
            self,
            text="Tip: press Enter in an entry to start. Only one command "
                 "runs at a time; use Cancel on the Log tab to stop it.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(12, 0))

        song_entry.bind("<Return>", lambda _e: self.download_song())
        album_entry.bind("<Return>", lambda _e: self.download_album())
        self.run_buttons = [self.btn_song, self.btn_album]

    def download_song(self):
        query = self.song_var.get().strip()
        if not query:
            messagebox.showinfo("Song name needed",
                                "Type a song name first.",
                                parent=self.winfo_toplevel())
            return
        args = ["song", query]
        if self.skip_lyrics.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download song "{query}"')

    def download_album(self):
        query = self.album_var.get().strip()
        if not query:
            messagebox.showinfo("Album name needed",
                                "Type an album name first.",
                                parent=self.winfo_toplevel())
            return
        args = ["album", query]
        if self.skip_lyrics.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download album "{query}"')


# ---------------------------------------------------------------------------
# Playlists tab
# ---------------------------------------------------------------------------
class PlaylistsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(16, 14))
        self.app = app
        self.run_buttons = []
        default_limit = _read_config_silent().get("playlist_limit", 20)
        try:
            default_limit = max(int(default_limit), 1)
        except (TypeError, ValueError):
            default_limit = 20
        self.limit_var = tk.StringVar(value=str(default_limit))
        self.artist_var = tk.StringVar()
        self.skip_lyrics = tk.BooleanVar(value=False)
        self._build()

    def _build(self):
        ttk.Label(self, text="Last.fm playlists",
                  style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            self,
            text="Every button runs one non-interactive sync.py command; "
                 "there are no console menus or prompts.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))

        stations = ttk.Frame(self, style="Card.TFrame", padding=14)
        stations.pack(fill="x")
        stations.columnconfigure(0, weight=1)
        stations.columnconfigure(1, weight=1)
        ttk.Label(stations, text="Stations", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self._station_buttons = []
        for index, (label, flag) in enumerate(STATIONS):
            button = ttk.Button(
                stations, text=label,
                command=lambda f=flag, l=label: self.run_station(f, l))
            button.grid(row=1 + index // 2, column=index % 2, sticky="ew",
                        padx=(0, 6) if index % 2 == 0 else (6, 0),
                        pady=(0, 6))
            self._station_buttons.append(button)

        options = ttk.Frame(self, style="Card.TFrame", padding=14)
        options.pack(fill="x", pady=(10, 0))
        options.columnconfigure(2, weight=1)
        ttk.Label(options, text="Limit", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w")
        self.limit_box = ttk.Spinbox(options, from_=1, to=999, increment=5,
                                     width=6, textvariable=self.limit_var)
        self.limit_box.grid(row=0, column=1, sticky="w", padx=(12, 8))
        ttk.Label(options, text="tracks per playlist",
                  style="CardMuted.TLabel").grid(row=0, column=2,
                                                 sticky="w")
        ttk.Checkbutton(
            options, text="Skip lyrics (--no-lyrics)",
            variable=self.skip_lyrics, style="Card.TCheckbutton",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))

        artist = ttk.Frame(self, style="Card.TFrame", padding=14)
        artist.pack(fill="x", pady=(10, 0))
        artist.columnconfigure(1, weight=1)
        ttk.Label(artist, text="Artist radio",
                  style="CardTitle.TLabel").grid(row=0, column=0, sticky="w",
                                                 columnspan=3, pady=(0, 8))
        ttk.Label(artist, text="Artist", style="CardMuted.TLabel").grid(
            row=1, column=0, sticky="w")
        self.artist_entry = ttk.Entry(artist, textvariable=self.artist_var)
        self.artist_entry.grid(row=1, column=1, sticky="ew", padx=(12, 12))
        self.btn_artist = ttk.Button(artist, text="Artist radio",
                                     command=self.run_artist)
        self.btn_artist.grid(row=1, column=2, sticky="e")

        maintenance = ttk.Frame(self, style="Card.TFrame", padding=14)
        maintenance.pack(fill="x", pady=(10, 0))
        maintenance.columnconfigure(0, weight=1)
        self.btn_refresh_lyrics = ttk.Button(
            maintenance, text="Refresh all lyrics",
            command=self.refresh_all_lyrics)
        self.btn_refresh_lyrics.grid(row=0, column=0, sticky="w")
        ttk.Label(
            maintenance,
            text="Re-fetches synced lyrics for every library track. "
                 "Uses --refresh-all-lyrics.",
            style="CardMuted.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))

        self.artist_entry.bind("<Return>", lambda _e: self.run_artist())
        self.run_buttons = list(self._station_buttons) + [
            self.btn_artist, self.btn_refresh_lyrics]

    def set_limit(self, value):
        self.limit_var.set(str(value))

    def _limit(self):
        text = self.limit_var.get().strip()
        if not text.isdigit():
            raise ValueError("Limit must be a whole number.")
        value = int(text)
        if value < 1:
            raise ValueError("Limit must be at least 1.")
        return value

    def _station_args(self, flag):
        try:
            limit = self._limit()
        except ValueError as exc:
            messagebox.showwarning("Invalid limit", str(exc),
                                   parent=self.winfo_toplevel())
            return None
        args = [flag, "--limit", str(limit)]
        if self.skip_lyrics.get():
            args.append("--no-lyrics")
        return args

    def run_station(self, flag, label):
        args = self._station_args(flag)
        if args is None:
            return
        self.app.run_command(args, f"{label} playlist")

    def run_artist(self):
        artist = self.artist_var.get().strip()
        if not artist:
            messagebox.showinfo("Artist needed",
                                "Type an artist name first.",
                                parent=self.winfo_toplevel())
            return
        try:
            limit = self._limit()
        except ValueError as exc:
            messagebox.showwarning("Invalid limit", str(exc),
                                   parent=self.winfo_toplevel())
            return
        args = ["--artist", artist, "--limit", str(limit)]
        if self.skip_lyrics.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Artist radio "{artist}"')

    def refresh_all_lyrics(self):
        self.app.run_command(["--refresh-all-lyrics"],
                             "Refresh all lyrics")


# ---------------------------------------------------------------------------
# Tools tab
# ---------------------------------------------------------------------------
class ToolsTab(ttk.Frame):
    """Non-interactive sync.py maintenance modes."""

    def __init__(self, master, app):
        super().__init__(master, padding=(16, 14))
        self.app = app
        self.run_buttons = []
        self._build()

    def _build(self):
        ttk.Label(self, text="Tools", style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            self,
            text="Maintenance modes from sync.py. Output streams to the Log "
                 "tab; Cancel there stops Watch folder or any running command.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))

        card = ttk.Frame(self, style="Card.TFrame", padding=16)
        card.pack(fill="x")
        card.columnconfigure(0, weight=1)

        self.btn_import = self._add_action(
            card, 0, "Import to iTunes",
            "Syncs the current library and playlists into iTunes.",
            "Import", self.import_to_itunes, last=False)
        self.btn_migrate = self._add_action(
            card, 3, "Migrate library",
            "Normalises and moves loose album folders into the canonical "
            "Library. Asks for confirmation before it runs.",
            "Migrate\u2026", self.migrate_library, last=False)
        self.btn_migrate_dry = self._add_action(
            card, 6, "Migrate (dry run)",
            "Reports what migration would move without changing or deleting "
            "anything.",
            "Dry run", self.migrate_dry_run, last=False)
        self.btn_watch = self._add_action(
            card, 9, "Watch folder",
            "Polls the music folder for new files and imports them. Runs "
            "until you press Cancel on the Log tab.",
            "Start watching", self.watch_folder, last=True)

        ttk.Label(
            self,
            text="Migrate (dry run) is safe to use any time. Import to iTunes "
                 "and Migrate write to the library and iTunes.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(12, 0))

        self.run_buttons = [self.btn_import, self.btn_migrate,
                            self.btn_migrate_dry, self.btn_watch]

    def _add_action(self, card, row, title, description, button_text, command,
                    last=False):
        ttk.Label(card, text=title, style="CardTitle.TLabel").grid(
            row=row, column=0, sticky="w")
        button = ttk.Button(card, text=button_text, command=command)
        button.grid(row=row, column=1, rowspan=2, sticky="e",
                    padx=(16, 0), pady=(0, 4))
        ttk.Label(card, text=description, style="CardMuted.TLabel",
                  wraplength=640, justify="left").grid(
            row=row + 1, column=0, sticky="w", pady=(2, 10 if last else 4))
        if not last:
            ttk.Separator(card, orient="horizontal").grid(
                row=row + 2, column=0, columnspan=2, sticky="ew",
                pady=(0, 10))
        return button

    def import_to_itunes(self):
        self.app.run_command(["import"], "Import to iTunes")

    def migrate_library(self):
        try:
            proceed = messagebox.askyesno(
                "Migrate library",
                "Normalise and move loose album folders into the canonical "
                "Library, then update the manifest and iTunes.\n\n"
                "Run Migrate (dry run) first if you want a preview.\n\n"
                "Proceed?",
                parent=self.winfo_toplevel(), icon="warning", default="no")
        except tk.TclError:
            return
        if not proceed:
            self.app.log("Migrate cancelled.", "muted")
            return
        self.app.run_command(["migrate"], "Migrate library")

    def migrate_dry_run(self):
        self.app.run_command(["migrate", "--dry-run"],
                             "Migrate library (dry run)")

    def watch_folder(self):
        self.app.run_command(["watch"], "Watch music folder")


# ---------------------------------------------------------------------------
# Settings tab
# ---------------------------------------------------------------------------
class SettingsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(16, 14))
        self.app = app
        self.run_buttons = []
        self.music_dir_var = tk.StringVar()
        self.limit_var = tk.StringVar(value="20")
        self.embed_var = tk.BooleanVar(value=True)
        self.verify_var = tk.BooleanVar(value=True)
        self.explicit_var = tk.BooleanVar(value=True)
        self.itunes_var = tk.BooleanVar(value=True)
        self.lastfm_var = tk.StringVar()
        self.listenbrainz_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Load settings to begin.")
        self._build()
        self.reload()

    def _build(self):
        ttk.Label(self, text="Settings", style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            self,
            text="Edits config.json in place. Unknown keys and secrets are "
                 "preserved and never displayed here.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))

        columns = ttk.Frame(self)
        columns.pack(fill="both", expand=True)
        columns.columnconfigure(0, weight=3, minsize=420)
        columns.columnconfigure(1, weight=2, minsize=340)
        columns.rowconfigure(0, weight=1)
        self._build_library_card(columns)
        self._build_filters_card(columns)

        footer = ttk.Frame(self)
        footer.pack(fill="x", pady=(10, 0))
        footer.columnconfigure(2, weight=1)
        self.btn_save = ttk.Button(footer, text="Save settings",
                                   style="Accent.TButton",
                                   command=self.save)
        self.btn_save.grid(row=0, column=0, sticky="w")
        ttk.Button(footer, text="Reload", command=self.reload).grid(
            row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(footer, textvariable=self.status_var,
                  style="Muted.TLabel").grid(row=0, column=2, sticky="e")
        self.run_buttons = [self.btn_save]

    def _build_library_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=14)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        card.columnconfigure(0, weight=1)

        ttk.Label(card, text="Library", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        ttk.Label(card, text="Music folder", style="CardMuted.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w")
        entry = ttk.Entry(card, textvariable=self.music_dir_var)
        entry.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(card, text="Browse\u2026", style="Mini.TButton",
                   command=self.browse_music_dir).grid(
            row=2, column=1, sticky="e", padx=(8, 0), pady=(4, 0))
        ttk.Button(card, text="Open folder", style="Mini.TButton",
                   command=self.open_library).grid(
            row=2, column=2, sticky="e", padx=(6, 0), pady=(4, 0))

        limit_row = ttk.Frame(card, style="Card.TFrame")
        limit_row.grid(row=3, column=0, columnspan=3, sticky="w",
                       pady=(12, 0))
        ttk.Label(limit_row, text="Playlist limit",
                  style="CardMuted.TLabel").pack(side="left")
        ttk.Spinbox(limit_row, from_=1, to=999, increment=5, width=6,
                    textvariable=self.limit_var).pack(side="left",
                                                      padx=(10, 0))

        ttk.Separator(card, orient="horizontal").grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=12)

        self._toggle(card, 5, "Embed lyrics (embed_lyrics)", self.embed_var)
        self._toggle(card, 6, "Verify downloads (verify_downloads)",
                     self.verify_var)
        self._toggle(card, 7, "Prefer explicit (prefer_explicit)",
                     self.explicit_var)
        self._toggle(card, 8, "Import into iTunes (auto_import_itunes)",
                     self.itunes_var)

        ttk.Label(
            card,
            text="Changes apply to the next command immediately. The Library "
                 "tab loads the music folder at startup, so restart after "
                 "changing it.",
            style="CardMuted.TLabel", wraplength=420, justify="left",
        ).grid(row=9, column=0, columnspan=3, sticky="w", pady=(12, 0))

    def _toggle(self, parent, row, text, variable):
        ttk.Checkbutton(parent, text=text, variable=variable,
                        style="Card.TCheckbutton").grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _build_filters_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=14)
        card.grid(row=0, column=1, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(6, weight=1)

        ttk.Label(card, text="Accounts & filters",
                  style="CardTitle.TLabel").grid(row=0, column=0, sticky="w",
                                                 pady=(0, 10))
        ttk.Label(card, text="Last.fm user",
                  style="CardMuted.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Entry(card, textvariable=self.lastfm_var).grid(
            row=2, column=0, sticky="ew", pady=(4, 8))
        ttk.Label(card, text="ListenBrainz user",
                  style="CardMuted.TLabel").grid(row=3, column=0, sticky="w")
        ttk.Entry(card, textvariable=self.listenbrainz_var).grid(
            row=4, column=0, sticky="ew", pady=(4, 8))

        ttk.Label(
            card, text="Blocked words (bad_words)",
            style="CardMuted.TLabel").grid(row=5, column=0, sticky="nw",
                                           pady=(4, 0))
        words_wrap = tk.Frame(card, bg=FIELD_BG, highlightthickness=1,
                              highlightbackground=BORDER,
                              highlightcolor=BORDER)
        words_wrap.grid(row=6, column=0, sticky="nsew", pady=(4, 0))
        card.rowconfigure(6, weight=1)
        self.words_text = tk.Text(
            words_wrap, height=7, width=20, wrap="word", bg=FIELD_BG,
            fg=FG, insertbackground=FG, relief="flat", bd=0, padx=8, pady=6,
            font=UI_FONT, selectbackground=SELECT_BG,
            selectforeground="#ffffff",
        )
        words_vsb = ttk.Scrollbar(words_wrap, orient="vertical",
                                  command=self.words_text.yview,
                                  style="Vertical.TScrollbar")
        self.words_text.configure(yscrollcommand=words_vsb.set)
        words_vsb.pack(side="right", fill="y")
        self.words_text.pack(side="left", fill="both", expand=True)

        ttk.Label(
            card,
            text="One per line or comma separated. Built-in filters always "
                 "apply on top.",
            style="CardMuted.TLabel", wraplength=320, justify="left",
        ).grid(row=7, column=0, sticky="w", pady=(6, 0))

    # -- config access ---------------------------------------------------
    def _read_config(self, report):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        except Exception as exc:
            if report:
                self.app._fail("config.json could not be read", exc)
            else:
                self.status_var.set(
                    "config.json could not be read; fix it before saving.")
            return None
        if not isinstance(data, dict):
            message = "config.json must contain a JSON object."
            if report:
                messagebox.showerror("Invalid config.json", message,
                                     parent=self.winfo_toplevel())
            else:
                self.status_var.set(message)
            return None
        return data

    def reload(self):
        data = self._read_config(report=False)
        if data is None:
            return
        self.music_dir_var.set(str(data.get("music_dir", "./Music")))
        try:
            limit = int(data.get("playlist_limit", 20))
        except (TypeError, ValueError):
            limit = 20
        self.limit_var.set(str(max(limit, 1)))
        self.embed_var.set(bool(data.get("embed_lyrics", True)))
        self.verify_var.set(bool(data.get("verify_downloads", True)))
        self.explicit_var.set(bool(data.get("prefer_explicit", True)))
        self.itunes_var.set(bool(data.get("auto_import_itunes", True)))
        self.lastfm_var.set(str(data.get("lastfm_user") or ""))
        self.listenbrainz_var.set(str(data.get("listenbrainz_user") or ""))

        words = data.get("bad_words") or []
        if isinstance(words, list):
            text = "\n".join(str(word) for word in words)
        else:
            text = str(words)
        try:
            self.words_text.delete("1.0", "end")
            self.words_text.insert("1.0", text)
        except tk.TclError:
            pass
        self.status_var.set("Loaded current settings.")

    def save(self):
        data = self._read_config(report=True)
        if data is None:
            return

        music_dir = self.music_dir_var.get().strip()
        if not music_dir:
            messagebox.showwarning("Music folder",
                                   "Music folder cannot be empty.",
                                   parent=self.winfo_toplevel())
            return
        limit_text = self.limit_var.get().strip()
        if not limit_text.isdigit() or int(limit_text) < 1:
            messagebox.showwarning("Playlist limit",
                                   "Playlist limit must be a whole number "
                                   "of at least 1.",
                                   parent=self.winfo_toplevel())
            return
        limit = int(limit_text)

        try:
            words = self.words_text.get("1.0", "end")
        except tk.TclError:
            words = ""

        data["music_dir"] = music_dir
        data["playlist_limit"] = limit
        data["embed_lyrics"] = bool(self.embed_var.get())
        data["verify_downloads"] = bool(self.verify_var.get())
        data["prefer_explicit"] = bool(self.explicit_var.get())
        data["auto_import_itunes"] = bool(self.itunes_var.get())
        data["lastfm_user"] = self.lastfm_var.get().strip()
        data["listenbrainz_user"] = self.listenbrainz_var.get().strip()
        data["bad_words"] = _parse_bad_words(words)

        try:
            _write_config_atomic(data)
        except Exception as exc:
            self.app._fail("Could not save config.json", exc)
            return

        self.app.log("Settings saved to config.json.", "ok")
        self.app.log("Secrets and unrecognised keys were left untouched.",
                     "muted")
        self.status_var.set("Saved config.json.")
        self.app.playlists_tab.set_limit(limit)

    # -- folder actions --------------------------------------------------
    def _resolved_music_dir(self):
        data = self._read_config(report=False) or {}
        path = Path(str(data.get("music_dir") or "./Music"))
        if not path.is_absolute():
            path = (PROJECT_DIR / path).resolve()
        return path

    def browse_music_dir(self):
        try:
            current = self._resolved_music_dir()
            start = current if current.is_dir() else PROJECT_DIR
            chosen = filedialog.askdirectory(
                parent=self.winfo_toplevel(), title="Choose music folder",
                initialdir=str(start), mustexist=True)
        except Exception as exc:
            self.app._fail("Could not open the folder picker", exc)
            return
        if chosen:
            self.music_dir_var.set(chosen)

    def open_library(self):
        path = self._resolved_music_dir()
        if not path.is_dir():
            messagebox.showwarning(
                "Folder not found",
                f"{path}\n\nThe music folder does not exist yet.",
                parent=self.winfo_toplevel())
            return
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            messagebox.showinfo("Not available",
                                "Opening folders is Windows-only.",
                                parent=self.winfo_toplevel())
            return
        try:
            startfile(str(path))
        except Exception as exc:
            self.app._fail("Could not open the music folder", exc)


# ---------------------------------------------------------------------------
# Log tab
# ---------------------------------------------------------------------------
class LogTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(16, 14))
        self.app = app
        self._build()

    def _build(self):
        head = ttk.Frame(self)
        head.pack(fill="x")
        ttk.Label(head, text="Activity log", style="H1.TLabel").pack(
            side="left")
        self.app.cancel_button = ttk.Button(
            head, text="Cancel", command=self.app.cancel_command,
            state="disabled")
        self.app.cancel_button.pack(side="right")
        ttk.Button(head, text="Clear", style="Mini.TButton",
                   command=self.app.clear_log).pack(side="right",
                                                    padx=(0, 6))

        ttk.Label(
            self,
            text="Commands and library actions write here. Only one command "
                 "runs at a time.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 10))

        wrap = tk.Frame(self, bg=LOG_BG, highlightthickness=1,
                        highlightbackground=BORDER, highlightcolor=BORDER)
        wrap.pack(fill="both", expand=True)
        self.app.log_text = tk.Text(
            wrap, wrap="word", bg=LOG_BG, fg=FG, insertbackground=FG,
            relief="flat", bd=0, padx=10, pady=8, font=MONO_FONT,
            state="disabled", cursor="arrow", selectbackground=SELECT_BG,
            selectforeground="#ffffff",
        )
        vsb = ttk.Scrollbar(wrap, orient="vertical",
                            command=self.app.log_text.yview,
                            style="Vertical.TScrollbar")
        self.app.log_text.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.app.log_text.pack(side="left", fill="both", expand=True)

        self.app.log_text.tag_configure("head", foreground=ACCENT,
                                        font=("Consolas", 9, "bold"))
        self.app.log_text.tag_configure("ok", foreground=OK_COLOR)
        self.app.log_text.tag_configure("warn", foreground=WARN_COLOR)
        self.app.log_text.tag_configure("err", foreground=ERR_COLOR)
        self.app.log_text.tag_configure("muted", foreground=MUTED)


# ---------------------------------------------------------------------------
# Application shell
# ---------------------------------------------------------------------------
class BrainzPodApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("BrainzPod")
        self.minsize(980, 640)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.report_callback_exception = self._on_tk_error

        self.busy = False
        self._closing = False
        self._proc = None
        self._proc_queue = None
        self._proc_blank = False
        self._task_queue = None
        self._log_line_count = 0
        self.run_buttons = []
        self.status_var = tk.StringVar(value="Ready")

        apply_theme(self)
        self._center(1040, 720)
        self._build()

        self.run_buttons = []
        for tab in (self.download_tab, self.playlists_tab, self.library,
                    self.tools_tab, self.settings_tab):
            self.run_buttons.extend(getattr(tab, "run_buttons", []))
        self.cancel_button.configure(state="disabled")

        self.after(120, self.library.refresh)
        self.log("BrainzPod ready.", "muted")

    # -- construction ----------------------------------------------------
    def _center(self, width, height):
        try:
            self.update_idletasks()
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
            x = max((screen_w - width) // 2, 0)
            y = max((screen_h - height) // 2 - 20, 0)
            self.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _build(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(10, 4))

        self.download_tab = DownloadTab(self.notebook, self)
        self.playlists_tab = PlaylistsTab(self.notebook, self)
        self.library = LibraryManagerFrame(self.notebook, self)
        self.tools_tab = ToolsTab(self.notebook, self)
        self.settings_tab = SettingsTab(self.notebook, self)
        self.log_tab = LogTab(self.notebook, self)

        self.notebook.add(self.download_tab, text="  Download  ")
        self.notebook.add(self.playlists_tab, text="  Playlists  ")
        self.notebook.add(self.library, text="  Library  ")
        self.notebook.add(self.tools_tab, text="  Tools  ")
        self.notebook.add(self.settings_tab, text="  Settings  ")
        self.notebook.add(self.log_tab, text="  Log  ")

        status = ttk.Frame(self, padding=(14, 4, 14, 8))
        status.pack(side="bottom", fill="x")
        ttk.Label(status, textvariable=self.status_var,
                  style="Muted.TLabel").pack(side="left")
        ttk.Label(status, text=f"{PROJECT_DIR}", style="Muted.TLabel").pack(
            side="right")

    # -- logging ---------------------------------------------------------
    def log(self, text="", tag=None):
        if not hasattr(self, "log_text"):
            return
        try:
            at_bottom = self.log_text.yview()[1] > 0.995
            self.log_text.configure(state="normal")
            if self._log_line_count > LOG_MAX_LINES:
                self.log_text.delete("1.0", f"{LOG_TRIM_LINES}.0")
                self._log_line_count = max(
                    self._log_line_count - LOG_TRIM_LINES + 1, 0)
            if text:
                self.log_text.insert("end", text + "\n", tag or ())
                self._log_line_count += text.count("\n") + 1
            else:
                self.log_text.insert("end", "\n", tag or ())
                self._log_line_count += 1
            self.log_text.configure(state="disabled")
            if at_bottom:
                self.log_text.yview_moveto(1.0)
        except tk.TclError:
            pass

    def clear_log(self):
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
            self._log_line_count = 0
        except (AttributeError, tk.TclError):
            pass

    def show_log(self):
        try:
            self.notebook.select(self.log_tab)
        except tk.TclError:
            pass

    # -- errors ----------------------------------------------------------
    def _fail(self, title, exc):
        if isinstance(exc, str):
            message = exc
        else:
            message = (f"{type(exc).__name__}: {exc}" if str(exc)
                       else type(exc).__name__)
        self.log(f"{title}: {message}", "err")
        if isinstance(exc, Exception) and not isinstance(exc, ValueError):
            tb = "".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__)).rstrip()
            if tb:
                self.log(tb, "muted")
        try:
            if isinstance(exc, ValueError):
                messagebox.showwarning(title, message, parent=self)
            else:
                messagebox.showerror(title, message, parent=self)
        except tk.TclError:
            pass

    def _on_tk_error(self, _exc_type, exc, _tb):
        self._fail("Unexpected error", exc)

    # -- busy state ------------------------------------------------------
    def _set_busy(self, busy, label=""):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for button in self.run_buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass
        if hasattr(self, "cancel_button"):
            cancel_state = "normal" if (busy and self._proc is not None) \
                else "disabled"
            try:
                self.cancel_button.configure(state=cancel_state)
            except tk.TclError:
                pass
        self.status_var.set(label if busy else "Ready")

    # -- subprocess runner ----------------------------------------------
    def run_command(self, args, label):
        if self.busy or self._closing:
            return
        if not SYNC_SCRIPT.is_file():
            self._fail("sync.py not found", f"Missing {SYNC_SCRIPT}")
            return

        argv = [sys.executable, str(SYNC_SCRIPT)] + [str(a) for a in args]
        display = " ".join(_display_arg(arg) for arg in args)
        self.log()
        self.log(f"{time.strftime('%H:%M:%S')} $ sync.py {display}", "head")
        self.log(label, "muted")

        kwargs = dict(
            cwd=str(PROJECT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags

        try:
            proc = subprocess.Popen(argv, **kwargs)
        except Exception as exc:
            self._fail("Could not start sync.py", exc)
            return

        self._proc = proc
        self._proc_queue = queue.Queue()
        self._proc_blank = False
        self._set_busy(True, f"Running: {label}")
        self.show_log()
        threading.Thread(target=self._read_process,
                         args=(proc, self._proc_queue), daemon=True).start()
        self.after(80, self._poll_process)

    def _read_process(self, proc, q):
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    q.put(("line", line))
        except Exception as exc:
            q.put(("line", f"[gui] read error: {exc}\n"))
        finally:
            try:
                code = proc.wait()
            except Exception:
                code = -1
            q.put(("done", code))

    def _poll_process(self):
        if self._closing or self._proc_queue is None:
            return
        q = self._proc_queue
        code = None
        finished = False
        while True:
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                text = ANSI_RE.sub("", str(payload)).replace("\r", "").rstrip()
                if not text:
                    if self._proc_blank:
                        continue
                    self._proc_blank = True
                else:
                    self._proc_blank = False
                self.log(text)
            else:
                code = payload
                finished = True

        if not finished:
            try:
                self.after(80, self._poll_process)
            except tk.TclError:
                pass
            return

        self._proc = None
        self._proc_queue = None
        self._set_busy(False)
        if code == 0:
            self.log(f"{time.strftime('%H:%M:%S')} Finished (exit code 0).",
                     "ok")
        else:
            self.log(f"{time.strftime('%H:%M:%S')} Finished with exit code "
                     f"{code}.", "err")
        try:
            self.library.refresh(announce=False)
        except Exception as exc:
            self.log(f"Library refresh failed: {exc}", "warn")

    def cancel_command(self):
        proc = self._proc
        if proc is None:
            return
        self.log("Cancelling command\u2026", "warn")
        try:
            proc.terminate()
        except Exception as exc:
            self.log(f"Could not cancel: {exc}", "err")

    # -- background task runner (library work) ---------------------------
    def run_task(self, label, func, on_done):
        if self.busy or self._closing:
            return False
        self._task_queue = queue.Queue()
        self._set_busy(True, label)

        def worker():
            try:
                self._task_queue.put(("ok", func()))
            except Exception as exc:
                self._task_queue.put(("err", exc))

        threading.Thread(target=worker, daemon=True).start()
        try:
            self.after(100, lambda: self._poll_task(on_done))
        except tk.TclError:
            self.busy = False
            self._set_busy(False)
            return False
        return True

    def _poll_task(self, on_done):
        if self._closing or self._task_queue is None:
            return
        try:
            status, payload = self._task_queue.get_nowait()
        except queue.Empty:
            try:
                self.after(100, lambda: self._poll_task(on_done))
            except tk.TclError:
                pass
            return
        except Exception:
            status, payload = "err", "Unknown task failure"
        self._task_queue = None
        self._set_busy(False)
        try:
            on_done(status, payload)
        except Exception as exc:
            self._fail("The operation finished, but the result could not be "
                       "shown", exc)

    # -- close -----------------------------------------------------------
    def _on_close(self):
        if self._proc is not None:
            try:
                proceed = messagebox.askyesno(
                    "Command running",
                    "A sync.py command is still running. Cancel it and quit?",
                    parent=self)
            except tk.TclError:
                proceed = True
            if not proceed:
                return
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None
        elif self.busy:
            try:
                messagebox.showinfo(
                    "Busy",
                    "A library operation is still running. Wait for it to "
                    "finish before closing.", parent=self)
            except tk.TclError:
                pass
            return
        self._closing = True
        try:
            self.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run_app():
    app = BrainzPodApp()
    app.mainloop()


if __name__ == "__main__":
    run_app()
