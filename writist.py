#!/usr/bin/env python3
"""
Writist V1.2 - A distraction-free, keyboard-only Linux Writerdeck.
Version: 1.2
License: GNU General Public License v3.0 (GPLv3)
Copyright (c) 2026 Kira Herdman.
"""

import argparse
import base64
import curses
import fcntl
import json
import locale
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import tkinter as tk
    import tkinter.font as tkfont
except Exception:  # pragma: no cover
    tk = None
    tkfont = None


APP_VERSION = "1.2"
APP_TITLE = f"Writist V{APP_VERSION}"


# Lightweight attribute object for GUI mode so curses.color_pair() is never called.
class GuiAttr:
    def __init__(self, role=1, bold=False, reverse=False):
        self.role = role
        self.bold = bold
        self.reverse = reverse

    def __or__(self, other):
        if isinstance(other, int):
            return GuiAttr(
                role=self.role,
                bold=self.bold or bool(other & curses.A_BOLD),
                reverse=self.reverse or bool(other & curses.A_REVERSE),
            )
        return NotImplemented


# Persistent user preferences stored in ~/.writist_config.json.
class ConfigManager:
    def __init__(self):
        self.config_file = Path.home() / ".writist_config.json"
        self.data = {
            "theme_index": 0,
            "layout_index": 0,
            "font_size": 15,
            "word_goal": 0,
            "show_metrics": {
                "chars": True,
                "words": True,
                "paragraphs": True,
                "read_time": True,
            },
        }
        self.load()

    def load(self):
        if not self.config_file.exists():
            return
        try:
            loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key in ("theme_index", "layout_index", "font_size", "word_goal"):
                    if key in loaded and isinstance(loaded[key], int):
                        self.data[key] = loaded[key]
                if isinstance(loaded.get("show_metrics"), dict):
                    for k in self.data["show_metrics"]:
                        if isinstance(loaded["show_metrics"].get(k), bool):
                            self.data["show_metrics"][k] = loaded["show_metrics"][k]
        except (OSError, ValueError, TypeError):
            pass

    def save(self):
        try:
            self.config_file.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        except OSError:
            pass


