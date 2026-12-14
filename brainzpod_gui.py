#!/usr/bin/env python3
"""BrainzPod - one Apple-styled desktop app for the whole toolchain.

Pages:
  Download    a song or an album
  Playlists   several Last.fm stations at once, or playlist links from
              YouTube / Spotify / Apple Music / JioSaavn / Last.fm
  Library     keep albums and playlists, permanently delete the rest
  Tools       iTunes import, migrate, dry run, watch folder
  Settings    config.json (unknown keys and secrets preserved)
  Activity    live, colourised output from every command

Only Tkinter/ttk from the standard library is used. Importing this module has
no side effects; ``run_app()`` opens the window.
"""

from __future__ import annotations

import ctypes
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
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox
from tkinter import ttk

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
SYNC_SCRIPT = PROJECT_DIR / "sync.py"

APP_NAME = "BrainzPod"
APP_TAGLINE = "Music library"
APP_VERSION = "1.0"

# ---------------------------------------------------------------------------
# Theme tokens
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    sidebar: str
    card: str
    card_alt: str
    field: str
    field_border: str
    border: str
    text: str
    text2: str
    text3: str
    sep: str
    accent: str
    accent_text: str
    accent_soft: str
    accent_hover: str
    accent_pressed: str
    on_accent: str
    green: str
    orange: str
    red: str
    red_soft: str
    log_bg: str
    log_text: str
    button: str
    button_hover: str
    button_pressed: str


LIGHT = Theme(
    name="light",
    bg="#F5F5F7",
    sidebar="#ECECEE",
    card="#FFFFFF",
    card_alt="#F5F5F7",
    field="#FFFFFF",
    field_border="#D2D2D7",
    border="#E3E3E6",
    text="#1D1D1F",
    text2="#6E6E73",
    text3="#8E8E93",
    sep="#E5E5EA",
    accent="#0071E3",
    accent_text="#0066CC",
    accent_soft="#E8F1FD",
    accent_hover="#0077ED",
    accent_pressed="#0062C4",
    on_accent="#FFFFFF",
    green="#248A3D",
    orange="#B25000",
    red="#D70015",
    red_soft="#FDECEC",
    log_bg="#1C1C1E",
    log_text="#E5E5E7",
    button="#FFFFFF",
    button_hover="#F2F2F4",
    button_pressed="#E8E8EA",
)

DARK = Theme(
    name="dark",
    bg="#1C1C1E",
    sidebar="#232325",
    card="#2C2C2E",
    card_alt="#242426",
    field="#1C1C1E",
    field_border="#3A3A3C",
    border="#3A3A3C",
    text="#F5F5F7",
    text2="#A1A1A6",
    text3="#8E8E93",
    sep="#38383A",
    accent="#0A84FF",
    accent_text="#409CFF",
    accent_soft="#12304F",
    accent_hover="#2494FF",
    accent_pressed="#0070D8",
    on_accent="#FFFFFF",
    green="#30D158",
    orange="#FF9F0A",
    red="#FF8A80",
    red_soft="#3A1D1C",
    log_bg="#111113",
    log_text="#E5E5E7",
    button="#3A3A3C",
    button_hover="#444446",
    button_pressed="#333335",
)

STATIONS = [
    ("weekly", "Weekly Chart", "Your week's top tracks", "--weekly"),
    ("mix", "Mix", "Favourites plus new finds", "--mix"),
    ("neighbours", "Neighbours", "Similar listeners' tracks", "--neighbours"),
    ("recommendations", "Recommendations", "Personalised picks", "--recommendations"),
    ("library", "Library Rotation", "From your Last.fm library", "--library"),
    ("obsessions", "Obsessions", "Tracks you marked as obsessions", "--obsessions"),
]

SUPPORTED_HOSTS = (
    "youtube.com",
    "youtu.be",
    "spotify.com",
    "music.apple.com",
    "apple.com",
    "jiosaavn.com",
    "last.fm",
)

FALLBACK_ICONS = {
    "download": "↓",
    "playlists": "♫",
    "library": "▤",
    "tools": "⚒",
    "settings": "⚙",
    "log": "≡",
}

LOG_MAX_LINES = 4000
LOG_TRIM_LINES = 1200
MAX_LISTED = 12

# ---------------------------------------------------------------------------
# ANSI parsing (Rich writes real ANSI when FORCE_COLOR is set)
# ---------------------------------------------------------------------------
ESC_RE = re.compile(
    r"\x1b\[([0-9;]*)m"                       # SGR
    r"|\x1b\[[0-?]*[ -/]*[@-~]"               # other CSI
    r"|\x1b\][^\x07]*(?:\x07|\x1b\\)"         # OSC
    r"|\x1b[@-_]"                             # single-char escapes
)

ANSI_BASE = [
    "#6E6E73", "#FF453A", "#30D158", "#FFD60A",
    "#0A84FF", "#BF5AF2", "#64D2FF", "#F2F2F7",
]
ANSI_BRIGHT = [
    "#8E8E93", "#FF6961", "#32D74B", "#FFE066",
    "#64A8FF", "#DA8FFF", "#8BE9FD", "#FFFFFF",
]


def _xterm_palette():
    palette = list(ANSI_BASE) + list(ANSI_BRIGHT)
    steps = [0, 95, 135, 175, 215, 255]
    for r in steps:
        for g in steps:
            for b in steps:
                palette.append(f"#{r:02X}{g:02X}{b:02X}")
    for index in range(24):
        level = 8 + index * 10
        palette.append(f"#{level:02X}{level:02X}{level:02X}")
    return palette


XTERM = _xterm_palette()


def _blank_state():
    return {"fg": None, "bg": None, "bold": False, "dim": False,
            "italic": False, "underline": False}


def _apply_sgr(state, params):
    try:
        codes = [int(part) if part else 0 for part in params.replace(":", ";").split(";")]
    except ValueError:
        return
    index = 0
    while index < len(codes):
        code = codes[index]
        if code == 0:
            state.update(_blank_state())
        elif code == 1:
            state["bold"] = True
        elif code == 2:
            state["dim"] = True
        elif code == 3:
            state["italic"] = True
        elif code == 4:
            state["underline"] = True
        elif code == 22:
            state["bold"] = False
            state["dim"] = False
        elif code == 23:
            state["italic"] = False
        elif code == 24:
            state["underline"] = False
        elif 30 <= code <= 37:
            state["fg"] = ANSI_BASE[code - 30]
        elif code == 39:
            state["fg"] = None
        elif 40 <= code <= 47:
            state["bg"] = ANSI_BASE[code - 40]
        elif code == 49:
            state["bg"] = None
        elif 90 <= code <= 97:
            state["fg"] = ANSI_BRIGHT[code - 90]
        elif 100 <= code <= 107:
            state["bg"] = ANSI_BRIGHT[code - 100]
        elif code in (38, 48) and index + 2 < len(codes):
            target = "fg" if code == 38 else "bg"
            mode = codes[index + 1]
            if mode == 5 and index + 2 < len(codes):
                value = codes[index + 2]
                if 0 <= value < len(XTERM):
                    state[target] = XTERM[value]
                index += 2
            elif mode == 2 and index + 4 < len(codes):
                r, g, b = codes[index + 2], codes[index + 3], codes[index + 4]
                state[target] = f"#{max(0, min(r, 255)):02X}{max(0, min(g, 255)):02X}{max(0, min(b, 255)):02X}"
                index += 4
        index += 1


def parse_ansi(text):
    """Split text into ``(segment, style)`` pairs, applying SGR codes."""
    segments = []
    state = _blank_state()
    pos = 0
    for match in ESC_RE.finditer(text):
        if match.start() > pos:
            segments.append((text[pos:match.start()], dict(state)))
        if match.group(1) is not None:
            _apply_sgr(state, match.group(1))
        pos = match.end()
    if pos < len(text):
        segments.append((text[pos:], dict(state)))
    return segments


def heuristic_tag(line):
    """Fallback colouring for lines that arrive without ANSI codes."""
    low = line.lower()
    if re.match(r"\s*(✓|✔|finished|success)", low):
        return "ok"
    if re.search(r"error|failed|traceback|exception|✗|danger", low):
        return "err"
    if re.search(r"warning|warn|skipped|could not|no tracks|not found", low):
        return "warn"
    if re.match(r"\s*\[\d+/\d+\]", line):
        return "accent"
    if re.match(r"\s*(syncing|downloading|fetching|searching|tracks found)", low):
        return "head"
    return None


# ---------------------------------------------------------------------------
# Fonts and small helpers
# ---------------------------------------------------------------------------
def _first_family(root, candidates, fallback):
    available = set(tkfont.families(root))
    for name in candidates:
        if name in available:
            return name
    return fallback


def build_fonts(root):
    body = _first_family(
        root, ("Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Arial"), "Arial")
    display = _first_family(
        root, ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue"),
        body)
    mono = _first_family(root, ("Cascadia Mono", "Consolas", "Courier New"), "Courier New")
    icons = _first_family(root, ("Segoe Fluent Icons", "Segoe MDL2 Assets", "Segoe UI Symbol"),
                          "Segoe UI Symbol")

    def make(family, size, weight="normal", slant="roman"):
        return tkfont.Font(root=root, family=family, size=size, weight=weight, slant=slant)

    return {
        "icon_pua": icons in ("Segoe Fluent Icons", "Segoe MDL2 Assets"),
        "display": make(display, 24, "bold"),
        "title": make(display, 17, "bold"),
        "section": make(body, 13, "bold"),
        "nav": make(body, 12),
        "body": make(body, 12),
        "body_bold": make(body, 12, "bold"),
        "caption": make(body, 10),
        "caption_bold": make(body, 10, "bold"),
        "logo": make(display, 16, "bold"),
        "icon": make(icons, 13),
        "icon_small": make(icons, 11),
        "mono": make(mono, 10),
        "mono_bold": make(mono, 10, "bold"),
        "mono_italic": make(mono, 10, slant="italic"),
        "mono_bold_italic": make(mono, 10, "bold", "italic"),
    }


def detect_dark_mode():
    override = os.environ.get("BRAINZPOD_THEME", "").strip().lower()
    if override in ("light", "dark"):
        return override == "dark"
    if sys.platform != "win32":
        return False
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:
        return False


def widget_bg(widget, fallback):
    try:
        return widget.cget("bg")
    except tk.TclError:
        return fallback


def rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    radius = max(1, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + radius, y1,
        x2 - radius, y1,
        x2, y1,
        x2, y1 + radius,
        x2, y2 - radius,
        x2, y2,
        x2 - radius, y2,
        x1 + radius, y2,
        x1, y2,
        x1, y2 - radius,
        x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


def label(parent, app, text=None, textvariable=None, font="body", fg="text",
          bg=None, **kwargs):
    return tk.Label(
        parent,
        text=text,
        textvariable=textvariable,
        font=app.fonts[font],
        fg=getattr(app.t, fg),
        bg=bg if bg is not None else app.t.bg,
        anchor=kwargs.pop("anchor", "w"),
        justify=kwargs.pop("justify", "left"),
        **kwargs,
    )


def separator(parent, app, bg=None, pady=0):
    frame = tk.Frame(parent, bg=bg or app.t.sep, height=1)
    frame.pack(fill="x", pady=pady)
    return frame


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
    return f'"{text}"' if (" " in text or "\t" in text) else text


def _colorref(colour):
    value = colour.lstrip("#")
    red, green, blue = (int(value[index:index + 2], 16)
                        for index in (0, 2, 4))
    return (blue << 16) | (green << 8) | red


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
# Widgets
# ---------------------------------------------------------------------------
class PillButton(tk.Canvas):
    """Rounded button drawn on a canvas (primary / secondary / quiet / danger)."""

    COLORS = {
        "primary": ("accent", "accent_hover", "accent_pressed", "on_accent", None),
        "secondary": ("button", "button_hover", "button_pressed", "text", "field_border"),
        "quiet": ("__bg__", "accent_soft", "accent_soft", "accent_text", None),
        "danger": ("red", "red", "red", "on_accent", None),
        "danger_quiet": ("__bg__", "red_soft", "red_soft", "red", None),
        "danger_outline": ("__bg__", "red_soft", "red_soft", "red", "red"),
    }

    def __init__(self, master, app, text, command=None, variant="secondary",
                 width=None, height=32, font="body", bg=None, radius=8,
                 pad=16):
        parent_bg = bg if bg is not None else widget_bg(master, app.t.bg)
        self._font = app.fonts[font]
        self._pad = pad
        computed = self._font.measure(text) + pad * 2
        super().__init__(
            master,
            width=width or max(computed, 44),
            height=height,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        self.app = app
        self.t = app.t
        self.variant = variant
        self.command = command
        self._text = text
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._radius = radius
        self._bg = parent_bg
        self._focus = False
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", lambda _e: self._invoke())
        self.bind("<space>", lambda _e: self._invoke())
        self._draw()

    # -- state -----------------------------------------------------------
    def set_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        if not enabled:
            self._hover = self._pressed = False
        self._draw()

    def set_text(self, text):
        self._text = text
        self._draw()

    # -- drawing ---------------------------------------------------------
    def _palette(self):
        fill_key, hover_key, pressed_key, fg_key, border_key = self.COLORS[self.variant]
        if not self._enabled:
            fill = self.t.card_alt
            fg = self.t.text3
            border = self.t.border
        else:
            fill = self._bg if fill_key == "__bg__" else getattr(self.t, fill_key)
            fg = getattr(self.t, fg_key)
            border = getattr(self.t, border_key) if border_key else None
            if self.variant == "danger":
                fill = getattr(self.t, pressed_key if self._pressed else fill_key)
            elif self._pressed:
                fill = getattr(self.t, pressed_key)
            elif self._hover:
                fill = getattr(self.t, hover_key)
        return fill, fg, border

    def _draw(self):
        width = max(self.winfo_width(), int(self.cget("width")))
        height = max(self.winfo_height(), int(self.cget("height")))
        self.delete("all")
        fill, fg, border = self._palette()
        kwargs = {"fill": fill, "outline": border or fill, "width": 1}
        rounded_rect(self, 1, 1, width - 1, height - 1, self._radius, **kwargs)
        self.create_text(width / 2, height / 2, text=self._text, fill=fg,
                         font=self._font)
        if self._focus:
            rounded_rect(self, 2.5, 2.5, width - 2.5, height - 2.5,
                         max(self._radius - 2, 3), fill="",
                         outline=self.t.accent, width=1)

    # -- events ----------------------------------------------------------
    def _on_enter(self, _event):
        if not self._enabled:
            return
        self._hover = True
        self._draw()

    def _on_leave(self, _event):
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event):
        if not self._enabled:
            return
        self._pressed = True
        self._draw()

    def _on_release(self, event):
        if not self._enabled:
            return
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._pressed = False
        self._draw()
        if inside:
            self._invoke()

    def _invoke(self):
        if self._enabled and self.command is not None:
            self.command()

    def _on_focus_in(self, _event):
        self._focus = True
        self._draw()

    def _on_focus_out(self, _event):
        self._focus = False
        self._draw()


class Switch(tk.Canvas):
    """iOS-style switch bound to a BooleanVar."""

    WIDTH = 46
    HEIGHT = 28

    def __init__(self, master, app, variable, command=None, bg=None):
        parent_bg = bg if bg is not None else widget_bg(master, app.t.card)
        super().__init__(master, width=self.WIDTH, height=self.HEIGHT,
                         bg=parent_bg, highlightthickness=0, bd=0,
                         takefocus=1, cursor="hand2")
        self.app = app
        self.t = app.t
        self.var = variable
        self.command = command
        self._pos = 1.0 if variable.get() else 0.0
        self._job = None
        self.bind("<Button-1>", lambda _e: self.toggle())
        self.bind("<space>", lambda _e: self.toggle())
        self.bind("<Return>", lambda _e: self.toggle())
        self.bind("<FocusIn>", lambda _e: self._draw())
        self.bind("<FocusOut>", lambda _e: self._draw())
        self._trace = variable.trace_add("write", self._on_var)
        self._draw()

    def _on_var(self, *_args):
        target = 1.0 if self.var.get() else 0.0
        self._animate_to(target)

    def toggle(self):
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _animate_to(self, target):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        start = self._pos
        steps = 6

        def step(index=1):
            if not self.winfo_exists():
                return
            self._pos = start + (target - start) * index / steps
            self._draw()
            if index < steps:
                self._job = self.after(16, lambda: step(index + 1))
            else:
                self._job = None

        step()

    def _draw(self):
        self.delete("all")
        on = self._pos > 0.5
        track = self.t.accent if on else (self.t.field_border if self.t.name == "light" else "#48484A")
        rounded_rect(self, 1, 1, self.WIDTH - 1, self.HEIGHT - 1,
                     self.HEIGHT / 2 - 1, fill=track, outline=track)
        diameter = self.HEIGHT - 8
        left = 4 + (self.WIDTH - 8 - diameter) * self._pos
        self.create_oval(left, 4, left + diameter, 4 + diameter,
                         fill="#FFFFFF", outline="")
        if self.focus_get() is self:
            rounded_rect(self, 0.5, 0.5, self.WIDTH - 0.5, self.HEIGHT - 0.5,
                         self.HEIGHT / 2, fill="", outline=self.t.accent,
                         width=1)


class Field(tk.Frame):
    """A flat text field with an accent focus ring and optional placeholder."""

    def __init__(self, master, app, textvariable, bg=None, show=None, width=None,
                 placeholder=None):
        parent_bg = bg if bg is not None else widget_bg(master, app.t.card)
        super().__init__(master, bg=parent_bg, highlightthickness=1,
                         highlightbackground=app.t.field_border,
                         highlightcolor=app.t.accent, bd=0)
        self.app = app
        self.entry = tk.Entry(
            self,
            textvariable=textvariable,
            show=show or "",
            width=width or 20,
            bg=app.t.field,
            fg=app.t.text,
            insertbackground=app.t.accent,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=app.fonts["body"],
            selectbackground=app.t.accent_soft,
            selectforeground=app.t.text,
        )
        self.entry.pack(fill="x", padx=10, pady=7)
        self._placeholder = None
        if placeholder:
            self._placeholder = tk.Label(
                self, text=placeholder, bg=app.t.field, fg=app.t.text3,
                font=app.fonts["body"], anchor="w", cursor="xterm")
            self._placeholder.bind("<Button-1>",
                                   lambda _e: self.entry.focus_set())
            self._placeholder.place(x=11, rely=0.5, anchor="w")
            textvariable.trace_add("write",
                                   lambda *_a: self._sync_placeholder())
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)

    def _on_focus_in(self, _event):
        self.configure(highlightbackground=self.app.t.accent)
        self._sync_placeholder()

    def _on_focus_out(self, _event):
        self.configure(highlightbackground=self.app.t.field_border)
        self._sync_placeholder()

    def _sync_placeholder(self):
        if self._placeholder is None:
            return
        if self.entry.get() or self.entry.focus_get() is self.entry:
            self._placeholder.place_forget()
        else:
            self._placeholder.place(x=11, rely=0.5, anchor="w")

    def focus(self):
        self.entry.focus_set()

    def bind_return(self, callback):
        self.entry.bind("<Return>", lambda _e: callback())


class TextBox(tk.Frame):
    """Bordered multiline text box with an accent focus ring."""

    def __init__(self, master, app, height=4, bg=None):
        parent_bg = bg if bg is not None else widget_bg(master, app.t.card)
        super().__init__(master, bg=parent_bg, highlightthickness=1,
                         highlightbackground=app.t.field_border,
                         highlightcolor=app.t.accent, bd=0)
        self.text = tk.Text(
            self,
            height=height,
            wrap="word",
            bg=app.t.field,
            fg=app.t.text,
            insertbackground=app.t.accent,
            relief="flat",
            bd=0,
            padx=10,
            pady=8,
            font=app.fonts["body"],
            selectbackground=app.t.accent_soft,
            selectforeground=app.t.text,
            undo=True,
        )
        self.text.pack(fill="both", expand=True)
        self.text.bind("<FocusIn>", lambda _e: self.configure(
            highlightbackground=app.t.accent))
        self.text.bind("<FocusOut>", lambda _e: self.configure(
            highlightbackground=app.t.field_border))

    def get(self):
        return self.text.get("1.0", "end")

    def set(self, value):
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value)


class CheckRow(tk.Frame):
    """A list row with a rounded checkbox."""

    BOX = 18

    def __init__(self, master, app, text, variable, subtext=None,
                 command=None, bg=None):
        self.app = app
        self.t = app.t
        self.var = variable
        self.command = command
        self._bg = bg if bg is not None else widget_bg(master, app.t.card)
        super().__init__(master, bg=self._bg, highlightthickness=2,
                         highlightbackground=self._bg,
                         highlightcolor=self.t.accent, bd=0, takefocus=1,
                         cursor="hand2")
        self.box = tk.Canvas(self, width=self.BOX, height=self.BOX, bg=self._bg,
                             highlightthickness=0, bd=0, cursor="hand2")
        self.box.pack(side="left", padx=(12, 10), pady=6)
        text_wrap = tk.Frame(self, bg=self._bg)
        text_wrap.pack(side="left", fill="both", expand=True, pady=5,
                       padx=(0, 12))
        self.primary = label(text_wrap, app, text=text, font="body",
                             bg=self._bg)
        self.primary.pack(anchor="w")
        self.secondary = None
        if subtext:
            self.secondary = label(text_wrap, app, text=subtext,
                                   font="caption", fg="text2", bg=self._bg)
            self.secondary.pack(anchor="w", pady=(1, 0))

        self._targets = [self, self.box, text_wrap, self.primary]
        if self.secondary is not None:
            self._targets.append(self.secondary)
        for widget in self._targets:
            widget.bind("<Button-1>", self._toggle)
            widget.bind("<Enter>", self._on_enter)
            widget.bind("<Leave>", self._on_leave)
        self.bind("<Configure>", self._on_configure)
        self.bind("<space>", lambda _e: self._toggle(None))
        self.bind("<Return>", lambda _e: self._toggle(None))
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self._trace = variable.trace_add("write", lambda *_a: self._draw_box())
        self._draw_box()

    def _on_configure(self, event):
        wrap = max(event.width - 74, 140)
        self.primary.configure(wraplength=wrap)
        if self.secondary is not None:
            self.secondary.configure(wraplength=wrap)

    def _on_enter(self, _event):
        self._set_bg(self.t.card_alt)

    def _on_leave(self, _event):
        self._set_bg(self._bg)

    def _set_bg(self, colour):
        for widget in self._targets:
            try:
                widget.configure(bg=colour)
            except tk.TclError:
                pass
        self.box.configure(bg=colour)

    def _on_focus_in(self, _event):
        self.configure(highlightbackground=self.t.accent)

    def _on_focus_out(self, _event):
        self.configure(highlightbackground=self._bg)

    def _toggle(self, _event):
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _draw_box(self):
        if not self.box.winfo_exists():
            return
        self.box.delete("all")
        checked = bool(self.var.get())
        if checked:
            rounded_rect(self.box, 1, 1, self.BOX - 1, self.BOX - 1, 5,
                         fill=self.t.accent, outline=self.t.accent)
            self.box.create_line(5, 9.5, 8, 12.5, 13.5, 5.5,
                                 fill="#FFFFFF", width=2,
                                 capstyle="round", joinstyle="round")
        else:
            rounded_rect(self.box, 1, 1, self.BOX - 1, self.BOX - 1, 5,
                         fill=self.t.field, outline=self.t.field_border,
                         width=1)

    def set_text(self, text, subtext=None):
        self.primary.configure(text=text)
        if subtext is not None and self.secondary is not None:
            self.secondary.configure(text=subtext)


