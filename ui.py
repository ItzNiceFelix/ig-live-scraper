#!/usr/bin/env python3
"""Terminal UI layer for ig_live_scraper: colour, bars, spinner, tables, menus.

Stdlib only (Termux-friendly). Every visual element degrades in this order:

  1. full  -- TTY, colour on, live single-line progress bar + spinner
  2. plain -- TTY but --plain / TERM=dumb / no colour: one line per step, the
              same events, no cursor games (log/CI friendly)
  3. quiet -- only the final result lines are printed

Colour is disabled when stdout is not a TTY, when NO_COLOR is set (see
no-color.org) or when TERM=dumb. `--no-color` / `--color` override the TTY
guess; NO_COLOR still wins over `--color` (it is an explicit user request).

The progress bar ALWAYS renders to one line via '\r' and is cleared before any
other line is written, so failure messages appear ABOVE the bar without
destroying it.
"""

import os
import re
import sys
import threading
import time
import unicodedata

# ---------------------------------------------------------------------------
# display width -- wcwidth-ish, no dependency
# ---------------------------------------------------------------------------
# Hand-picked: the emoji-bearing ranges the built-in unicodedata (3.2 tables)
# cannot see.  Everything else goes through east_asian_width().
_ZWJ = "\u200d"
_VS = ("\ufe0e", "\ufe0f")            # text/emoji variation selectors
_ZERO_WIDTH = (_ZWJ,) + _VS + ("\u200b",)

# \u231a..\u231b watches, \u23e9..\u23fa media controls, \u25aa..\u25ff shapes,
# \u2600..\u27bf misc symbols/dingbats, \u2b00..\u2bff arrows,
# \u1f000..\u1faff pictographs (+ \u1fb00..\u1fbff legacy computing).
_WIDE = (
    (0x1100, 0x115F), (0x2329, 0x232A), (0x2E80, 0x303E), (0x3041, 0x33FF),
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA000, 0xA4CF), (0xA960, 0xA97F),
    (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE10, 0xFE19), (0xFE30, 0xFE6F),
    (0xFF00, 0xFF60), (0xFFE0, 0xFFE6),
    (0x1F000, 0x1FBFF), (0x1F0CF, 0x1F0CF), (0x1F18E, 0x1F18E),
    (0x1F191, 0x1F19A), (0x1F1E6, 0x1F1FF), (0x1F201, 0x1F202),
    (0x1F21A, 0x1F21A), (0x1F22F, 0x1F22F), (0x1F232, 0x1F23A),
    (0x1F250, 0x1F251), (0x1F300, 0x1F64F), (0x1F680, 0x1F6FF),
    (0x1F7E0, 0x1F7EB), (0x1F90C, 0x1FAFF), (0x20000, 0x3FFFD),
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _char_width(ch):
    """Columns one character occupies (0, 1 or 2)."""
    o = ord(ch)
    if o < 32 or 0x7F <= o < 0xA0:
        return 0
    if ch in _ZERO_WIDTH:
        return 0
    if 0x1F3FB <= o <= 0x1F3FF:                  # skin-tone modifiers ride along
        return 0
    if unicodedata.combining(ch):
        return 0
    for lo, hi in _WIDE:
        if lo <= o <= hi:
            return 2
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text):
    """Printable width of `text`, ANSI escapes ignored, CRLF-tolerant."""
    if not text:
        return 0
    text = _ANSI_RE.sub("", text)
    # hyperlink-style OSC sequences, should any ever appear
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)
    return sum(_char_width(c) for c in text)


def pad(text, width):
    """Left-align `text` to `width` DISPLAY columns (wide chars stay aligned)."""
    w = display_width(text)
    return text + " " * (width - w) if w < width else text


def truncate(text, width, ellipsis="\u2026"):
    """Cut `text` to <= `width` display columns; wide chars demoted to '.'."""
    if display_width(text) <= width:
        return text
    keep = width - display_width(ellipsis)
    out, used = [], 0
    for ch in text:
        w = _char_width(ch)
        if used + w > keep:
            break
        out.append(ch)
        used += w
    return "".join(out) + ellipsis


def human_bytes(n):
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return "%d%s" % (n, unit) if unit == "B" else "%.1f%s" % (n, unit)
        n /= 1024.0