# Detects GUI vs TTY, normalizes locale/TERM, requests fullscreen, and can re-launch inside a monospace terminal app.
class EnvironmentDetector:
    MONO_FONT_NAME = "Monospace"
    TERMINAL_EMULATORS = [
        ("x-terminal-emulator", []),
        ("foot", ["--fullscreen"]),
        ("alacritty", ["--option", 'window.startup_mode="Fullscreen"', "-e"]),
        ("kitty", ["--start-as=fullscreen"]),
        ("wezterm", ["start", "--"]),
        ("gnome-terminal", ["--full-screen", "--"]),
        ("konsole", ["--fullscreen", "-e"]),
        ("xfce4-terminal", ["--fullscreen", "-e"]),
        ("tilix", ["--quake", "-e"]),
        ("mate-terminal", ["--full-screen", "-e"]),
        ("xterm", ["-fullscreen", "-fa", "Monospace", "-fs", "12", "-e"]),
    ]

    @staticmethod
    def has_gui_display():
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

    @staticmethod
    def can_use_gui_window(allow_gui=True):
        if not allow_gui or "--no-gui" in sys.argv[1:]:
            return False
        return EnvironmentDetector.has_gui_display() and tk is not None

    @staticmethod
    def ensure_locale():
        for var in ("LC_ALL", "LC_CTYPE", "LANG"):
            val = os.environ.get(var, "").strip()
            if val:
                try:
                    locale.setlocale(locale.LC_ALL, val)
                    return val
                except locale.Error:
                    pass
        for fallback in ("C.UTF-8", "en_US.UTF-8", "POSIX"):
            try:
                locale.setlocale(locale.LC_ALL, fallback)
                os.environ["LC_CTYPE"] = fallback
                return fallback
            except locale.Error:
                continue
        return "default"

    @staticmethod
    def ensure_valid_term():
        has_gui = EnvironmentDetector.has_gui_display()
        term = os.environ.get("TERM", "").strip()
        candidates = []
        if term and term != "unknown":
            candidates.append(term)
        if has_gui:
            candidates.extend(["xterm-256color", "xterm-color", "xterm", "vt100", "linux"])
        else:
            candidates.extend(["linux", "vt100", "xterm", "dumb"])

        for candidate in candidates:
            if EnvironmentDetector._terminfo_exists(candidate):
                os.environ["TERM"] = candidate
                return candidate

        fallback = "xterm" if has_gui else "linux"
        os.environ["TERM"] = fallback
        return fallback

    @staticmethod
    def _terminfo_exists(term_name):
        search_dirs = [
            Path("/lib/terminfo"),
            Path("/usr/share/terminfo"),
            Path("/etc/terminfo"),
        ]
        terminfo_env = os.environ.get("TERMINFO")
        if terminfo_env:
            search_dirs.insert(0, Path(terminfo_env))

        first_char = term_name[0]
        hex_char = f"{ord(first_char):x}"
        for base in search_dirs:
            if (base / first_char / term_name).exists() or (base / hex_char / term_name).exists():
                return True

        infocmp = shutil.which("infocmp")
        if infocmp:
            try:
                res = subprocess.run(
                    [infocmp, term_name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                return res.returncode == 0
            except OSError:
                return False
        return False

    @staticmethod
    def request_fullscreen():
        if os.environ.get("WRITIST_FULLSCREEN_APPLIED") == "1":
            return False
        os.environ["WRITIST_FULLSCREEN_APPLIED"] = "1"

        window_id = os.environ.get("WINDOWID", "").strip()
        if os.environ.get("DISPLAY") and window_id:
            wmctrl = shutil.which("wmctrl")
            if wmctrl:
                try:
                    res = subprocess.run(
                        [wmctrl, "-i", "-r", window_id, "-b", "add,fullscreen"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
                    if res.returncode == 0:
                        return True
                except OSError:
                    pass
            xdotool = shutil.which("xdotool")
            if xdotool:
                try:
                    res = subprocess.run(
                        [xdotool, "windowstate", "--add", "FULLSCREEN", window_id],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
                    if res.returncode == 0:
                        return True
                except OSError:
                    pass

        if not EnvironmentDetector.has_gui_display() and sys.stdout.isatty():
            try:
                sys.stdout.write("\x1b[9;0]")
                sys.stdout.flush()
                fcntl.ioctl(sys.stdout.fileno(), 0x541B, struct.pack("B", 11))
                return True
            except OSError:
                pass

        return False

    @staticmethod
    def launch_in_terminal_if_needed():
        if sys.stdin.isatty() and sys.stdout.isatty():
            return False
        if os.environ.get("WRITIST_SPAWNED") == "1":
            return False

        script_path = str(Path(__file__).resolve())
        env = os.environ.copy()
        env["WRITIST_SPAWNED"] = "1"
        if not env.get("TERM") or env["TERM"] == "unknown":
            env["TERM"] = "xterm-256color" if EnvironmentDetector.has_gui_display() else "linux"

        for exe, prefix_args in EnvironmentDetector.TERMINAL_EMULATORS:
            found = shutil.which(exe)
            if not found:
                continue
            cmd = [found, *prefix_args, sys.executable, script_path, *sys.argv[1:]]
            try:
                subprocess.Popen(cmd, env=env, start_new_session=True)
                return True
            except OSError:
                continue
        return False

    @staticmethod
    def get_environment_info(gui_mode=False):
        loc = EnvironmentDetector.ensure_locale()
        resolved_term = EnvironmentDetector.ensure_valid_term()
        has_gui = EnvironmentDetector.has_gui_display()
        if gui_mode:
            mode = "GUI Fullscreen Frame"
        else:
            mode = "GUI Terminal" if has_gui else "Headless TTY"
        return {
            "has_gui": has_gui,
            "term": resolved_term,
            "locale": loc,
            "mode": mode,
            "font": EnvironmentDetector.MONO_FONT_NAME,
        }


# Fullscreen GUI border wrapper backed by a diff-updated tk.Text grid.
class GuiCursesScreen:
    COLOR_HEX = {
        curses.COLOR_BLACK: "#111111",
        curses.COLOR_WHITE: "#F5F5F0",
        curses.COLOR_YELLOW: "#FFB000",
        curses.COLOR_GREEN: "#33FF66",
        curses.COLOR_CYAN: "#66E0FF",
        curses.COLOR_BLUE: "#10243E",
    }

    KEYSYM_TO_CURSES = {
        "Up": curses.KEY_UP,
        "Down": curses.KEY_DOWN,
        "Left": curses.KEY_LEFT,
        "Right": curses.KEY_RIGHT,
        "Prior": curses.KEY_PPAGE,
        "Page_Up": curses.KEY_PPAGE,
        "Next": curses.KEY_NPAGE,
        "Page_Down": curses.KEY_NPAGE,
        "Home": curses.KEY_HOME,
        "End": curses.KEY_END,
        "BackSpace": curses.KEY_BACKSPACE,
        "Delete": curses.KEY_DC,
        "Return": 10,
        "KP_Enter": 10,
        "Tab": 9,
        "Escape": 27,
        "F1": curses.KEY_F1,
    }

    def __init__(self, font_size=15):
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.attributes("-fullscreen", True)

        self.border_frame = tk.Frame(
            self.root,
            bg="#2A2A2A",
            bd=6,
            relief="ridge",
            highlightthickness=2,
            highlightbackground="#555555",
        )
        self.border_frame.pack(fill="both", expand=True)

        family = self._pick_mono_family()
        self.font = tkfont.Font(family=family, size=max(10, min(32, font_size)))
        self.font_family = self.font.actual("family")
        self.font_size = self.font.actual("size")
        self.char_w = max(8, self.font.measure("M"))
        self.char_h = max(14, self.font.metrics("linespace"))
        self.pad = 12

        self.text = tk.Text(
            self.border_frame,
            bg="#F5F5F0",
            fg="#111111",
            insertbackground="#111111",
            wrap="none",
            highlightthickness=0,
            bd=0,
            padx=self.pad,
            pady=self.pad,
            undo=False,
            cursor="xterm",
        )
        self.text.pack(fill="both", expand=True)

        self.rows = 24
        self.cols = 80
        self.bg_color = "#F5F5F0"
        self.pair_colors = {
            0: ("#111111", "#F5F5F0"),
            1: ("#111111", "#F5F5F0"),
            2: ("#F5F5F0", "#111111"),
            3: ("#111111", "#F5F5F0"),
        }
        self._pending_spans = []
        self._prev_rows = []
        self._text_initialized = False

        self.cursor_y = 0
        self.cursor_x = 0
        self.timeout_ms = 500
        self.closed = False
        self.pending_resize = False
        self.key_queue = queue.Queue()

        self._configure_tags()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.text.bind("<Configure>", self._on_resize)
        self.text.bind("<KeyPress>", self._on_keypress)
        self.root.bind("<KeyPress>", self._on_keypress)
        self.text.bind("<Button-1>", self._on_click)
        self.text.focus_set()
        self._recompute_grid()
        self.erase()

    def _pick_mono_family(self):
        try:
            families = set(tkfont.families(self.root))
        except Exception:
            return "TkFixedFont"
        for candidate in ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "Monospace", "Courier New"):
            if candidate in families:
                return candidate
        return "TkFixedFont"

    def _tag_name(self, role, bold, reverse):
        return f"r{role}{'_b' if bold else ''}{'_rev' if reverse else ''}"

    def _configure_tags(self):
        fg_cursor = self.pair_colors.get(3, ("#111111", self.bg_color))[0]
        self.text.configure(bg=self.bg_color, insertbackground=fg_cursor)
        for role, (fg, bg) in self.pair_colors.items():
            for bold in (False, True):
                for rev in (False, True):
                    name = self._tag_name(role, bold, rev)
                    f_fg, f_bg = (bg, fg) if rev else (fg, bg)
                    font_spec = (self.font_family, self.font_size, "bold" if bold else "normal")
                    self.text.tag_configure(name, foreground=f_fg, background=f_bg, font=font_spec)

    def _on_close(self):
        self.closed = True
        self.key_queue.put(17)

    def _on_click(self, _event):
        self.text.focus_set()
        return "break"

    def _on_resize(self, event):
        old_rows, old_cols = self.rows, self.cols
        self._recompute_grid(event.width, event.height)
        if (self.rows, self.cols) != (old_rows, old_cols):
            self.pending_resize = True
            self._prev_rows = []
            self._text_initialized = False
            self.erase()
            self.key_queue.put(curses.KEY_RESIZE)

    def _recompute_grid(self, width=None, height=None):
        if width is None or height is None:
            self.root.update_idletasks()
            width = self.text.winfo_width() or self.root.winfo_screenwidth()
            height = self.text.winfo_height() or self.root.winfo_screenheight()
        inner_w = max(1, width - self.pad * 2)
        inner_h = max(1, height - self.pad * 2)
        self.cols = max(25, inner_w // self.char_w)
        self.rows = max(6, inner_h // self.char_h)

    def _on_keypress(self, event):
        state = getattr(event, "state", 0)
        ctrl_pressed = bool(state & 0x4)
        keysym = event.keysym

        if ctrl_pressed and keysym:
            low = keysym.lower()
            ctrl_map = {
                "f": 6,
                "g": 7,
                "n": 14,
                "o": 15,
                "p": 16,
                "q": 17,
                "r": 18,
                "s": 19,
                "t": 20,
                "w": 23,
                "k": 11,
                "y": 25,
                "z": 26,
            }
            if low in ctrl_map:
                self.key_queue.put(ctrl_map[low])
                return "break"

        if keysym in self.KEYSYM_TO_CURSES:
            self.key_queue.put(self.KEYSYM_TO_CURSES[keysym])
            return "break"

        if event.char and len(event.char) == 1:
            code = ord(event.char)
            if code == 127:
                code = curses.KEY_BACKSPACE
            elif code == 13:
                code = 10
            if code in (9, 10, 27) or 32 <= code <= 126:
                self.key_queue.put(code)
                return "break"
        return "break"

    def apply_theme_colors(self, fg_code, bg_code, accent_code):
        fg = self.COLOR_HEX.get(fg_code, "#111111")
        bg = self.COLOR_HEX.get(bg_code, "#F5F5F0")
        accent = self.COLOR_HEX.get(accent_code, "#111111")
        self.bg_color = bg
        self.border_frame.configure(bg=accent, highlightbackground=accent)
        self.pair_colors = {
            0: (fg, bg),
            1: (fg, bg),
            2: (bg, accent),
            3: (accent, bg),
        }
        self._configure_tags()
        self._prev_rows = []

    def keypad(self, _enabled):
        pass

    def timeout(self, ms):
        self.timeout_ms = ms

    def getmaxyx(self):
        return self.rows, self.cols

    def erase(self):
        self._pending_spans = [[] for _ in range(self.rows)]

    def bkgd(self, _ch, attr):
        _, bg, _ = self._attr_to_colors(attr)
        if bg != self.bg_color:
            self.bg_color = bg
            self.text.configure(bg=bg)

    def _attr_to_tag(self, attr):
        if isinstance(attr, GuiAttr):
            role = attr.role if attr.role in self.pair_colors else 1
            fg, bg = self.pair_colors.get(role, ("#111111", self.bg_color))
            bold = attr.bold
            reverse = attr.reverse
        else:
            role = curses.pair_number(attr)
            if role not in self.pair_colors:
                role = 1
            fg, bg = self.pair_colors.get(role, ("#111111", self.bg_color))
            bold = bool(attr & curses.A_BOLD)
            reverse = bool(attr & curses.A_REVERSE)
        tag = self._tag_name(role, bold, reverse)
        if reverse:
            fg, bg = bg, fg
        return tag, fg, bg, bold

    def _attr_to_colors(self, attr):
        _, fg, bg, bold = self._attr_to_tag(attr)
        return fg, bg, bold

    def addstr(self, y, x, text, attr=0):
        if y < 0 or y >= self.rows or x >= self.cols:
            return
        clipped = text[: max(0, self.cols - x)]
        if not clipped:
            return
        tag, _, _, _ = self._attr_to_tag(attr)
        self._pending_spans[y].append((x, clipped, tag))

    def move(self, y, x):
        self.cursor_y = max(0, min(self.rows - 1, y))
        self.cursor_x = max(0, min(self.cols - 1, x))

    def _ensure_line_skeleton(self):
        if self._text_initialized and len(self._prev_rows) == self.rows:
            return
        self.text.delete("1.0", "end")
        blank_line = " " * self.cols
        for y in range(self.rows):
            suffix = "\n" if y < self.rows - 1 else ""
            self.text.insert("end", blank_line + suffix, "r1")
        self._prev_rows = [(blank_line, (("r1", self.cols),))] * self.rows
        self._text_initialized = True

    def refresh(self):
        if self.closed:
            return
        try:
            self._ensure_line_skeleton()
            default_tag = "r1"
            for y in range(self.rows):
                chars = [" "] * self.cols
                tags = [default_tag] * self.cols
                for x, chunk, tag in self._pending_spans[y]:
                    for i, ch in enumerate(chunk):
                        cx = x + i
                        if 0 <= cx < self.cols:
                            chars[cx] = ch
                            tags[cx] = tag
                line_str = "".join(chars)

                runs = []
                run_start = 0
                while run_start < self.cols:
                    run_tag = tags[run_start]
                    run_end = run_start + 1
                    while run_end < self.cols and tags[run_end] == run_tag:
                        run_end += 1
                    runs.append((run_tag, run_end - run_start))
                    run_start = run_end
                runs_key = tuple(runs)

                prev_str, prev_runs = self._prev_rows[y]
                if line_str != prev_str or runs_key != prev_runs:
                    line_start = f"{y + 1}.0"
                    line_end = f"{y + 1}.end"
                    self.text.delete(line_start, line_end)
                    pos = 0
                    for run_tag, length in runs:
                        self.text.insert(f"{y + 1}.{pos}", line_str[pos : pos + length], run_tag)
                        pos += length
                    self._prev_rows[y] = (line_str, runs_key)

            insert_idx = f"{self.cursor_y + 1}.{self.cursor_x}"
            self.text.mark_set("insert", insert_idx)
            self.text.see(insert_idx)
            self.root.update_idletasks()
            self.root.update()
        except tk.TclError:
            self.closed = True

    def getch(self):
        if self.closed:
            return 17
        deadline = None if self.timeout_ms < 0 else (time.time() + self.timeout_ms / 1000.0)
        while not self.closed:
            if not self.key_queue.empty():
                return self.key_queue.get_nowait()
            try:
                self.root.update_idletasks()
                self.root.update()
            except tk.TclError:
                self.closed = True
                return 17
            if deadline is not None and time.time() >= deadline:
                return -1
            time.sleep(0.015)
        return 17

    def getstr(self, y, x, max_len, secret=False):
        buf = []
        self.timeout(-1)
        prompt_attr = GuiAttr(role=2)
        while True:
            display = ("*" * len(buf)) if secret else "".join(buf)
            self.addstr(y, x, display.ljust(max_len)[:max_len], prompt_attr)
            self.move(y, x + min(len(buf), max_len - 1))
            self.refresh()
            key = self.getch()
            if key in (10, 13, curses.KEY_ENTER):
                return "".join(buf).encode("utf-8")
            if key == 27:
                return b""
            if key in (8, 127, curses.KEY_BACKSPACE):
                if buf:
                    buf.pop()
            elif 32 <= key <= 126 and len(buf) < max_len:
                buf.append(chr(key))

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.root.destroy()
            except tk.TclError:
                pass


# Manages color themes tailored for writers with safe monochrome fallbacks for minimal terminals.
class ThemeManager:
    THEMES = {
        "Typewriter (Classic)": (curses.COLOR_BLACK, curses.COLOR_WHITE, curses.COLOR_BLACK),
        "Amber Phosphor": (curses.COLOR_YELLOW, curses.COLOR_BLACK, curses.COLOR_YELLOW),
        "Matrix Terminal": (curses.COLOR_GREEN, curses.COLOR_BLACK, curses.COLOR_GREEN),
        "Midnight Ink": (curses.COLOR_CYAN, curses.COLOR_BLUE, curses.COLOR_WHITE),
        "High Contrast": (curses.COLOR_WHITE, curses.COLOR_BLACK, curses.COLOR_CYAN),
    }

    def __init__(self, gui_screen=None, initial_index=0):
        self.gui_screen = gui_screen
        self.theme_names = list(self.THEMES.keys())
        self.current_index = initial_index % len(self.theme_names)
        self.colors_enabled = False

    def apply_theme(self):
        self.colors_enabled = False
        name = self.theme_names[self.current_index]
        fg, bg, accent = self.THEMES[name]
        if self.gui_screen is not None:
            self.gui_screen.apply_theme_colors(fg, bg, accent)
            self.colors_enabled = True
            return
        try:
            if not curses.has_colors():
                return
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, fg, bg)
            curses.init_pair(2, bg, accent)
            curses.init_pair(3, accent, bg)
            self.colors_enabled = True
        except curses.error:
            self.colors_enabled = False

    def attr(self, role):
        if self.gui_screen is not None:
            if self.colors_enabled:
                return GuiAttr(role=role, bold=(role == 3))
            return GuiAttr(role=1, bold=(role == 3), reverse=(role == 2))
        if self.colors_enabled:
            base = curses.color_pair(role)
            return (base | curses.A_BOLD) if role == 3 else base
        if role == 2:
            return curses.A_REVERSE
        if role == 3:
            return curses.A_BOLD
        return curses.A_NORMAL

    def cycle_theme(self):
        self.current_index = (self.current_index + 1) % len(self.theme_names)
        self.apply_theme()
        return self.theme_names[self.current_index]

    @property
    def current_name(self):
        return self.theme_names[self.current_index]


# Manages responsive scaling and common writer page-size column presets.
class PageLayoutManager:
    PRESETS = [
        ("Auto (Full)", None),
        ("A4 (~82 cols)", 82),
        ("Letter (~85 cols)", 85),
        ("Manuscript (66 cols)", 66),
        ("Paperback (54 cols)", 54),
        ("Wide (100 cols)", 100),
    ]

    def __init__(self, initial_index=0):
        self.preset_index = initial_index % len(self.PRESETS)

    @property
    def current_name(self):
        return self.PRESETS[self.preset_index][0]

    @property
    def target_width(self):
        return self.PRESETS[self.preset_index][1]

    def cycle_preset(self):
        self.preset_index = (self.preset_index + 1) % len(self.PRESETS)
        return self.current_name

    def compute_column_width(self, max_x):
        usable = max(20, max_x - 4)
        target = self.target_width
        if target is None:
            return usable
        return min(usable, target)


# Tracks current session word counts, sprint goals, overall lifetime words, and optional countdown timers.
class WritingStats:
    def __init__(self, word_goal=0):
        self.stats_file = Path.home() / ".writist_stats.json"
        self.overall_words = self._load_overall_words()
        self.session_start_time = time.time()
        self.baseline_words = 0
        self.session_words_typed = 0
        self.word_goal = max(0, int(word_goal))
        self.timer_duration = 0
        self.timer_end = None
        self._cached_key = None
        self._cached_metrics = None

    def _load_overall_words(self):
        if self.stats_file.exists():
            try:
                data = json.loads(self.stats_file.read_text(encoding="utf-8"))
                return int(data.get("overall_words", 0))
            except (json.JSONDecodeError, ValueError, OSError):
                return 0
        return 0

    def save_overall_words(self):
        try:
            self.stats_file.write_text(
                json.dumps({"overall_words": self.overall_words}, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def reset_baseline(self, current_word_count):
        self.baseline_words = current_word_count

    def update_word_progress(self, current_word_count):
        delta = current_word_count - self.baseline_words
        if delta > 0:
            self.session_words_typed += delta
            self.overall_words += delta
        self.baseline_words = current_word_count

    def get_goal_status(self):
        if self.word_goal <= 0:
            return ""
        pct = min(100, int((self.session_words_typed / self.word_goal) * 100))
        return f"G:{self.session_words_typed}/{self.word_goal}({pct}%)"

    def start_timer(self, minutes):
        if minutes <= 0:
            self.timer_duration = 0
            self.timer_end = None
        else:
            self.timer_duration = minutes * 60
            self.timer_end = time.time() + self.timer_duration

    def get_timer_status(self):
        if not self.timer_end:
            return "Timer: Off"
        remaining = int(self.timer_end - time.time())
        if remaining <= 0:
            return "Timer: DONE!"
        mins, secs = divmod(remaining, 60)
        return f"Timer: {mins:02d}:{secs:02d}"

    def get_session_elapsed(self):
        elapsed = int(time.time() - self.session_start_time)
        mins, secs = divmod(elapsed, 60)
        hours, mins = divmod(mins, 60)
        return f"{hours:02d}:{mins:02d}:{secs:02d}"

    def analyze_text_cached(self, lines):
        key = tuple(lines)
        if key == self._cached_key and self._cached_metrics is not None:
            return self._cached_metrics
        metrics = self.analyze_text(lines)
        self._cached_key = key
        self._cached_metrics = metrics
        return metrics

    @staticmethod
    def analyze_text(lines):
        full_text = "\n".join(lines)
        char_count = len(full_text)
        words = re.findall(r"\b\w+(?:['’-]\w+)*\b", full_text)
        word_count = len(words)
        paragraphs = [p for p in full_text.split("\n\n") if p.strip()]
        para_count = len(paragraphs) if full_text.strip() else 0
        read_minutes = max(1, round(word_count / 200)) if word_count > 0 else 0
        return {
            "chars": char_count,
            "words": word_count,
            "paragraphs": para_count,
            "read_time": f"{read_minutes}m",
        }


# Handles plain text (.txt) and basic Rich Text Format (.rtf) reading, writing, and folder/file operations
# strictly rooted inside the user's Documents folder.
class FileManager:
    SUPPORTED_EXTENSIONS = (".txt", ".rtf")

    @staticmethod
    def get_documents_root():
        home = Path.home().resolve()
        docs_dir = home / "Documents"
        user_dirs = home / ".config" / "user-dirs.dirs"
        if user_dirs.is_file():
            try:
                for raw_line in user_dirs.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = raw_line.strip()
                    if not line.startswith("XDG_DOCUMENTS_DIR="):
                        continue
                    val = line.split("=", 1)[1].strip().strip('"')
                    expanded = os.path.expandvars(val)
                    candidate = Path(expanded).expanduser()
                    if not candidate.is_absolute():
                        candidate = home / candidate
                    resolved = candidate.resolve()
                    if resolved == home or home in resolved.parents:
                        docs_dir = resolved
                    break
            except OSError:
                pass
        docs_dir.mkdir(parents=True, exist_ok=True)
        return docs_dir

    @staticmethod
    def _is_within_root(target, root):
        return target == root or root in target.parents

    @staticmethod
    def resolve_within_root(filepath, root=None, base_dir=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        raw = Path(filepath).expanduser()
        if raw.is_absolute():
            candidate = raw.resolve()
        else:
            anchor = (Path(base_dir) if base_dir is not None else root_path).resolve()
            if not FileManager._is_within_root(anchor, root_path):
                anchor = root_path
            candidate = (anchor / raw).resolve()
        if not FileManager._is_within_root(candidate, root_path):
            raise PermissionError(f"Path must stay inside {root_path}")
        return candidate

    @staticmethod
    def clamp_directory(directory, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        if directory is None:
            return root_path
        try:
            candidate = FileManager.resolve_within_root(directory, root=root_path, base_dir=root_path)
        except PermissionError:
            return root_path
        if candidate.is_file():
            candidate = candidate.parent
        return candidate if candidate.exists() and candidate.is_dir() else root_path

    @staticmethod
    def is_supported(filepath):
        return Path(filepath).suffix.lower() in FileManager.SUPPORTED_EXTENSIONS

    @staticmethod
    def load_file(filepath, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        path = FileManager.resolve_within_root(filepath, root=root_path)
        if not FileManager.is_supported(path):
            raise ValueError("Only .txt and .rtf formats are supported.")
        raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        if path.suffix.lower() == ".rtf":
            text = FileManager._rtf_to_plain(raw)
        else:
            text = raw
        lines = text.splitlines()
        return lines if lines else [""]

    @staticmethod
    def save_file(filepath, lines, root=None, base_dir=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        path = FileManager.resolve_within_root(filepath, root=root_path, base_dir=base_dir or root_path)
        if not FileManager.is_supported(path):
            raise ValueError("Only .txt and .rtf formats are supported.")
        path.parent.mkdir(parents=True, exist_ok=True)
        plain_text = "\n".join(lines)
        if path.suffix.lower() == ".rtf":
            content = FileManager._plain_to_rtf(plain_text)
        else:
            content = plain_text
        path.write_text(content, encoding="utf-8")
        return str(path)

    @staticmethod
    def delete_file(filepath, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        path = FileManager.resolve_within_root(filepath, root=root_path)
        if not FileManager.is_supported(path):
            raise ValueError("Only .txt and .rtf files can be managed.")
        if path.exists() and path.is_file():
            path.unlink()
            return True
        return False

    @staticmethod
    def rename_file(old_path, new_path, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        src = FileManager.resolve_within_root(old_path, root=root_path)
        dst = FileManager.resolve_within_root(new_path, root=root_path, base_dir=src.parent)
        if not (FileManager.is_supported(src) and FileManager.is_supported(dst)):
            raise ValueError("Both source and destination must be .txt or .rtf.")
        src.rename(dst)
        return str(dst)

    @staticmethod
    def move_file(source_file, target_folder, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        src = FileManager.resolve_within_root(source_file, root=root_path)
        if not src.exists() or not src.is_file():
            raise FileNotFoundError("Source file does not exist.")
        if not FileManager.is_supported(src):
            raise ValueError("Only .txt and .rtf files can be moved.")
        dest_dir = FileManager.resolve_within_root(target_folder, root=root_path)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if not dest_dir.is_dir():
            raise NotADirectoryError("Target path is not a folder.")
        dest_file = dest_dir / src.name
        shutil.move(str(src), str(dest_file))
        return str(dest_file)

    @staticmethod
    def create_directory(parent_dir, folder_name, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        parent = FileManager.resolve_within_root(parent_dir, root=root_path)
        cleaned = folder_name.strip()
        if not cleaned or cleaned in (".", "..") or "/" in cleaned or "\\" in cleaned:
            raise ValueError("Invalid folder name.")
        target = FileManager.resolve_within_root(cleaned, root=root_path, base_dir=parent)
        target.mkdir(parents=True, exist_ok=False)
        return str(target)

    @staticmethod
    def delete_directory(folder_path, recursive=False, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        target = FileManager.resolve_within_root(folder_path, root=root_path)
        protected = {Path("/").resolve(), Path.home().resolve(), root_path}
        if target in protected:
            raise ValueError("Refusing to delete a protected or root directory.")
        if not target.exists() or not target.is_dir():
            raise FileNotFoundError("Folder does not exist.")
        if recursive:
            shutil.rmtree(target)
        else:
            target.rmdir()
        return str(target)

    @staticmethod
    def list_entries(directory=None, root=None):
        root_path = (Path(root) if root is not None else FileManager.get_documents_root()).resolve()
        base = FileManager.clamp_directory(directory, root=root_path)
        if not base.exists() or not base.is_dir():
            return []
        entries = []
        if base != root_path and base.parent != base:
            entries.append(("up", "..", base.parent))
        dirs = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda p: p.name.lower())
        files = sorted(
            [f for f in base.iterdir() if f.is_file() and FileManager.is_supported(f)],
            key=lambda p: p.name.lower(),
        )
        for d in dirs:
            entries.append(("dir", f"[DIR] {d.name}", d))
        for f in files:
            entries.append(("file", f.name, f))
        return entries

    @staticmethod
    def _plain_to_rtf(text):
        escaped = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
        rtf_body = escaped.replace("\n", "\\par\n")
        return (
            "{\\rtf1\\ansi\\deff0\n"
            "{\\fonttbl{\\f0 Courier New;}}\n"
            "\\f0\\fs24\n"
            f"{rtf_body}\n}}"
        )

    @staticmethod
    def _rtf_to_plain(rtf_text):
        text = re.sub(r"\\par[d]?\s?", "\n", rtf_text)
        text = re.sub(r"\\line\s?", "\n", text)
        text = re.sub(r"{\\[^{}]+}", "", text)
        text = re.sub(r"\\[a-zA-Z]+\d*\s?", "", text)
        text = text.replace("\\{", "{").replace("\\}", "}").replace("\\\\", "\\")
        text = text.replace("{", "").replace("}", "")
        return text.strip()


# Transfers documents over HTTP/HTTPS WebDAV without requiring root or kernel mounts.
class NetworkTransfer:
    @staticmethod
    def transfer_via_webdav(source_file, destination_url, username="", password=""):
        src = Path(source_file).expanduser().resolve()
        if not src.exists():
            return False, "Save your file locally before transferring."

        url = destination_url.strip()
        if not url.startswith(("http://", "https://")):
            return False, "WebDAV URL must start with http:// or https://."

        target_url = url if url.lower().endswith((".txt", ".rtf")) else f"{url.rstrip('/')}/{src.name}"

        try:
            data = src.read_bytes()
        except OSError as err:
            return False, f"Read error: {err}"

        headers = {"Content-Type": "application/octet-stream"}
        if username:
            token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"

        req = urllib.request.Request(target_url, data=data, headers=headers, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = getattr(resp, "status", 200)
                if 200 <= status < 300:
                    return True, f"Uploaded via WebDAV ({status}) to {target_url}"
                return False, f"WebDAV upload returned HTTP {status}."
        except urllib.error.HTTPError as err:
            return False, f"WebDAV failed: HTTP {err.code} {err.reason}"
        except urllib.error.URLError as err:
            return False, f"WebDAV connection error: {err.reason}"
        except OSError as err:
            return False, f"WebDAV error: {err}"


# Main text-based UI controller with always-on word wrap, page scaling, undo, search, and folder/file management.
class WritistApp:
    SHORTCUTS = [
        ("Ctrl+G / F1", "Open Command Menu"),
        ("Ctrl+N", "New Document (.txt / .rtf)"),
        ("Ctrl+O", "File & Folder Manager"),
        ("Ctrl+S", "Save Current Document"),
        ("Ctrl+F", "Find Text in Document"),
        ("Ctrl+Z", "Undo Last Edit"),
        ("Ctrl+W", "Set Session Word Goal"),
        ("Ctrl+P", "Cycle Page Size Preset"),
        ("Ctrl+K", "Toggle Display Counters"),
        ("Ctrl+R", "Set / Disable Writing Timer"),
        ("Ctrl+T", "Cycle Writer Color Theme"),
        ("Ctrl+Y", "Transfer File (WebDAV)"),
        ("Ctrl+Q", "Quit Writist"),
        ("Arrows/PgUp/PgDn", "Navigate Document"),
        ("Enter / Backspace", "Split or Join Lines"),
        ("Tab", "Insert 4 Spaces"),
    ]

    def __init__(self, stdscr, initial_file=None):
        self.stdscr = stdscr
        self.is_gui = isinstance(stdscr, GuiCursesScreen)
        self.env = EnvironmentDetector.get_environment_info(gui_mode=self.is_gui)
        self.config = ConfigManager()
        self.theme = ThemeManager(
            gui_screen=stdscr if self.is_gui else None,
            initial_index=self.config.data["theme_index"],
        )
        self.layout = PageLayoutManager(initial_index=self.config.data["layout_index"])
        self.stats = WritingStats(word_goal=self.config.data["word_goal"])
        self.root_dir = FileManager.get_documents_root()

        self.lines = [""]
        self.cursor_y = 0
        self.cursor_x = 0
        self.scroll_row = 0
        self.current_file = None
        self.dirty = False
        self.last_query = ""
        self.undo_stack = []
        self.status_message = f"{APP_TITLE} ready"

        self.show_metrics = dict(self.config.data["show_metrics"])

        if initial_file:
            self._try_load_initial_file(initial_file)

    def _try_load_initial_file(self, raw_path):
        try:
            resolved = FileManager.resolve_within_root(raw_path, root=self.root_dir)
            if resolved.is_file() and FileManager.is_supported(resolved):
                self.lines = FileManager.load_file(resolved, root=self.root_dir)
                self.current_file = str(resolved)
                self.stats.reset_baseline(self.stats.analyze_text_cached(self.lines)["words"])
                self.status_message = f"Loaded {resolved.name}"
        except Exception as err:
            self.status_message = f"Startup open skipped: {err}"

    def _push_undo(self):
        snapshot = (list(self.lines), self.cursor_y, self.cursor_x)
        if not self.undo_stack or self.undo_stack[-1][0] != snapshot[0]:
            self.undo_stack.append(snapshot)
            if len(self.undo_stack) > 100:
                self.undo_stack.pop(0)

    def _action_undo(self):
        if not self.undo_stack:
            self.status_message = "Nothing to undo."
            return
        lines, cy, cx = self.undo_stack.pop()
        self.lines = lines
        self.cursor_y = min(cy, len(self.lines) - 1)
        self.cursor_x = min(cx, len(self.lines[self.cursor_y]))
        self.dirty = True
        self.stats.reset_baseline(self.stats.analyze_text_cached(self.lines)["words"])
        self.status_message = "Undid last change."

    def _persist_prefs(self):
        self.config.data["theme_index"] = self.theme.current_index
        self.config.data["layout_index"] = self.layout.preset_index
        self.config.data["word_goal"] = self.stats.word_goal
        self.config.data["show_metrics"] = dict(self.show_metrics)
        self.config.save()

    def run(self):
        if not self.is_gui:
            EnvironmentDetector.request_fullscreen()
            try:
                curses.raw()
            except curses.error:
                try:
                    curses.cbreak()
                except curses.error:
                    pass
            curses.noecho()
        self.stdscr.keypad(True)
        self.stdscr.timeout(500)
        self.theme.apply_theme()

        while True:
            self._render()
            key = self.stdscr.getch()
            if key == -1:
                continue
            if not self._handle_keypress(key):
                break

        self._persist_prefs()
        self.stats.save_overall_words()

    def _build_visual_rows(self, col_width):
        rows = []
        for line_idx, text in enumerate(self.lines):
            if len(text) == 0:
                rows.append((line_idx, 0, ""))
                continue
            start = 0
            while start < len(text):
                end = start + col_width
                if end < len(text):
                    split_at = text.rfind(" ", start + 1, end + 1)
                    if split_at > start:
                        end = split_at + 1
                rows.append((line_idx, start, text[start:end]))
                start = end
        return rows

    def _cursor_visual_pos(self, rows, col_width):
        for idx, (line_idx, start, chunk) in enumerate(rows):
            if line_idx != self.cursor_y:
                continue
            chunk_end = start + len(chunk)
            is_last_chunk = (idx + 1 >= len(rows)) or (rows[idx + 1][0] != line_idx)
            if start <= self.cursor_x < chunk_end or (is_last_chunk and self.cursor_x >= start):
                return idx, min(self.cursor_x - start, max(0, col_width - 1))
        return 0, 0

    def _handle_keypress(self, key):
        max_y, _ = self.stdscr.getmaxyx()
        page_step = max(1, max_y - 4)

        if key == curses.KEY_RESIZE:
            if not self.is_gui:
                try:
                    curses.resizeterm(*self.stdscr.getmaxyx())
                except curses.error:
                    pass
            return True
        if key == 17:
            if self.dirty:
                choice = self._prompt_input("Unsaved changes! Save before exit? (y/n/c): ").lower()
                if choice == "c":
                    return True
                if choice == "y":
                    self._action_save()
            return False
        elif key in (7, curses.KEY_F1):
            self._open_command_menu()
        elif key == 6:
            self._action_find()
        elif key == 26:
            self._action_undo()
        elif key == 23:
            self._action_set_goal()
        elif key == 19:
            self._action_save()
        elif key == 15:
            self._action_file_browser()
        elif key == 14:
            self._action_new_file()
        elif key == 20:
            self._action_cycle_theme()
        elif key == 18:
            self._action_set_timer()
        elif key == 25:
            self._action_transfer()
        elif key == 11:
            self._action_toggle_metrics()
        elif key == 16:
            preset = self.layout.cycle_preset()
            self._persist_prefs()
            self.status_message = f"Page size: {preset}"
        elif key == curses.KEY_PPAGE:
            self.cursor_y = max(0, self.cursor_y - page_step)
            self.cursor_x = min(self.cursor_x, len(self.lines[self.cursor_y]))
        elif key == curses.KEY_NPAGE:
            self.cursor_y = min(len(self.lines) - 1, self.cursor_y + page_step)
            self.cursor_x = min(self.cursor_x, len(self.lines[self.cursor_y]))
        elif key == curses.KEY_UP:
            if self.cursor_y > 0:
                self.cursor_y -= 1
                self.cursor_x = min(self.cursor_x, len(self.lines[self.cursor_y]))
        elif key == curses.KEY_DOWN:
            if self.cursor_y < len(self.lines) - 1:
                self.cursor_y += 1
                self.cursor_x = min(self.cursor_x, len(self.lines[self.cursor_y]))
        elif key == curses.KEY_LEFT:
            if self.cursor_x > 0:
                self.cursor_x -= 1
            elif self.cursor_y > 0:
                self.cursor_y -= 1
                self.cursor_x = len(self.lines[self.cursor_y])
        elif key == curses.KEY_RIGHT:
            if self.cursor_x < len(self.lines[self.cursor_y]):
                self.cursor_x += 1
            elif self.cursor_y < len(self.lines) - 1:
                self.cursor_y += 1
                self.cursor_x = 0
        elif key == curses.KEY_HOME:
            self.cursor_x = 0
        elif key == curses.KEY_END:
            self.cursor_x = len(self.lines[self.cursor_y])
        elif key in (10, 13, curses.KEY_ENTER):
            self._push_undo()
            current = self.lines[self.cursor_y]
            self.lines[self.cursor_y] = current[: self.cursor_x]
            self.lines.insert(self.cursor_y + 1, current[self.cursor_x :])
            self.cursor_y += 1
            self.cursor_x = 0
            self._mark_modified()
        elif key in (8, 127, curses.KEY_BACKSPACE):
            if self.cursor_x > 0:
                self._push_undo()
                line = self.lines[self.cursor_y]
                self.lines[self.cursor_y] = line[: self.cursor_x - 1] + line[self.cursor_x :]
                self.cursor_x -= 1
                self._mark_modified()
            elif self.cursor_y > 0:
                self._push_undo()
                prev_len = len(self.lines[self.cursor_y - 1])
                self.lines[self.cursor_y - 1] += self.lines.pop(self.cursor_y)
                self.cursor_y -= 1
                self.cursor_x = prev_len
                self._mark_modified()
        elif key == curses.KEY_DC:
            line = self.lines[self.cursor_y]
            if self.cursor_x < len(line):
                self._push_undo()
                self.lines[self.cursor_y] = line[: self.cursor_x] + line[self.cursor_x + 1 :]
                self._mark_modified()
            elif self.cursor_y < len(self.lines) - 1:
                self._push_undo()
                self.lines[self.cursor_y] += self.lines.pop(self.cursor_y + 1)
                self._mark_modified()
        elif key == 9:
            self._push_undo()
            line = self.lines[self.cursor_y]
            self.lines[self.cursor_y] = line[: self.cursor_x] + "    " + line[self.cursor_x :]
            self.cursor_x += 4
            self._mark_modified()
        elif 32 <= key <= 126:
            self._push_undo()
            ch = chr(key)
            line = self.lines[self.cursor_y]
            self.lines[self.cursor_y] = line[: self.cursor_x] + ch + line[self.cursor_x :]
            self.cursor_x += 1
            self._mark_modified()
        return True

    def _safe_addstr(self, y, x, text, attr):
        max_y, max_x = self.stdscr.getmaxyx()
        if y < 0 or y >= max_y or x >= max_x:
            return
        usable = max_x - x - (1 if y == max_y - 1 and x + len(text) >= max_x else 0)
        if usable <= 0:
            return
        try:
            self.stdscr.addstr(y, x, text[:usable], attr)
        except curses.error:
            pass

    def _show_dialog(self, title, message, is_warning=False):
        self.stdscr.timeout(-1)
        self.stdscr.erase()
        max_y, max_x = self.stdscr.getmaxyx()
        banner_attr = (curses.A_BOLD | curses.A_REVERSE) if is_warning else self.theme.attr(2)
        self._safe_addstr(2, 4, f" {title} ", banner_attr)

        wrap_width = max(16, max_x - 8)
        words = message.split()
        lines = []
        current = ""
        for w in words:
            candidate = f"{current} {w}".strip()
            if len(candidate) <= wrap_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = w
        if current:
            lines.append(current)

        for idx, line in enumerate(lines[: max(1, max_y - 8)]):
            self._safe_addstr(4 + idx, 4, line, self.theme.attr(1))

        prompt_y = min(max_y - 2, 5 + len(lines))
        self._safe_addstr(prompt_y, 4, " Press any key to continue... ", self.theme.attr(3))
        self.stdscr.refresh()
        self.stdscr.getch()
        self.stdscr.timeout(500)

    def _mark_modified(self):
        self.dirty = True
        metrics = self.stats.analyze_text_cached(self.lines)
        self.stats.update_word_progress(metrics["words"])

    def _fit_bar(self, parts, max_x, sep=" | "):
        if not parts:
            return " ".ljust(max_x)[:max_x]
        fitted = []
        current_len = 1
        for part in parts:
            add_len = len(part) if not fitted else len(sep) + len(part)
            if current_len + add_len >= max_x:
                break
            fitted.append(part)
            current_len += add_len
        return (" " + sep.join(fitted)).ljust(max_x)[:max_x]

    def _render(self):
        try:
            self.stdscr.bkgd(" ", self.theme.attr(1))
        except curses.error:
            pass
        self.stdscr.erase()
        max_y, max_x = self.stdscr.getmaxyx()
        if max_y < 6 or max_x < 25:
            self._safe_addstr(0, 0, "Terminal too small.", self.theme.attr(1))
            self.stdscr.refresh()
            return

        doc_name = Path(self.current_file).name if self.current_file else "[Untitled.txt]"
        dirty_flag = "*" if self.dirty else ""
        header_left = f" WRITIST V{APP_VERSION} | {doc_name}{dirty_flag}"
        header_candidates = [
            f"{self.layout.current_name} | {self.stats.get_timer_status()} | {self.theme.current_name} ",
            f"{self.layout.current_name} | {self.stats.get_timer_status()} ",
            f"{self.stats.get_timer_status()} ",
            "",
        ]
        header_right = ""
        for cand in header_candidates:
            if len(header_left) + len(cand) <= max_x:
                header_right = cand
                break
        header_space = max(0, max_x - len(header_left) - len(header_right))
        header = (header_left + (" " * header_space) + header_right)[:max_x]
        self._safe_addstr(0, 0, header, self.theme.attr(2))

        edit_height = max_y - 3
        col_width = self.layout.compute_column_width(max_x)
        left_margin = max(2, (max_x - col_width) // 2)

        rows = self._build_visual_rows(col_width)
        cursor_row, cursor_col = self._cursor_visual_pos(rows, col_width)

        if cursor_row < self.scroll_row:
            self.scroll_row = cursor_row
        elif cursor_row >= self.scroll_row + edit_height:
            self.scroll_row = cursor_row - edit_height + 1

        for screen_offset in range(edit_height):
            row_idx = self.scroll_row + screen_offset
            if row_idx >= len(rows):
                break
            _, _, chunk = rows[row_idx]
            self._safe_addstr(screen_offset + 1, left_margin, chunk, self.theme.attr(1))

        metrics = self.stats.analyze_text_cached(self.lines)
        metric_parts = []
        if self.show_metrics["words"]:
            metric_parts.append(f"W:{metrics['words']}")
        if self.show_metrics["chars"]:
            metric_parts.append(f"C:{metrics['chars']}")
        if self.show_metrics["paragraphs"]:
            metric_parts.append(f"P:{metrics['paragraphs']}")
        if self.show_metrics["read_time"]:
            metric_parts.append(f"R:{metrics['read_time']}")
        goal_str = self.stats.get_goal_status()
        if goal_str:
            metric_parts.append(goal_str)
        metric_parts.append(f"S:{self.stats.session_words_typed}w ({self.stats.get_session_elapsed()})")
        metric_parts.append(f"T:{self.stats.overall_words}w")
        self._safe_addstr(max_y - 2, 0, self._fit_bar(metric_parts, max_x), self.theme.attr(2))

        footer_parts = [
            self.status_message,
            "Ctrl+F:Find",
            "Ctrl+Z:Undo",
            "Ctrl+O:Files",
            "Ctrl+G:Menu",
            "Ctrl+Q:Quit",
        ]
        self._safe_addstr(max_y - 1, 0, self._fit_bar(footer_parts, max_x), self.theme.attr(3))

        screen_y = (cursor_row - self.scroll_row) + 1
        screen_x = left_margin + cursor_col
        if 1 <= screen_y <= edit_height and 0 <= screen_x < max_x:
            try:
                self.stdscr.move(screen_y, screen_x)
            except curses.error:
                pass

        self.stdscr.refresh()

    def _prompt_input(self, prompt_text, secret=False):
        max_y, max_x = self.stdscr.getmaxyx()
        if not self.is_gui and not secret:
            curses.echo()
        self.stdscr.timeout(-1)
        self._safe_addstr(max_y - 1, 0, (" " + prompt_text).ljust(max_x)[:max_x], self.theme.attr(2))
        start_x = min(len(prompt_text) + 1, max(0, max_x - 2))
        try:
            self.stdscr.move(max_y - 1, start_x)
            if self.is_gui:
                raw = self.stdscr.getstr(max_y - 1, start_x, max(1, max_x - start_x - 1), secret=secret)
            else:
                raw = self.stdscr.getstr(max_y - 1, start_x, max(1, max_x - start_x - 1))
            value = raw.decode("utf-8", errors="ignore").strip()
        except curses.error:
            value = ""
        if not self.is_gui:
            curses.noecho()
        self.stdscr.timeout(500)
        return value

    def _action_cycle_theme(self):
        name = self.theme.cycle_theme()
        self._persist_prefs()
        self.status_message = f"Theme: {name}"

    def _action_find(self):
        prompt = f"Find [{self.last_query}]: " if self.last_query else "Find: "
        query = self._prompt_input(prompt) or self.last_query
        if not query:
            return
        self.last_query = query
        needle = query.lower()

        total = len(self.lines)
        for offset in range(total):
            idx = (self.cursor_y + offset) % total
            line = self.lines[idx].lower()
            start_col = self.cursor_x + 1 if offset == 0 else 0
            pos = line.find(needle, start_col)
            if pos != -1:
                self.cursor_y = idx
                self.cursor_x = pos
                self.status_message = f"Found '{query}' at line {idx + 1}."
                return
        self.status_message = f"'{query}' not found."

    def _action_set_goal(self):
        val = self._prompt_input("Session word goal (0 to disable): ")
        if val.isdigit():
            self.stats.word_goal = int(val)
            self._persist_prefs()
            self.status_message = (
                f"Word goal set to {self.stats.word_goal}." if self.stats.word_goal > 0 else "Word goal disabled."
            )

    def _open_command_menu(self):
        options = [
            ("1. New Document (.txt / .rtf)", self._action_new_file),
            ("2. File & Folder Manager", self._action_file_browser),
            ("3. Save Document", self._action_save),
            ("4. Save As (.txt or .rtf)", self._action_save_as),
            ("5. Page Size Settings", self._action_page_settings),
            ("6. Toggle Counters (Chars/Words/Paras/Read)", self._action_toggle_metrics),
            ("7. Set Writing Timer", self._action_set_timer),
            ("8. Cycle Writer Theme", self._action_cycle_theme),
            ("9. Transfer File (WebDAV)", self._action_transfer),
            ("F. Find in Document", self._action_find),
            ("U. Undo Last Edit", self._action_undo),
            ("W. Set Session Word Goal", self._action_set_goal),
            ("S. Keyboard Shortcuts", self._action_shortcuts),
            ("A. About Writist", self._action_about),
            ("0. Return to Editor", lambda: None),
        ]
        selected = 0
        self.stdscr.timeout(-1)
        while True:
            self.stdscr.erase()
            max_y, max_x = self.stdscr.getmaxyx()
            self._safe_addstr(1, 3, f"=== WRITIST V{APP_VERSION} COMMAND MENU ===", self.theme.attr(3))
            for idx, (label, _) in enumerate(options):
                attr = self.theme.attr(2) if idx == selected else self.theme.attr(1)
                self._safe_addstr(3 + idx, 5, f" {label} ".ljust(min(55, max(1, max_x - 6))), attr)
            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key in (27, 7):
                break
            elif key == curses.KEY_UP:
                selected = (selected - 1) % len(options)
            elif key == curses.KEY_DOWN:
                selected = (selected + 1) % len(options)
            elif key in (ord("f"), ord("F")):
                self.stdscr.timeout(500)
                self._action_find()
                return
            elif key in (ord("u"), ord("U")):
                self.stdscr.timeout(500)
                self._action_undo()
                return
            elif key in (ord("w"), ord("W")):
                self.stdscr.timeout(500)
                self._action_set_goal()
                return
            elif key in (ord("s"), ord("S")):
                self.stdscr.timeout(500)
                self._action_shortcuts()
                return
            elif key in (ord("a"), ord("A")):
                self.stdscr.timeout(500)
                self._action_about()
                return
            elif ord("0") <= key <= ord("9"):
                num = key - ord("0")
                idx = len(options) - 1 if num == 0 else num - 1
                if idx < len(options):
                    self.stdscr.timeout(500)
                    options[idx][1]()
                    return
            elif key in (10, 13, curses.KEY_ENTER):
                self.stdscr.timeout(500)
                options[selected][1]()
                return
        self.stdscr.timeout(500)

    def _action_shortcuts(self):
        offset = 0
        self.stdscr.timeout(-1)
        while True:
            self.stdscr.erase()
            max_y, max_x = self.stdscr.getmaxyx()
            self._safe_addstr(1, 3, "=== KEYBOARD SHORTCUTS (Up/Down to scroll, Esc to return) ===", self.theme.attr(3))
            visible_rows = max(1, max_y - 5)
            max_offset = max(0, len(self.SHORTCUTS) - visible_rows)
            offset = min(offset, max_offset)

            for i in range(visible_rows):
                idx = offset + i
                if idx >= len(self.SHORTCUTS):
                    break
                keys, desc = self.SHORTCUTS[idx]
                row_text = f" {keys:<18}  {desc}"
                self._safe_addstr(3 + i, 4, row_text[: max(1, max_x - 5)], self.theme.attr(1))

            self._safe_addstr(max_y - 1, 2, " Esc / Enter: Back ", self.theme.attr(2))
            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key in (27, 10, 13, curses.KEY_ENTER):
                break
            elif key == curses.KEY_UP:
                offset = max(0, offset - 1)
            elif key == curses.KEY_DOWN:
                offset = min(max_offset, offset + 1)
        self.stdscr.timeout(500)

    def _action_page_settings(self):
        selected = self.layout.preset_index
        self.stdscr.timeout(-1)
        while True:
            self.stdscr.erase()
            self._safe_addstr(1, 3, "=== PAGE SIZE (Enter: Apply, Esc: Back) ===", self.theme.attr(3))
            for idx, (name, _) in enumerate(PageLayoutManager.PRESETS):
                mark = "*" if idx == self.layout.preset_index else " "
                attr = self.theme.attr(2) if idx == selected else self.theme.attr(1)
                self._safe_addstr(3 + idx, 5, f" [{mark}] {name} ", attr)
            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key == 27:
                break
            elif key == curses.KEY_UP:
                selected = (selected - 1) % len(PageLayoutManager.PRESETS)
            elif key == curses.KEY_DOWN:
                selected = (selected + 1) % len(PageLayoutManager.PRESETS)
            elif key in (10, 13, curses.KEY_ENTER):
                self.layout.preset_index = selected
                self.scroll_row = 0
                self._persist_prefs()
                self.status_message = f"Page size: {self.layout.current_name}"
                break
        self.stdscr.timeout(500)

    def _action_new_file(self):
        if self.dirty:
            if self._prompt_input("Discard unsaved changes? (y/n): ").lower() != "y":
                return
        self.lines = [""]
        self.cursor_y = 0
        self.cursor_x = 0
        self.scroll_row = 0
        self.current_file = None
        self.dirty = False
        self.undo_stack.clear()
        self.stats.reset_baseline(0)
        self.status_message = "Started new document."

    def _action_save(self):
        if not self.current_file:
            self._action_save_as()
            return
        try:
            saved = FileManager.save_file(self.current_file, self.lines, root=self.root_dir)
            self.current_file = saved
            self.dirty = False
            self.stats.save_overall_words()
            self.status_message = f"Saved: {Path(saved).name}"
        except Exception as err:
            self.status_message = f"Save error: {err}"

    def _action_save_as(self):
        filename = self._prompt_input("Save as (.txt or .rtf) in Documents: ")
        if not filename:
            return
        if not FileManager.is_supported(filename):
            filename += ".txt"
        try:
            saved = FileManager.save_file(filename, self.lines, root=self.root_dir, base_dir=self.root_dir)
            self.current_file = saved
            self.dirty = False
            self.stats.save_overall_words()
            self.status_message = f"Saved as: {Path(saved).name}"
        except Exception as err:
            self.status_message = f"Save error: {err}"

    def _action_file_browser(self):
        root_dir = FileManager.get_documents_root()
        self.root_dir = root_dir
        current_dir = root_dir
        selected = 0
        self.stdscr.timeout(-1)
        while True:
            current_dir = FileManager.clamp_directory(current_dir, root=root_dir)
            entries = FileManager.list_entries(current_dir, root=root_dir)
            self.stdscr.erase()
            max_y, max_x = self.stdscr.getmaxyx()
            self._safe_addstr(1, 2, f"ROOT/DIR: {current_dir} (Root: {root_dir})", self.theme.attr(3))
            self._safe_addstr(
                2,
                2,
                "[Enter]Open [R]Rename [D]DelFile [V]Move [M]NewDir [X]DelDir [C]Path [Esc]Back",
                self.theme.attr(1),
            )
            if not entries:
                self._safe_addstr(4, 4, "(No folders or .txt/.rtf files here)", self.theme.attr(1))
            else:
                selected = min(selected, len(entries) - 1)
                for idx, (_, label, _) in enumerate(entries[: max(1, max_y - 6)]):
                    attr = self.theme.attr(2) if idx == selected else self.theme.attr(1)
                    self._safe_addstr(4 + idx, 4, f" {label} ".ljust(min(60, max(1, max_x - 6))), attr)
            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key == 27:
                break
            elif key == curses.KEY_UP and entries:
                selected = (selected - 1) % len(entries)
            elif key == curses.KEY_DOWN and entries:
                selected = (selected + 1) % len(entries)
            elif key in (10, 13, curses.KEY_ENTER) and entries:
                kind, _, target = entries[selected]
                if kind in ("dir", "up"):
                    current_dir = FileManager.clamp_directory(target, root=root_dir)
                    selected = 0
                else:
                    try:
                        self.lines = FileManager.load_file(target, root=root_dir)
                        self.current_file = str(target)
                        self.cursor_y = 0
                        self.cursor_x = 0
                        self.scroll_row = 0
                        self.dirty = False
                        self.undo_stack.clear()
                        self.stats.reset_baseline(self.stats.analyze_text_cached(self.lines)["words"])
                        self.status_message = f"Loaded {target.name}"
                    except Exception as err:
                        self.status_message = f"Open error: {err}"
                    break
            elif key in (ord("r"), ord("R")) and entries:
                kind, _, target = entries[selected]
                if kind == "file":
                    new_name = self._prompt_input(f"Rename {target.name} to: ")
                    if new_name:
                        try:
                            new_path = FileManager.rename_file(target, target.parent / new_name, root=root_dir)
                            if self.current_file == str(target):
                                self.current_file = new_path
                            self.status_message = f"Renamed to {Path(new_path).name}"
                        except Exception as err:
                            self.status_message = f"Rename error: {err}"
            elif key in (ord("d"), ord("D")) and entries:
                kind, _, target = entries[selected]
                if kind == "file":
                    if self._prompt_input(f"Delete {target.name}? (y/n): ").lower() == "y":
                        try:
                            FileManager.delete_file(target, root=root_dir)
                            if self.current_file == str(target):
                                self.current_file = None
                            self.status_message = f"Deleted {target.name}"
                        except Exception as err:
                            self.status_message = f"Delete error: {err}"
            elif key in (ord("v"), ord("V")) and entries:
                kind, _, target = entries[selected]
                if kind == "file":
                    dest_folder = self._prompt_input(f"Move {target.name} to subfolder (in Documents): ")
                    if dest_folder:
                        try:
                            moved = FileManager.move_file(target, dest_folder, root=root_dir)
                            if self.current_file == str(target):
                                self.current_file = moved
                            self.status_message = f"Moved to {Path(moved).parent.name}/"
                        except Exception as err:
                            self.status_message = f"Move error: {err}"
            elif key in (ord("m"), ord("M")):
                folder_name = self._prompt_input("New folder name: ")
                if folder_name:
                    try:
                        created = FileManager.create_directory(current_dir, folder_name, root=root_dir)
                        self.status_message = f"Created folder: {Path(created).name}"
                    except Exception as err:
                        self.status_message = f"Folder error: {err}"
            elif key in (ord("x"), ord("X")) and entries:
                kind, _, target = entries[selected]
                if kind == "dir":
                    mode = self._prompt_input(f"Delete {target.name}? (e=empty / r=recursive / n=no): ").lower()
                    try:
                        if mode == "e":
                            FileManager.delete_directory(target, recursive=False, root=root_dir)
                            self.status_message = f"Deleted folder: {target.name}"
                        elif mode == "r":
                            FileManager.delete_directory(target, recursive=True, root=root_dir)
                            self.status_message = f"Deleted folder & contents: {target.name}"
                    except Exception as err:
                        self.status_message = f"Delete folder error: {err}"
            elif key in (ord("c"), ord("C")):
                new_dir = self._prompt_input("Subfolder path (within Documents): ")
                if new_dir:
                    try:
                        resolved_dir = FileManager.resolve_within_root(new_dir, root=root_dir, base_dir=root_dir)
                        if resolved_dir.is_dir():
                            current_dir = resolved_dir
                            selected = 0
                        else:
                            self.status_message = "Folder not found inside Documents."
                    except PermissionError:
                        self.status_message = "Cannot leave Documents root."
        self.stdscr.timeout(500)

    def _action_toggle_metrics(self):
        keys = ["chars", "words", "paragraphs", "read_time"]
        labels = ["Character Count", "Word Count", "Paragraph Count", "Read Time"]
        selected = 0
        self.stdscr.timeout(-1)
        while True:
            self.stdscr.erase()
            self._safe_addstr(1, 3, "=== TOGGLE DISPLAY METRICS ===", self.theme.attr(3))
            for idx, (k, label) in enumerate(zip(keys, labels)):
                state = "[ON ]" if self.show_metrics[k] else "[OFF]"
                attr = self.theme.attr(2) if idx == selected else self.theme.attr(1)
                self._safe_addstr(3 + idx, 5, f" {state} {label} ", attr)
            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key == 27:
                break
            elif key == curses.KEY_UP:
                selected = (selected - 1) % len(keys)
            elif key == curses.KEY_DOWN:
                selected = (selected + 1) % len(keys)
            elif key in (32, 10, 13, curses.KEY_ENTER):
                self.show_metrics[keys[selected]] = not self.show_metrics[keys[selected]]
                self._persist_prefs()
        self.stdscr.timeout(500)

    def _action_set_timer(self):
        val = self._prompt_input("Set timer in minutes (0 to disable): ")
        if val.isdigit():
            mins = int(val)
            self.stats.start_timer(mins)
            self.status_message = f"Timer set for {mins} min." if mins > 0 else "Timer disabled."

    def _action_transfer(self):
        if not self.current_file:
            self._action_save_as()
            if not self.current_file:
                return
        elif self.dirty:
            self._action_save()

        dest_url = self._prompt_input("WebDAV URL (folder or file): ")
        if not dest_url:
            return
        username = self._prompt_input("WebDAV username (blank if none): ")
        password = self._prompt_input("WebDAV password (blank if none): ", secret=True) if username else ""

        ok, msg = NetworkTransfer.transfer_via_webdav(
            source_file=self.current_file,
            destination_url=dest_url,
            username=username,
            password=password,
        )
        if ok:
            self.status_message = msg
            self._show_dialog("TRANSFER SUCCESS", msg, is_warning=False)
        else:
            warning_msg = f"Transfer failed: {msg}"
            self.status_message = warning_msg
            self._show_dialog("WARNING: TRANSFER FAILED", warning_msg, is_warning=True)

    def _action_about(self):
        self.stdscr.timeout(-1)
        self.stdscr.erase()
        self._safe_addstr(2, 4, f"WRITIST V{APP_VERSION} - Minimalist Linux Writerdeck", self.theme.attr(3))
        self._safe_addstr(3, 4, "Copyright (c) 2026 Kira Herdman.", self.theme.attr(1))
        self._safe_addstr(4, 4, "License: GNU General Public License v3.0 (GPLv3)", self.theme.attr(1))
        self._safe_addstr(6, 4, f"Env: {self.env['mode']} | TERM={self.env['term']} | Font={self.env['font']}", self.theme.attr(1))
        self._safe_addstr(7, 4, f"Root: {self.root_dir} | Formats: .txt & .rtf", self.theme.attr(1))
        self._safe_addstr(9, 4, "Press any key to return...", self.theme.attr(2))
        self.stdscr.refresh()
        self.stdscr.getch()
        self.stdscr.timeout(500)


def _parse_args(argv):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--no-gui", action="store_true")
    parser.add_argument("--file", dest="file_path", default=None)
    args, _ = parser.parse_known_args(argv)
    return args


# Application entry point that uses a fullscreen GUI border on GUI systems and curses/TTY otherwise.
def main():
    args = _parse_args(sys.argv[1:])
    if args.version:
        print(APP_TITLE)
        return

    EnvironmentDetector.ensure_locale()
    EnvironmentDetector.ensure_valid_term()
    cfg = ConfigManager()

    if EnvironmentDetector.can_use_gui_window(allow_gui=not args.no_gui):
        try:
            gui_screen = GuiCursesScreen(font_size=cfg.data.get("font_size", 15))
            try:
                WritistApp(gui_screen, initial_file=args.file_path).run()
            finally:
                gui_screen.close()
            return
        except Exception:
            pass

    if EnvironmentDetector.launch_in_terminal_if_needed():
        return
    EnvironmentDetector.request_fullscreen()
    try:
        curses.wrapper(lambda stdscr: WritistApp(stdscr, initial_file=args.file_path).run())
    except curses.error as err:
        print(f"Writist terminal error: {err}")
        print("Try: TERM=xterm-256color writist  (or TERM=linux writist in a TTY)")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()