class Stepper(tk.Frame):
    """Numeric field with minus / plus buttons."""

    def __init__(self, master, app, variable, minimum=1, maximum=999,
                 step=5, bg=None):
        parent_bg = bg if bg is not None else widget_bg(master, app.t.card)
        super().__init__(master, bg=parent_bg)
        self.app = app
        self.var = variable
        self.minimum = minimum
        self.maximum = maximum
        self.step = step
        self.minus = PillButton(self, app, "−", self._dec, "secondary",
                                width=28, height=28, bg=parent_bg, pad=0,
                                font="body_bold")
        self.minus.pack(side="left")
        self.value = tk.Entry(
            self, textvariable=variable, width=4, justify="center",
            bg=app.t.field, fg=app.t.text, insertbackground=app.t.accent,
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground=app.t.field_border,
            highlightcolor=app.t.accent, font=app.fonts["body"],
        )
        self.value.pack(side="left", padx=6, ipady=5)
        self.plus = PillButton(self, app, "+", self._inc, "secondary",
                               width=28, height=28, bg=parent_bg, pad=0,
                               font="body_bold")
        self.plus.pack(side="left")

    def _current(self):
        try:
            return max(self.minimum, min(int(self.var.get()), self.maximum))
        except (TypeError, ValueError):
            return self.minimum

    def _dec(self):
        self.var.set(str(max(self.minimum, self._current() - self.step)))

    def _inc(self):
        self.var.set(str(min(self.maximum, self._current() + self.step)))


class ScrollArea(tk.Frame):
    """A canvas-backed scroll region that only reacts to its own pointer."""

    def __init__(self, master, app, bg=None, style="Apple.Vertical.TScrollbar",
                 height=120):
        self.bg = bg if bg is not None else widget_bg(master, app.t.bg)
        super().__init__(master, bg=self.bg)
        self.canvas = tk.Canvas(self, bg=self.bg, highlightthickness=0, bd=0,
                                yscrollincrement=18, takefocus=0,
                                height=height)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical",
                                       command=self.canvas.yview, style=style)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=self.bg)
        self._window = self.canvas.create_window((0, 0), window=self.inner,
                                                 anchor="nw")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind_all("<MouseWheel>", self._on_wheel, add="+")

    def _on_inner(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass
        self._sync_scrollbar()

    def _on_canvas(self, event):
        try:
            self.canvas.itemconfigure(self._window, width=event.width)
        except tk.TclError:
            pass
        self._sync_scrollbar()

    def _sync_scrollbar(self):
        try:
            needed = self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1
        except tk.TclError:
            return
        try:
            shown = bool(self.scrollbar.winfo_manager())
        except tk.TclError:
            return
        if needed and not shown:
            self.scrollbar.pack(side="right", fill="y", before=self.canvas)
        elif not needed and shown:
            self.scrollbar.pack_forget()

    def _on_wheel(self, event):
        if not self.winfo_exists():
            return None
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return None
        if widget is None:
            return None
        path = str(widget)
        inner = str(self.inner)
        if not (path == inner or path.startswith(inner + ".") or widget is self.canvas):
            return None
        try:
            self.canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")
        except tk.TclError:
            return None
        return "break"

    def scroll_top(self):
        try:
            self.canvas.yview_moveto(0)
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
class Page(tk.Frame):
    def __init__(self, master, app, title, subtitle=""):
        super().__init__(master, bg=app.t.bg)
        self.app = app
        self.t = app.t
        self.run_controls = []
        self.header = tk.Frame(self, bg=app.t.bg)
        self.header.pack(fill="x", padx=32, pady=(26, 14))
        left = tk.Frame(self.header, bg=app.t.bg)
        left.pack(side="left", fill="x", expand=True)
        label(left, app, text=title, font="display", bg=app.t.bg).pack(anchor="w")
        self.subtitle_var = tk.StringVar(value=subtitle)
        label(left, app, textvariable=self.subtitle_var, font="body",
              fg="text2", bg=app.t.bg).pack(anchor="w", pady=(3, 0))
        self.actions = tk.Frame(self.header, bg=app.t.bg)
        self.actions.pack(side="right")
        self.body = tk.Frame(self, bg=app.t.bg)
        self.body.pack(fill="both", expand=True, padx=32, pady=(0, 26))

    def set_subtitle(self, text):
        self.subtitle_var.set(text)

    def on_show(self):
        pass


class DownloadPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app, "Download",
                         "Add a song or an album to your library.")
        self.song_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.song_error = tk.StringVar()
        self.album_error = tk.StringVar()
        config = _read_config_silent()
        self.embed_var = tk.BooleanVar(value=bool(config.get("embed_lyrics", True)))
        self._build()

    def _card_label(self, parent, text, fg="text", font="caption"):
        return label(parent, self.app, text=text, fg=fg, font=font,
                     bg=self.t.card)

    def _build(self):
        body = self.body
        body.columnconfigure(0, weight=1)

        # Song
        song_card = Card(body, self.app)
        song_card.pack(fill="x")
        song_card.columnconfigure(0, weight=1)
        self._card_label(song_card, "Song", "text", "section").grid(
            row=0, column=0, sticky="w")
        self._card_label(song_card, "Adds a single track to your library.",
                         "text2").grid(row=1, column=0, sticky="w", pady=(2, 10))
        song_row = tk.Frame(song_card, bg=self.t.card)
        song_row.grid(row=2, column=0, sticky="ew")
        song_row.columnconfigure(0, weight=1)
        self.song_field = Field(song_row, self.app, self.song_var,
                                placeholder="Song title and artist")
        self.song_field.grid(row=0, column=0, sticky="ew")
        self.song_field.bind_return(self.download_song)
        self.btn_song = PillButton(song_row, self.app, "Download",
                                   self.download_song, "primary", bg=self.t.card)
        self.btn_song.grid(row=0, column=1, padx=(10, 0))
        label(song_card, self.app, textvariable=self.song_error, font="caption",
              fg="red", bg=self.t.card).grid(row=3, column=0, sticky="w",
                                             pady=(6, 0))
        self.song_var.trace_add("write", lambda *_a: self.song_error.set(""))

        # Album
        album_card = Card(body, self.app)
        album_card.pack(fill="x", pady=(14, 0))
        album_card.columnconfigure(0, weight=1)
        self._card_label(album_card, "Album", "text", "section").grid(
            row=0, column=0, sticky="w")
        self._card_label(album_card, "Downloads the full tracklist with metadata.",
                         "text2").grid(row=1, column=0, sticky="w", pady=(2, 10))
        album_row = tk.Frame(album_card, bg=self.t.card)
        album_row.grid(row=2, column=0, sticky="ew")
        album_row.columnconfigure(0, weight=1)
        self.album_field = Field(album_row, self.app, self.album_var,
                                 placeholder="Album title and artist")
        self.album_field.grid(row=0, column=0, sticky="ew")
        self.album_field.bind_return(self.download_album)
        self.btn_album = PillButton(album_row, self.app, "Download",
                                    self.download_album, "primary",
                                    bg=self.t.card)
        self.btn_album.grid(row=0, column=1, padx=(10, 0))
        label(album_card, self.app, textvariable=self.album_error,
              font="caption", fg="red", bg=self.t.card).grid(
            row=3, column=0, sticky="w", pady=(6, 0))
        self.album_var.trace_add("write", lambda *_a: self.album_error.set(""))

        # Options
        options = Card(body, self.app)
        options.pack(fill="x", pady=(14, 0))
        row = tk.Frame(options, bg=self.t.card)
        row.pack(fill="x")
        Switch(row, self.app, self.embed_var, bg=self.t.card).pack(side="left")
        text_wrap = tk.Frame(row, bg=self.t.card)
        text_wrap.pack(side="left", padx=(12, 0))
        label(text_wrap, self.app, text="Embed lyrics", font="body",
              bg=self.t.card).pack(anchor="w")
        label(text_wrap, self.app,
              text="Adds synced lyrics when the source has them.",
              font="caption", fg="text2", bg=self.t.card).pack(anchor="w")

        # Library snapshot
        summary = Card(body, self.app)
        summary.pack(fill="x", pady=(14, 0))
        row = tk.Frame(summary, bg=self.t.card)
        row.pack(fill="x")
        text_wrap = tk.Frame(row, bg=self.t.card)
        text_wrap.pack(side="left", fill="x", expand=True)
        label(text_wrap, self.app, text="Your library", font="section",
              bg=self.t.card).pack(anchor="w")
        self.library_var = tk.StringVar(value="Loading…")
        label(text_wrap, self.app, textvariable=self.library_var,
              font="caption", fg="text2", bg=self.t.card).pack(anchor="w")
        PillButton(row, self.app, "Manage", lambda: self.app.show_page("library"),
                   "secondary", bg=self.t.card).pack(side="right")
        PillButton(row, self.app, "Open folder", self.open_folder, "quiet",
                   bg=self.t.card).pack(side="right", padx=(0, 8))

        label(body, self.app,
              text="Downloads run in the background. Follow progress in Activity.",
              font="caption", fg="text2").pack(anchor="w", pady=(14, 0))

        self.run_controls = [self.btn_song, self.btn_album]

    def on_show(self):
        try:
            import library_manager as core
            lib, playlists = core.load_state()
            tracks = len(lib.get("tracks", {}))
            albums = len(core.album_catalog(lib))
            self.library_var.set(
                f"{tracks} track{'' if tracks == 1 else 's'} · "
                f"{albums} album{'' if albums == 1 else 's'} · "
                f"{len(playlists)} playlist"
                f"{'' if len(playlists) == 1 else 's'}")
        except Exception as exc:
            self.library_var.set(f"Library unavailable: {exc}")

    def open_folder(self):
        try:
            import sync
            path = sync.MUSIC_DIR
        except Exception as exc:
            self.app.fail("Could not find the music folder", exc)
            return
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            messagebox.showinfo("Not available",
                                "Opening folders is Windows-only.",
                                parent=self.winfo_toplevel())
            return
        if not Path(path).is_dir():
            messagebox.showwarning("Folder not found",
                                   f"{path}\n\nThe folder does not exist yet.",
                                   parent=self.winfo_toplevel())
            return
        try:
            startfile(str(path))
        except Exception as exc:
            self.app.fail("Could not open the music folder", exc)

    def download_song(self):
        query = self.song_var.get().strip()
        if not query:
            self.song_error.set("Enter a song name.")
            self.song_field.focus()
            return
        args = ["song", query]
        if not self.embed_var.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download song "{query}"')

    def download_album(self):
        query = self.album_var.get().strip()
        if not query:
            self.album_error.set("Enter an album name.")
            self.album_field.focus()
            return
        args = ["album", query]
        if not self.embed_var.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download album "{query}"')


class PlaylistsPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app, "Playlists",
                         "Sync several stations at once, or import links.")
        config = _read_config_silent()
        try:
            default_limit = max(int(config.get("playlist_limit", 20)), 1)
        except (TypeError, ValueError):
            default_limit = 20
        self.limit_var = tk.StringVar(value=str(default_limit))
        self.embed_var = tk.BooleanVar(value=bool(config.get("embed_lyrics", True)))
        self.artist_var = tk.StringVar()
        self.url_error = tk.StringVar()
        self.station_vars = {}
        self._build()

    def _build(self):
        body = self.body
        body.columnconfigure(0, weight=6, minsize=380, uniform="playlists")
        body.columnconfigure(1, weight=5, minsize=320, uniform="playlists")
        body.rowconfigure(0, weight=1)

        # -- stations (left) ------------------------------------------------
        stations_card = Card(body, self.app)
        stations_card.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        stations_card.columnconfigure(0, weight=1)
        stations_card.rowconfigure(2, weight=1)
        label(stations_card, self.app, text="Last.fm stations",
              font="section", bg=self.t.card).grid(row=0, column=0, sticky="w")
        label(stations_card, self.app,
              text="Select one or more. Each becomes its own playlist.",
              font="caption", fg="text2", bg=self.t.card).grid(
            row=1, column=0, sticky="w", pady=(2, 4))

        self.station_area = ScrollArea(stations_card, self.app,
                                       bg=self.t.card,
                                       style="Card.Vertical.TScrollbar",
                                       height=210)
        self.station_area.grid(row=2, column=0, sticky="nsew")
        rows = self.station_area.inner
        rows.columnconfigure(0, weight=1, uniform="stations")
        rows.columnconfigure(1, weight=1, uniform="stations")
        self.station_rows = []
        self._station_columns = None
        for index, (key, name, description, _flag) in enumerate(STATIONS):
            var = tk.BooleanVar(value=False)
            self.station_vars[key] = var
            row = CheckRow(rows, self.app, name, var, subtext=description,
                           command=self._update_station_action, bg=self.t.card)
            self.station_rows.append(row)
        self._layout_stations(2)
        self.station_area.inner.bind("<Configure>", self._on_station_resize,
                                     add="+")

        sep = tk.Frame(stations_card, bg=self.t.sep, height=1)
        sep.grid(row=3, column=0, sticky="ew", pady=(8, 10))

        limit_row = tk.Frame(stations_card, bg=self.t.card)
        limit_row.grid(row=4, column=0, sticky="w")
        label(limit_row, self.app, text="Limit", font="body",
              bg=self.t.card).pack(side="left")
        Stepper(limit_row, self.app, self.limit_var, 1, 999, 5,
                bg=self.t.card).pack(side="left", padx=(10, 8))
        label(limit_row, self.app, text="tracks per playlist", font="caption",
              fg="text2", bg=self.t.card).pack(side="left")

        lyric_row = tk.Frame(stations_card, bg=self.t.card)
        lyric_row.grid(row=5, column=0, sticky="w", pady=(8, 0))
        Switch(lyric_row, self.app, self.embed_var, bg=self.t.card).pack(side="left")
        label(lyric_row, self.app, text="Embed lyrics", font="caption",
              fg="text2", bg=self.t.card).pack(side="left", padx=(10, 0))

        action_row = tk.Frame(stations_card, bg=self.t.card)
        action_row.grid(row=6, column=0, sticky="ew", pady=(14, 0))
        action_row.columnconfigure(1, weight=1)
        self.btn_stations = PillButton(
            action_row, self.app, "Download playlists", self.run_stations,
            "primary", width=200, bg=self.t.card)
        self.btn_stations.grid(row=0, column=0, sticky="w")

        # -- right column ---------------------------------------------------
        right = tk.Frame(body, bg=self.t.bg)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)

        link_card = Card(right, self.app)
        link_card.grid(row=0, column=0, sticky="ew")
        label(link_card, self.app, text="From a link", font="section",
              bg=self.t.card).pack(anchor="w")
        label(link_card, self.app,
              text="Paste playlist links, one per line. YouTube, Spotify, "
                   "Apple Music, JioSaavn and Last.fm.",
              font="caption", fg="text2", bg=self.t.card,
              wraplength=330).pack(anchor="w", pady=(2, 8))
        self.urls_box = TextBox(link_card, self.app, height=4, bg=self.t.card)
        self.urls_box.pack(fill="x")
        self.urls_box.text.bind("<KeyRelease>", lambda _e: self._update_url_action())
        self.urls_box.text.bind("<<Paste>>", lambda _e: self.after(20, self._update_url_action))
        self.urls_box.text.bind("<<Cut>>", lambda _e: self.after(20, self._update_url_action))
        self.url_error_label = label(link_card, self.app,
                                     textvariable=self.url_error,
                                     font="caption", fg="red", bg=self.t.card)
        link_footer = tk.Frame(link_card, bg=self.t.card)
        link_footer.pack(fill="x", pady=(10, 0))
        self.link_footer = link_footer
        self.btn_urls = PillButton(link_footer, self.app, "Import playlists",
                                   self.run_urls, "primary", width=180,
                                   bg=self.t.card)
        self.btn_urls.pack(side="left")

        artist_card = Card(right, self.app)
        artist_card.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        label(artist_card, self.app, text="Artist radio", font="section",
              bg=self.t.card).pack(anchor="w")
        label(artist_card, self.app, text="A station built around one artist.",
              font="caption", fg="text2", bg=self.t.card).pack(
            anchor="w", pady=(2, 8))
        artist_row = tk.Frame(artist_card, bg=self.t.card)
        artist_row.pack(fill="x")
        artist_row.columnconfigure(0, weight=1)
        self.artist_field = Field(artist_row, self.app, self.artist_var)
        self.artist_field.grid(row=0, column=0, sticky="ew")
        self.artist_field.bind_return(self.run_artist)
        self.btn_artist = PillButton(artist_row, self.app, "Create",
                                     self.run_artist, "secondary",
                                     bg=self.t.card)
        self.btn_artist.grid(row=0, column=1, padx=(10, 0))

        lyrics_card = Card(right, self.app)
        lyrics_card.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        row = tk.Frame(lyrics_card, bg=self.t.card)
        row.pack(fill="x")
        text_wrap = tk.Frame(row, bg=self.t.card)
        text_wrap.pack(side="left", fill="x", expand=True)
        label(text_wrap, self.app, text="Lyrics", font="section",
              bg=self.t.card).pack(anchor="w")
        label(text_wrap, self.app,
              text="Re-fetch synced lyrics for every track.",
              font="caption", fg="text2", bg=self.t.card).pack(anchor="w")
        self.btn_lyrics = PillButton(row, self.app, "Refresh",
                                     self.refresh_all_lyrics, "secondary",
                                     bg=self.t.card)
        self.btn_lyrics.pack(side="right")

        self.run_controls = [self.btn_stations, self.btn_urls, self.btn_artist,
                             self.btn_lyrics]
        self._update_station_action()
        self._update_url_action()

    # -- stations --------------------------------------------------------
    def _on_station_resize(self, event):
        self._layout_stations(2 if event.width >= 360 else 1)

    def _layout_stations(self, columns):
        if self._station_columns == columns:
            return
        self._station_columns = columns
        inner = self.station_area.inner
        inner.columnconfigure(0, weight=1,
                              uniform="stations" if columns == 2 else "")
        inner.columnconfigure(1, weight=1 if columns == 2 else 0,
                              uniform="stations" if columns == 2 else "")
        for index, row in enumerate(self.station_rows):
            row.grid_forget()
            if columns == 2:
                padx = (0, 6) if index % 2 == 0 else (6, 0)
            else:
                padx = 0
            row.grid(row=index // columns, column=index % columns,
                     sticky="ew", padx=padx, pady=2)

    def _selected_flags(self):
        return [flag for key, _name, _desc, flag in STATIONS
                if self.station_vars[key].get()]

    def _update_station_action(self):
        count = len(self._selected_flags())
        self.btn_stations.set_text(
            f"Download {count} playlist{'' if count == 1 else 's'}")
        self.btn_stations.set_enabled(count > 0 and not self.app.busy)

    def _limit(self):
        text = self.limit_var.get().strip()
        if not text.isdigit() or int(text) < 1:
            messagebox.showwarning("Invalid limit",
                                   "Limit must be a whole number of at least 1.",
                                   parent=self.winfo_toplevel())
            return None
        return int(text)

    def run_stations(self):
        flags = self._selected_flags()
        if not flags:
            return
        limit = self._limit()
        if limit is None:
            return
        args = list(flags) + ["--limit", str(limit)]
        if not self.embed_var.get():
            args.append("--no-lyrics")
        names = [name for key, name, _d, _f in STATIONS
                 if self.station_vars[key].get()]
        self.app.run_command(args, "Stations: " + ", ".join(names))

    # -- links -----------------------------------------------------------
    def _url_lines(self):
        return [line.strip() for line in self.urls_box.get().splitlines()
                if line.strip()]

    def _split_urls(self):
        good, bad = [], []
        for line in self._url_lines():
            low = line.lower()
            if not low.startswith(("http://", "https://")):
                bad.append(line)
            elif not any(host in low for host in SUPPORTED_HOSTS):
                bad.append(line)
            else:
                good.append(line)
        return good, bad

    def _update_url_action(self):
        good, _bad = self._split_urls()
        self.btn_urls.set_text(
            f"Import {len(good)} playlist{'' if len(good) == 1 else 's'}")
        self.btn_urls.set_enabled(bool(good) and not self.app.busy)
        if getattr(self, "url_error_label", None) is not None and self.url_error.get():
            self._set_url_error("")

    def _set_url_error(self, message):
        self.url_error.set(message)
        widget = getattr(self, "url_error_label", None)
        if widget is None:
            return
        if message:
            if not widget.winfo_manager():
                widget.pack(anchor="w", pady=(4, 0), before=self.link_footer)
        else:
            widget.pack_forget()

    def run_urls(self):
        good, bad = self._split_urls()
        if bad:
            self._set_url_error("Unsupported link: " + bad[0])
            return
        if not good:
            self._set_url_error("Paste at least one playlist link.")
            return
        self._set_url_error("")
        limit = self._limit()
        if limit is None:
            return
        args = ["playlist"]
        for url in good:
            args.extend(["--playlist-url", url])
        args.extend(["--limit", str(limit)])
        if not self.embed_var.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f"Import {len(good)} playlist link(s)")

    def run_artist(self):
        artist = self.artist_var.get().strip()
        if not artist:
            messagebox.showinfo("Artist needed", "Type an artist name first.",
                                parent=self.winfo_toplevel())
            return
        limit = self._limit()
        if limit is None:
            return
        args = ["--artist", artist, "--limit", str(limit)]
        if not self.embed_var.get():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Artist radio "{artist}"')

    def refresh_all_lyrics(self):
        self.app.run_command(["--refresh-all-lyrics"], "Refresh all lyrics")

    def set_limit(self, value):
        self.limit_var.set(str(value))

    def on_show(self):
        self._update_station_action()
        self._update_url_action()


