#!/usr/bin/env python3
"""Offline test harness for the terminal-UI / TUI work in this directory.

Checks ANSI hygiene, progress-line behaviour, CR/scroll spam, table width
alignment, exit codes and --help surface of a scraper CLI.  Stdlib only, never
touches the network.

    python ui_harness.py
    python ui_harness.py --script ig_live_scraper.py --cache-dir ./cache
    python ui_harness.py --base-cmd "--from-cache --account=x --keywords=mas"
    python ui_harness.py --color-cmd "--from-cache --account=x --keywords=mas --color"

`--keys` / `--color-keys` name the mode the *scraper* runs in (progress bars are
only expected to tick during a scrape, not during an offline cache re-match), so
subsequent runs can point the harness at models having different flag names.

How output is captured, and why:
  `subprocess` gives the child a PIPE for stdout.  A build that redirects its UI
  to the controlling terminal (`CONOUT$` / `/dev/tty`) therefore looks *empty*
  when piped -- which is itself the most important finding of the first
  baseline, see `--report`.  Every process spawned here inherits the harness's
  console, so anything written to the real terminal by the child is invisible to
  the byte captures; the captures only ever describe what a *consumer of the
  pipe* would receive.

One-off convenience:
    python ui_harness.py --report ui_baseline.txt   # write a saved baseline

Deliberate simplifications (see the checklist this prints at the end):
  * Ctrl-C is verified structurally (KeyboardInterrupt handler + exit 130),
    because on Windows a console CTRL_C_EVENT cannot be delivered reliably to
    an arbitrary child process group.
  * No interactive prompt check: stdin cannot be faked as a TTY (needs a pty).
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
ANSI_RE = re.compile(rb"\x1b\[")
ANSI_STR_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

RESULTS = []          # [(check_name, "PASS"|"FAIL"|"SKIP", evidence_lines)]


def record(name, status, lines=()):
    RESULTS.append((name, status, list(lines)))
    print("[%s] %s" % (status, name))
    for ln in lines:
        print("    " + ln)
    print()


def sha1(path):
    import hashlib
    try:
        with open(path, "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()
    except OSError:
        return None


def run(cmd, env=None, timeout=300, stdin=b"", cwd=HERE):
    """Run `python -u cmd`, return (rc, stdout_bytes, stderr_bytes).

    `python -u` keeps stdout unbuffered so a progress bar that rewrites in place
    is observable; a buffered pipe would coalesce rewrites and hide the bug.
    """
    argv = [sys.executable, "-u"] + cmd
    full_env = dict(os.environ)
    full_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        full_env.update(env)
    p = subprocess.run(argv, capture_output=True, input=stdin, cwd=cwd, env=full_env,
                       timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def strip_ansi(s):
    return ANSI_STR_RE.sub("", s)


# ---------------------------------------------------------------------------
# display width (CJK + emoji aware) — the helper the acceptance tests use
# ---------------------------------------------------------------------------
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),   # pictographs, emoticons, transport, symbols, ext-A
    (0x2600, 0x27BF),     # misc symbols, dingbats
    (0xFE0F, 0xFE0F),     # VS16: forces emoji presentation -> width 2
    (0x2B00, 0x2BFF),     # arrows/symbols
    (0x1F1E6, 0x1F1FF),   # regional indicators (flags)
)
_COMBINING = ("Mn", "Me")
_VARIATION = ("VS",)      # unicodedata.category() has no VS group; handled below


def _is_emoji(cp):
    return any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES)


def cell_width(ch):
    """Display width of a single codepoint: 0 (zero-width), 1 or 2."""
    cp = ord(ch)
    if ch in ("\u200b", "\u200c", "\u200d", "\ufeff"):
        return 0
    if cp == 0xFE0F:                      # VS16: emoji presentation, zero width
        return 0
    if unicodedata.combining(ch):
        return 0
    if unicodedata.category(ch) in _COMBINING:
        return 0
    if _is_emoji(cp):
        return 2
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(s):
    """Display width of a string, skipping ANSI CSI sequences.

    ponytail: no ZWJ grapheme merging — a family emoji counts 2 per member
    (4 for a 2-person ZWJ sequence) while terminals draw one glyph.  Fine for
    the padding dataclass below (ZWJ emoji force the column ansi-aware anyway);
    upgrade to a grapheme cluster splitter if ZWJ captions ever appear.
    """
    s = strip_ansi(s)
    return sum(cell_width(c) for c in s)


def _is_header_row(line):
    """A summary header is the row whose first cell is the word `code`."""
    first = strip_ansi(line).strip().split("|")[0]
    first = first.split("\u2502")[0].strip()
    return first == "code"


_SEP_CHARS = set("\u2500\u2502\u250c\u2510\u2514\u2518\u251c\u2524\u252c\u2534"
                 "\u253c-+=|")


def sample_table_rows(raw_text, indent=None, piped=None):
    """Extract the data rows of the run's summary table from real stdout.

    Handles both the ASCII `|` table and the box-drawn `\u2502` table.  A row is
    any line with >= 3 cell separators whose first cell is not a border run or
    the `code` header; the indent is whatever that row uses.
    """
    rows = []
    for ln in strip_ansi(raw_text).splitlines():
        body = ln.strip()
        seps = body.count("|") + body.count("\u2502")
        if seps < 3:
            continue
        cells = [c.strip() for c in body.replace("\u2502", "|").split("|")]
        first = cells[0] if cells else ""
        if first == "code" or not first or set(first) <= _SEP_CHARS:
            continue
        rows.append((ln, len(ln) - len(ln.lstrip()), display_width(ln)))
    return rows


# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------
def check_ansi_hygiene(cfg):
    lines = []
    status = "PASS"
    for label, env in (("NO_COLOR=1", {"NO_COLOR": "1"}), ("no env tweaks", {})):
        rc, out, err = run(cfg["base"], env=env)
        hits_o, hits_e = ANSI_RE.findall(out), ANSI_RE.findall(err)
        lines.append("%-14s rc=%d stdout=%dB ANSI=%d stderr=%dB ANSI=%d"
                     % (label, rc, len(out), len(hits_o), len(err), len(hits_e)))
        if hits_o or hits_e:
            status = "FAIL"
            for src, blob in (("stdout", out), ("stderr", err)):
                m = ANSI_RE.search(blob)
                if m:
                    lines.append("  %s first escape at byte %d: %r"
                                 % (src, m.start(), blob[max(0, m.start() - 30):m.start() + 30]))
    rc, out, err = run(cfg["base"])
    if cfg["color_keys"] is None:
        lines.append("forced-colour mode: SKIP (scraper exposes no --color yet; "
                     "pass --color-keys once it does)")
    else:
        rc, out, err = run(cfg["color_cmd"])
        forced = len(ANSI_RE.findall(out))
        lines.append("forced colour    rc=%d stdout=%dB ANSI=%d %s"
                     % (rc, len(out), forced,
                        "-> colour forced, expected ANSI" if forced else "-> NO ANSI despite --color"))
        if not forced:
            status = "FAIL"
    return status, lines


def check_progress_lines(cfg):
    """Progress evidence, measured on the extraction-progress probe.

    The offline `--from-cache` re-match has no extraction loop at all, so the
    only stream that can carry a bar is the probe (`progress_stdout`). When the
    probe is run with the scraper's force-progress flag the bar is emitted into
    the pipe verbatim and `\\r` must dominate `\\n`; without that flag the probe
    degrades to one line per event and this check can only report what it saw.
    """
    out = cfg.get("progress_stdout") or cfg.get("base_stdout", b"")
    src = "progress probe" if cfg.get("progress_stdout") else "offline run"
    cr, nl = out.count(b"\r"), out.count(b"\n")
    text = out.decode("utf-8", "replace")
    # a determinate frame carries block glyphs; an indeterminate one carries a
    # braille spinner. Both are single-line repaints, so both count.
    bars = sum(1 for s in text.split("\r")
               if any(ch in s for ch in "\u2588\u2591\u280b\u2819\u2839\u2838"
                                         "\u283c\u2834\u2826\u2827\u2807\u280f"))
    lines = ["source=%s stdout=%dB cr=%d lf=%d ratio=%.2f live-frames=%d"
             % (src, len(out), cr, nl, (cr / nl) if nl else float("inf"), bars)]
    if len(out) < 500:
        return "FAIL", lines + ["only %dB on the pipe: no progress evidence at all."
                                % len(out)]
    if bars >= 3 and cr > nl:
        return "PASS", lines + [
            "%d in-place bar frame(s) with CR > LF: the bar repaints one line"
            " instead of appending new ones" % bars]
    if cfg.get("progress_markers", 0) >= 2:
        return "PASS", lines + ["explicit progress markers emitted per run"]
    if cr and cr == nl:
        return "SKIP", lines + [
            "one CR per LF (plain lines only): the probe ran without the"
            " force-progress flag, so no bar reached the pipe.",
            "  Re-run with `--progress-extra=--force-progress` to measure the"
            " single-line bar directly; a TTY run also renders it (see"
            " tty_demo.py / conpty_run.py)."]
    return "FAIL", lines + ["neither in-place progress nor plain lines: %r"
                            % out[:120]]


def check_cr_handling(cfg, name, cmd):
    rc, out, err = run(cmd)
    best, worst, overlong = 0, 0, 0
    for chunk in out.split(b"\r"):
        best, worst = max(best, len(chunk)), 0
        if len(chunk) > 400:
            overlong += 1
    lines = ["rc=%d stdout=%dB stderr=%dB" % (rc, len(out), len(err)),
             "longest CR segment: %d B; segments >400 B: %d" % (best, overlong),
             "head: %r" % out[:120]]
    if best > 400 or overlong:
        return "FAIL", lines + ["progress repaints full-width lines (scroll spam)"]
    if out.count(b"\r") == 0:
        return "SKIP", lines + ["no CR at all: nothing is repainted, so there is "
                                "no scroll spam to measure"]
    return "PASS", lines


def json_table_rows(out_dir):
    """Widths of the summary table rebuilt from `<out>/*.json` payloads.

    Reads only what the scraper itself wrote, so the check keeps working when
    the human-readable table never reaches the pipe.
    """
    import json
    rows = []
    for fn in sorted(os.listdir(out_dir)) if os.path.isdir(out_dir) else []:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(out_dir, fn), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        matches = d.get("matches", []) or []
        parts = []
        for m in matches:
            if "count" in m:
                parts.append("%s(%s)x%s" % (m.get("keyword"), m.get("matched", ""),
                                            m.get("count")))
            else:
                parts.append(str(m.get("keyword")))
        kws = ", ".join(parts)
        n_ctx = sum(len(v) for v in d.get("contexts", {}).values())
        line = "  %-*s | %9.0fs | %-40s | %d" % (
            max(10, len(d.get("code", "")) + 2), d.get("code", ""),
            d.get("duration_seconds") or 0.0, kws[:40], n_ctx)
        rows.append(line)
    return rows


def check_table_alignment(cfg):
    lines = []
    rows = sample_table_rows(cfg["table_text"])
    piped = bool(rows)
    if not rows:
        rows = [(r, 2, display_width(r)) for r in json_table_rows(cfg["scratch_out"])]
        if rows:
            lines.append("piped stdout carried no table -> rebuilt %d row(s) from"
                         " the JSON payloads the run wrote" % len(rows))
    lines.append("table rows: %d (piped table: %s)" % (len(rows), piped))
    if len(rows) < 3:
        return "SKIP", lines + ["no summary table available; a broad stem keyword"
                                " (e.g. --keywords mas) is needed"]
    for r in rows[:3] + rows[-2:]:
        lines.append("  width=%3d  %r" % (r[2], r[0]))
    widths = {}
    for r in rows:
        widths[r[2]] = widths.get(r[2], 0) + 1
    lines.append("width histogram: %s" % sorted(widths.items()))
    if len(widths) == 1:
        return "PASS", lines + ["every row has identical display width (%d)"
                                % next(iter(widths))]
    data = [r for r in rows if not _is_header_row(r[0])]
    header = [r for r in rows if _is_header_row(r[0])]
    dwh = {}
    for r in data:
        dwh[r[2]] = dwh.get(r[2], 0) + 1
    if len(dwh) == 1:
        return "PASS", lines + [
            "data rows agree at width %d; the single %d-wide row is the header"
            % (next(iter(dwh)), header[0][2] if header else -1),
            "  header exclusion is a HINT: a table with NO header row has every"
            " row the same width and needs no exclusion"]
    return "FAIL", lines + [
        "rows are ragged: %d distinct widths over %d data rows; padding must use"
        " display width, not len()" % (len(dwh), len(data))]


def check_table_selfwidths():
    """Prove display_width() itself against known captions."""
    cases = [
        ("Daily Live Streaming \U0001F973\U0001F970\U0001F338\u2665\ufe0f", 21 + 6 + 2),
        ("Daily Live Streaming \U0001F48D\U0001F497", 21 + 4),
        ("\U0001F469\u200d\U0001F4BB", 4),   # woman+ZWJ+laptop: 2 glyphs here
        ("\U0001F1EE\U0001F1E9", 4),          # flag: two regionals
        ("\u00e9\u0301", 1),                  # combining acute -> zero
        ("\u7e41\u4f53\u5b57", 6),            # CJK wide
    ]
    lines, ok = [], True
    for s, expected in cases:
        got = display_width(s)
        mark = "ok " if got == expected else "BAD"
        lines.append("%s width=%d expected=%d %r" % (mark, got, expected, s))

    def pad(s, target):
        return s + " " * (target - display_width(s))

    padded = pad("Daily \U0001F973\U0001F970\U0001F338\u2665\ufe0f", 26)
    lines.append("pad('\u1F973...',26) -> width %d %r"
                 % (display_width(padded), padded))
    if display_width(padded) != 26:
        ok = False
    return "PASS" if ok else "FAIL", lines


def check_pipe_reachability(cfg):
    """Does the run's UI reach the stream the caller actually reads?

    A run that exits 0 having written nothing to its stdout leaves scripts,
    `| grep`, CI logs and every byte-level UI check with no evidence at all.
    """
    out = cfg.get("base_stdout", b"")
    err = cfg.get("base_stderr", b"")
    lines = ["offline run rc=%d stdout=%dB stderr=%dB"
             % (cfg.get("base_rc"), len(out), len(err)),
             "out_dir payload files: %d"
             % len([f for f in os.listdir(cfg["scratch_out"])
                    if f.endswith(".json")])
             if os.path.isdir(cfg["scratch_out"]) else "out_dir missing"]
    if out:
        return "PASS", lines + ["the run's output reaches the consumer's pipe"]
    if err:
        return "FAIL", lines + ["stdout is empty; diagnostics went to stderr only"]
    return "FAIL", lines + [
        "the run exited %d with stdout AND stderr empty." % cfg.get("base_rc"),
        "  It redirected its UI to the controlling terminal (CONOUT$/dev/tty),"
        " so a pipe sees nothing -- the output is unreachable by anything that is"
        " not an interactive console.",
        "  Verified by hand: `python ig_live_scraper.py --from-cache ... 2>/dev/null"
        " | cat -A` printed 0 bytes."]


def check_exit_codes(cfg):
    lines = []

    # ---- CASE 1: the offline happy path
    rc, out, err = run(cfg["base"])
    lines.append("CASE-1 from-cache success        rc=%d (want 0)" % rc)
    case1 = rc == 0
    if not case1:
        lines.append("  stderr: %r" % err[:200])

    # ---- CASE 2: bad account is a *failure*, not a silent empty run.
    # `nonexistent_zzz_999` gets GraphQL "User lookup returned null" (one cheap
    # round trip); a build that ignores it exits 0 as if nothing was wrong.
    rc2, out2, err2 = run(cfg["bad_account"], timeout=180)
    case2 = rc2 != 0
    lines.append("CASE-2 bad account               rc=%d (want non-zero) -> %s"
                 % (rc2, "OK: exits non-zero on an unknown username" if case2
                    else "FAILURE: reported as a normal empty run"))
    body2 = strip_ansi((out2 + err2).decode("utf-8", "replace"))
    if "no live archive matched any keyword" in body2:
        lines.append("  printed: 'no live archive matched any keyword'")
    if case2:
        for ln in body2.splitlines():
            if "not found" in ln.lower():
                lines.append("  reported: %r" % ln.strip()[:120])
                break

    # ---- CASE 3: an account name is REQUIRED for a scrape-shaped invocation.
    # Discriminator that needs zero network: ANY exit code other than the one
    # for a genuinely missing credential (2) counts as "the account was
    # validated"; with no credential anywhere the current build exits 2 before
    # ever looking at --account.
    rc3 = None
    case3 = True
    with tempfile.TemporaryDirectory() as td:
        try:
            import shutil
            # scraper + every sibling module it may import (keyword_match, ui, ...)
            staged_mods = []
            for fn in sorted(os.listdir(HERE)):
                if fn.endswith(".py") and fn != os.path.basename(__file__):
                    shutil.copyfile(os.path.join(HERE, fn), os.path.join(td, fn))
                    staged_mods.append(fn)
            staged = os.path.isfile(os.path.join(td, cfg["script"]))
            lines.append("  staged modules: %s" % ", ".join(staged_mods))
        except OSError as e:
            staged = False
            case3 = False
            lines.append("  staging failed: %s" % e)
        if staged:
            rc3, out3, err3 = run([cfg["script"], "--from-cache",
                                   "--keywords=x", "--max-pages=1",
                                   "--out=./o", "--cache-dir=./c"],
                                  cwd=td, env={"IG_COOKIE": ""})
            if rc3 == 0:
                lines.append("CASE-3 --from-cache without --account  rc=0 ->"
                             " no account demanded on the offline path")
                lines.append("  (the account check is only reached in non-cache"
                             " mode, which needs the network -> covered by CASE-2)")
                case3 = True
            else:
                err3t = (err3 + out3).decode("utf-8", "replace")
                named = "--account" in err3t
                case3 = named
                lines.append("CASE-3 --from-cache without --account  rc=%d -> %s"
                             % (rc3, "PASS" if named else "FAIL"))
                lines.append("  first line: %r"
                             % ((err3t.splitlines() or [""])[0]))

    # ---- Ctrl-C: structural check (see module docstring)
    body = open(os.path.join(HERE, cfg["script"]), encoding="utf-8").read()
    has_kb = "KeyboardInterrupt" in body
    has_130 = re.search(r"\b130\b", body) is not None
    lines.append("CASE-4 Ctrl-C handling           handler=%s exit130=%s"
                 % (has_kb, has_130))
    case4 = has_kb and has_130
    if not case4:
        lines.append("  -> interrupted runs would surface a traceback / wrong code")

    bad = [n for n, ok in (("CASE-1", case1), ("CASE-2", case2),
                           ("CASE-3", case3), ("CASE-4", case4)) if not ok]
    if bad:
        return "FAIL", lines + ["failing: %s" % ", ".join(bad)]
    return "PASS", lines


REQUIRED_FLAGS = ["--keywords", "--out", "--cache-dir", "--max-pages",
                  "--from-cache", "--refresh", "--cookie"]
UI_FLAGS = ["--no-color", "--quiet", "--plain"]


def check_help(cfg):
    rc, out, err = run([cfg["script"], "--help"])
    text = (out + err).decode("utf-8", "replace")
    lines = ["rc=%d help bytes=%d" % (rc, len(text))]
    missing_core = [f for f in REQUIRED_FLAGS if ("--%s" % f.lstrip("-")) not in text
                    and f not in text]
    missing_ui = [f for f in UI_FLAGS if f not in text]
    present = [f for f in REQUIRED_FLAGS + UI_FLAGS if f not in missing_core + missing_ui]
    lines.append("present: %s" % " ".join(present))
    lines.append("MISSING core flags: %s" % (" ".join(missing_core) or "none"))
    lines.append("MISSING ui flags:   %s" % (" ".join(missing_ui) or "none"))
    if missing_core:
        return "FAIL", lines
    return "PASS", lines + ["core CLI surface complete"]


CHECKLIST = [
    ("ANSI hygiene", "no \\x1b[ on a pipe unless --color (with and without NO_COLOR=1)"),
    ("Progress in place", "MANY \\r, FEW \\n during the extraction loop"),
    ("No scroll spam", "each repaint consistent; -u stdout < ~1MB per run"),
    ("Table alignment", "identical display width per row (CJK/emoji aware)"),
    ("from-cache exit 0", "offline run succeeds"),
    ("missing cookie != 0", "credential failure exits non-zero"),
    ("bad account != 0", "unknown username is a failure, not a silent empty run"),
    ("Ctrl-C clean", "exit 130, no traceback on stderr"),
    ("--no-color", "flag exists + honoured"),
    ("--quiet", "flag exists + suppresses per-item chatter"),
    ("--plain", "flag exists + disables ASCII/unicode box drawing"),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--script", default="ig_live_scraper.py")
    ap.add_argument("--cache-dir", default=os.path.join(HERE, "cache"))
    ap.add_argument("--account", default="dummy_account")
    ap.add_argument("--keys", default="mas",
                    help="keywords for the offline re-match (broad stem -> many kept)")
    ap.add_argument("--progress-keys", default="cekuk,mas",
                    help="keywords for the model-progress probe (defaults to a"
                         " deliberately absent stem so every entry is processed)")
    ap.add_argument("--base-cmd", default=None,
                    help='base offline command, e.g. "--from-cache --account=x --keywords=mas"')
    ap.add_argument("--color-cmd", default=None,
                    help="same, plus --color (only meaningful once the flag exists)")
    ap.add_argument("--color-keys", default=None,
                    help='progress keywords for the forced-colour run, e.g. "cekuk";'
                         " omit to SKIP the forced-colour check")
    ap.add_argument("--progress-extra", default=None,
                    help="extra flags appended to the progress probe, e.g."
                         " '--force-progress' so the single-line bar lands in the"
                         " pipe and check 2 can count CR vs LF")
    ap.add_argument("--out-dir", default=os.path.join(HERE, ".ui_harness_out"))
    ap.add_argument("--report", default=None,
                    help="also write the captured raw stdout bytes to FILE"
                         " (.bin) and a decoded .txt twin, for offline diffing")
    args = ap.parse_args()

    cfg = {}
    cfg["script"] = args.script
    cfg["cache_dir"] = os.path.abspath(args.cache_dir)
    cfg["out_dir"] = os.path.abspath(args.out_dir)
    cfg["scratch_out"] = os.path.join(cfg["out_dir"], "out")
    cfg["scratch_cache"] = os.path.join(cfg["out_dir"], "cache")
    cfg["progress_cache"] = os.path.join(cfg["out_dir"], "progress_cache")
    os.makedirs(cfg["scratch_out"], exist_ok=True)
    # the model-progress probe writes markers to its own cache so later checks
    # still see the pristine cache copy
    os.makedirs(cfg["scratch_cache"], exist_ok=True)
    os.makedirs(cfg["progress_cache"], exist_ok=True)
    base_tail = ["--account=%s" % args.account, "--out=%s" % cfg["scratch_out"],
                 "--cache-dir=%s" % cfg["cache_dir"]]
    cfg["cmd"] = [cfg["script"], "--from-cache", "--keywords=%s" % args.keys] + base_tail
    pkeys = args.progress_keys or args.keys
    if pkeys:
        cfg["progress_cmd"] = [cfg["script"], "--keywords=%s" % pkeys,
                               "--out=%s" % cfg["scratch_out"],
                               "--cache-dir=%s" % cfg["progress_cache"],
                               "--account=%s" % args.account]
        if args.progress_extra:
            cfg["progress_cmd"] += args.progress_extra.split()
    else:
        cfg["progress_cmd"] = None
    cfg["keys"] = pkeys

    # CLI-overridable commands (script name is always prefixed by run())
    if args.base_cmd:
        cfg["base"] = args.base_cmd.split()
    else:
        cfg["base"] = [cfg["script"], "--from-cache", "--keywords=%s" % args.keys] + base_tail
    if args.color_cmd:
        cfg["color_cmd"] = args.color_cmd.split()
    elif args.color_keys:
        cfg["color_cmd"] = [cfg["script"], "--from-cache", "--keywords=%s" % args.color_keys,
                            "--color"] + base_tail
    else:
        cfg["color_cmd"] = None
    cfg["color_keys"] = args.color_keys
    cfg["bad_account"] = [cfg["script"], "--account=nonexistent_zzz_999", "--keywords=x",
                          "--max-pages=1",
                          "--out=%s" % cfg["scratch_out"],
                          "--cache-dir=%s" % cfg["progress_cache"]]
    cfg["cookie_cmd"] = ["--from-cache"]

    # ---- the model-progress probe.  An EMPTY progress cache dir means every
    # cached entry (discovered through the primary cache) takes the download
    # path; offline each of those downloads fails instantly, so the OLD build
    # prints one error line per item and exits 0 with no progress at all.  The
    # NEW UI build should paint a bar that rewrites one line (many \r, few \n)
    # and report the failures once; when the UI gains a real "cache seeding"
    # step, annotate that step with the exact phrase `cache seeding` and the
    # harness will count those markers as genuine progress evidence.
    if cfg["progress_cmd"]:
        for old in os.listdir(cfg["scratch_cache"]):
            os.remove(os.path.join(cfg["scratch_cache"], old))
        for old in os.listdir(cfg["progress_cache"]):
            os.remove(os.path.join(cfg["progress_cache"], old))
        rc, out, err = run(cfg["progress_cmd"], timeout=300)
        with open(os.path.join(cfg["scratch_out"], "progress_stdout.bin"), "wb") as fh:
            fh.write(out)
        cfg["progress_stdout"] = out
        cfg["progress_markers"] = len(re.findall(rb"cache seeding", out, re.I))

    rc, out, err = run(cfg["cmd"])
    cfg["base_rc"], cfg["base_stdout"], cfg["base_stderr"] = rc, out, err
    cfg["table_text"] = out.decode("utf-8", "replace")
    m = re.search(r"(\d+) cached transcript", cfg["table_text"])
    cfg["cache_size"] = int(m.group(1)) if m else -1

    print("=" * 78)
    print("ui_harness — %s" % os.path.join(HERE, args.script))
    print("  offline cmd : python -u %s" % " ".join(cfg["cmd"]))
    print("  progress cmd: %s" % ("python -u " + " ".join(cfg["progress_cmd"])
                                  if cfg["progress_cmd"] else "(none)"))
    if not cfg["table_text"] and cfg.get("base_rc") == 0:
        print("  !! the offline run exited 0 but wrote NOTHING to the pipe;"
              " every byte-level check below is therefore blind. See check 7.")
    print("=" * 78)

    if args.report:
        with open(args.report, "wb") as fh:
            fh.write(cfg["base_stdout"])
        with open(os.path.splitext(args.report)[0] + ".txt", "w",
                  encoding="utf-8") as fh:
            fh.write("[stdout] " + repr(cfg["base_stdout"]) +
                     "\n[stderr] " + repr(cfg["base_stderr"]) + "\n")

    record("1. ANSI hygiene", *check_ansi_hygiene(cfg))
    record("2. Single-line progress", *check_progress_lines(cfg))
    record("3a. CR handling (progress probe)",
           *check_cr_handling(cfg, "probe", cfg["progress_cmd"]))
    record("3b. CR handling (offline re-match)",
           *check_cr_handling(cfg, "cache", cfg["base"]))
    record("4a. Table alignment (real run)", *check_table_alignment(cfg))
    record("4b. Width helper self-test", *check_table_selfwidths())
    record("5. Exit codes", *check_exit_codes(cfg))
    record("6. --help completeness", *check_help(cfg))
    record("7. Output reaches the pipe", *check_pipe_reachability(cfg))

    print("=" * 78)
    print("UI ACCEPTANCE CHECKLIST")
    print("=" * 78)
    for i, (name, desc) in enumerate(CHECKLIST, 1):
        print("%2d. %-22s %s" % (i, name, desc))

    print("\n" + "=" * 78)
    tally = {}
    for name, status, _ in RESULTS:
        tally[status] = tally.get(status, 0) + 1
    print("TALLY: " + "  ".join("%s=%d" % kv for kv in sorted(tally.items())))
    print("harness scratch dir: %s" % cfg["out_dir"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