def human_dur(sec):
    """Seconds -> '2h14m' / '14m' / '42s' (for durations and ETAs)."""
    sec = int(max(0, sec))
    if sec >= 3600:
        return "%dh%02dm" % (sec // 3600, (sec % 3600) // 60)
    if sec >= 60:
        return "%dm%02ds" % (sec // 60, sec % 60)
    return "%ds" % sec


def hms(sec):
    """Seconds -> 'HH:MM:SS' (live-archive lengths run past an hour)."""
    sec = int(max(0, sec))
    return "%d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


def term_width(default=80, minimum=40):
    """Terminal columns; 80 when there is no TTY (never raises on Termux).

    `os.get_terminal_size` raises OSError when stdout is a pipe, a file, or any
    Termux session without a controlling terminal -- that is the normal case
    under `| cat`, and it MUST fall back instead of crashing.
    """
    for var in ("COLUMNS", "TERM_WIDTH"):
        raw = os.environ.get(var)
        if raw and raw.strip().isdigit() and int(raw) > 0:
            return max(minimum, int(raw))
    try:
        columns = os.get_terminal_size(sys.stdout.fileno()).columns
    except (OSError, ValueError, AttributeError):
        try:
            columns = os.get_terminal_size().columns      # no fileno: env/stdout
        except (OSError, ValueError):
            return default
    return max(minimum, columns) if columns > 0 else default


# ---------------------------------------------------------------------------
# ANSI + colours
# ---------------------------------------------------------------------------
CSI = "\x1b["
RESET = CSI + "0m"
_STYLES = {
    "bold": "1", "dim": "2", "italic": "3", "underline": "4",
    "red": "31", "green": "32", "yellow": "33", "blue": "34",
    "magenta": "35", "cyan": "36", "white": "37", "grey": "90",
    "bright_green": "92", "bright_yellow": "93", "bright_cyan": "96",
}


def _isatty(stream):
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _env_no_color():
    return bool(os.environ.get("NO_COLOR")) or os.environ.get("TERM", "") == "dumb"


def color_enabled(stream=None, mode="auto"):
    """mode: 'auto' (TTY) | 'on' (--color) | 'off' (--no-color / --plain).

    `on` is EXPLICIT user intent, so it outranks the auto-detection (no TTY,
    NO_COLOR, TERM=dumb) -- a consumer that handles ANSI (`less -R`, CI log
    viewers, `--color | cat`) has to be able to ask for it. `off` always wins.
    """
    stream = stream or sys.stdout
    if mode == "off":
        return False
    if mode == "on":
        return True
    if _env_no_color():
        return False
    if not _isatty(stream):
        return False
    if os.environ.get("TERM") == "" and os.name == "nt":
        return False                        # classic cmd.exe without ANSI
    return True


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
class UI(object):
    """One object owning every byte the UI prints.

    verbose=0 quiet (final results only), 1 normal, 2 debug.
    plain=True: no bars/spinners/cursor games, one line per event.

    `stream` defaults to the real console (CONOUT$ on Windows) when stdout is a
    redirected pipe: stdout keeps the pipe-safe event lines, the live bar goes
    to the console, so `python scraper.py | tee log` shows BOTH.
    """

    SPINNER = "\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f"
    BAR_FULL, BAR_EMPTY = "\u2588", "\u2591"

    def __init__(self, stream=None, color="auto", plain=False, verbose=1,
                 is_tty=None, width=None):
        self.stream = stream or sys.stdout
        self.plain = bool(plain)
        self.verbose = verbose
        self.color_on = color_enabled(self.stream, color)
        self.is_tty = _isatty(self.stream) if is_tty is None else bool(is_tty)
        self._width = width
        self._active = None                # the live single-line bar
        self._frame = 0
        self._label = ""
        self._total = None
        self._last_render = 0.0
        self._tick = None
        self._stop = False
        self._dead = False
        self._lock = threading.RLock()

    # -- capability helpers -------------------------------------------------
    @property
    def live(self):
        """True when the single-line bar/spinner may be used."""
        return self.is_tty and not self.plain and self.verbose >= 1

    @property
    def columns(self):
        return self._width or term_width()

    def c(self, text, *styles):
        if not (self.color_on and styles):
            return text
        return "".join(CSI + _STYLES[s] + "m" for s in styles if s in _STYLES) \
               + text + RESET

    # -- primitives ---------------------------------------------------------
    # SIGPIPE is ignored on Windows/Python, so a closed reader (`... | head`)
    # surfaces as OSError(22) on write. That MUST NOT kill a run: mark the
    # stream dead and go quiet instead of raising.
    class _Closed(Exception):
        pass

    def write(self, text):
        if self._dead:
            return
        try:
            self.stream.write(text)
        except (BrokenPipeError, OSError, ValueError):
            self._dead = True

    def flush(self):
        if self._dead:
            return
        try:
            self.stream.flush()
        except (BrokenPipeError, OSError, ValueError):
            self._dead = True

    def _clear_live(self):
        """Erase the bar so the next line starts clean."""
        if self._active:
            self.write("\r" + " " * self._active + "\r")
            self._active = None

    def line(self, text=""):
        """Write a full line, keeping the live bar intact underneath."""
        with self._lock:
            self._clear_live()
            self.write(text + "\n")
            self.flush()

    def clear(self):
        with self._lock:
            self._clear_live()
            self.flush()

    # -- colourised event lines --------------------------------------------
    def ok(self, text):
        return self.line("  " + self.c("\u2713", "green") + " " + text)

    def fail(self, text):
        return self.line("  " + self.c("\u2717", "red") + " " + text)

    def skip(self, text):
        return self.line("  " + self.c("!", "yellow") + " " + text)

    def warn(self, text):
        return self.line("  " + self.c("!", "yellow") + " " + text)

    def info(self, text):
        return self.line("  " + text)

    def debug(self, text):
        if self.verbose >= 2:
            return self.line(self.c("  \u00b7 " + text, "grey"))

    def step(self, title, detail=""):
        """Cyan step header, e.g. '[3/6] matching transcripts'."""
        if not self.verbose:
            return
        head = self.c(title, "cyan", "bold")
        self.line()
        return self.line("%s%s" % (head, ("  " + self.c(detail, "grey")) if detail else ""))

    def kv(self, key, value, key_width=12, value_style=None):
        value = self.c(value, value_style) if value_style else value
        return self.line("  " + self.c(pad(key, key_width), "grey") + value)

    # -- banner -------------------------------------------------------------
    def banner(self, account, keywords, source, cookie, extra=None):
        cols = min(self.columns, 78)
        inner = cols - 4
        title = "ig-live-scraper \u00b7 LIVE-ARCHIVE transcript search"
        self.line()
        self.line(self.c("\u256d" + "\u2500" * (inner + 2) + "\u256e", "cyan"))
        self.line(self.c("\u2502 ", "cyan") + self.c(pad(truncate(title, inner), inner), "bold")
                  + self.c(" \u2502", "cyan"))
        self.line(self.c("\u251c" + "\u2500" * (inner + 2) + "\u2524", "cyan"))
        self.line(self.c("\u2502 ", "cyan") + pad("account  " + truncate(account, inner - 9), inner)
                  + self.c(" \u2502", "cyan"))
        self.line(self.c("\u2502 ", "cyan") + pad("keywords " + truncate(", ".join(keywords), inner - 9), inner)
                  + self.c(" \u2502", "cyan"))
        self.line(self.c("\u2502 ", "cyan") + pad("source   " + truncate(source, inner - 9), inner)
                  + self.c(" \u2502", "cyan"))
        self.line(self.c("\u2502 ", "cyan") + pad("cookie   " + truncate(cookie, inner - 9), inner)
                  + self.c(" \u2502", "cyan"))
        for row in (extra or []):
            self.line(self.c("\u2502 ", "cyan") + pad(truncate(row, inner), inner)
                      + self.c(" \u2502", "cyan"))
        self.line(self.c("\u2570" + "\u2500" * (inner + 2) + "\u256f", "cyan"))

    # -- live single-line render -------------------------------------------
    def _render(self, text):
        """Repaint the one live line via CR -- never a newline."""
        text = truncate(text, self.columns - 1)
        w = display_width(text)
        pad = " " * max(0, (self._active or 0) - w)
        self.write("\r" + text + pad)
        self._active = w
        self.flush()

    def tick(self, label=None, advance=0, total=None, elapsed=None, rate=None,
             force=False):
        """Advance the live bar. Spinner when `total` is unknown/<= 0.

        `advance` 0 means "keep the count, just repaint the spinner/E.T.A.";
        `total` of None keeps the total this bar was last started with.
        A repaint is skipped only when NOTHING moved: a step that advances the
        count always lands on screen, however fast the loop is.
        """
        with self._lock:
            if label is not None:
                changed = label != self._label
                self._label = label
            else:
                changed = False
            if not self.live:
                return
            if advance:
                self._frame += advance
                changed = True
            now = time_now()
            if not force and not changed and now - self._last_render < 0.2:
                return
            self._last_render = now
            spin = self.SPINNER[self._frame % len(self.SPINNER)]
            if total is None:
                total = self._total
            else:
                self._total = total
            if total and total > 0:
                self._render(self.bar_text(self._label, min(self._frame, total),
                                           total, spin, elapsed=elapsed, rate=rate))
            else:
                self._render("%s %s" % (self.c(spin, "cyan"), self._label))

    def bar_text(self, label, done, total, spin=None, width=None, elapsed=None,
                 rate=None):
        """Build the single-line determinate bar (pure, unit-testable)."""
        spin = spin if spin is not None else self.SPINNER[self._frame % len(self.SPINNER)]
        width = width if width is not None else self.columns
        pct = (100.0 * done / total) if total else 0.0
        tail = "%d/%d %5.1f%%" % (done, total, pct)
        if elapsed is not None:
            tail += " " + human_dur(elapsed)
        if rate:
            tail += " %.1f/s" % rate
            if elapsed and done and total > done:
                tail += " eta " + human_dur((total - done) / rate)
        bar_w = max(8, width - display_width(label) - display_width(tail) - 5)
        filled = int(bar_w * pct / 100.0)
        bar = self.c(self.BAR_FULL * filled, "green") \
            + self.c(self.BAR_EMPTY * (bar_w - filled), "grey")
        return "%s %s %s %s" % (self.c(spin, "cyan"), self.c(label, "bold"), bar, tail)

    def start(self, label):
        """Start the spinner thread for the indeterminate phase."""
        if not self.live or self._tick:
            return
        self._label = label
        self._stop = False

        def loop():
            while not self._stop:
                self.tick(None, 1)
                time_sleep(0.1)
        self._tick = threading.Thread(target=loop, daemon=True)
        self._tick.start()

    def stop(self):
        """Stop the spinner thread and clear the live line."""
        with self._lock:
            self._stop = True
            t, self._tick = self._tick, None
        if t:
            t.join(timeout=0.5)
        self.clear()

    # -- match feed ---------------------------------------------------------
    def match_line(self, code, time_str, text, url, max_text=None):
        """The user's favourite output: one inline hit with its timestamp."""
        if self.verbose < 1:
            return
        room = self.columns - display_width(time_str) - 22
        max_text = max_text if max_text is not None else max(20, room)
        stamp = self.c("[%s]" % time_str, "bright_yellow")
        body = truncate(" ".join((text or "").split()), max_text)
        self.line("    %s %s  %s  %s"
                  % (stamp, self.c(code, "bold"), body, self.c(url, "grey")))

    # -- table --------------------------------------------------------------
    def table(self, headers, rows, aligns=None, title=None, max_col=None):
        """Box-drawn table; column widths use DISPLAY width (CJK/emoji safe)."""
        rows = [["" if c is None else str(c) for c in r] for r in rows]
        n = len(headers)
        aligns = aligns or (["left"] * n)
        widths = [display_width(h) for h in headers]
        for r in rows:
            for i in range(n):
                widths[i] = max(widths[i], display_width(r[i]))
        if max_col:
            for i, cap in enumerate(max_col):
                if cap and widths[i] > cap:
                    widths[i] = cap
                    for r in rows:
                        r[i] = truncate(r[i], cap)
                    headers = [truncate(h, widths[j]) for j, h in enumerate(headers)]

        def rules(l, m, rr):
            return ("  " + l + m.join("\u2500" * (w + 2) for w in widths) + rr)

        def row(cells, styles=None):
            out = []
            for i, cell in enumerate(cells):
                text = pad(cell, widths[i]) if aligns[i] == "left" \
                    else " " * (widths[i] - display_width(cell)) + cell
                out.append(" " + (self.c(text, styles[i]) if styles and styles[i] else text) + " ")
            return "  " + self.c("\u2502", "cyan").join(out)

        lines = []
        if title:
            lines.append("  " + self.c(title, "bold"))
        lines.append(rules("\u250c", "\u252c", "\u2510"))
        lines.append(row(headers, ["bold"] * n))
        lines.append(rules("\u251c", "\u253c", "\u2524"))
        for r in rows:
            lines.append(row(r))
        lines.append(rules("\u2514", "\u2534", "\u2518"))
        self.line("\n".join(lines))

    # -- prompts ------------------------------------------------------------
    def menu(self, prompt, options, default=None, note=None):
        """Numbered menu on the real TTY; returns (value, label)."""
        while True:
            self.line()
            self.line(self.c(prompt, "cyan", "bold"))
            for i, (value, label, hint) in enumerate(options, 1):
                marker = "*" if default is not None and value == default else " "
                text = "   %s %d) %s" % (marker, i, label)
                self.line(text + ("   " + self.c(hint, "grey") if hint else ""))
            if note:
                self.line(self.c("   " + note, "grey"))
            raw = None
            for _ in range(2):                       # one re-ask on bad input
                raw = input("   choose 1-%d [%s]: " % (len(options),
                                                       _default_index(options, default))).strip()
                if not raw and default is not None:
                    return default, _label_of(options, default)
                if raw.isdigit() and 1 <= int(raw) <= len(options):
                    value, label, _ = options[int(raw) - 1]
                    return value, label
                if raw:
                    for value, label, _ in options:   # accept the full label too
                        if raw.lower() == label.lower():
                            return value, label
                self.line(self.c("   '%s' is not one of 1-%d -- try again"
                                 % (raw, len(options)), "yellow"))
            self.line(self.c("   still not valid; showing the menu again", "yellow"))

    def ask(self, prompt, default=None, validate=None, hint=None, secret=False):
        """input() with a visible default and re-ask on invalid input."""
        suffix = " [%s]" % default if default not in (None, "") else ""
        while True:
            if hint:
                self.line(self.c("   " + hint, "grey"))
            try:
                raw = input("   %s%s: " % (prompt, suffix)).strip()
            except EOFError:
                raise
            except KeyboardInterrupt:
                raise
            if not raw:
                if default is not None:
                    return default
                self.line(self.c("   cannot be empty -- try again", "yellow"))
                continue
            if validate:
                ok, msg = validate(raw)
                if not ok:
                    self.line(self.c("   %s -- try again" % msg, "yellow"))
                    continue
            if secret:
                return raw
            return raw

    def ask_yes(self, prompt, default=False):
        mark = "Y/n" if default else "y/N"
        while True:
            raw = input("   %s [%s]: " % (prompt, mark)).strip().lower()
            if not raw:
                return default
            if raw in ("y", "yes"):
                return True
            if raw in ("n", "no"):
                return False
            self.line(self.c("   please answer y or n", "yellow"))

    def ask_int(self, prompt, default, minimum=0, maximum=None, hint=None):
        def check(raw):
            try:
                v = int(raw)
            except ValueError:
                return False, "not a whole number"
            if v < minimum:
                return False, "must be >= %d" % minimum
            if maximum is not None and v > maximum:
                return False, "must be <= %d" % maximum
            return True, ""
        return int(self.ask(prompt, _fmt_num(default), check, hint))

    def ask_float(self, prompt, default, minimum=0.0, hint=None):
        def check(raw):
            try:
                v = float(raw)
            except ValueError:
                return False, "not a number"
            if v < minimum:
                return False, "must be >= %g" % minimum
            return True, ""
        return float(self.ask(prompt, _fmt_num(default), check, hint))

    def ask_secret(self, prompt="cookie (paste, then Enter)", validate=None):
        """Secret prompt. `validate` (optional) is STRUCTURE-only by contract:
        the caller must not verify a credential value here, only that what was
        pasted parses at all. The rejected input is never echoed back."""
        return self.ask(prompt, secret=True, validate=validate)

    def review(self, items, title="review"):
        """Boxed pre-flight screen. EVERY row is padded to one display width."""
        key_w = max([display_width(k) for k, _ in items] + [4])
        # box content = "  " + "- " + key + "  " + value + " "
        budget = max(16, min(self.columns - 2, 96) - key_w - 8)
        rows = [(k, truncate(v, budget)) for k, v in items]
        inner = max([display_width(k) + key_w - display_width(k) + 4 + display_width(v)
                     for k, v in rows] + [display_width(title) + 4, 24])
        head = "\u2500 " + title + " "
        self.line()
        self.line(self.c("\u250c" + head + "\u2500" * max(0, inner + 2 - display_width(head))
                         + "\u2510", "cyan"))
        for k, v in rows:
            body = "- " + pad(k, key_w) + "  " + v
            self.line(self.c("\u2502 ", "cyan") + pad(body, inner) + self.c(" \u2502", "cyan"))
        self.line(self.c("\u2514" + "\u2500" * (inner + 2) + "\u2518", "cyan"))

    def next_steps(self, lines):
        self.line()
        self.line(self.c("what next?", "cyan", "bold"))
        for text in lines:
            self.line("  " + text)

    def progress_summary(self, total, elapsed, kept, errors):
        self.line()
        self.line("  " + self.c("\u2713 done", "green", "bold") + "  "
                  + "%d transcript(s) in %s \u00b7 %d kept \u00b7 %d error(s)"
                  % (total, human_dur(elapsed), kept, errors))


def _default_index(options, default):
    for i, (value, _, _) in enumerate(options, 1):
        if value == default:
            return i
    return 1


def _label_of(options, default):
    for value, label, _ in options:
        if value == default:
            return label
    return str(default)


def _fmt_num(value):
    return ("%g" % value) if isinstance(value, float) else str(value)


# --- tiny time shims so the scraper has one clock source --------------------
def time_now():
    return time.monotonic()


def time_sleep(sec):
    time.sleep(sec)
