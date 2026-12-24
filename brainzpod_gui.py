#!/usr/bin/env python3
"""BrainzPod - a PyQt6 desktop app for the whole toolchain.

Pages:
  Download    a song or an album
  Playlists   several Last.fm stations at once, or playlist links from
              YouTube / Spotify / Apple Music / JioSaavn / Last.fm
  Library     tick albums and playlists to delete; everything else stays
  Tools       iTunes import, migrate, dry run, watch folder
  Settings    config.json (unknown keys and secrets preserved)
  Activity    live, colourised output from every command

Importing this module has no side effects; ``run_app()`` starts Qt.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path

from PyQt6.QtCore import (
    QEasingCurve,
    QObject,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QIntValidator,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
SYNC_SCRIPT = PROJECT_DIR / "sync.py"

APP_NAME = "BrainzPod"
APP_TAGLINE = "Music library"
APP_VERSION = "1.0"


# ---------------------------------------------------------------------------
# Theme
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
    search_bg: str
    search_border: str
    border: str
    shadow: str
    hover: str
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
    scroll: str
    scroll_hover: str
    switch_off: str


LIGHT = Theme(
    name="light",
    bg="#F5F5F7",
    sidebar="#ECECEE",
    card="#FFFFFF",
    card_alt="#F5F5F7",
    field="#FFFFFF",
    field_border="#D2D2D7",
    search_bg="#EFEFF2",
    search_border="#EFEFF2",
    border="#E3E3E6",
    shadow="#E7E7EA",
    hover="#F2F2F4",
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
    scroll="#C7C7CC",
    scroll_hover="#A8A8AE",
    switch_off="#D2D2D7",
)

DARK = Theme(
    name="dark",
    bg="#1C1C1E",
    sidebar="#232325",
    card="#2C2C2E",
    card_alt="#242426",
    field="#1C1C1E",
    field_border="#3A3A3C",
    search_bg="#1C1C1E",
    search_border="#3A3A3C",
    border="#3A3A3C",
    shadow="#101012",
    hover="#38383A",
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
    scroll="#48484A",
    scroll_hover="#636366",
    switch_off="#48484A",
)

THEME = LIGHT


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


def font_family():
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Arial"):
        if name in families:
            return name
    return "Arial"


def display_family():
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI"):
        if name in families:
            return name
    return font_family()


def mono_family():
    families = set(QFontDatabase.families())
    for name in ("Cascadia Mono", "Consolas", "Courier New"):
        if name in families:
            return name
    return "Courier New"


def icon_family():
    families = set(QFontDatabase.families())
    if "Segoe Fluent Icons" in families:
        return "Segoe Fluent Icons", True
    if "Segoe MDL2 Assets" in families:
        return "Segoe MDL2 Assets", True
    return "Segoe UI Symbol", False


def ui_font(size=10, weight=QFont.Weight.Normal, italic=False):
    f = QFont(font_family())
    f.setPointSizeF(float(size))
    f.setWeight(weight)
    f.setItalic(italic)
    return f


def title_font(size=22):
    f = QFont(display_family())
    f.setPointSizeF(float(size))
    f.setWeight(QFont.Weight.Bold)
    return f


ICON_FAMILY = "Segoe UI Symbol"
ICON_PUA = False

FALLBACK_ICONS = {
    "download": "↓",
    "playlists": "♫",
    "library": "▤",
    "tools": "⚒",
    "settings": "⚙",
    "log": "≡",
}

NAV_ICONS = {
    "download": "\uE896",
    "playlists": "\uE8FD",
    "library": "\uE8F1",
    "tools": "\uE90F",
    "settings": "\uE713",
    "log": "\uE756",
}


def build_qss(t, family):
    tokens = {**asdict(t), "font": family}
    qss = """
    QWidget { color: @text@; font-family: "@font@"; }
    QWidget#Root { background: @bg@; }
    QFrame#Sidebar { background: @sidebar@; border-right: 1px solid @sep@; }
    QLabel { background: transparent; }
    QLabel#PageTitle { color: @text@; }
    QLabel#PageSubtitle { color: @text2@; }
    QLabel#Section { color: @text@; }
    QLabel#Caption { color: @text2@; }
    QLabel#Tiny { color: @text3@; }
    QLabel#Group { color: @text3@; }
    QLabel#SidebarTitle { color: @text@; }
    QLabel#SidebarTag { color: @text2@; }

    QFrame#Card { background: @card@; border: 1px solid @border@; border-radius: 14px; }
    QFrame#Strip { background: @card_alt@; border: 1px solid @border@; border-radius: 12px; }
    QFrame#Console { background: @log_bg@; border: 1px solid @border@; border-radius: 12px; }
    QFrame#FieldBox { background: @field@; border: 1px solid @field_border@; border-radius: 10px; }
    QFrame#Divider { background: @sep@; }

    QPushButton {
        background: @button@; color: @text@; border: 1px solid @field_border@;
        border-radius: 8px; padding: 7px 16px;
    }
    QPushButton:hover { background: @button_hover@; }
    QPushButton:pressed { background: @button_pressed@; }
    QPushButton:disabled { background: @card_alt@; color: @text3@; border-color: @border@; }
    QPushButton#Primary { background: @accent@; color: @on_accent@; border-color: @accent@; }
    QPushButton#Primary:hover { background: @accent_hover@; border-color: @accent_hover@; }
    QPushButton#Primary:pressed { background: @accent_pressed@; border-color: @accent_pressed@; }
    QPushButton#Primary:disabled { background: @card_alt@; color: @text3@; border-color: @border@; }
    QPushButton#Quiet { background: transparent; color: @accent_text@; border: none; padding: 4px 8px; }
    QPushButton#Quiet:hover { background: @accent_soft@; border-radius: 7px; }
    QPushButton#Quiet:disabled { color: @text3@; background: transparent; }
    QPushButton#Danger { background: transparent; color: @red@; border: 1px solid @red@; }
    QPushButton#Danger:hover { background: @red_soft@; }
    QPushButton#Danger:disabled { color: @text3@; border-color: @border@; background: transparent; }

    QLineEdit {
        background: @field@; color: @text@; border: 1px solid @field_border@;
        border-radius: 10px; padding: 7px 11px;
        selection-background-color: @accent_soft@; selection-color: @text@;
    }
    QLineEdit:focus { border: 2px solid @accent@; padding: 6px 10px; }
    QLineEdit#Search {
        background: @search_bg@; border: 1px solid @search_border@;
        border-radius: 16px; padding: 7px 12px;
    }
    QLineEdit#Search:focus { border: 2px solid @accent@; padding: 6px 11px; }
    QLineEdit#Stepper { background: transparent; border: none; padding: 0; }

    QPlainTextEdit {
        background: @field@; color: @text@; border: 1px solid @field_border@;
        border-radius: 10px; padding: 6px;
        selection-background-color: @accent_soft@; selection-color: @text@;
    }
    QPlainTextEdit:focus { border: 2px solid @accent@; }
    QPlainTextEdit#Log {
        background: @log_bg@; color: @log_text@; border: none; padding: 4px;
    }

    QScrollArea { background: transparent; border: none; }
    QScrollArea > QWidget > QWidget { background: transparent; }
    QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 1px; }
    QScrollBar::handle:vertical { background: @scroll@; border-radius: 4px; min-height: 28px; }
    QScrollBar::handle:vertical:hover { background: @scroll_hover@; }
    QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
    QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
    QScrollBar:horizontal { background: transparent; height: 10px; }
    QScrollBar::handle:horizontal { background: @scroll@; border-radius: 4px; min-width: 28px; }

    QToolButton { background: transparent; border: none; border-radius: 7px; color: @text@; padding: 0; }
    QToolButton:hover { background: @hover@; }
    QToolButton:disabled { color: @text3@; }

    QToolTip { background: @card@; color: @text@; border: 1px solid @border@; padding: 5px 8px; }
    QMessageBox { background: @card@; }
    QDialog { background: @bg@; }
    QMenu { background: @card@; color: @text@; border: 1px solid @border@; }
    QMenu::item:selected { background: @accent_soft@; }
    """
    for key, value in tokens.items():
        qss = qss.replace(f"@{key}@", str(value))
    return qss


def make_palette(t):
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: t.bg,
        QPalette.ColorRole.WindowText: t.text,
        QPalette.ColorRole.Base: t.card,
        QPalette.ColorRole.AlternateBase: t.card_alt,
        QPalette.ColorRole.Text: t.text,
        QPalette.ColorRole.Button: t.button,
        QPalette.ColorRole.ButtonText: t.text,
        QPalette.ColorRole.Highlight: t.accent,
        QPalette.ColorRole.HighlightedText: t.on_accent,
        QPalette.ColorRole.ToolTipBase: t.card,
        QPalette.ColorRole.ToolTipText: t.text,
        QPalette.ColorRole.Mid: t.sep,
        QPalette.ColorRole.Dark: t.border,
    }
    for role, colour in roles.items():
        pal.setColor(role, QColor(colour))
    return pal


# ---------------------------------------------------------------------------
# ANSI parsing
# ---------------------------------------------------------------------------
ESC_RE = re.compile(
    r"\x1b\[([0-9;]*)m"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07]*(?:\x07|\x1b\\)"
    r"|\x1b[@-_]"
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
    for red in steps:
        for green in steps:
            for blue in steps:
                palette.append(f"#{red:02X}{green:02X}{blue:02X}")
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
                red, green, blue = codes[index + 2], codes[index + 3], codes[index + 4]
                state[target] = (f"#{max(0, min(red, 255)):02X}"
                                 f"{max(0, min(green, 255)):02X}"
                                 f"{max(0, min(blue, 255)):02X}")
                index += 4
        index += 1


def parse_ansi(text):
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
    low = line.lower()
    if re.match(r"\s*(✓|✔|finished|success)", low):
        return "ok"
    if re.search(r"error|failed|traceback|exception|✗|danger", low):
        return "err"
    if re.search(r"warning|warn|skipped|could not|no tracks|not found", low):
        return "warn"
    if re.match(r"\s*\[\d+/\d+\]", line):
        return "head"
    if re.match(r"\s*(syncing|downloading|fetching|searching|tracks found)", low):
        return "head"
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _fmt_mb(num_bytes):
    try:
        return f"{float(num_bytes) / (1024 * 1024):.1f} MB"
    except (TypeError, ValueError):
        return "0.0 MB"


def _display_arg(arg):
    text = str(arg)
    return f'"{text}"' if (" " in text or "\t" in text) else text


def _short_json(obj, limit=320):
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        text = repr(obj)
    return text if len(text) <= limit else text[:limit] + " ..."


def _read_config_silent():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _config_workers():
    data = _read_config_silent()
    try:
        return max(1, min(int(data.get("download_workers", 3)), 8))
    except (TypeError, ValueError):
        return 3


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


def _colorref(colour):
    value = colour.lstrip("#")
    red, green, blue = (int(value[index:index + 2], 16) for index in (0, 2, 4))
    return (blue << 16) | (green << 8) | red


def label(text="", name=None, wrap=False, selectable=False):
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


def divider():
    line = QFrame()
    line.setObjectName("Divider")
    line.setFixedHeight(1)
    return line


def magnifier_icon(colour):
    pixmap = QPixmap(36, 36)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(colour), 2.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawEllipse(QRectF(8, 8, 14, 14))
    painter.drawLine(QPointF(20.5, 20.5), QPointF(26, 26))
    painter.end()
    return QIcon(pixmap)


def cursor_hand(widget):
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    return widget


def confirm(parent, title, text):
    answer = QMessageBox.question(
        parent, title, text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    return answer == QMessageBox.StandardButton.Yes


def confirm_empty_library(parent, plan, selected_playlists):
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("Delete the entire library?")
    box.setText("Every track will be permanently deleted.")
    details = (f"{len(plan['deleted'])} tracks "
               f"({_fmt_mb(plan['deleted_bytes'])})")
    if selected_playlists:
        details += f" and {selected_playlists} playlist(s)"
    details += ".\n\nThis cannot be undone."
    box.setInformativeText(details)
    delete_button = box.addButton("Delete Everything",
                                  QMessageBox.ButtonRole.DestructiveRole)
    delete_button.setObjectName("Danger")
    delete_button.style().unpolish(delete_button)
    delete_button.style().polish(delete_button)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is delete_button


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------
class Card(QFrame):
    def __init__(self, object_name="Card", shadow=True, margins=(22, 20, 22, 20)):
        super().__init__()
        self.setObjectName(object_name)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*margins)
        layout.setSpacing(0)
        self.body = layout
        if shadow:
            effect = QGraphicsDropShadowEffect(self)
            effect.setBlurRadius(30)
            effect.setOffset(0, 7)
            effect.setColor(QColor(0, 0, 0, 26 if THEME.name == "light" else 110))
            self.setGraphicsEffect(effect)


class Switch(QAbstractButton):
    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(46, 26)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        cursor_hand(self)
        self._offset = 1.0 if checked else 0.0
        self._animation = QPropertyAnimation(self, b"offset", self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self):
        return QSize(46, 26)

    def _animate(self, checked):
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    @pyqtProperty(float)
    def offset(self):
        return self._offset

    @offset.setter
    def offset(self, value):
        self._offset = value
        self.update()

    def paintEvent(self, _event):
        t = THEME
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(1, 2, 44, 22)
        colour = t.accent if self.isChecked() else t.switch_off
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.drawRoundedRect(track, 11, 11)
        knob_x = 4 + 20 * self._offset
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QPen(QColor(0, 0, 0, 26), 1))
        painter.drawEllipse(QRectF(knob_x, 4, 18, 18))
        if self.hasFocus():
            pen = QPen(QColor(t.accent), 2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(0, 1, 46, 24), 12, 12)


class CheckRow(QAbstractButton):
    """A list row with a painted Apple checkbox."""

    def __init__(self, title, subtitle="", checked=False, divider_line=True,
                 parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self._title = title
        self._subtitle = subtitle
        self._divider = divider_line
        self._title_font = ui_font(10, QFont.Weight.DemiBold)
        self._sub_font = ui_font(8.5)
        self.setMinimumHeight(56 if subtitle else 44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        cursor_hand(self)
        if title:
            self.setToolTip(title)

    def sizeHint(self):
        return QSize(200, 56 if self._subtitle else 44)

    def enterEvent(self, _event):
        self.update()

    def leaveEvent(self, _event):
        self.update()

    def paintEvent(self, _event):
        t = THEME
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.hover))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 2, -4, -2), 8, 8)

        box = QRectF(14, (self.height() - 18) / 2, 18, 18)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(box, 5, 5)
            tick = QPainterPath()
            tick.moveTo(box.left() + 4.5, box.center().y() + 0.2)
            tick.lineTo(box.left() + 7.4, box.bottom() - 4.4)
            tick.lineTo(box.right() - 4.0, box.top() + 5.0)
            pen = QPen(QColor("#FFFFFF"), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(tick)
        else:
            painter.setPen(QPen(QColor(t.field_border), 1.2))
            painter.setBrush(QColor(t.card))
            painter.drawRoundedRect(box, 5, 5)

        text_x = 46
        text_width = max(self.width() - text_x - 16, 20)
        painter.setFont(self._title_font)
        painter.setPen(QColor(t.text))
        metrics = QFontMetrics(self._title_font)
        title = metrics.elidedText(self._title, Qt.TextElideMode.ElideRight, text_width)
        if self._subtitle:
            painter.drawText(QPointF(text_x, 24), title)
            painter.setFont(self._sub_font)
            painter.setPen(QColor(t.text2))
            metrics = QFontMetrics(self._sub_font)
            sub = metrics.elidedText(self._subtitle, Qt.TextElideMode.ElideRight,
                                     text_width)
            painter.drawText(QPointF(text_x, 41), sub)
        else:
            painter.drawText(QPointF(text_x, self.height() / 2 + 4), title)

        if self._divider:
            painter.setPen(QPen(QColor(t.sep), 1))
            painter.drawLine(QPointF(text_x, self.height() - 0.5),
                             QPointF(self.width() - 14, self.height() - 0.5))

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(t.accent), 1.5))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)


class NavButton(QAbstractButton):
    HEIGHT = 38

    def __init__(self, key, icon, text, parent=None):
        super().__init__(parent)
        self.key = key
        self.icon_glyph = icon
        self.text_label = text
        self.setCheckable(True)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        cursor_hand(self)
        self._icon_font = QFont(ICON_FAMILY, 12)
        self._text_font = ui_font(10, QFont.Weight.Medium)

    def sizeHint(self):
        return QSize(204, self.HEIGHT)

    def enterEvent(self, _event):
        self.update()

    def leaveEvent(self, _event):
        self.update()

    def paintEvent(self, _event):
        t = THEME
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 1, -2, -1)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(rect, 9, 9)
            colour = QColor("#FFFFFF")
        elif self.underMouse():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.hover))
            painter.drawRoundedRect(rect, 9, 9)
            colour = QColor(t.text)
        else:
            colour = QColor(t.text)

        painter.setFont(self._icon_font)
        painter.setPen(colour)
        painter.drawText(QPointF(18, self.HEIGHT / 2 + 5), self.icon_glyph)
        painter.setFont(self._text_font)
        painter.drawText(QPointF(44, self.HEIGHT / 2 + 4), self.text_label)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#FFFFFF" if self.isChecked() else t.accent), 1.4))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 8, 8)


class SearchField(QLineEdit):
    def __init__(self, placeholder="Search", parent=None):
        super().__init__(parent)
        self.setObjectName("Search")
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setMinimumHeight(34)
        self.addAction(magnifier_icon(THEME.text3),
                       QLineEdit.ActionPosition.LeadingPosition)


class Stepper(QWidget):
    def __init__(self, value=20, minimum=1, maximum=999, parent=None):
        super().__init__(parent)
        self.minimum = minimum
        self.maximum = maximum
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)

        frame = QFrame()
        frame.setObjectName("FieldBox")
        frame.setFixedHeight(34)
        inner = QHBoxLayout(frame)
        inner.setContentsMargins(4, 0, 4, 0)
        inner.setSpacing(0)

        self.minus = QToolButton()
        self.minus.setText("−")
        self.minus.setFixedSize(26, 26)
        self.minus.setFont(ui_font(13, QFont.Weight.DemiBold))
        cursor_hand(self.minus)
        self.value = QLineEdit(str(value))
        self.value.setObjectName("Stepper")
        self.value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value.setFixedWidth(42)
        self.value.setFont(ui_font(10, QFont.Weight.DemiBold))
        self.plus = QToolButton()
        self.plus.setText("+")
        self.plus.setFixedSize(26, 26)
        self.plus.setFont(ui_font(13, QFont.Weight.DemiBold))
        cursor_hand(self.plus)

        inner.addWidget(self.minus)
        inner.addWidget(self.value)
        inner.addWidget(self.plus)
        box.addWidget(frame)
        self.minus.clicked.connect(self._dec)
        self.plus.clicked.connect(self._inc)
        self.value.editingFinished.connect(self._clamp)

        validator = QIntValidator(minimum, maximum, self)
        self.value.setValidator(validator)

    def setValue(self, value):
        self.value.setText(str(int(value)))

    def value_(self):
        try:
            return max(self.minimum, min(int(self.value.text()), self.maximum))
        except (TypeError, ValueError):
            return self.minimum

    def _clamp(self):
        self.value.setText(str(self.value_()))

    def _dec(self):
        self.setValue(max(self.minimum, self.value_() - 1))

    def _inc(self):
        self.setValue(min(self.maximum, self.value_() + 1))


try:
    from PyQt6.QtGui import QIntValidator as _IntValidator
except ImportError:  # pragma: no cover
    _IntValidator = None


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------
class CommandWorker(QObject):
    line = pyqtSignal(str)
    done = pyqtSignal(int)

    def __init__(self, args):
        super().__init__()
        self.args = args
        self._process = None
        self._cancelled = False

    def start(self):
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            console_python = exe.with_name("python.exe")
            if console_python.is_file():
                exe = console_python
        argv = [str(exe), "-u", str(SYNC_SCRIPT)] + [str(a) for a in self.args]
        if not any(a == "--workers" for a in argv) and not any(
                a in ("migrate", "import", "watch", "--refresh-all-lyrics",
                      "--refresh-lyrics") for a in argv):
            argv += ["--workers", str(_config_workers())]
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
            bufsize=0,
            env=env,
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flags:
            kwargs["creationflags"] = flags
        try:
            self._process = subprocess.Popen(argv, **kwargs)
        except Exception as exc:
            self.line.emit(f"[gui] could not start sync.py: {exc}\n")
            self.done.emit(-1)
            return
        try:
            for raw in iter(self._process.stdout.readline, b""):
                self.line.emit(raw.decode("utf-8", "replace"))
        except Exception as exc:
            self.line.emit(f"[gui] read error: {exc}\n")
        finally:
            try:
                code = self._process.wait()
            except Exception:
                code = -1
            self.done.emit(code)

    def cancel(self):
        self._cancelled = True
        if self._process is not None:
            try:
                self._process.terminate()
            except Exception:
                pass


class TaskWorker(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, func):
        super().__init__()
        self.func = func

    def start(self):
        try:
            self.done.emit(self.func())
        except Exception as exc:
            self.failed.emit(str(exc))


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
class Page(QWidget):
    def __init__(self, title, subtitle=""):
        super().__init__()
        self.run_controls = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QWidget()
        head = QHBoxLayout(header)
        head.setContentsMargins(34, 28, 34, 16)
        left = QVBoxLayout()
        left.setSpacing(3)
        self.title_label = label(title, "PageTitle")
        self.title_label.setFont(title_font(22))
        self.subtitle_label = label(subtitle, "PageSubtitle")
        self.subtitle_label.setFont(ui_font(10))
        left.addWidget(self.title_label)
        left.addWidget(self.subtitle_label)
        head.addLayout(left)
        head.addStretch(1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        head.addLayout(self.actions)
        outer.addWidget(header)

        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(34, 0, 34, 28)
        self.body.setSpacing(0)
        outer.addWidget(body, 1)
        self.setLayout(outer)

    def set_subtitle(self, text):
        self.subtitle_label.setText(text)

    def on_show(self):
        pass


def primary_button(text, callback):
    button = QPushButton(text)
    button.setObjectName("Primary")
    button.setMinimumHeight(36)
    button.setFont(ui_font(10, QFont.Weight.DemiBold))
    cursor_hand(button)
    button.clicked.connect(callback)
    return button


def secondary_button(text, callback):
    button = QPushButton(text)
    button.setMinimumHeight(34)
    button.setFont(ui_font(10, QFont.Weight.DemiBold))
    cursor_hand(button)
    button.clicked.connect(callback)
    return button


def quiet_button(text, callback):
    button = QPushButton(text)
    button.setObjectName("Quiet")
    button.setFont(ui_font(10, QFont.Weight.DemiBold))
    cursor_hand(button)
    button.clicked.connect(callback)
    return button


def danger_button(text, callback):
    button = QPushButton(text)
    button.setObjectName("Danger")
    button.setMinimumHeight(34)
    button.setFont(ui_font(10, QFont.Weight.DemiBold))
    cursor_hand(button)
    button.clicked.connect(callback)
    return button


class DownloadPage(Page):
    def __init__(self, app):
        super().__init__("Download", "Add a song or an album to your library.")
        self.app = app
        config = _read_config_silent()
        self.song_var = ""
        self.album_var = ""
        self.embed_switch = None
        self._build(config)

    def _build(self, config):
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)

        song_card = Card()
        song = song_card.body
        title = label("Song", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        song.addWidget(title)
        caption = label("Adds a single track to your library.", "Caption")
        caption.setFont(ui_font(8.5))
        song.addWidget(caption)
        song.addSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.song_field = QLineEdit()
        self.song_field.setPlaceholderText("Song title and artist")
        self.song_field.setMinimumHeight(36)
        self.song_field.returnPressed.connect(self.download_song)
        row.addWidget(self.song_field, 1)
        self.btn_song = primary_button("Download", self.download_song)
        self.btn_song.setMinimumHeight(36)
        row.addWidget(self.btn_song)
        song.addLayout(row)
        self.song_error = label("", "Caption")
        self.song_error.setStyleSheet(f"color: {THEME.red};")
        self.song_error.setFont(ui_font(8.5))
        self.song_error.hide()
        song.addWidget(self.song_error)
        self.song_field.textChanged.connect(self._clear_song_error)
        self.body.addWidget(song_card)
        self.body.addSpacing(16)

        album_card = Card()
        album = album_card.body
        title = label("Album", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        album.addWidget(title)
        caption = label("Downloads the full tracklist with metadata.", "Caption")
        caption.setFont(ui_font(8.5))
        album.addWidget(caption)
        album.addSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.album_field = QLineEdit()
        self.album_field.setPlaceholderText("Album title and artist")
        self.album_field.setMinimumHeight(36)
        self.album_field.returnPressed.connect(self.download_album)
        row.addWidget(self.album_field, 1)
        self.btn_album = primary_button("Download", self.download_album)
        self.btn_album.setMinimumHeight(36)
        row.addWidget(self.btn_album)
        album.addLayout(row)
        self.album_error = label("", "Caption")
        self.album_error.setStyleSheet(f"color: {THEME.red};")
        self.album_error.setFont(ui_font(8.5))
        self.album_error.hide()
        album.addWidget(self.album_error)
        self.album_field.textChanged.connect(self._clear_album_error)
        self.body.addWidget(album_card)
        self.body.addSpacing(16)

        options = Card()
        row = QHBoxLayout()
        row.setSpacing(14)
        self.embed_switch = Switch(bool(config.get("embed_lyrics", True)))
        row.addWidget(self.embed_switch)
        text = QVBoxLayout()
        text.setSpacing(1)
        title = label("Embed lyrics")
        title.setFont(ui_font(10))
        caption = label("Adds synced lyrics when the source has them.", "Caption")
        caption.setFont(ui_font(8.5))
        text.addWidget(title)
        text.addWidget(caption)
        row.addLayout(text)
        row.addStretch(1)
        options.body.addLayout(row)
        self.body.addWidget(options)
        self.body.addSpacing(16)

        summary = Card()
        row = QHBoxLayout()
        row.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(2)
        title = label("Your library", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        self.library_summary = label("Loading…", "Caption")
        self.library_summary.setFont(ui_font(8.5))
        text.addWidget(title)
        text.addWidget(self.library_summary)
        row.addLayout(text)
        row.addStretch(1)
        self.btn_open = quiet_button("Open folder", self.open_folder)
        self.btn_manage = secondary_button("Manage", lambda: self.app.show_page("library"))
        row.addWidget(self.btn_open)
        row.addWidget(self.btn_manage)
        summary.body.addLayout(row)
        self.body.addWidget(summary)
        self.body.addSpacing(16)

        hint = label("Downloads run in the background. Follow progress in Activity.",
                     "Caption")
        hint.setFont(ui_font(8.5))
        self.body.addWidget(hint)
        self.body.addStretch(1)

        self.run_controls = [self.btn_song, self.btn_album]

    def showEvent(self, event):
        super().showEvent(event)
        self.update_summary()

    def update_summary(self):
        try:
            import library_manager as core
            lib, playlists = core.load_state()
            tracks = len(lib.get("tracks", {}))
            albums = len(core.album_catalog(lib))
            self.library_summary.setText(
                f"{tracks} track{'' if tracks == 1 else 's'} · "
                f"{albums} album{'' if albums == 1 else 's'} · "
                f"{len(playlists)} playlist"
                f"{'' if len(playlists) == 1 else 's'}")
        except Exception as exc:
            self.library_summary.setText(f"Library unavailable: {exc}")

    def _clear_song_error(self, *_args):
        self.song_error.hide()

    def _clear_album_error(self, *_args):
        self.album_error.hide()

    def download_song(self):
        query = self.song_field.text().strip()
        if not query:
            self.song_error.setText("Enter a song name.")
            self.song_error.show()
            self.song_field.setFocus()
            return
        args = ["song", query]
        if self.embed_switch is not None and not self.embed_switch.isChecked():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download song "{query}"')

    def download_album(self):
        query = self.album_field.text().strip()
        if not query:
            self.album_error.setText("Enter an album name.")
            self.album_error.show()
            self.album_field.setFocus()
            return
        args = ["album", query]
        if self.embed_switch is not None and not self.embed_switch.isChecked():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Download album "{query}"')

    def open_folder(self):
        try:
            import sync
            path = sync.MUSIC_DIR
        except Exception as exc:
            self.app.fail("Could not find the music folder", exc)
            return
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            QMessageBox.information(self, "Not available",
                                    "Opening folders is Windows-only.")
            return
        if not Path(path).is_dir():
            QMessageBox.warning(self, "Folder not found",
                                f"{path}\n\nThe folder does not exist yet.")
            return
        try:
            startfile(str(path))
        except Exception as exc:
            self.app.fail("Could not open the music folder", exc)


class PlaylistsPage(Page):
    STATIONS = [
        ("weekly", "Weekly Chart", "Your week's top tracks", "--weekly"),
        ("mix", "Mix", "Favourites plus new finds", "--mix"),
        ("neighbours", "Neighbours", "Similar listeners' tracks", "--neighbours"),
        ("recommendations", "Recommendations", "Personalised picks", "--recommendations"),
        ("library", "Library Rotation", "From your Last.fm library", "--library"),
        ("obsessions", "Obsessions", "Tracks you marked as obsessions", "--obsessions"),
    ]

    def __init__(self, app):
        super().__init__("Playlists", "Sync several stations at once, or import links.")
        self.app = app
        config = _read_config_silent()
        try:
            default_limit = max(int(config.get("playlist_limit", 20)), 1)
        except (TypeError, ValueError):
            default_limit = 20
        self.station_rows = {}
        self.embed_switch = None
        self._build(default_limit, bool(config.get("embed_lyrics", True)))

    def _build(self, limit, embed):
        body = QHBoxLayout()
        body.setSpacing(16)
        self.body.addLayout(body, 1)

        left = Card()
        left.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        stations = left.body
        title = label("Last.fm stations", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        stations.addWidget(title)
        caption = label("Select one or more. Each becomes its own playlist.", "Caption")
        caption.setFont(ui_font(8.5))
        stations.addWidget(caption)
        stations.addSpacing(6)

        station_scroll = QScrollArea()
        station_scroll.setWidgetResizable(True)
        station_scroll.setFrameShape(QFrame.Shape.NoFrame)
        station_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        station_content = QWidget()
        rows = QVBoxLayout(station_content)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        for key, name, description, _flag in self.STATIONS[:-1]:
            row = CheckRow(name, description, divider_line=True)
            self.station_rows[key] = row
            row.toggled.connect(self._update_station_action)
            rows.addWidget(row)
        last = CheckRow(self.STATIONS[-1][1], self.STATIONS[-1][2], divider_line=False)
        self.station_rows[self.STATIONS[-1][0]] = last
        last.toggled.connect(self._update_station_action)
        rows.addWidget(last)
        rows.addStretch(1)
        station_scroll.setWidget(station_content)
        stations.addWidget(station_scroll, 1)
        stations.addWidget(divider())
        stations.addSpacing(10)

        limit_row = QHBoxLayout()
        limit_row.setSpacing(8)
        limit_label = label("Limit")
        limit_label.setFont(ui_font(10))
        self.limit = Stepper(limit)
        limit_row.addWidget(limit_label)
        limit_row.addWidget(self.limit)
        limit_caption = label("tracks per playlist", "Caption")
        limit_caption.setFont(ui_font(8.5))
        limit_row.addWidget(limit_caption)
        limit_row.addStretch(1)
        stations.addLayout(limit_row)
        stations.addSpacing(10)

        lyric_row = QHBoxLayout()
        lyric_row.setSpacing(10)
        self.embed_switch = Switch(embed)
        lyric_row.addWidget(self.embed_switch)
        lyric_label = label("Embed lyrics", "Caption")
        lyric_label.setFont(ui_font(8.5))
        lyric_row.addWidget(lyric_label)
        lyric_row.addStretch(1)
        stations.addLayout(lyric_row)
        stations.addSpacing(14)

        self.btn_stations = primary_button("Download playlists", self.run_stations)
        self.btn_stations.setMinimumWidth(210)
        stations.addWidget(self.btn_stations, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(left, 6)

        right = QVBoxLayout()
        right.setSpacing(12)

        link_card = Card(margins=(18, 16, 18, 16))
        link = link_card.body
        title = label("From a link", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        link.addWidget(title)
        caption = label(
            "Paste playlist links, one per line. YouTube, Spotify, Apple Music, "
            "JioSaavn and Last.fm.", "Caption", wrap=True)
        caption.setFont(ui_font(8.5))
        link.addWidget(caption)
        link.addSpacing(8)
        self.urls_box = QPlainTextEdit()
        self.urls_box.setPlaceholderText(
            "https://open.spotify.com/playlist/…")
        self.urls_box.setFixedHeight(92)
        self.urls_box.textChanged.connect(self._update_url_action)
        link.addWidget(self.urls_box)
        line = QHBoxLayout()
        line.setSpacing(8)
        self.url_error = label("", "Caption")
        self.url_error.setStyleSheet(f"color: {THEME.red};")
        self.url_error.setFont(ui_font(8.5))
        self.url_error.hide()
        link.addWidget(self.url_error)
        link.addSpacing(8)
        self.btn_urls = primary_button("Import playlists", self.run_urls)
        self.btn_urls.setMinimumWidth(180)
        line.addWidget(self.btn_urls)
        line.addStretch(1)
        link.addLayout(line)
        right.addWidget(link_card)

        artist_card = Card(margins=(18, 14, 18, 14))
        artist = artist_card.body
        title = label("Artist radio", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        artist.addWidget(title)
        caption = label("A station built around one artist.", "Caption")
        caption.setFont(ui_font(8.5))
        artist.addWidget(caption)
        artist.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.artist_field = QLineEdit()
        self.artist_field.setPlaceholderText("Artist name")
        self.artist_field.setMinimumHeight(36)
        self.artist_field.returnPressed.connect(self.run_artist)
        row.addWidget(self.artist_field, 1)
        self.btn_artist = secondary_button("Create", self.run_artist)
        row.addWidget(self.btn_artist)
        artist.addLayout(row)
        right.addWidget(artist_card)

        lyrics_card = Card(margins=(18, 14, 18, 14))
        lyrics = lyrics_card.body
        row = QHBoxLayout()
        row.setSpacing(10)
        text = QVBoxLayout()
        text.setSpacing(1)
        title = label("Lyrics", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        caption = label("Re-fetch synced lyrics for every track.", "Caption")
        caption.setFont(ui_font(8.5))
        text.addWidget(title)
        text.addWidget(caption)
        row.addLayout(text, 1)
        self.btn_lyrics = secondary_button("Refresh", self.refresh_all_lyrics)
        row.addWidget(self.btn_lyrics)
        lyrics.addLayout(row)
        right.addWidget(lyrics_card)
        right.addStretch(1)

        right_widget = QWidget()
        right_widget.setLayout(right)
        right_widget.setSizePolicy(QSizePolicy.Policy.Preferred,
                                   QSizePolicy.Policy.Expanding)
        body.addWidget(right_widget, 5)

        self.run_controls = [self.btn_stations, self.btn_urls, self.btn_artist,
                             self.btn_lyrics]
        self._update_station_action()
        self._update_url_action()

    def _selected_flags(self):
        return [flag for key, _name, _desc, flag in self.STATIONS
                if self.station_rows[key].isChecked()]

    def _update_station_action(self):
        count = len(self._selected_flags())
        self.btn_stations.setText(
            f"Download {count} playlist{'' if count == 1 else 's'}")
        self.btn_stations.setEnabled(count > 0 and not self.app.busy)

    def _limit(self):
        value = self.limit.value_()
        if value < 1:
            QMessageBox.warning(self, "Invalid limit",
                                "Limit must be a whole number of at least 1.")
            return None
        return value

    def run_stations(self):
        flags = self._selected_flags()
        if not flags:
            return
        limit = self._limit()
        if limit is None:
            return
        args = list(flags) + ["--limit", str(limit)]
        if not self.embed_switch.isChecked():
            args.append("--no-lyrics")
        names = [name for key, name, _d, _f in self.STATIONS
                 if self.station_rows[key].isChecked()]
        self.app.run_command(args, "Stations: " + ", ".join(names))

    def _url_lines(self):
        return [line.strip() for line in self.urls_box.toPlainText().splitlines()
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
        good, bad = self._split_urls()
        self.btn_urls.setText(
            f"Import {len(good)} playlist{'' if len(good) == 1 else 's'}")
        self.btn_urls.setEnabled(bool(good) and not self.app.busy)
        # A disabled button never emits clicked(), so show the reason inline:
        # otherwise a mistyped or unsupported link looks like a dead button.
        if bad and not good:
            self._set_url_error("Unsupported link: " + bad[0])
        elif self.url_error.isVisible():
            self.url_error.hide()

    def _set_url_error(self, message):
        self.url_error.setText(message)
        self.url_error.setVisible(bool(message))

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
        if not self.embed_switch.isChecked():
            args.append("--no-lyrics")
        self.app.run_command(args, f"Import {len(good)} playlist link(s)")

    def run_artist(self):
        artist = self.artist_field.text().strip()
        if not artist:
            QMessageBox.information(self, "Artist needed",
                                    "Type an artist name first.")
            return
        limit = self._limit()
        if limit is None:
            return
        args = ["--artist", artist, "--limit", str(limit)]
        if not self.embed_switch.isChecked():
            args.append("--no-lyrics")
        self.app.run_command(args, f'Artist radio "{artist}"')

    def refresh_all_lyrics(self):
        self.app.run_command(["--refresh-all-lyrics"], "Refresh all lyrics")

    def set_limit(self, value):
        self.limit.setValue(value)

    def on_show(self):
        self._update_station_action()
        self._update_url_action()


class LibraryPage(Page):
    def __init__(self, app):
        super().__init__("Library", "Loading…")
        self.app = app
        self.core = None
        self.lib = {"tracks": {}}
        self.playlists = {}
        self.album_items = []
        self.playlist_items = []
        self.album_rows = []
        self.playlist_rows = []
        self.search_text = ""
        self.summary_text = "Nothing previewed yet."
        self._build()
        self.refresh()

    def _build(self):
        self.btn_refresh = secondary_button("Refresh", lambda: self.refresh(True))
        self.actions.addWidget(self.btn_refresh)

        layout = QVBoxLayout()
        layout.setSpacing(16)
        self.body.addLayout(layout, 1)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        layout.addLayout(columns, 1)

        left = Card()
        left.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        left_body = left.body
        head = QHBoxLayout()
        title = label("Albums", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        head.addWidget(title)
        head.addStretch(1)
        self.album_count = label("0 selected", "Caption")
        self.album_count.setFont(ui_font(8.5))
        head.addWidget(self.album_count)
        left_body.addLayout(head)
        left_body.addSpacing(12)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search = SearchField("Search")
        self.search.textChanged.connect(self._on_search)
        search_row.addWidget(self.search, 1)
        self.btn_all = quiet_button("Select all",
                                    lambda: self._set_all_visible(True))
        self.btn_none = quiet_button("Clear",
                                     lambda: self._set_all_visible(False))
        search_row.addWidget(self.btn_all)
        search_row.addWidget(self.btn_none)
        left_body.addLayout(search_row)
        left_body.addSpacing(8)

        self.album_scroll = QScrollArea()
        self.album_scroll.setWidgetResizable(True)
        self.album_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.album_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.album_content = QWidget()
        self.album_layout = QVBoxLayout(self.album_content)
        self.album_layout.setContentsMargins(0, 0, 0, 0)
        self.album_layout.setSpacing(0)
        self.album_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.album_scroll.setWidget(self.album_content)
        left_body.addWidget(self.album_scroll, 1)

        caption = label("Tick albums to delete. Everything else is kept.", "Caption")
        caption.setFont(ui_font(8.5))
        left_body.addWidget(caption)
        columns.addWidget(left, 3)

        right = QVBoxLayout()
        right.setSpacing(12)

        play_card = Card(margins=(18, 16, 18, 16))
        play = play_card.body
        head = QHBoxLayout()
        title = label("Playlists", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        head.addWidget(title)
        head.addStretch(1)
        self.playlist_count = label("0 selected", "Caption")
        self.playlist_count.setFont(ui_font(8.5))
        head.addWidget(self.playlist_count)
        play.addLayout(head)
        caption = label("Tick playlists to delete. Their files go; songs stay.",
                        "Caption", wrap=True)
        caption.setFont(ui_font(8.5))
        play.addWidget(caption)
        play.addSpacing(6)

        self.playlist_scroll = QScrollArea()
        self.playlist_scroll.setWidgetResizable(True)
        self.playlist_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.playlist_scroll.setFixedHeight(140)
        self.playlist_content = QWidget()
        self.playlist_layout = QVBoxLayout(self.playlist_content)
        self.playlist_layout.setContentsMargins(0, 0, 0, 0)
        self.playlist_layout.setSpacing(0)
        self.playlist_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.playlist_scroll.setWidget(self.playlist_content)
        play.addWidget(self.playlist_scroll)
        right.addWidget(play_card)

        options = Card(margins=(16, 14, 16, 14))
        row = QHBoxLayout()
        row.setSpacing(14)
        self.itunes_switch = Switch(False)
        row.addWidget(self.itunes_switch)
        text = QVBoxLayout()
        text.setSpacing(1)
        title = label("Update iTunes")
        title.setFont(ui_font(10))
        caption = label("Remove deleted tracks from iTunes afterwards.",
                        "Caption", wrap=True)
        caption.setFont(ui_font(8.5))
        text.addWidget(title)
        text.addWidget(caption)
        row.addLayout(text)
        row.addStretch(1)
        options.body.addLayout(row)
        right.addWidget(options)

        self.btn_preview = secondary_button("Preview", self.preview)
        self.btn_delete = danger_button("Delete selected", self.delete_selected)
        right.addWidget(self.btn_preview)
        right.addWidget(self.btn_delete)
        right.addStretch(1)

        right_widget = QWidget()
        right_widget.setLayout(right)
        right_widget.setSizePolicy(QSizePolicy.Policy.Preferred,
                                   QSizePolicy.Policy.Expanding)
        columns.addWidget(right_widget, 2)

        strip = Card("Strip", margins=(14, 10, 14, 10))
        self.summary = label(self.summary_text, "Caption", wrap=True)
        self.summary.setFont(ui_font(8.5))
        strip.body.addWidget(self.summary)
        layout.addWidget(strip)

        self.run_controls = [self.btn_refresh, self.btn_preview, self.btn_delete]
        self.btn_delete.setEnabled(False)

    def _ensure_core(self):
        if self.core is not None:
            return True
        try:
            import library_manager as core
            self.core = core
            return True
        except Exception as exc:
            self.set_subtitle("Library unavailable")
            self.summary.setText(f"Library manager unavailable: {exc}")
            self.app.log(f"Library manager unavailable: {exc}", "err")
            return False

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def refresh(self, announce=False):
        if self.app.busy or not self._ensure_core():
            return
        checked = set(self.get_delete_albums())
        selected = set(self.get_delete_playlists())
        try:
            lib, playlists = self.core.load_state()
            album_items = self.core.album_catalog(lib)
            playlist_items = self.core.playlist_catalog(playlists, lib)
        except Exception as exc:
            self.summary.setText(f"Could not load the library: {exc}")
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

        self._clear_layout(self.album_layout)
        self.album_rows = []
        if not album_items:
            empty = label("No albums yet. Download something first.", "Caption")
            empty.setFont(ui_font(8.5))
            self.album_layout.addWidget(empty)
        for index, item in enumerate(album_items):
            text = self._album_selection(item)
            row = CheckRow(item["album"] or "Unknown album",
                           f'{item["artist"] or "Unknown artist"} · '
                           f'{item["count"]} track{"" if item["count"] == 1 else "s"}',
                           checked=text in checked,
                           divider_line=index < len(album_items) - 1)
            row.search = f'{item["artist"]} {item["album"]}'.lower()
            row.toggled.connect(self._update_counts)
            self.album_layout.addWidget(row)
            self.album_rows.append((text, row))
        self.album_layout.addStretch(1)

        self._clear_layout(self.playlist_layout)
        self.playlist_rows = []
        if not playlist_items:
            empty = label("No playlists.", "Caption")
            empty.setFont(ui_font(8.5))
            self.playlist_layout.addWidget(empty)
        for index, item in enumerate(playlist_items):
            row = CheckRow(item["name"],
                           f'{item["mapped"]}/{item["count"]} tracks · '
                           f'{item["filename"]}',
                           checked=item["filename"] in selected,
                           divider_line=index < len(playlist_items) - 1)
            row.toggled.connect(self._update_counts)
            self.playlist_layout.addWidget(row)
            self.playlist_rows.append((item["filename"], row))
        self.playlist_layout.addStretch(1)

        self._apply_filter()
        self._update_counts()
        if announce:
            self.app.log(f"Library loaded: {tracks} tracks, "
                         f"{len(album_items)} albums, "
                         f"{len(playlist_items)} playlists.", "muted")

    def _album_selection(self, item):
        separator = getattr(self.core, "ALBUM_SEP", "|")
        return f'{item["artist"]}{separator}{item["album"]}'

    def _on_search(self, text):
        self.search_text = text.strip().lower()
        self._apply_filter()

    def _apply_filter(self):
        shown = 0
        for _text, row in self.album_rows:
            visible = not self.search_text or self.search_text in row.search
            row.setVisible(visible)
            shown += 1 if visible else 0
        self.album_count.setText(
            f"{self._checked_album_count()} selected"
            + (f" · {shown} shown" if shown != len(self.album_rows) else ""))

    def _set_all_visible(self, value):
        for _text, row in self.album_rows:
            if not self.search_text or self.search_text in row.search:
                row.setChecked(bool(value))
        self._update_counts()

    def _checked_album_count(self):
        return sum(1 for _t, row in self.album_rows if row.isChecked())

    def get_delete_albums(self):
        return [text for text, row in self.album_rows if row.isChecked()]

    def get_delete_playlists(self):
        return [name for name, row in self.playlist_rows if row.isChecked()]

    def _update_counts(self):
        checked = self._checked_album_count()
        shown = sum(1 for _t, row in self.album_rows if not row.isHidden())
        text = f"{checked} selected"
        if shown != len(self.album_rows):
            text += f" · {shown} shown"
        self.album_count.setText(text)
        selected = len(self.get_delete_playlists())
        self.playlist_count.setText(f"{selected} selected")
        self.btn_delete.setEnabled(
            not self.app.busy and bool(checked or selected))

    def _build_plan(self):
        delete_albums = set(self.get_delete_albums())
        delete_playlists = set(self.get_delete_playlists())
        if not delete_albums and not delete_playlists:
            QMessageBox.information(self, "Nothing selected",
                                    "Tick the albums or playlists you want to delete.")
            return None
        keep_albums = [
            self._album_selection(item) for item in self.album_items
            if self._album_selection(item) not in delete_albums
        ]
        keep_playlists = [
            item["filename"] for item in self.playlist_items
            if item["filename"] not in delete_playlists
        ]
        try:
            lib, state = self.core.load_state()
            return self.core.plan_prune(
                lib, state, keep_albums, keep_playlists,
                protect_playlist_tracks=False, allow_empty=True)
        except Exception as exc:
            self.summary.setText(f"Could not plan the change: {exc}")
            self.app.fail("Could not plan the change", exc)
            return None

    def _selected_album_names(self):
        delete_albums = set(self.get_delete_albums())
        return [
            f'{item["artist"] or "Unknown artist"} — '
            f'{item["album"] or "Unknown album"} ({item["count"]})'
            for item in self.album_items
            if self._album_selection(item) in delete_albums
        ]

    def preview(self):
        if self.app.busy:
            return
        plan = self._build_plan()
        if plan is None:
            return
        log = self.app.log
        log()
        log("LIBRARY PREVIEW · nothing has been changed", "head")
        log(f'Selected albums:    {len(self.get_delete_albums())}')
        log(f'Selected playlists: {len(self.get_delete_playlists())}')
        log(f'Kept tracks:        {len(plan["kept"])}')
        log(f'Delete:             {len(plan["deleted"])} files '
            f'({_fmt_mb(plan["deleted_bytes"])})', "warn")
        log(f'Missing files:      {len(plan["missing"])}')
        log(f'Playlists left:     {len(plan["kept_playlists"])} of '
            f'{len(self.playlists)}')
        for line in self._selected_album_names()[:12]:
            log(f'  – {line}', "muted")
        for warning in plan["warnings"][:10]:
            log(f'  ! {warning}', "warn")
        for item in plan["deleted"][:12]:
            log(f'  – {item["artist"] or "?"} — {item["title"]}', "muted")
        remaining = len(plan["deleted"]) - 12
        if remaining > 0:
            log(f'  … {remaining} more', "muted")
        self.summary.setText(
            f'Preview: delete {len(plan["deleted"])} tracks '
            f'({_fmt_mb(plan["deleted_bytes"])}) · keep '
            f'{len(plan["kept"])} · nothing changed.')
        log("Preview only — nothing was deleted.", "muted")

    def delete_selected(self):
        if self.app.busy:
            return
        plan = self._build_plan()
        if plan is None:
            return
        selected_albums = len(self.get_delete_albums())
        selected_playlists = len(self.get_delete_playlists())
        if not plan["kept"]:
            if not confirm_empty_library(self, plan, selected_playlists):
                self.app.log("Delete cancelled.", "muted")
                self.summary.setText("Delete cancelled. Nothing changed.")
                return
        else:
            if plan["deleted"]:
                headline = (f'Permanently delete {len(plan["deleted"])} tracks '
                            f'({_fmt_mb(plan["deleted_bytes"])})?')
            else:
                headline = f'Remove {selected_playlists} playlist(s)?'
            message = (
                f"{headline}\n\n"
                f"{selected_albums} album(s) and {selected_playlists} playlist(s) "
                f"selected.\nKeep {len(plan['kept'])} tracks and "
                f"{len(plan['kept_playlists'])} playlist(s).\n"
            )
            if plan["deleted"]:
                message += "Deleted tracks are removed from any kept playlist.\n"
            message += "\nThis cannot be undone."
            if not confirm(self, "Delete permanently", message):
                self.app.log("Delete cancelled.", "muted")
                self.summary.setText("Delete cancelled. Nothing changed.")
                return
        lib, state = self.core.load_state()
        self.app.run_task(
            lambda: self.core.execute_prune(lib, state, plan,
                                            itunes=self.itunes_switch.isChecked()),
            self._after_delete,
            lambda error: self.app.fail("Delete failed", error),
        )

    def _after_delete(self, report):
        report = report or {}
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
        self.summary.setText(
            f'Deleted {len(report.get("deleted", []))} tracks '
            f'({_fmt_mb(report.get("deleted_bytes", 0))}). '
            f'Kept {len(report.get("kept", []))}.')
        self.refresh()
        self.app.log("Library refreshed.", "muted")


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
        ("Clean iPod", "Clean duplicate playlists in iTunes and sync the "
         "connected iPod. Songs stay on the device.",
         "Clean iPod", "clean_ipod"),
        ("Refresh YouTube cookies", "Export YouTube cookies from the configured "
         "browser into cookies.txt for yt-dlp.",
         "Refresh cookies", "cookies"),
    ]

    def __init__(self, app):
        super().__init__("Tools", "Maintenance tasks, streamed to Activity.")
        self.app = app
        self._build()

    def _build(self):
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        card = Card()
        for index, (title, description, button_text, key) in enumerate(self.ACTIONS):
            row = QHBoxLayout()
            row.setSpacing(16)
            text = QVBoxLayout()
            text.setSpacing(2)
            heading = label(title)
            heading.setFont(ui_font(10, QFont.Weight.DemiBold))
            caption = label(description, "Caption", wrap=True)
            caption.setFont(ui_font(8.5))
            text.addWidget(heading)
            text.addWidget(caption)
            row.addLayout(text, 1)
            button = secondary_button(
                button_text, lambda _checked=False, k=key: self._run(k))
            row.addWidget(button)
            card.body.addLayout(row)
            self.run_controls.append(button)
            if index < len(self.ACTIONS) - 1:
                card.body.addSpacing(16)
                card.body.addWidget(divider())
                card.body.addSpacing(16)
        self.body.addWidget(card)
        self.body.addSpacing(16)
        hint = label("Import and Migrate write to the library and iTunes. "
                     "Dry run is always safe.", "Caption", wrap=True)
        hint.setFont(ui_font(8.5))
        self.body.addWidget(hint)

    def _run(self, key):
        if key == "import":
            self.app.run_command(["import"], "Import to iTunes")
        elif key == "migrate":
            if not confirm(
                    self, "Migrate library",
                    "Move loose folders into the Library and update the manifest "
                    "and iTunes?\n\nRun Migrate dry run first if you want a preview."):
                self.app.log("Migrate cancelled.", "muted")
                return
            self.app.run_command(["migrate"], "Migrate library")
        elif key == "migrate_dry":
            self.app.run_command(["migrate", "--dry-run"],
                                 "Migrate library (dry run)")
        elif key == "watch":
            self.app.run_command(["watch"], "Watch music folder")
        elif key == "clean_ipod":
            if not confirm(
                    self, "Clean iPod",
                    "Clean duplicate playlists in iTunes and sync the connected iPod?\n\n"
                    "Songs stay on the device; duplicate playlists are removed."):
                self.app.log("Clean iPod cancelled.", "muted")
                return
            self.app.run_command(["device", "--fix"], "Clean iPod")
        elif key == "cookies":
            self.app.run_command(["cookies"], "Refresh YouTube cookies")


class SettingsPage(Page):
    def __init__(self, app):
        super().__init__("Settings", "Saved to config.json; secrets are never shown.")
        self.app = app
        self._build()
        self.reload()

    def _build(self):
        layout = QVBoxLayout()
        layout.setSpacing(12)
        self.body.addLayout(layout, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 8, 0)
        content_layout.setSpacing(16)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        library_card = Card()
        lib = library_card.body
        title = label("Library", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        lib.addWidget(title)
        lib.addSpacing(10)
        lib.addWidget(self._caption("Music folder"))
        row = QHBoxLayout()
        row.setSpacing(10)
        self.music_dir = QLineEdit()
        self.music_dir.setPlaceholderText("Path to your music folder")
        self.music_dir.setMinimumHeight(36)
        row.addWidget(self.music_dir, 1)
        self.btn_browse = secondary_button("Browse…", self.browse_music_dir)
        self.btn_open = quiet_button("Open", self.open_library)
        row.addWidget(self.btn_browse)
        row.addWidget(self.btn_open)
        lib.addLayout(row)
        lib.addSpacing(14)
        limit_row = QHBoxLayout()
        limit_row.setSpacing(8)
        limit_label = label("Playlist limit")
        limit_label.setFont(ui_font(10))
        self.limit = Stepper(20)
        limit_row.addWidget(limit_label)
        limit_row.addWidget(self.limit)
        caption = label("tracks per playlist", "Caption")
        caption.setFont(ui_font(8.5))
        limit_row.addWidget(caption)
        limit_row.addStretch(1)
        lib.addLayout(limit_row)
        lib.addSpacing(10)
        note = label("Restart BrainzPod after changing the music folder so the "
                     "Library page picks it up.", "Caption", wrap=True)
        note.setFont(ui_font(8.5))
        lib.addWidget(note)
        content_layout.addWidget(library_card)

        behaviour_card = Card()
        behaviour = behaviour_card.body
        title = label("Behaviour", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        behaviour.addWidget(title)
        behaviour.addSpacing(6)
        self.embed_switch = self._switch_row(
            behaviour, "Embed lyrics", "Add synced lyrics when available.")
        self.verify_switch = self._switch_row(
            behaviour, "Verify downloads",
            "Fingerprint-check each track with Shazam.")
        self.explicit_switch = self._switch_row(
            behaviour, "Prefer explicit",
            "Choose the explicit release when both exist.")
        self.itunes_switch = self._switch_row(
            behaviour, "Import into iTunes",
            "Add new downloads to iTunes automatically.")
        workers_row = QHBoxLayout()
        workers_row.setSpacing(8)
        workers_label = label("Parallel downloads")
        workers_label.setFont(ui_font(10))
        self.workers = Stepper(3, 1, 8)
        workers_row.addWidget(workers_label)
        workers_row.addWidget(self.workers)
        workers_caption = label("tracks at a time (1–8)", "Caption")
        workers_caption.setFont(ui_font(8.5))
        workers_row.addWidget(workers_caption)
        workers_row.addStretch(1)
        behaviour.addLayout(workers_row)
        behaviour.addSpacing(10)
        content_layout.addWidget(behaviour_card)

        accounts_card = Card()
        accounts = accounts_card.body
        title = label("Accounts & filters", "Section")
        title.setFont(ui_font(10.5, QFont.Weight.DemiBold))
        accounts.addWidget(title)
        accounts.addSpacing(10)
        accounts.addWidget(self._caption("Last.fm user"))
        self.lastfm_field = QLineEdit()
        self.lastfm_field.setPlaceholderText("Last.fm username")
        self.lastfm_field.setMinimumHeight(36)
        accounts.addWidget(self.lastfm_field)
        accounts.addSpacing(10)
        accounts.addWidget(self._caption("ListenBrainz user"))
        self.listenbrainz_field = QLineEdit()
        self.listenbrainz_field.setPlaceholderText("ListenBrainz username")
        self.listenbrainz_field.setMinimumHeight(36)
        accounts.addWidget(self.listenbrainz_field)
        accounts.addSpacing(10)
        accounts.addWidget(self._caption("Blocked words"))
        self.words_box = QPlainTextEdit()
        self.words_box.setFixedHeight(120)
        accounts.addWidget(self.words_box)
        accounts.addSpacing(4)
        note = label("One per line or comma separated. Built-in filters always apply.",
                     "Caption", wrap=True)
        note.setFont(ui_font(8.5))
        accounts.addWidget(note)
        content_layout.addWidget(accounts_card)
        content_layout.addStretch(1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.btn_save = primary_button("Save changes", self.save)
        self.btn_reload = secondary_button("Reload", self.reload)
        footer.addWidget(self.btn_save)
        footer.addWidget(self.btn_reload)
        footer.addStretch(1)
        self.status = label("", "Caption")
        self.status.setFont(ui_font(8.5))
        footer.addWidget(self.status)
        layout.addLayout(footer)
        self.run_controls = [self.btn_save]

    def _caption(self, text):
        widget = label(text, "Caption")
        widget.setFont(ui_font(8.5))
        return widget

    def _switch_row(self, parent, title, description):
        row = QHBoxLayout()
        row.setSpacing(14)
        switch = Switch(False)
        row.addWidget(switch)
        text = QVBoxLayout()
        text.setSpacing(1)
        heading = label(title)
        heading.setFont(ui_font(10))
        caption = label(description, "Caption", wrap=True)
        caption.setFont(ui_font(8.5))
        text.addWidget(heading)
        text.addWidget(caption)
        row.addLayout(text, 1)
        parent.addLayout(row)
        parent.addSpacing(10)
        return switch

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
                self.status.setText("config.json could not be read.")
            return None
        if not isinstance(data, dict):
            message = "config.json must contain a JSON object."
            if report:
                QMessageBox.critical(self, "Invalid config.json", message)
            else:
                self.status.setText(message)
            return None
        return data

    def reload(self):
        data = self._read_config(report=False)
        if data is None:
            return
        self.music_dir.setText(str(data.get("music_dir", "./Music")))
        try:
            limit = int(data.get("playlist_limit", 20))
        except (TypeError, ValueError):
            limit = 20
        self.limit.setValue(max(limit, 1))
        self.embed_switch.setChecked(bool(data.get("embed_lyrics", True)))
        self.verify_switch.setChecked(bool(data.get("verify_downloads", True)))
        self.explicit_switch.setChecked(bool(data.get("prefer_explicit", True)))
        self.itunes_switch.setChecked(bool(data.get("auto_import_itunes", True)))
        try:
            workers = int(data.get("download_workers", 3))
        except (TypeError, ValueError):
            workers = 3
        self.workers.setValue(max(1, min(workers, 8)))
        self.lastfm_field.setText(str(data.get("lastfm_user") or ""))
        self.listenbrainz_field.setText(str(data.get("listenbrainz_user") or ""))
        words = data.get("bad_words") or []
        if isinstance(words, list):
            text = "\n".join(str(word) for word in words)
        else:
            text = str(words)
        self.words_box.setPlainText(text)
        self.status.setText("Loaded current settings.")

    def save(self):
        data = self._read_config(report=True)
        if data is None:
            return
        music_dir = self.music_dir.text().strip()
        if not music_dir:
            QMessageBox.warning(self, "Music folder",
                                "Music folder cannot be empty.")
            return
        limit = self.limit.value_()
        if limit < 1:
            QMessageBox.warning(self, "Playlist limit",
                                "Playlist limit must be at least 1.")
            return
        data["music_dir"] = music_dir
        data["playlist_limit"] = limit
        data["embed_lyrics"] = self.embed_switch.isChecked()
        data["verify_downloads"] = self.verify_switch.isChecked()
        data["prefer_explicit"] = self.explicit_switch.isChecked()
        data["auto_import_itunes"] = self.itunes_switch.isChecked()
        data["download_workers"] = int(self.workers.value_())
        data["lastfm_user"] = self.lastfm_field.text().strip()
        data["listenbrainz_user"] = self.listenbrainz_field.text().strip()
        data["bad_words"] = _parse_bad_words(self.words_box.toPlainText())
        try:
            _write_config_atomic(data)
        except Exception as exc:
            self.app.fail("Could not save config.json", exc)
            return
        self.app.log("Settings saved to config.json.", "ok")
        self.app.log("Secrets and unrecognised keys were left untouched.", "muted")
        self.status.setText("Saved.")
        self.app.playlists_page.set_limit(limit)
        if self.app.download_page.embed_switch is not None:
            self.app.download_page.embed_switch.setChecked(
                self.embed_switch.isChecked())
        self.app.playlists_page.embed_switch.setChecked(
            self.embed_switch.isChecked())

    def _resolved_music_dir(self):
        data = self._read_config(report=False) or {}
        path = Path(str(data.get("music_dir") or "./Music"))
        if not path.is_absolute():
            path = (PROJECT_DIR / path).resolve()
        return path

    def browse_music_dir(self):
        current = self._resolved_music_dir()
        start = current if current.is_dir() else PROJECT_DIR
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose music folder", str(start))
        if chosen:
            self.music_dir.setText(chosen)

    def open_library(self):
        path = self._resolved_music_dir()
        if not path.is_dir():
            QMessageBox.warning(self, "Folder not found",
                                f"{path}\n\nThe folder does not exist yet.")
            return
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            QMessageBox.information(self, "Not available",
                                    "Opening folders is Windows-only.")
            return
        try:
            startfile(str(path))
        except Exception as exc:
            self.app.fail("Could not open the folder", exc)


class ActivityPage(Page):
    def __init__(self, app):
        super().__init__("Activity", "Live output from sync.py and library actions.")
        self.app = app
        self._build()

    def _build(self):
        layout = QVBoxLayout()
        layout.setSpacing(10)
        self.body.addLayout(layout, 1)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_cancel = danger_button("Cancel", self.app.cancel_command)
        self.btn_cancel.setEnabled(False)
        self.btn_clear = secondary_button("Clear", self.app.clear_log)
        toolbar.addWidget(self.btn_cancel)
        toolbar.addWidget(self.btn_clear)
        toolbar.addStretch(1)
        follow = label("Follow output", "Caption")
        follow.setFont(ui_font(8.5))
        toolbar.addWidget(follow)
        self.follow_switch = Switch(True)
        toolbar.addWidget(self.follow_switch)
        layout.addLayout(toolbar)

        console = Card("Console", margins=(10, 10, 10, 10))
        self.log_edit = QPlainTextEdit()
        self.log_edit.setObjectName("Log")
        self.log_edit.setReadOnly(True)
        self.log_edit.setFrameShape(QFrame.Shape.NoFrame)
        self.log_edit.setMaximumBlockCount(4000)
        self.log_edit.setFont(QFont(mono_family(), 9))
        self.log_edit.document().setDocumentMargin(6)
        console.body.addWidget(self.log_edit)
        layout.addWidget(console, 1)
        self.app.log_edit = self.log_edit
        self.app.follow_switch = self.follow_switch


SUPPORTED_HOSTS = (
    "youtube.com", "youtu.be", "spotify.com", "music.apple.com", "apple.com",
    "jiosaavn.com", "last.fm",
)


# ---------------------------------------------------------------------------
# Sidebar / window
# ---------------------------------------------------------------------------
class Sidebar(QFrame):
    WIDTH = 244

    def __init__(self, app):
        super().__init__()
        self.setObjectName("Sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(self.WIDTH)
        self.app = app
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 22, 16, 18)
        layout.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(10)
        logo = QLabel()
        icon_path = PROJECT_DIR / "assets" / "brainzpod.png"
        if icon_path.is_file():
            pixmap = QPixmap(str(icon_path)).scaled(
                36, 36, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            logo.setPixmap(pixmap)
        else:
            logo.setText("♪")
            logo.setFont(QFont(display_family(), 18, QFont.Weight.Bold))
            logo.setStyleSheet(f"color: {THEME.accent};")
        logo.setFixedSize(36, 36)
        head.addWidget(logo)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        name = label(APP_NAME, "SidebarTitle")
        name.setFont(QFont(display_family(), 14, QFont.Weight.Bold))
        tagline = label(APP_TAGLINE, "SidebarTag")
        tagline.setFont(ui_font(8))
        titles.addWidget(name)
        titles.addWidget(tagline)
        head.addLayout(titles)
        head.addStretch(1)
        layout.addLayout(head)
        layout.addSpacing(16)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}
        groups = [
            ("BROWSE", ["download", "playlists", "library"]),
            ("MANAGE", ["tools", "settings"]),
            (None, ["log"]),
        ]
        names = {"download": "Download", "playlists": "Playlists",
                 "library": "Library", "tools": "Tools",
                 "settings": "Settings", "log": "Activity"}
        for caption, keys in groups:
            if caption:
                group_label = label(caption, "Group")
                group_label.setFont(ui_font(7.5, QFont.Weight.Bold))
                layout.addSpacing(10)
                layout.addWidget(group_label)
                layout.addSpacing(4)
            for key in keys:
                icon = NAV_ICONS[key] if ICON_PUA else FALLBACK_ICONS[key]
                button = NavButton(key, icon, names[key])
                button.clicked.connect(lambda _c=False, k=key: self.app.show_page(k))
                self.group.addButton(button)
                self.buttons[key] = button
                layout.addWidget(button)
                layout.addSpacing(2)
        layout.addStretch(1)

        layout.addWidget(divider())
        layout.addSpacing(12)
        status = QHBoxLayout()
        status.setSpacing(8)
        self.dot = QLabel("●")
        self.dot.setStyleSheet(f"color: {THEME.text3};")
        self.dot.setFont(ui_font(8))
        status.addWidget(self.dot)
        self.status_label = label("Ready", "Caption")
        self.status_label.setFont(ui_font(8))
        status.addWidget(self.status_label)
        status.addStretch(1)
        layout.addLayout(status)
        layout.addSpacing(10)
        version = label(f"Version {APP_VERSION}", "Tiny")
        version.setFont(ui_font(7.5))
        layout.addWidget(version)

    def set_active(self, key):
        button = self.buttons.get(key)
        if button is not None:
            button.setChecked(True)

    def set_status(self, text):
        self.status_label.setText(text)

    def set_dot(self, colour):
        self.dot.setStyleSheet(f"color: {colour};")


class MainWindow(QMainWindow):
    def __init__(self):
        global THEME, ICON_FAMILY, ICON_PUA
        THEME = DARK if detect_dark_mode() else LIGHT
        ICON_FAMILY, ICON_PUA = icon_family()
        super().__init__()
        self.t = THEME
        self.busy = False
        self._worker = None
        self._task_worker = None
        self._thread = None
        self._task_thread = None
        self._closing = False
        self._log_tags = {}
        self.run_controls = []
        self.pages = {}
        self.active = None
        self.log_edit = None
        self.follow_switch = None

        self.setWindowTitle(APP_NAME)
        icon = PROJECT_DIR / "assets" / "brainzpod.ico"
        if icon.is_file():
            self.setWindowIcon(QIcon(str(icon)))
        self.setMinimumSize(1060, 700)
        self.resize(1220, 800)
        self._build_ui()
        self._apply_theme()
        self._center()
        self._bind_keys()
        for page in self.pages.values():
            self.run_controls.extend(getattr(page, "run_controls", []))
        self.log("BrainzPod ready.", "muted")
        self.show_page("download")
        QTimer.singleShot(0, self.download_page.song_field.setFocus)
        QTimer.singleShot(80, self._apply_titlebar)

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("Root")
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.sidebar = Sidebar(self)
        outer.addWidget(self.sidebar)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.stack = QStackedWidget()
        content_layout.addWidget(self.stack)
        outer.addWidget(content, 1)
        self.setCentralWidget(root)

        self.download_page = DownloadPage(self)
        self.playlists_page = PlaylistsPage(self)
        self.library_page = LibraryPage(self)
        self.tools_page = ToolsPage(self)
        self.settings_page = SettingsPage(self)
        self.activity_page = ActivityPage(self)
        for key, page in (
            ("download", self.download_page),
            ("playlists", self.playlists_page),
            ("library", self.library_page),
            ("tools", self.tools_page),
            ("settings", self.settings_page),
            ("log", self.activity_page),
        ):
            self.pages[key] = page
            self.stack.addWidget(page)
        self.library = self.library_page

    def _apply_theme(self):
        app = QApplication.instance()
        app.setPalette(make_palette(self.t))
        app.setFont(ui_font(10))
        app.setStyleSheet(build_qss(self.t, font_family()))
        # The log widget is created before the stylesheet; keep its mono font.
        if self.log_edit is not None:
            self.log_edit.setFont(QFont(mono_family(), 9))

    def _center(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = min(1220, max(available.width() - 80, 1060))
        height = min(800, max(available.height() - 80, 700))
        self.resize(width, height)
        self.move(available.center().x() - width // 2,
                  available.center().y() - height // 2)

    def _bind_keys(self):
        keys = (("download", "1"), ("playlists", "2"), ("library", "3"),
                ("tools", "4"), ("settings", "5"), ("log", "6"))
        for key, digit in keys:
            shortcut = QShortcut(QKeySequence(f"Ctrl+{digit}"), self)
            shortcut.activated.connect(lambda k=key: self.show_page(k))
        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(
            lambda: self.show_page("log"))
        QShortcut(QKeySequence("Ctrl+R"), self).activated.connect(
            lambda: self.library_page.refresh(True))
        QShortcut(QKeySequence("Ctrl+Q"), self).activated.connect(self.close)

    def _apply_titlebar(self):
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            dark = ctypes.c_int(1 if self.t.name == "dark" else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            for attribute, colour in ((35, self.t.bg), (36, self.t.text)):
                value = ctypes.c_int(_colorref(colour))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass

    def show_page(self, key):
        page = self.pages.get(key)
        if page is None:
            return
        self.stack.setCurrentWidget(page)
        self.active = key
        self.sidebar.set_active(key)
        try:
            page.on_show()
        except Exception as exc:
            self.fail("Page error", exc)

    # -- log -------------------------------------------------------------
    def _log_colour(self, kind):
        return {
            "head": "#64A8FF",
            "ok": "#32D74B",
            "warn": "#FFD60A",
            "err": "#FF6961",
            "muted": "#8E8E93",
            "body": self.t.log_text,
        }.get(kind or "body", self.t.log_text)

    def log(self, text="", kind=None):
        if self.log_edit is None:
            return
        edit = self.log_edit
        cursor = QTextCursor(edit.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QBrush(QColor(self._log_colour(kind))))
        if kind == "head":
            fmt.setFontWeight(QFont.Weight.Bold)
        cursor.insertText(text + "\n", fmt)
        if self.follow_switch is not None and self.follow_switch.isChecked():
            edit.verticalScrollBar().setValue(edit.verticalScrollBar().maximum())

    def log_ansi(self, raw):
        if self.log_edit is None:
            return
        edit = self.log_edit
        text = raw.rstrip("\r\n").rstrip()
        cursor = QTextCursor(edit.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if "\x1b[" in text:
            for segment, state in parse_ansi(text):
                if not segment:
                    continue
                fmt = QTextCharFormat()
                colour = state["fg"]
                if colour is None and state["dim"]:
                    colour = "#8E8E93"
                fmt.setForeground(QBrush(QColor(colour or self.t.log_text)))
                if state["bg"]:
                    fmt.setBackground(QBrush(QColor(state["bg"])))
                if state["bold"]:
                    fmt.setFontWeight(QFont.Weight.Bold)
                if state["italic"]:
                    fmt.setFontItalic(True)
                if state["underline"]:
                    fmt.setFontUnderline(True)
                cursor.insertText(segment, fmt)
        else:
            tag = heuristic_tag(text)
            fmt = QTextCharFormat()
            colour = self._log_colour(tag) if tag else self.t.log_text
            fmt.setForeground(QBrush(QColor(colour)))
            if tag == "head":
                fmt.setFontWeight(QFont.Weight.Bold)
            cursor.insertText(text, fmt)
        cursor.insertText("\n")
        if self.follow_switch is not None and self.follow_switch.isChecked():
            edit.verticalScrollBar().setValue(edit.verticalScrollBar().maximum())

    def clear_log(self):
        if self.log_edit is not None:
            self.log_edit.clear()

    def fail(self, title, exc):
        message = str(exc) if isinstance(exc, str) else (
            f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__)
        self.log(f"{title}: {message}", "err")
        QMessageBox.critical(self, title, message)

    # -- busy ------------------------------------------------------------
    def set_busy(self, busy, label=""):
        self.busy = busy
        for control in self.run_controls:
            control.setEnabled(not busy)
        if hasattr(self, "activity_page"):
            self.activity_page.btn_cancel.setEnabled(bool(busy and self._worker))
        self.sidebar.set_status(label if busy else "Ready")
        self.sidebar.set_dot(self.t.accent if busy else self.t.text3)
        if hasattr(self, "playlists_page"):
            self.playlists_page._update_station_action()
            self.playlists_page._update_url_action()
        if hasattr(self, "library_page"):
            self.library_page._update_counts()

    # -- process ---------------------------------------------------------
    def run_command(self, args, label):
        if self.busy or self._closing:
            return
        if not SYNC_SCRIPT.is_file():
            self.fail("sync.py not found", f"Missing {SYNC_SCRIPT}")
            return
        display = " ".join(_display_arg(arg) for arg in args)
        self.log()
        self.log(f"{time.strftime('%H:%M:%S')}  sync.py {display}", "head")
        self.log(label, "muted")
        worker = CommandWorker(args)
        worker.line.connect(self.log_ansi)
        worker.done.connect(self._command_done)
        self._worker = worker
        self.set_busy(True, f"Running: {label}")
        self.show_page("log")
        self._thread = threading.Thread(target=worker.start, daemon=True)
        self._thread.start()

    def _command_done(self, code):
        self._worker = None
        self.set_busy(False)
        if code == 0:
            self.log(f"{time.strftime('%H:%M:%S')}  Finished (exit code 0).", "ok")
        else:
            self.log(f"{time.strftime('%H:%M:%S')}  Finished with exit code {code}.",
                     "err")
        try:
            self.library_page.refresh()
        except Exception as exc:
            self.log(f"Library refresh failed: {exc}", "warn")

    def cancel_command(self):
        if self._worker is not None:
            self.log("Cancelling command…", "warn")
            self._worker.cancel()

    # -- background task -------------------------------------------------
    def run_task(self, func, on_done, on_error):
        if self.busy or self._closing:
            return
        worker = TaskWorker(func)

        def ok(result):
            self._task_worker = None
            self.set_busy(False)
            on_done(result)

        def fail(message):
            self._task_worker = None
            self.set_busy(False)
            on_error(message)

        worker.done.connect(ok)
        worker.failed.connect(fail)
        self._task_worker = worker
        self.set_busy(True, "Working…")
        self._task_thread = threading.Thread(target=worker.start, daemon=True)
        self._task_thread.start()

    def closeEvent(self, event):
        if self._worker is not None:
            answer = QMessageBox.question(
                self, "Command running",
                "A sync.py command is still running. Cancel it and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._worker.cancel()
        elif self._task_worker is not None:
            QMessageBox.information(
                self, "Busy",
                "A library operation is still running. Wait for it to finish.")
            event.ignore()
            return
        self._closing = True
        event.accept()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run_app():
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BrainzPod")
        except Exception:
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("BrainzPod")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    run_app()