class LibraryPage(Page):
    CHUNK = 50

    def __init__(self, master, app):
        super().__init__(master, app, "Library", "Loading…")
        self.core = None
        self.sync = None
        self.lib = {"tracks": {}}
        self.playlists = {}
        self.album_items = []
        self.playlist_items = []
        self.album_rows = []
        self.playlist_rows = []
        self._generation = 0
        self._create_index = 0
        self._pending_checked = set()
        self._filter_job = None
        self.summary_var = tk.StringVar(value="Nothing previewed yet.")
        self._build()
        self.after(80, self.refresh)

    # -- construction ----------------------------------------------------
    def _build(self):
        self.btn_refresh = PillButton(self.actions, self.app, "Refresh",
                                      lambda: self.refresh(True), "secondary",
                                      bg=self.t.bg)
        self.btn_refresh.pack(side="right")

        body = self.body
        body.columnconfigure(0, weight=3, minsize=400)
        body.columnconfigure(1, weight=2, minsize=300)
        body.rowconfigure(0, weight=1)

        left = Card(body, self.app)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(3, weight=1)

        head = tk.Frame(left, bg=self.t.card)
        head.grid(row=0, column=0, sticky="ew")
        label(head, self.app, text="Albums", font="section",
              bg=self.t.card).pack(side="left")
        self.album_count = tk.StringVar(value="0 selected")
        label(head, self.app, textvariable=self.album_count, font="caption",
              fg="text2", bg=self.t.card).pack(side="right")

        search_row = tk.Frame(left, bg=self.t.card)
        search_row.grid(row=1, column=0, sticky="ew", pady=(10, 8))
        search_row.columnconfigure(0, weight=1)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_change)
        self.search_field = Field(search_row, self.app, self.search_var,
                                  bg=self.t.card, placeholder="Search albums")
        self.search_field.grid(row=0, column=0, sticky="ew")
        self.btn_all = PillButton(search_row, self.app, "Select all",
                                  lambda: self._set_all_visible(True), "quiet",
                                  bg=self.t.card, height=30)
        self.btn_all.grid(row=0, column=1, padx=(8, 0))
        self.btn_none = PillButton(search_row, self.app, "Clear",
                                   lambda: self._set_all_visible(False), "quiet",
                                   bg=self.t.card, height=30)
        self.btn_none.grid(row=0, column=2, padx=(4, 0))

        self.album_area = ScrollArea(left, self.app, bg=self.t.card,
                                     style="Card.Vertical.TScrollbar")
        self.album_area.grid(row=3, column=0, sticky="nsew")
        self.album_inner = self.album_area.inner
        self.album_empty = label(self.album_inner, self.app,
                                 text="No albums yet. Download something first.",
                                 font="caption", fg="text2", bg=self.t.card)

        label(left, self.app,
              text="Everything unchecked is deleted permanently.",
              font="caption", fg="text2", bg=self.t.card).grid(
            row=4, column=0, sticky="w", pady=(8, 0))

        # Right column
        right = tk.Frame(body, bg=self.t.bg)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(3, weight=1)

        play_card = Card(right, self.app)
        play_card.grid(row=0, column=0, sticky="new")
        play_card.columnconfigure(0, weight=1)
        play_card.rowconfigure(2, weight=0)
        head = tk.Frame(play_card, bg=self.t.card)
        head.grid(row=0, column=0, sticky="ew")
        label(head, self.app, text="Playlists", font="section",
              bg=self.t.card).pack(side="left")
        self.playlist_count = tk.StringVar(value="0 selected")
        label(head, self.app, textvariable=self.playlist_count, font="caption",
              fg="text2", bg=self.t.card).pack(side="right")
        label(play_card, self.app,
              text="Checked playlists are kept with every track they use.",
              font="caption", fg="text2", bg=self.t.card,
              wraplength=290).grid(
            row=1, column=0, sticky="w", pady=(2, 6))
        self.playlist_area = ScrollArea(play_card, self.app, bg=self.t.card,
                                        style="Card.Vertical.TScrollbar",
                                        height=150)
        self.playlist_area.grid(row=2, column=0, sticky="nsew")
        self.playlist_inner = self.playlist_area.inner
        self.playlist_empty = label(self.playlist_inner, self.app,
                                    text="No playlists.", font="caption",
                                    fg="text2", bg=self.t.card)

        options = Card(right, self.app)
        options.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        opt_row = tk.Frame(options, bg=self.t.card)
        opt_row.pack(fill="x")
        self.itunes_var = tk.BooleanVar(value=False)
        Switch(opt_row, self.app, self.itunes_var, bg=self.t.card).pack(side="left")
        opt_text = tk.Frame(opt_row, bg=self.t.card)
        opt_text.pack(side="left", padx=(12, 0), fill="x", expand=True)
        label(opt_text, self.app, text="Update iTunes", font="body",
              bg=self.t.card).pack(anchor="w")
        label(opt_text, self.app,
              text="Remove deleted tracks from iTunes afterwards.",
              font="caption", fg="text2", bg=self.t.card,
              wraplength=210).pack(anchor="w")

        actions = tk.Frame(right, bg=self.t.bg)
        actions.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        actions.columnconfigure(0, weight=1)
        self.btn_preview = PillButton(actions, self.app, "Preview",
                                      self.preview, "secondary", bg=self.t.bg)
        self.btn_preview.grid(row=0, column=0, sticky="ew")
        self.btn_delete = PillButton(actions, self.app,
                                     "Delete unselected tracks",
                                     self.delete_unselected, "danger_outline",
                                     bg=self.t.bg)
        self.btn_delete.grid(row=1, column=0, sticky="ew", pady=(8, 0))

        strip = tk.Frame(body, bg=self.t.card_alt, highlightthickness=1,
                         highlightbackground=self.t.border)
        strip.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        summary = label(strip, self.app, textvariable=self.summary_var,
                        font="caption", fg="text2", bg=self.t.card_alt,
                        justify="left")
        summary.pack(fill="x", padx=14, pady=10)
        summary.bind("<Configure>", lambda e: summary.configure(
            wraplength=max(e.width - 8, 280)))

        self.run_controls = [self.btn_preview, self.btn_delete,
                             self.btn_refresh]

    # -- core ------------------------------------------------------------
    def _ensure_core(self):
        if self.core is not None:
            return True
        try:
            import library_manager as core
            import sync
        except Exception as exc:
            self.set_subtitle("Library unavailable")
            self.summary_var.set(f"Library manager unavailable: {exc}")
            self.app.log(f"Library manager unavailable: {exc}", "err")
            return False
        self.core = core
        self.sync = sync
        return True

    # -- catalogs --------------------------------------------------------
    def refresh(self, announce=False):
        if self.app.busy or not self.winfo_exists() or not self._ensure_core():
            return
        checked = set(self.get_keep_album_texts())
        selected = set(self.get_selected_playlists())
        try:
            lib, playlists = self.core.load_state()
            album_items = self.core.album_catalog(lib)
            playlist_items = self.core.playlist_catalog(playlists, lib)
        except Exception as exc:
            self.summary_var.set(f"Could not load the library: {exc}")
            self.app.fail("Could not load the library", exc)
            return

        self.lib = lib
        self.playlists = playlists
        self.album_items = album_items
        self.playlist_items = playlist_items
        tracks = len(lib.get("tracks", {}))
        self.set_subtitle(
            f"{tracks} track{'' if tracks == 1 else 's'} · "
            f"{len(album_items)} album{'' if len(album_items) == 1 else 's'} · "
            f"{len(playlist_items)} playlist{'' if len(playlist_items) == 1 else 's'}")
        self._rebuild_albums(checked)
        self._rebuild_playlists(selected)
        if announce:
            self.app.log(f"Library loaded: {tracks} tracks, "
                         f"{len(album_items)} albums, "
                         f"{len(playlist_items)} playlists.", "muted")

    def _rebuild_albums(self, checked):
        self._generation += 1
        for row in self.album_rows:
            try:
                row["widget"].destroy()
            except Exception:
                pass
        self.album_rows = []
        self._create_index = 0
        self._pending_checked = set(checked or ())
        for child in self.album_inner.winfo_children():
            if child is not self.album_empty:
                child.destroy()
        self.album_empty.pack_forget()
        if not self.album_items:
            self.album_empty.pack(anchor="w", padx=12, pady=16)
        self.album_area.scroll_top()
        self._update_counts()
        self.after_idle(self._create_chunk)

    def _create_chunk(self):
        generation = self._generation
        if generation != self._generation or not self.winfo_exists():
            return
        total = len(self.album_items)
        end = min(self._create_index + self.CHUNK, total)
        query = self.search_var.get().strip().lower()
        for item in self.album_items[self._create_index:end]:
            text = self._album_selection(item)
            var = tk.BooleanVar(value=text in self._pending_checked)
            widget = CheckRow(
                self.album_inner, self.app,
                item["album"] or "Unknown album", var,
                subtext=f'{item["artist"] or "Unknown artist"} · '
                        f'{item["count"]} track{"" if item["count"] == 1 else "s"}',
                command=self._update_counts, bg=self.t.card)
            search = f'{item["artist"]} {item["album"]}'.lower()
            row = {"text": text, "var": var, "widget": widget,
                   "search": search, "visible": False}
            self.album_rows.append(row)
            if not query or query in search:
                widget.pack(fill="x")
                row["visible"] = True
        self._create_index = end
        self._update_counts()
        if end < total:
            self.after(1, self._create_chunk)

    def _album_selection(self, item):
        separator_value = getattr(self.core, "ALBUM_SEP", "|")
        return f'{item["artist"]}{separator_value}{item["album"]}'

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
                if not query or query in row["search"]:
                    row["widget"].pack(fill="x")
                    row["visible"] = True
            self.album_area.scroll_top()
        except tk.TclError:
            return
        self._update_counts()

    def _set_all_visible(self, value):
        query = self.search_var.get().strip().lower()
        for row in self.album_rows:
            if not query or query in row["search"]:
                row["var"].set(bool(value))
        self._update_counts()

    def _update_counts(self):
        checked = sum(1 for row in self.album_rows if row["var"].get())
        shown = sum(1 for row in self.album_rows if row["visible"])
        text = f"{checked} selected"
        if shown != len(self.album_items):
            text += f" · {shown} shown"
        self.album_count.set(text)
        selected = self.get_selected_playlists()
        self.playlist_count.set(f"{len(selected)} selected")
        self.btn_delete.set_enabled(
            not self.app.busy and bool(checked or selected))

    def get_keep_album_texts(self):
        return [row["text"] for row in self.album_rows if row["var"].get()]

    def _rebuild_playlists(self, selected_files):
        for row in self.playlist_rows:
            try:
                row["widget"].destroy()
            except Exception:
                pass
        self.playlist_rows = []
        self.playlist_empty.pack_forget()
        if not self.playlist_items:
            self.playlist_empty.pack(anchor="w", padx=12, pady=14)
        for item in self.playlist_items:
            var = tk.BooleanVar(value=item["filename"] in selected_files)
            widget = CheckRow(
                self.playlist_inner, self.app, item["name"], var,
                subtext=f'{item["mapped"]}/{item["count"]} tracks · '
                        f'{item["filename"]}',
                command=self._update_counts, bg=self.t.card)
            widget.pack(fill="x")
            self.playlist_rows.append({"filename": item["filename"],
                                       "var": var, "widget": widget})
        self._update_counts()

    def get_selected_playlists(self):
        return [row["filename"] for row in self.playlist_rows if row["var"].get()]

    # -- preview ---------------------------------------------------------
    def _build_plan(self):
        albums = self.get_keep_album_texts()
        playlists = self.get_selected_playlists()
        if not albums and not playlists:
            messagebox.showinfo(
                "Nothing selected",
                "Tick at least one album or playlist to keep first.",
                parent=self.winfo_toplevel())
            return None
        self.configure(cursor="watch")
        try:
            lib, state = self.core.load_state()
            plan = self.core.plan_prune(lib, state, albums, playlists)
        except Exception as exc:
            self.configure(cursor="")
            self.summary_var.set(f"Could not plan the change: {exc}")
            self.app.fail("Could not plan the change", exc)
            return None
        self.configure(cursor="")
        return plan

    def preview(self):
        if self.app.busy:
            return
        plan = self._build_plan()
        if plan is None:
            return
        log = self.app.log
        log()
        log("LIBRARY PREVIEW · nothing has been changed", "head")
        log(f'Kept tracks:      {len(plan["kept"])}')
        log(f'Delete:           {len(plan["deleted"])} files '
            f'({_fmt_mb(plan["deleted_bytes"])})', "warn")
        log(f'Missing files:    {len(plan["missing"])}')
        log(f'Kept playlists:   {len(plan["kept_playlists"])} of '
            f'{len(self.playlists)}')
        for line in plan["matched_albums"][:MAX_LISTED]:
            log(f'  • {line}')
        for filename in plan["kept_playlists"][:MAX_LISTED]:
            log(f'  • {filename}')
        for warning in plan["warnings"][:10]:
            log(f'  ! {warning}', "warn")
        for item in plan["deleted"][:MAX_LISTED]:
            log(f'  – {item["artist"] or "?"} — {item["title"]}', "muted")
        remaining = len(plan["deleted"]) - MAX_LISTED
        if remaining > 0:
            log(f'  … {remaining} more', "muted")
        self.summary_var.set(
            f'Preview: keep {len(plan["kept"])} tracks · delete '
            f'{len(plan["deleted"])} ({_fmt_mb(plan["deleted_bytes"])}) · '
            f'{len(plan["missing"])} missing · nothing changed.')
        log("Preview only — nothing was deleted.", "muted")

    # -- delete ----------------------------------------------------------
    def delete_unselected(self):
        if self.app.busy:
            return
        plan = self._build_plan()
        if plan is None:
            return
        retiring = len(plan["retired_playlists"])
        message = (
            f'Permanently delete {len(plan["deleted"])} tracks '
            f'({_fmt_mb(plan["deleted_bytes"])})?\n\n'
            f'Keep {len(plan["kept"])} tracks.\n'
        )
        if retiring:
            message += f"Also remove {retiring} playlist(s) that are not selected.\n"
        message += "\nThis cannot be undone."
        try:
            proceed = messagebox.askyesno(
                "Delete permanently", message,
                parent=self.winfo_toplevel(), icon="warning", default="no")
        except tk.TclError:
            return
        if not proceed:
            self.app.log("Delete cancelled.", "muted")
            self.summary_var.set("Delete cancelled. Nothing changed.")
            return

        lib, state = self.core.load_state()
        self.app.run_task(
            "Deleting tracks…",
            lambda: self.core.execute_prune(lib, state, plan,
                                            itunes=bool(self.itunes_var.get())),
            self._after_delete,
        )

    def _after_delete(self, status, payload):
        if status != "ok":
            self.summary_var.set("Delete failed.")
            self.app.fail("Delete failed", payload)
            return
        report = payload or {}
        log = self.app.log
        log()
        log("LIBRARY UPDATED", "head")
        log(f'Kept {len(report.get("kept", []))} · '
            f'deleted {len(report.get("deleted", []))} · '
            f'missing {len(report.get("missing", []))}', "ok")
        errors = report.get("errors") or []
        if errors:
            log(f'{len(errors)} file(s) could not be deleted:', "warn")
            for item in errors[:10]:
                log(f'  ! {item.get("path")} — {item.get("error")}', "warn")
        itunes = report.get("itunes")
        if itunes is None:
            log("iTunes: not touched.", "muted")
        elif isinstance(itunes, dict) and itunes.get("error"):
            log(f'iTunes error: {itunes["error"]}', "warn")
        else:
            log(f"iTunes: {_short_json(itunes)}", "ok")
        self.summary_var.set(
            f'Deleted {len(report.get("deleted", []))} tracks '
            f'({_fmt_mb(report.get("deleted_bytes", 0))}). '
            f'Kept {len(report.get("kept", []))}.')
        self.refresh()
        self.app.log("Library refreshed.", "muted")

    def on_show(self):
        self._update_counts()


