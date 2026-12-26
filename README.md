# WRITIST V1.2 - COMPLETE FEATURE OVERVIEW

A distraction-free, keyboard-only Linux Writerdeck.

This program is ment to be used on a text only debian based linux system but can be used on a GUI linux system as well with all the functionality on both systems.

License: GNU General Public License v3.0 (GPLv3) | Copyright (c) 2026 Kira Herdman


# ENVIRONMENT & LAUNCH DETECTION

- Dual-Mode Execution: Automatically detects whether it is running inside a 
  GUI Terminal (X11/Wayland) or a Headless Linux Console TTY.

- Auto-Terminal Spawning: If launched outside an interactive TTY (e.g., from a 
  desktop application launcher), it automatically locates and launches inside an 
  installed monospace terminal emulator (supports foot, alacritty, kitty, 
  wezterm, gnome-terminal, konsole, xfce4-terminal, tilix, mate-terminal, xterm, 
  and x-terminal-emulator).

- Automatic Fullscreen & Unblanking: Requests fullscreen mode via X11 window 
  managers (wmctrl / xdotool) or terminal emulator flags, and unblanks the screen 
  on raw Linux TTY consoles.

- Locale & Terminfo Normalization: Automatically configures UTF-8 locales and 
  verifies valid TERM definitions (falling back safely to xterm-256color, 
  linux, vt100, etc.) to prevent curses initialization errors.


# DISTRACTION-FREE TEXT EDITOR

- Keyboard-Only Interface: Designed for mouse-free, zero-distraction writing.

- Dynamic Word Wrapping: Always-on word wrapping that cleanly breaks lines at 
  word boundaries based on the active page width preset.

- Centered Writing Column: Automatically centers the text column horizontally 
  within the terminal window with balanced margins.

- Responsive Terminal Resizing: Dynamically adapts layout, wrapping, and 
  status bars when the terminal window is resized.

- Unsaved Changes Protection: Prompts to save, discard, or cancel before 
  creating a new document or exiting the application.

- Standard Editing Controls: Full cursor navigation (Arrows, Home, End), line 
  splitting/joining (Enter, Backspace, Delete), and 4-space Tab indentation.


# PAGE LAYOUT & COLUMN PRESETS

Cycle quickly between writer-friendly column widths (Ctrl+P or via Menu):
- Auto (Full): Adapts dynamically to the full usable width of the terminal.

- A4 (~82 cols): Approximates standard A4 page line width.

- Letter (~85 cols): Approximates US Letter page line width.

- Manuscript (66 cols): Classic standard manuscript formatting width.

- Paperback (54 cols): Simulates narrow trade paperback book columns.

- Wide (100 cols): Wide-format drafting view.


# WRITER COLOR THEMES

Built-in color schemes tailored for long writing sessions, with automatic monochrome/reverse-video fallbacks for minimal terminals (Ctrl+T or via Menu):

- Typewriter (Classic): Crisp black ink on white paper.

- Amber Phosphor: Warm retro amber text on a black background.

- Matrix Terminal: Classic phosphor green text on black.

- Midnight Ink: Cyan and white text on a deep blue background.

- High Contrast: Stark white text with cyan accents on black.


# REAL-TIME WRITING ANALYTICS & TIMERS

- Document Metrics Bar: Live tracking of:
  * Word Count (W)
  * Character Count (C)
  * Paragraph Count (P)
  * Estimated Reading Time (R, calculated at ~200 words per minute)

- Customizable HUD: Toggle individual counters (Characters, Words, Paragraphs, 
  Read Time) on or off via Ctrl+K.

- Session & Lifetime Tracking:
  * Tracks net new words typed during the current session alongside elapsed 
    session time (HH:MM:SS).
  * Overall lifetime word count across sessions.

- Built-in Countdown Timer: Set a custom writing sprint timer in minutes 
  (Ctrl+R) with live MM:SS countdown in the top header and a "DONE!" alert.


# SANDBOXED FILE & FOLDER MANAGER

Strict Documents Root Sandboxing: Automatically detects the user's default Documents directory (defaulting to ~/Documents) and confines all file and folder operations strictly inside it for safety.

- Supported File Formats:
  * Plain Text (.txt)
  * Rich Text Format (.rtf) with automatic conversion between RTF markup and clean plain text on load/save.

- Full Built-In File Browser (Ctrl+O):
  * Navigate subdirectories and parent folders within Documents.
  * Open existing .txt and .rtf documents.
  * Rename files ([R]).
  * Delete files with confirmation ([D]).
  * Move files between subfolders ([V]).
  * Create new folders ([M]).
  * Delete folders—either empty-only or recursive ([X]).
  * Jump directly to a subfolder path ([C]).


# WEBDAV FILE TRANSFER

Built-in document transfer can transfer files to a webdav server (CTL-Y).


# COMMAND MENU & KEYBOARD SHORTCUTS

- Unified Command Menu (Ctrl+G or F1): Access every feature, setting, shortcut 
  reference, and system environment info screen from a single navigable menu.

- Quick Keyboard Shortcuts:

  * Ctrl+G / F1 : Open Command Menu
  * Ctrl+N      : New Document (.txt / .rtf)
  * Ctrl+O      : File & Folder Manager
  * Ctrl+S      : Save Current Document
  * Ctrl+P      : Cycle Page Size Preset
  * Ctrl+K      : Toggle Display Counters
  * Ctrl+R      : Set / Disable Writing Timer
  * Ctrl+T      : Cycle Writer Color Theme
  * Ctrl+Y      : Transfer File (WEBDAV)
  * Ctrl+Q      : Quit Writist