class ToolsPage(Page):
    ACTIONS = [
        ("Import to iTunes", "Sync the library and playlists into iTunes.",
         "Import", "import"),
        ("Migrate library", "Normalise and move loose folders into the Library.",
         "Migrate…", "migrate"),
        ("Migrate dry run", "Report what migration would move, write nothing.",
         "Dry run", "migrate_dry"),
        ("Watch folder", "Poll for new files until you press Cancel in Activity.",
         "Start watching", "watch"),
    ]

    def __init__(self, master, app):
        super().__init__(master, app, "Tools",
                         "Maintenance tasks, streamed to Activity.")
        self.run_controls = []
        self._build()

    def _build(self):
        card = Card(self.body, self.app)
        card.pack(fill="x")
        for index, (title, description, button_text, key) in enumerate(self.ACTIONS):
            row = tk.Frame(card, bg=self.t.card)
            row.pack(fill="x", pady=(0 if index == 0 else 14, 0))
            text_wrap = tk.Frame(row, bg=self.t.card)
            text_wrap.pack(side="left", fill="x", expand=True)
            label(text_wrap, self.app, text=title, font="body_bold",
                  bg=self.t.card).pack(anchor="w")
            label(text_wrap, self.app, text=description, font="caption",
                  fg="text2", bg=self.t.card).pack(anchor="w", pady=(1, 0))
            button = PillButton(row, self.app, button_text,
                                lambda k=key: self._run(k), "secondary",
                                bg=self.t.card)
            button.pack(side="right", padx=(16, 0))
            self.run_controls.append(button)
            if index < len(self.ACTIONS) - 1:
                separator(card, self.app, pady=(14, 0))

        label(self.body, self.app,
              text="Import and Migrate write to the library and iTunes. "
                   "Dry run is always safe.",
              font="caption", fg="text2").pack(anchor="w", pady=(14, 0))

    def _run(self, key):
        if key == "import":
            self.app.run_command(["import"], "Import to iTunes")
        elif key == "migrate":
            try:
                proceed = messagebox.askyesno(
                    "Migrate library",
                    "Move loose folders into the Library and update the "
                    "manifest and iTunes?\n\nRun Migrate dry run first if you "
                    "want a preview.",
                    parent=self.winfo_toplevel(), icon="warning",
                    default="no")
            except tk.TclError:
                return
            if not proceed:
                self.app.log("Migrate cancelled.", "muted")
                return
            self.app.run_command(["migrate"], "Migrate library")
        elif key == "migrate_dry":
            self.app.run_command(["migrate", "--dry-run"],
                                 "Migrate library (dry run)")
        elif key == "watch":
            self.app.run_command(["watch"], "Watch music folder")


class SettingsPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app, "Settings",
                         "Saved to config.json; secrets are never shown.")
        self.music_dir_var = tk.StringVar()
        self.limit_var = tk.StringVar(value="20")
        self.embed_var = tk.BooleanVar(value=True)
        self.verify_var = tk.BooleanVar(value=True)
        self.explicit_var = tk.BooleanVar(value=True)
        self.itunes_var = tk.BooleanVar(value=True)
        self.lastfm_var = tk.StringVar()
        self.listenbrainz_var = tk.StringVar()
        self.status_var = tk.StringVar(value="")
        self._build()
        self.reload()

    def _build(self):
        area = ScrollArea(self.body, self.app, bg=self.t.bg)
        area.pack(fill="both", expand=True)
        holder = area.inner
        holder.columnconfigure(0, weight=1)
        self._build_library_card(holder)
        self._build_behaviour_card(holder)
        self._build_accounts_card(holder)
        tk.Frame(holder, bg=self.t.bg, height=8).pack()

        footer = tk.Frame(self.body, bg=self.t.bg)
        footer.pack(fill="x", pady=(14, 0))
        self.btn_save = PillButton(footer, self.app, "Save changes", self.save,
                                   "primary", bg=self.t.bg)
        self.btn_save.pack(side="left")
        PillButton(footer, self.app, "Reload", self.reload, "secondary",
                   bg=self.t.bg).pack(side="left", padx=(8, 0))
        label(footer, self.app, textvariable=self.status_var, font="caption",
              fg="text2", bg=self.t.bg).pack(side="right")
        self.run_controls = [self.btn_save]

    def _build_library_card(self, parent):
        card = Card(parent, self.app)
        card.pack(fill="x")
        card.columnconfigure(0, weight=1)
        label(card, self.app, text="Library", font="section",
              bg=self.t.card).grid(row=0, column=0, sticky="w")
        label(card, self.app, text="Music folder", font="caption", fg="text2",
              bg=self.t.card).grid(row=1, column=0, sticky="w", pady=(10, 4))
        field_row = tk.Frame(card, bg=self.t.card)
        field_row.grid(row=2, column=0, sticky="ew")
        field_row.columnconfigure(0, weight=1)
        Field(field_row, self.app, self.music_dir_var,
              bg=self.t.card).grid(row=0, column=0, sticky="ew")
        PillButton(field_row, self.app, "Browse…", self.browse_music_dir,
                   "secondary", bg=self.t.card).grid(row=0, column=1,
                                                     padx=(8, 0))
        PillButton(field_row, self.app, "Open", self.open_library, "quiet",
                   bg=self.t.card).grid(row=0, column=2, padx=(4, 0))

        row = tk.Frame(card, bg=self.t.card)
        row.grid(row=3, column=0, sticky="w", pady=(14, 0))
        label(row, self.app, text="Playlist limit", font="body",
              bg=self.t.card).pack(side="left")
        Stepper(row, self.app, self.limit_var, 1, 999, 5,
                bg=self.t.card).pack(side="left", padx=(12, 8))
        label(row, self.app, text="tracks per playlist", font="caption",
              fg="text2", bg=self.t.card).pack(side="left")

        label(card, self.app,
              text="Restart BrainzPod after changing the music folder so the "
                   "Library page picks it up.",
              font="caption", fg="text2", bg=self.t.card).grid(
            row=4, column=0, sticky="w", pady=(12, 0))

    def _toggle(self, parent, row, title, description, variable):
        wrap = tk.Frame(parent, bg=self.t.card)
        wrap.grid(row=row, column=0, sticky="ew", pady=(10, 0))
        Switch(wrap, self.app, variable, bg=self.t.card).pack(side="left")
        text = tk.Frame(wrap, bg=self.t.card)
        text.pack(side="left", padx=(12, 0), fill="x", expand=True)
        label(text, self.app, text=title, font="body",
              bg=self.t.card).pack(anchor="w")
        label(text, self.app, text=description, font="caption", fg="text2",
              bg=self.t.card).pack(anchor="w")

    def _build_behaviour_card(self, parent):
        card = Card(parent, self.app)
        card.pack(fill="x", pady=(14, 0))
        label(card, self.app, text="Behaviour", font="section",
              bg=self.t.card).grid(row=0, column=0, sticky="w")
        self._toggle(card, 1, "Embed lyrics", "Add synced lyrics when available.",
                     self.embed_var)
        self._toggle(card, 2, "Verify downloads",
                     "Fingerprint-check each track with Shazam.", self.verify_var)
        self._toggle(card, 3, "Prefer explicit",
                     "Choose the explicit release when both exist.",
                     self.explicit_var)
        self._toggle(card, 4, "Import into iTunes",
                     "Add new downloads to iTunes automatically.",
                     self.itunes_var)

    def _build_accounts_card(self, parent):
        card = Card(parent, self.app)
        card.pack(fill="x", pady=(14, 0))
        card.columnconfigure(0, weight=1)
        label(card, self.app, text="Accounts & filters", font="section",
              bg=self.t.card).grid(row=0, column=0, sticky="w")

        label(card, self.app, text="Last.fm user", font="caption", fg="text2",
              bg=self.t.card).grid(row=1, column=0, sticky="w", pady=(10, 4))
        Field(card, self.app, self.lastfm_var, bg=self.t.card).grid(
            row=2, column=0, sticky="ew")

        label(card, self.app, text="ListenBrainz user", font="caption",
              fg="text2", bg=self.t.card).grid(row=3, column=0, sticky="w",
                                                pady=(10, 4))
        Field(card, self.app, self.listenbrainz_var, bg=self.t.card).grid(
            row=4, column=0, sticky="ew")

        label(card, self.app, text="Blocked words", font="caption", fg="text2",
              bg=self.t.card).grid(row=5, column=0, sticky="w", pady=(10, 4))
        self.words_box = TextBox(card, self.app, height=6, bg=self.t.card)
        self.words_box.grid(row=6, column=0, sticky="ew")
        label(card, self.app,
              text="One per line or comma separated. Built-in filters always apply.",
              font="caption", fg="text2", bg=self.t.card).grid(
            row=7, column=0, sticky="w", pady=(6, 0))

    # -- config ----------------------------------------------------------
    def _read_config(self, report):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        except Exception as exc:
            if report:
                self.app.fail("config.json could not be read", exc)
            else:
                self.status_var.set("config.json could not be read.")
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
        self.words_box.set(text)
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
                                   "Playlist limit must be at least 1.",
                                   parent=self.winfo_toplevel())
            return
        limit = int(limit_text)
        data["music_dir"] = music_dir
        data["playlist_limit"] = limit
        data["embed_lyrics"] = bool(self.embed_var.get())
        data["verify_downloads"] = bool(self.verify_var.get())
        data["prefer_explicit"] = bool(self.explicit_var.get())
        data["auto_import_itunes"] = bool(self.itunes_var.get())
        data["lastfm_user"] = self.lastfm_var.get().strip()
        data["listenbrainz_user"] = self.listenbrainz_var.get().strip()
        data["bad_words"] = _parse_bad_words(self.words_box.get())
        try:
            _write_config_atomic(data)
        except Exception as exc:
            self.app.fail("Could not save config.json", exc)
            return
        self.app.log("Settings saved to config.json.", "ok")
        self.app.log("Secrets and unrecognised keys were left untouched.",
                     "muted")
        self.status_var.set("Saved.")
        self.app.playlists_page.set_limit(limit)
        self.app.playlists_page.embed_var.set(bool(self.embed_var.get()))
        self.app.download_page.embed_var.set(bool(self.embed_var.get()))

    # -- folders ---------------------------------------------------------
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
            self.app.fail("Could not open the folder picker", exc)
            return
        if chosen:
            self.music_dir_var.set(chosen)

    def open_library(self):
        path = self._resolved_music_dir()
        if not path.is_dir():
            messagebox.showwarning("Folder not found",
                                   f"{path}\n\nThe folder does not exist yet.",
                                   parent=self.winfo_toplevel())
            return
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            messagebox.showinfo("Not available", "Opening folders is Windows-only.",
                                parent=self.winfo_toplevel())
            return
        try:
            startfile(str(path))
        except Exception as exc:
            self.app.fail("Could not open the folder", exc)


class LogPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app, "Activity",
                         "Live output from sync.py and library actions.")
        self._tag_names = {}
        self._build()

    def _build(self):
        toolbar = tk.Frame(self.body, bg=self.t.bg)
        toolbar.pack(fill="x", pady=(0, 10))
        self.app.cancel_button = PillButton(toolbar, self.app, "Cancel",
                                            self.app.cancel_command,
                                            "danger_outline", bg=self.t.bg)
        self.app.cancel_button.pack(side="left")
        self.app.cancel_button.set_enabled(False)
        PillButton(toolbar, self.app, "Clear", self.app.clear_log,
                   "secondary", bg=self.t.bg).pack(side="left", padx=(8, 0))
        self.app.follow_var = tk.BooleanVar(value=True)
        follow = tk.Frame(toolbar, bg=self.t.bg)
        follow.pack(side="right")
        label(follow, self.app, text="Follow output", font="caption",
              fg="text2", bg=self.t.bg).pack(side="left", padx=(0, 8))
        Switch(follow, self.app, self.app.follow_var, bg=self.t.bg).pack(
            side="left")

        wrap = tk.Frame(self.body, bg=self.t.log_bg, highlightthickness=1,
                        highlightbackground=self.t.border)
        wrap.pack(fill="both", expand=True)
        self.app.log_text = tk.Text(
            wrap, wrap="word", bg=self.t.log_bg, fg=self.t.log_text,
            insertbackground=self.t.log_text, relief="flat", bd=0,
            padx=14, pady=12, font=self.app.fonts["mono"], state="disabled",
            cursor="arrow", selectbackground="#264F78", selectforeground="#FFFFFF",
        )
        scrollbar = ttk.Scrollbar(wrap, orient="vertical",
                                  command=self.app.log_text.yview,
                                  style="Console.Vertical.TScrollbar")
        self.app.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.app.log_text.pack(side="left", fill="both", expand=True)

        tags = {
            "body": (self.t.log_text, None),
            "head": ("#64A8FF", "mono_bold"),
            "ok": ("#32D74B", None),
            "warn": ("#FFD60A", None),
            "err": ("#FF6961", None),
            "muted": ("#8E8E93", None),
            "accent": ("#8BE9FD", None),
        }
        for name, (colour, font) in tags.items():
            kwargs = {"foreground": colour}
            if font:
                kwargs["font"] = self.app.fonts[font]
            self.app.log_text.tag_configure(name, **kwargs)


class Card(tk.Frame):
    def __init__(self, master, app, padx=18, pady=16, bg=None):
        colour = bg if bg is not None else app.t.card
        super().__init__(master, bg=colour, highlightthickness=1,
                         highlightbackground=app.t.border,
                         highlightcolor=app.t.border, bd=0, padx=padx, pady=pady)


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
class NavItem(tk.Canvas):
    WIDTH = 236 - 24
    HEIGHT = 36

    def __init__(self, master, app, key, icon, title):
        super().__init__(master, width=self.WIDTH, height=self.HEIGHT,
                         bg=app.t.sidebar, highlightthickness=0, bd=0,
                         takefocus=1, cursor="hand2")
        self.app = app
        self.t = app.t
        self.key = key
        self.icon = icon
        self.title = title
        self.selected = False
        self._hover = False
        self._focus = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", lambda _e: app.show_page(key))
        self.bind("<Return>", lambda _e: app.show_page(key))
        self.bind("<space>", lambda _e: app.show_page(key))
        self.bind("<FocusIn>", self._on_focus)
        self.bind("<FocusOut>", self._on_focus)
        self._draw()

    def _on_enter(self, _event):
        self._hover = True
        self._draw()

    def _on_leave(self, _event):
        self._hover = False
        self._draw()

    def _on_focus(self, _event):
        self._focus = self.focus_get() is self
        self._draw()

    def set_selected(self, selected):
        self.selected = bool(selected)
        self._draw()

    def _draw(self):
        self.delete("all")
        fill = self.t.sidebar
        if self.selected:
            fill = self.t.accent_soft
        elif self._hover:
            fill = self.t.card_alt
        rounded_rect(self, 2, 3, self.WIDTH - 2, self.HEIGHT - 3, 8,
                     fill=fill, outline=fill)
        colour = self.t.accent_text if self.selected else self.t.text
        self.create_text(16, self.HEIGHT / 2, text=self.icon,
                         font=self.app.fonts["icon"], fill=colour, anchor="w")
        self.create_text(40, self.HEIGHT / 2, text=self.title,
                         font=self.app.fonts["nav"], fill=colour, anchor="w")
        if self._focus:
            rounded_rect(self, 2.5, 2.5, self.WIDTH - 2.5, self.HEIGHT - 2.5,
                         8, fill="", outline=self.t.accent, width=1)


class Sidebar(tk.Frame):
    WIDTH = 236
    NAV = [
        ("download", "\uE896", "Download"),
        ("playlists", "\uE8FD", "Playlists"),
        ("library", "\uE8F1", "Library"),
        ("tools", "\uE90F", "Tools"),
        ("settings", "\uE713", "Settings"),
        ("log", "\uE756", "Activity"),
    ]

    def __init__(self, master, app):
        super().__init__(master, bg=app.t.sidebar, width=self.WIDTH)
        self.pack_propagate(False)
        self.app = app
        self.t = app.t
        self.items = {}

        head = tk.Frame(self, bg=self.t.sidebar)
        head.pack(fill="x", padx=16, pady=(24, 20))
        logo = tk.Canvas(head, width=32, height=32, bg=self.t.sidebar,
                         highlightthickness=0, bd=0)
        rounded_rect(logo, 1, 1, 31, 31, 9, fill=self.t.accent,
                     outline=self.t.accent)
        logo.create_text(16, 16, text="♪", fill="#FFFFFF",
                         font=self.app.fonts["logo"])
        logo.pack(side="left")
        titles = tk.Frame(head, bg=self.t.sidebar)
        titles.pack(side="left", padx=(10, 0))
        label(titles, app, text=APP_NAME, font="title",
              bg=self.t.sidebar).pack(anchor="w")
        label(titles, app, text=APP_TAGLINE, font="caption", fg="text2",
              bg=self.t.sidebar).pack(anchor="w")

        nav = tk.Frame(self, bg=self.t.sidebar)
        nav.pack(fill="x", padx=12)
        pua = bool(app.fonts.get("icon_pua"))
        for key, icon, title in self.NAV:
            if not pua:
                icon = FALLBACK_ICONS.get(key, "•")
            item = NavItem(nav, app, key, icon, title)
            item.pack(fill="x", pady=1)
            self.items[key] = item

        tk.Frame(self, bg=self.t.sidebar).pack(fill="both", expand=True)

        tk.Frame(self, bg=self.t.sep, height=1).pack(fill="x", padx=16,
                                                     pady=(0, 14))
        status = tk.Frame(self, bg=self.t.sidebar)
        status.pack(fill="x", padx=18, pady=(0, 18))
        self.dot = tk.Canvas(status, width=10, height=10, bg=self.t.sidebar,
                             highlightthickness=0, bd=0)
        self._dot_item = self.dot.create_oval(1, 1, 9, 9, fill=self.t.text3,
                                              outline=self.t.text3)
        self.dot.pack(side="left", pady=(2, 0))
        self.status_var = tk.StringVar(value="Ready")
        label(status, app, textvariable=self.status_var, font="caption",
              fg="text2", bg=self.t.sidebar).pack(side="left", padx=(8, 0))
        label(self, app, text=f"Version {APP_VERSION}", font="caption",
              fg="text3", bg=self.t.sidebar).pack(anchor="w", padx=18,
                                                  pady=(0, 18))

    def set_active(self, key):
        for item_key, item in self.items.items():
            item.set_selected(item_key == key)

    def set_status(self, text):
        self.status_var.set(text)

    def set_dot(self, colour):
        try:
            self.dot.itemconfigure(self._dot_item, fill=colour, outline=colour)
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Application shell
# ---------------------------------------------------------------------------
class BrainzPodApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        icon = PROJECT_DIR / "assets" / "brainzpod.ico"
        if icon.is_file():
            try:
                self.iconbitmap(default=str(icon))
            except tk.TclError:
                pass
        self.minsize(1040, 680)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.report_callback_exception = self._on_tk_error

        self.t = DARK if detect_dark_mode() else LIGHT
        self.fonts = build_fonts(self)
        self.configure(bg=self.t.bg)

        self.busy = False
        self._closing = False
        self._proc = None
        self._proc_queue = None
        self._proc_blank = False
        self._task_queue = None
        self._log_lines = 0
        self._tag_cache = {}
        self._dot_job = None
        self._dot_phase = 0
        self._kill_job = None
        self.run_controls = []
        self.pages = {}
        self.active = None

        self._style_ttk()
        self._center(1180, 780)
        self._build()
        self._bind_keys()

        for page in self.pages.values():
            self.run_controls.extend(getattr(page, "run_controls", []))
        self.cancel_button.set_enabled(False)

        self.log("BrainzPod ready.", "muted")
        self.show_page("download")
        self.after(80, self._apply_titlebar)

    def _apply_titlebar(self):
        if sys.platform != "win32":
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if not hwnd:
                hwnd = self.winfo_id()
            dark = ctypes.c_int(1 if self.t.name == "dark" else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            for attribute, colour in ((35, self.t.bg), (36, self.t.text)):
                value = ctypes.c_int(_colorref(colour))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass

    # -- construction ----------------------------------------------------
    def _style_ttk(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        for name, trough in (("Apple.Vertical.TScrollbar", self.t.bg),
                             ("Card.Vertical.TScrollbar", self.t.card),
                             ("Console.Vertical.TScrollbar", self.t.log_bg)):
            style.configure(
                name, background=self.t.text3, troughcolor=trough,
                bordercolor=trough, arrowcolor=trough, width=10,
                arrowsize=8, relief="flat")
            style.map(name, background=[("active", self.t.text2)])

    def _center(self, width, height):
        try:
            self.update_idletasks()
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
            width = min(width, max(screen_w - 80, 720))
            height = min(height, max(screen_h - 100, 560))
            self.minsize(min(1040, width), min(680, height))
            x = max((screen_w - width) // 2, 0)
            y = max((screen_h - height) // 2 - 24, 0)
            self.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _build(self):
        shell = tk.Frame(self, bg=self.t.bg)
        shell.pack(fill="both", expand=True)

        self.sidebar = Sidebar(shell, self)
        self.sidebar.pack(side="left", fill="y")
        tk.Frame(shell, bg=self.t.sep, width=1).pack(side="left", fill="y")

        content = tk.Frame(shell, bg=self.t.bg)
        content.pack(side="left", fill="both", expand=True)
        content.rowconfigure(0, weight=1)
        content.columnconfigure(0, weight=1)

        self.download_page = DownloadPage(content, self)
        self.playlists_page = PlaylistsPage(content, self)
        self.library_page = LibraryPage(content, self)
        self.tools_page = ToolsPage(content, self)
        self.settings_page = SettingsPage(content, self)
        self.log_page = LogPage(content, self)

        for key, page in (
            ("download", self.download_page),
            ("playlists", self.playlists_page),
            ("library", self.library_page),
            ("tools", self.tools_page),
            ("settings", self.settings_page),
            ("log", self.log_page),
        ):
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page
        self.library = self.library_page
        self.cancel_button = self.log_page.app.cancel_button

    def _bind_keys(self):
        for index, key in enumerate(("download", "playlists", "library",
                                     "tools", "settings", "log"), start=1):
            self.bind(f"<Control-Key-{index}>",
                      lambda _e, k=key: self.show_page(k))
        self.bind("<Control-Key-l>", lambda _e: self.show_page("log"))
        self.bind("<Control-Key-r>", lambda _e: self.library_page.refresh(True))
        self.bind("<Control-Key-q>", lambda _e: self._on_close())

    def show_page(self, key):
        page = self.pages.get(key)
        if page is None:
            return
        page.tkraise()
        self.active = key
        self.sidebar.set_active(key)
        try:
            page.on_show()
        except Exception as exc:
            self.fail("Page error", exc)

    # -- logging ---------------------------------------------------------
    def log(self, text="", tag=None):
        if not hasattr(self, "log_text"):
            return
        try:
            at_bottom = self.log_text.yview()[1] > 0.995
            self.log_text.configure(state="normal")
            self._trim_log()
            if text:
                self.log_text.insert("end", text + "\n", tag or "body")
                self._log_lines += text.count("\n") + 1
            else:
                self.log_text.insert("end", "\n", "body")
                self._log_lines += 1
            self.log_text.configure(state="disabled")
            if at_bottom and self.follow_var.get():
                self.log_text.yview_moveto(1.0)
        except tk.TclError:
            pass

    def log_ansi(self, raw):
        if not hasattr(self, "log_text"):
            return
        text = raw.rstrip("\r\n").rstrip()
        try:
            at_bottom = self.log_text.yview()[1] > 0.995
            self.log_text.configure(state="normal")
            self._trim_log()
            if "\x1b[" in text:
                for segment, state in parse_ansi(text):
                    if not segment:
                        continue
                    self.log_text.insert("end", segment, self._tag_for(state))
            else:
                tag = heuristic_tag(text) or "body"
                self.log_text.insert("end", text, tag)
            self.log_text.insert("end", "\n", "body")
            self._log_lines += 1 + text.count("\n")
            self.log_text.configure(state="disabled")
            if at_bottom and self.follow_var.get():
                self.log_text.yview_moveto(1.0)
        except tk.TclError:
            pass

    def _trim_log(self):
        if self._log_lines > LOG_MAX_LINES:
            self.log_text.delete("1.0", f"{LOG_TRIM_LINES}.0")
            self._log_lines = max(self._log_lines - LOG_TRIM_LINES, 0)

    def _tag_for(self, state):
        fg = state["fg"]
        if fg is None and state["dim"]:
            fg = "#8E8E93"
        bg = state["bg"]
        bold = bool(state["bold"])
        italic = bool(state["italic"])
        underline = bool(state["underline"])
        key = (fg, bg, bold, italic, underline)
        name = self._tag_cache.get(key)
        if name:
            return name
        name = f"ansi{len(self._tag_cache)}"
        kwargs = {"foreground": fg or self.t.log_text}
        if bg:
            kwargs["background"] = bg
        if bold and italic:
            kwargs["font"] = self.fonts["mono_bold_italic"]
        elif bold:
            kwargs["font"] = self.fonts["mono_bold"]
        elif italic:
            kwargs["font"] = self.fonts["mono_italic"]
        if underline:
            kwargs["underline"] = True
        self.log_text.tag_configure(name, **kwargs)
        self._tag_cache[key] = name
        return name

    def clear_log(self):
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
            self._log_lines = 0
        except (AttributeError, tk.TclError):
            pass

    def show_log(self):
        self.show_page("log")

    # -- errors ----------------------------------------------------------
    def fail(self, title, exc):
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

    _fail = fail

    def _on_tk_error(self, _exc_type, exc, _tb):
        self.fail("Unexpected error", exc)

    # -- busy state ------------------------------------------------------
    def _set_busy(self, busy, label=""):
        self.busy = busy
        for control in self.run_controls:
            try:
                control.set_enabled(not busy)
            except AttributeError:
                try:
                    control.configure(state="normal" if busy is False else "disabled")
                except tk.TclError:
                    pass
            except tk.TclError:
                pass
        if hasattr(self, "cancel_button"):
            self.cancel_button.set_enabled(bool(busy and self._proc is not None))
        self.sidebar.set_status(label if busy else "Ready")
        if busy:
            if self._dot_job is None:
                self._animate_dot()
        else:
            if self._dot_job is not None:
                try:
                    self.after_cancel(self._dot_job)
                except tk.TclError:
                    pass
                self._dot_job = None
            self.sidebar.set_dot(self.t.text3)
        if hasattr(self, "playlists_page"):
            self.playlists_page._update_station_action()
            self.playlists_page._update_url_action()

    def _animate_dot(self):
        if not self.busy or self._closing:
            self._dot_job = None
            return
        self._dot_phase = (self._dot_phase + 1) % 16
        ratio = abs(8 - (self._dot_phase % 16)) / 8
        colour = self._blend(self.t.accent, self.t.text3, ratio)
        self.sidebar.set_dot(colour)
        try:
            self._dot_job = self.after(110, self._animate_dot)
        except tk.TclError:
            self._dot_job = None

    @staticmethod
    def _blend(colour_a, colour_b, ratio):
        a = [int(colour_a[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(colour_b[i:i + 2], 16) for i in (1, 3, 5)]
        mixed = [round(x + (y - x) * ratio) for x, y in zip(a, b)]
        return "#" + "".join(f"{value:02X}" for value in mixed)

    # -- subprocess runner ----------------------------------------------
    def run_command(self, args, label):
        if self.busy or self._closing:
            return
        if not SYNC_SCRIPT.is_file():
            self.fail("sync.py not found", f"Missing {SYNC_SCRIPT}")
            return

        argv = [sys.executable, "-u", str(SYNC_SCRIPT)] + [str(a) for a in args]
        display = " ".join(_display_arg(arg) for arg in args)
        self.log()
        self.log(f"{time.strftime('%H:%M:%S')}  sync.py {display}", "head")
        self.log(label, "muted")

        env = os.environ.copy()
        env.pop("NO_COLOR", None)
        env.update({
            "FORCE_COLOR": "1",
            "BRAINZPOD_GUI": "1",
            "TERM": "xterm-256color",
            "COLUMNS": "100",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        kwargs = dict(
            cwd=str(PROJECT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags
        try:
            proc = subprocess.Popen(argv, **kwargs)
        except Exception as exc:
            self.fail("Could not start sync.py", exc)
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
                text = str(payload).replace("\r", "")
                if not text.strip():
                    if self._proc_blank:
                        continue
                    self._proc_blank = True
                else:
                    self._proc_blank = False
                self.log_ansi(text)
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
            self.log(f"{time.strftime('%H:%M:%S')}  Finished (exit code 0).",
                     "ok")
        else:
            self.log(f"{time.strftime('%H:%M:%S')}  Finished with exit code "
                     f"{code}.", "err")
        try:
            self.library_page.refresh(announce=False)
        except Exception as exc:
            self.log(f"Library refresh failed: {exc}", "warn")

    def cancel_command(self):
        proc = self._proc
        if proc is None:
            return
        self.log("Cancelling command…", "warn")
        try:
            proc.terminate()
        except Exception as exc:
            self.log(f"Could not cancel: {exc}", "err")
            return
        self._kill_job = self.after(2500, self._force_kill)

    def _force_kill(self):
        self._kill_job = None
        proc = self._proc
        if proc is None:
            return
        try:
            proc.kill()
        except Exception:
            pass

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
            self.fail("The operation finished, but the result could not be shown",
                      exc)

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
                    "A library operation is still running. Wait for it to finish.",
                    parent=self)
            except tk.TclError:
                pass
            return
        self._closing = True
        if self._dot_job is not None:
            try:
                self.after_cancel(self._dot_job)
            except tk.TclError:
                pass
        try:
            self.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run_app():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    app = BrainzPodApp()
    app.mainloop()


if __name__ == "__main__":
    run_app()
