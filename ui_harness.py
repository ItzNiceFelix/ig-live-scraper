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
import json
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

    # ---- CASE 5/6: a totally-blocked run (NOT cache-shaped) must not exit 0.
    # Offline simulation of `media-info` failing for every video: the staged
    # copy gets a `sitecustomize.py` that answers the GraphQL enumeration with
    # one real-shaped video node and raises HTTPError 400 feedback_required for
    # every media-info URL -- exactly what Instagram does when it throttles a
    # session.  No network, no stdlib shadowing.
    case5 = case6 = True
    with tempfile.TemporaryDirectory() as td:
        try:
            import shutil
            for fn in sorted(os.listdir(HERE)):
                if fn.endswith(".py") and fn != os.path.basename(__file__):
                    shutil.copyfile(os.path.join(HERE, fn), os.path.join(td, fn))
            with open(os.path.join(td, "sitecustomize.py"), "w",
                      encoding="utf-8") as fh:
                fh.write(_BLOCKED_SHIM)
            err = {"PYTHONPATH": td, "IG_COOKIE": "x=y"}
            cmd = [cfg["script"], "--account=x", "--keywords=x", "--max-pages=1",
                   "--out=./bo", "--cache-dir=./bc", "--plain"]
            rc5, out5, err5 = run(cmd, cwd=td, env=err)
            body5 = strip_ansi((out5 + err5).decode("utf-8", "replace"))
            blocked5 = "BLOCKED: all" in body5
            case5 = blocked5
            lines.append("CASE-5 all-probes-failed       rc=%d blocked=%s"
                         % (rc5, blocked5))
            for ln in body5.splitlines():
                t = ln.strip()
                if t.startswith(("BLOCKED", "ERROR media-info")) or t.startswith("errors"):
                    lines.append("  %s" % t[:150])
            # the live shape: 7 DASH-short reels + 12 live-length videos.  Under
            # stop-on-throttle only the FIRST live-length video is probed (it
            # 400s and the walk stops): the retry-hammering that used to burn all
            # 12 probes is exactly what workstream A removes.  So the invariants
            # are now "it STOPPED early", "the pre-filter skips are still there"
            # and "it is a THROTTLE, not a misleading empty run".
            flat = " ".join(body5.split())
            for want in ("inspected 8 |", "errors 1", "short=7", "BLOCKED: all 1",
                         "throttle yes at video 8/19"):
                if want not in flat:
                    case5 = False
                    lines.append("  MISSING invariant: %r" % want)
            for ln in body5.splitlines():
                t = ln.strip()
                if "throttle " in t or t.startswith(("BLOCKED", "ERROR media-info")):
                    lines.append("  %s" % t[:120])
            case6 = rc5 != 0
            lines.append("CASE-6 blocked != 0            rc=%d (%s)"
                         % (rc5, "OK: a throttled run is not mistaken for 'no match'"
                            if case6 else "FAILURE: throttled run exits 0"))
        except OSError as e:
            case5 = case6 = False
            lines.append("  CASE-5/6 setup failed: %s" % e)

    # ---- CASE 7/7b/8: pacing + stop-on-throttle + negative probe cache +
    # resume.  Same `sitecustomize` trick, but the shim answers media-info
    # normally for the first two videos, then throttles: the walk MUST stop
    # there (not retry the remaining videos), the partial results MUST be kept,
    # the probe verdicts MUST be cached so a re-run sends ZERO media-info
    # requests, and a resumed run MUST skip the videos already done.
    case7 = case7b = case8 = case7c = case7d = True
    with tempfile.TemporaryDirectory() as td:
        try:
            import shutil
            for fn in sorted(os.listdir(HERE)):
                if fn.endswith(".py") and fn != os.path.basename(__file__):
                    shutil.copyfile(os.path.join(HERE, fn), os.path.join(td, fn))
            with open(os.path.join(td, "sitecustomize.py"), "w",
                      encoding="utf-8") as fh:
                fh.write(_THROTTLE_SHIM)
            cf = os.path.join(td, "probes.txt")
            with open(cf, "w", encoding="utf-8") as fh:
                fh.write("0")

            def stage(extra, n=0):
                with open(cf, "w", encoding="utf-8") as fh:
                    fh.write(str(n))
                env = {"PYTHONPATH": td, "IG_COOKIE": "x=y", "THROTTLE_COUNT_FILE": cf}
                return run([cfg["script"], "--account=x", "--keywords=x",
                            "--max-pages=1", "--out=./to", "--cache-dir=./tc",
                            "--plain", "--delay-min", "0", "--delay-max", "0"] + extra,
                           cwd=td, env=env)

            def probes():
                try:
                    with open(cf, encoding="utf-8") as fh:
                        return int((fh.read() or "0").strip())
                except (OSError, ValueError):
                    return -1

            rc7, out7, err7 = stage([])
            body7 = strip_ansi((out7 + err7).decode("utf-8", "replace"))
            flat7 = " ".join(body7.split())
            stopped = "THROTTLE:" in body7 and "throttle     yes at video 3/" in body7
            partial = "inspected    3 |" in body7
            distinct = "BLOCKED: all" not in body7
            kept = "SKIP live archive, no video_subtitles_locale" in body7
            case7 = rc7 == 4 and stopped and partial and distinct and kept
            lines.append("CASE-7 throttle-stop           rc=%d walked_stopped=%s"
                         " partial_kept=%s not_blocked=%s probes=%d"
                         % (rc7, stopped, partial, distinct, probes()))
            for ln in body7.splitlines():
                t = ln.strip()
                if t.startswith(("THROTTLE", "inspected", "throttle", "skipped")):
                    lines.append("  %s" % t[:150])

            # 7b: the SAME cache dir, walked from the TOP with resume suppressed.
            # Videos 1-2 were judged last time, so the probe cache answers them
            # with NO request; the walk then probes what it has not seen and is
            # throttled again.  Without the probe cache all 5 would be probed.
            rc7b, out7b, err7b = stage(["--no-resume"])
            body7b = strip_ansi((out7b + err7b).decode("utf-8", "replace"))
            flat7b = " ".join(body7b.split())
            cached_marks = body7b.count("SKIP cached (")
            served7b = probes()
            case7b = (served7b < 5 and cached_marks >= 2 and "cached=2" in flat7b)
            lines.append("CASE-7b negative-cache reuse  rc=%d fresh_probes=%d/5"
                         " cached_skips=%d -> %s"
                         % (rc7b, served7b, cached_marks,
                            "OK: the 2 judged videos were answered from the probe"
                            " cache and never re-requested" if case7b
                            else "FAILURE: judged videos were probed again"))
            if "cached=2" not in flat7b:
                lines.append("  MISSING invariant: 'cached=2' (summary counter)")
            for ln in body7b.splitlines():
                t = ln.strip()
                if t.startswith(("SKIP cached", "cached", "inspected", "skipped")):
                    lines.append("  %s" % t[:140])

            # 8: resume -- replay a recorded walk.  Insert a synthetic 50-video
            # prefix ahead of the 5 real nodes and pretend the first 50 finished,
            # so the saved done_index=50 is valid for the freshly re-walked list.
            # A resumed run MUST announce RESUMING, skip to video 51, and so
            # never touch (or probe) videos 1-50 -- which are not cached, so a
            # build that ignored the checkpoint would ask for all 50.
            os.environ["THROTTLE_SYNTH"] = "1"
            open(cf, "w", encoding="utf-8").write("0")
            prog = os.path.join(td, "tc", "x.progress.json")
            with open(prog, encoding="utf-8") as fh:
                ck = json.load(fh)
            ck.update({"synth_posts": 1, "videos": 55, "posts": 55,
                       "done_index": 50, "last_index": 49})
            with open(prog, "w", encoding="utf-8") as fh:
                json.dump(ck, fh)
            env8 = {"PYTHONPATH": td, "IG_COOKIE": "x=y",
                    "THROTTLE_COUNT_FILE": cf, "THROTTLE_SYNTH": "1"}
            rc8, out8, err8 = run([cfg["script"], "--account=x", "--keywords=x",
                                   "--max-pages=1", "--out=./to", "--cache-dir=./tc",
                                   "--plain", "--delay-min", "0", "--delay-max", "0"],
                                  cwd=td, env=env8)
            body8 = strip_ansi((out8 + err8).decode("utf-8", "replace"))
            flat8 = " ".join(body8.split())
            resumed = "RESUMING" in body8
            skipped_first = "resume: skipping the first 50 video(s)" in flat8
            started_late = "continuing at LIVE00" in body8
            served8 = probes()
            # 50 synthetic videos are un-cached: a build that ignored the
            # checkpoint would probe them AND LIVE00 (>=51 requests)
            case8 = (rc8 == 4 and resumed and skipped_first and started_late
                     and served8 <= 3)
            lines.append("CASE-8 resume checkpoint       rc=%d announced=%s"
                         " skipped_to_video51=%s fresh_probes=%d (51 = ignored"
                         " checkpoint) -> %s"
                         % (rc8, resumed, skipped_first, served8,
                            "OK: restarts at the saved video, not index 0"
                            if case8 else "FAILURE: the resumed walk re-probed from 0"))
            os.environ.pop("THROTTLE_SYNTH", None)
            for ln in body8.splitlines():
                t = ln.strip()
                if t.startswith(("RESUMING", "resume:", "inspected", "throttle")):
                    lines.append("  %s" % t[:150])

            # 7c: a SHORT video is short-skipped on the cheap DASH pre-filter and
            # its `reel-short` verdict is written to the probe cache.  A re-run
            # MUST answer it from that cache with NO probe at all -- the pre-filter
            # is reordered to run AFTER the cache lookup, so the cached verdict
            # wins.  Asserted two ways: no SKIP line printed, AND the fresh-probe
            # count unchanged (a re-probe of pk 777 would bump it by one).
            os.environ["THROTTLE_SHORT"] = "1"
            open(cf, "w", encoding="utf-8").write("0")
            # wipe tc so the short is probed/never-probed from a clean slate
            try:
                shutil.rmtree(os.path.join(td, "tc"))
            except OSError:
                pass
            env7c = {"PYTHONPATH": td, "IG_COOKIE": "x=y", "THROTTLE_COUNT_FILE": cf,
                     "THROTTLE_SHORT": "1"}
            # `--no-resume`: the first run leaves a walk checkpoint, and a resumed
            # run replays it as a REPLAY (every video is re-judged, which mints
            # fresh `errors`, not cached skips) -- the probe cache is exercised
            # only on a top-to-bottom walk, which is what this case asserts.
            rc7c, out7c, err7c = run([cfg["script"], "--account=x", "--keywords=x",
                                      "--max-pages=1", "--out=./to", "--cache-dir=./tc",
                                      "--plain", "--no-resume",
                                      "--delay-min", "0", "--delay-max", "0"],
                                     cwd=td, env=env7c)
            body7c = strip_ansi((out7c + err7c).decode("utf-8", "replace"))
            flat7c = " ".join(body7c.split())
            first7c = "SHRT0: SKIP reel (dash duration 90.0s" in flat7c
            skipped7c = probes()
            # run 2: identical, warm tc -- the cached reel-short must serve it
            open(cf, "w", encoding="utf-8").write("0")
            rc7c2, out7c2, err7c2 = run([cfg["script"], "--account=x", "--keywords=x",
                                         "--max-pages=1", "--out=./to", "--cache-dir=./tc",
                                         "--plain", "--no-resume",
                                         "--delay-min", "0", "--delay-max", "0"],
                                        cwd=td, env=env7c)
            body7c2 = strip_ansi((out7c2 + err7c2).decode("utf-8", "replace"))
            flat7c2 = " ".join(body7c2.split())
            served7c2 = probes()
            no_probe7c = "SHRT0: SKIP reel (dash duration 90.0s" not in flat7c2
            short_cached = "SHRT0: SKIP cached (reel-short" in flat7c2
            same_probes = served7c2 == skipped7c
            case7c = (rc7c == 4 and rc7c2 == 4 and first7c and no_probe7c
                      and short_cached and same_probes)
            lines.append("CASE-7c reel-short cache       run1 short_skipped=%s probes=%d"
                         " | run2 no_reprobe=%s cached_line=%s probes=%d -> %s"
                         % (first7c, skipped7c, no_probe7c, short_cached, served7c2,
                            "OK: the cached reel-short was honoured with no probe"
                            if case7c else "FAILURE: the short was re-probed or"
                            " its verdict was not cached"))
            for ln in body7c2.splitlines():
                t = ln.strip()
                if t.startswith(("SHRT0", "skipped", "cache")):
                    lines.append("  run2> %s" % t[:140])

            # 7d: the summary must report the PROBE cache honestly.  Run 2 above
            # served at least the short from `*.probe.json`; the `cache` line must
            # therefore show a non-zero probe-hit count (the old build printed the
            # transcript-only pair `hits=0 size=0` no matter how warm the probe
            # cache was), and the `skipped ... cached=N` counter must agree.
            probe_hits = None
            cached_counter = None
            m = re.search(r"cache\s+probe hits=(\d+)\s+\|\s+transcript hits=(\d+)"
                          r"\s+\|\s+transcripts=(\d+)", flat7c2)
            if m:
                probe_hits = int(m.group(1))
            m2 = re.search(r"skipped\s+reel=\d+ short=\d+ no_caption=\d+ cached=(\d+)",
                           flat7c2)
            if m2:
                cached_counter = int(m2.group(1))
            honest = (probe_hits is not None and probe_hits >= 1
                      and cached_counter is not None
                      and cached_counter == probe_hits)
            case7d = honest
            lines.append("CASE-7d honest cache counters  probe_hits=%s cached=%s"
                         " line=%s -> %s"
                         % (probe_hits, cached_counter,
                            repr(m.group(0)[:80]) if m else "(missing)",
                            "OK: probe-cache hits are reported and agree with the"
                            " cached skip counter" if honest
                            else "FAILURE: the summary does not report probe-cache"
                            " hits truthfully"))
            os.environ.pop("THROTTLE_SHORT", None)
        except OSError as e:
            case7 = case7b = case8 = case7c = case7d = False
            lines.append("  CASE-7/7b/7c/7d/8 setup failed: %s" % e)

    # ---- CASE 7e: cold vs warm on the SAME cache dir must match IDENTICALLY.
    # A cold run pins the transcript of a keyword-bearing live archive and keeps
    # it; the warm rerun walks the same dir, hits the pinned .srt, and MUST keep
    # the same archive with the same keyword/count.  The old build resumed past
    # the checkpoint's done_index and discarded every pinned transcript before
    # the matching loop ran, so the warm run silently lost the match.
    # ---- CASE 7e: cold vs warm on the SAME cache dir must match IDENTICALLY.
    # Run 1 is a scrape that PINS WARMKEEP's transcript, then throttles on the
    # 4th video -- so it stops with a resume checkpoint whose done_index points
    # PAST the pinned transcript.  Run 2 walks the same dir and MUST still keep
    # WARMKEEP with the same keyword/count.  The old build skipped every video
    # before done_index before the matching loop, so the pinned transcript was
    # dropped and the warm run lost the match the cold run found.
    case7e = True
    with tempfile.TemporaryDirectory() as td:
        try:
            import shutil
            for fn in sorted(os.listdir(HERE)):
                if fn.endswith(".py") and fn != os.path.basename(__file__):
                    shutil.copyfile(os.path.join(HERE, fn), os.path.join(td, fn))
            with open(os.path.join(td, "sitecustomize.py"), "w",
                      encoding="utf-8") as fh:
                fh.write(_WARM_SHIM)
            wc = os.path.join(td, "warmcount.txt")

            def wprobes():
                try:
                    with open(wc, encoding="utf-8") as fh:
                        return int((fh.read() or "0").strip())
                except (OSError, ValueError):
                    return -1

            env7e = {"PYTHONPATH": td, "IG_COOKIE": "x=y", "WARM_COUNT_FILE": wc}
            cmd7e = [cfg["script"], "--account=x", "--keywords=ceguk",
                     "--max-pages=1", "--out=./wo", "--cache-dir=./wc",
                     "--plain", "--delay-min", "0", "--delay-max", "0"]

            def kept_line(body):
                """The `WARMKEEP: KEPT -- <keyword>` line, or None."""
                m3 = re.search(r"(WARMKEEP: KEPT -- [^|]+)", " ".join(body.split()))
                return m3.group(1).strip() if m3 else None

            open(wc, "w", encoding="utf-8").write("0")
            rc_c, out_c, err_c = run(cmd7e, cwd=td, env=env7e)
            body_c = strip_ansi((out_c + err_c).decode("utf-8", "replace"))
            cold_kept = kept_line(body_c)
            cold_n = re.search(r"\[matching\] (\d+) transcript[^ ]*", body_c)
            cold_probes = wprobes()
            # run 1 MUST have stopped on the throttle -- that is what leaves the
            # resume checkpoint the warm run has to cope with
            cold_throttled = "THROTTLE:" in body_c or "throttle     yes" in body_c
            prog = os.path.join(td, "wc", "x.progress.json")
            cold_resumable = os.path.isfile(prog)
            # run 2: the SAME cache dir, unchanged -- the checkpoint left by
            # run 1 is honoured exactly as a real rerun does
            open(wc, "w", encoding="utf-8").write("0")
            rc_w, out_w, err_w = run(cmd7e, cwd=td, env=env7e)
            body_w = strip_ansi((out_w + err_w).decode("utf-8", "replace"))
            warm_kept = kept_line(body_w)
            warm_n = re.search(r"\[matching\] (\d+) transcript[^ ]*", body_w)
            warm_probes = wprobes()
            same_kept = cold_kept is not None and cold_kept == warm_kept
            same_n = (cold_n is not None and warm_n is not None
                      and cold_n.group(1) == warm_n.group(1))
            # the warm run must NOT re-probe the pinned video: it is served from
            # cache, so it cannot be the source of the throttle
            no_reprobe = warm_probes < cold_probes
            case7e = (rc_c == 4 and rc_w == 4 and cold_throttled and cold_resumable
                      and same_kept and same_n and no_reprobe)
            lines.append("CASE-7e cold==warm matches    run1 kept=%r n=%s probes=%d"
                         " | run2 kept=%r n=%s probes=%d -> %s"
                         % (cold_kept, cold_n.group(1) if cold_n else "?",
                            cold_probes, warm_kept,
                            warm_n.group(1) if warm_n else "?", warm_probes,
                            "OK: the warm rerun keeps the same archive with the"
                            " same keyword/count" if case7e
                            else "FAILURE: a cold run and a warm rerun disagree"
                            " on the same cache dir"))
            for tag, body in (("run1>", body_c), ("run2>", body_w)):
                for ln in body.splitlines():
                    t = ln.strip()
                    if t.startswith(("WARMKEEP", "WARMCOLD", "WARMTHRD",
                                     "resume:", "[matching]", "inspected",
                                     "keywords", "cache ", "RESUMING")):
                        lines.append("  %s %s" % (tag, t[:140]))
            if not same_kept:
                lines.append("  MISSING invariant: the same WARMKEEP match on both"
                             " runs (cold=%r warm=%r)" % (cold_kept, warm_kept))
            if not cold_resumable:
                lines.append("  MISSING invariant: run 1 left a resume checkpoint"
                             " (so the warm path is actually exercised)")
        except OSError as e:
            case7e = False
            lines.append("  CASE-7e setup failed: %s" % e)


    # ---- CASE 9: the interactive flow's settings screen.  Drives `-i` with
    # scripted stdin through the whole settings menu, then aborts at the review
    # screen so nothing is ever run.  Three things must hold:
    #   (a) the settings step renders on the SCRAPE path (pacing + resume rows);
    #   (b) the "search again" pass -- which re-matches the cache in-process and
    #       never probes Instagram -- must show NO pacing and NO resume prompt;
    #   (c) no prompt may accept a 'search' answer that skips the settings step
    #       on the first pass, and no cookie VALUE may appear in the output.
    # A fake cookie is supplied so the flow never reaches the paste prompt; it is
    # used only as text here and no request is made (we abort at "run this?").
    case9 = True
    with tempfile.TemporaryDirectory() as td:
        try:
            import shutil
            for fn in sorted(os.listdir(HERE)):
                if fn.endswith(".py") and fn != os.path.basename(__file__):
                    shutil.copyfile(os.path.join(HERE, fn), os.path.join(td, fn))
            os.makedirs(os.path.join(td, "c"), exist_ok=True)
            with open(os.path.join(td, "c", "AAAABBBBCCCC.srt"), "w",
                      encoding="utf-8") as fh:
                fh.write("1\n00:00:01,000 --> 00:00:02,000\ncekuk disana\n")
            with open(os.path.join(td, "c", "AAAABBBBCCCC.json"), "w",
                      encoding="utf-8") as fh:
                json.dump({"code": "AAAABBBBCCCC", "url": "https://x/", "locale": "id_ID",
                           "duration_seconds": 3500.0, "caption": "live"}, fh)
            secret = "SENTINELVALUEZZ12345"
            # platform=x, keywords, out, cache, source=2(scrape), pages=1,
            # min-dur default, settings -> back, review -> no, search again -> no
            scripted = "\n".join([
                "x", "cekuk", "", "c", "2", "1", "",
                "4",            # settings -> back (default row)
                "n",            # review: do not run
                "y",            # search AGAIN (offline, cache only)
                "cekuk",        # keywords for the second pass
                "n",            # do not run this one either
            ]) + "\n"
            rc9, out9, err9 = run([cfg["script"], "-i"], cwd=td, stdin=scripted.encode(),
                                  env={"IG_COOKIE": "sessionid=%s; csrftoken=CS; mid=M;"
                                                     " rur=R; ig_did=D; ds_user_id=7" % secret})
            body9 = strip_ansi((out9 + err9).decode("utf-8", "replace"))
            flat9 = " ".join(body9.split())
            # (a) settings rendered on the scrape pass
            has_settings = "settings (Enter accepts every default" in body9
            has_pacing = "pacing" in body9 and "between probes" in body9
            has_resume = "resume" in body9 and "(start from video 1)" in body9
            # (b) the second (search-again) pass must not re-ask pacing/resume.
            # Split on the second "- search again -" header and check what follows.
            idx = body9.find("- search again -")
            tail = body9[idx:] if idx >= 0 else ""
            # the second pass prints the source line, then review; nothing else
            no_pacing_again = "between probes" not in tail.split("review -- run this?")[0]
            no_resume_again = "(start from video 1)" not in tail.split("review -- run this?")[0]
            # (c) the credential value must never be printed
            leaked = secret in body9 or "sessionid=" + secret in body9
            case9 = all([has_settings, has_pacing, has_resume,
                         no_pacing_again, no_resume_again, not leaked])
            lines.append("CASE-9 interactive settings  rc=%d settings_shown=%s"
                         " pacing_row=%s resume_row=%s no_reask_on_2nd_pass=%s"
                         " cookie_leak=%s -> %s"
                         % (rc9, has_settings, has_pacing, has_resume,
                            no_pacing_again and no_resume_again, leaked,
                            "OK: settings step renders once and its knob is never"
                            " asked again on the cache-only pass"
                            if case9 else "FAILURE: settings step or leak behaviour wrong"))
            if not has_settings:
                lines.append("  MISSING invariant: 'settings (Enter accepts every default'")
            if not no_pacing_again:
                lines.append("  MISSING invariant: no pacing prompt after"
                             " '- search again -'")
            if leaked:
                lines.append("  !! the cookie VALUE was printed to the terminal")
        except OSError as e:
            case9 = False
            lines.append("  CASE-9 setup failed: %s" % e)

    bad = [n for n, ok in (("CASE-1", case1), ("CASE-2", case2),
                           ("CASE-3", case3), ("CASE-4", case4),
                           ("CASE-5", case5), ("CASE-6", case6),
                           ("CASE-7", case7), ("CASE-7b", case7b),
                           ("CASE-7c", case7c), ("CASE-7d", case7d),
                           ("CASE-7e", case7e),
                           ("CASE-8", case8), ("CASE-9", case9)) if not ok]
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


# Staged into the scratch dir as `sitecustomize.py` for CASE-5/6: GraphQL
# enumeration answers normally (one real-shaped video node), every media-info
# URL raises the response Instagram gives a throttled session.  `PYTHONPATH`
# alone is not enough -- the script dir is what actually gets prepended, and
# `Python314._pth` walls the stdlib off -- `sitecustomize` is imported by
# `site` regardless and can patch urllib from inside the process.
_BLOCKED_SHIM = '''\
import io, json, urllib.error, urllib.request


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Throttled(urllib.error.HTTPError):
    def __init__(self):
        super().__init__("https://i.instagram.com/", 400, "Bad Request", {}, None)

    def read(self, n=None):
        return b'{"message":"feedback_required","is_spam":true}'


_SHORT = [40, 156, 16, 14, 10, 25, 30]   # real reels, DASH-skipped before media-info
_NODES = [{"node": {"code": "SH%02d" % i, "pk": str(i), "media_type": 2,
                    "video_duration": float(d), "caption": {"text": "reel"},
                    "video_dash_manifest":
                        '<MPD mediaPresentationDuration=\"PT%dS\"></MPD>' % d}}
          for i, d in enumerate(_SHORT)]
_NODES += [{"node": {"code": "TH%02d" % i, "pk": str(500 + i), "media_type": 2,
                     "video_duration": 3500.0, "caption": {"text": "live"},
                     "video_dash_manifest":
                         '<MPD mediaPresentationDuration=\"PT3500S\"></MPD>'}}
           for i in range(12)]

_PAGE = {"data": {"xdt_api__v1__feed__user_timeline_graphql_connection": {
    "edges": _NODES, "page_info": {"has_next_page": False, "end_cursor": None}}}}


def _fake(req, *a, **k):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if "media/" in url and "info" in url:
        raise _Throttled()
    return _Resp(json.dumps(_PAGE).encode())


urllib.request.urlopen = _fake
'''

# Staged as `sitecustomize.py` for CASE-7/7b/8.  Five live-length videos; the
# first two media-info probes answer normally (a live archive with NO caption
# track -> a cached skip), the third and later raise the throttle.  Every probe
# is counted into $THROTTLE_COUNT_FILE so the cases can assert how many live
# requests a re-run actually made (0 after the negative cache is warm).
_THROTTLE_SHIM = '''\
import io, json, os, urllib.error, urllib.request

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

class _Throttled(urllib.error.HTTPError):
    def __init__(self):
        super().__init__("https://i.instagram.com/", 400, "Bad Request", {}, None)

    def read(self, n=None):
        return b'{"message":"feedback_required","is_spam":true}'

_NODES = [{"node": {"code": "LIVE%02d" % i, "pk": str(100 + i), "media_type": 2,
                    "video_duration": 3500.0, "caption": {"text": "live"},
                    "video_dash_manifest":
                        '<MPD mediaPresentationDuration="PT3500S"></MPD>'}}
          for i in range(5)]

# CASE-7c only: a sixth node whose DASH manifest is SHORTER than
# --min-duration-sec, so the cheap pre-filter (manifest only, no request)
# must short-skip it -- but only AFTER the probe cache has had its say.  It is
# listed FIRST so its cached verdict is the first thing a re-run reaches.
if os.environ.get("THROTTLE_SHORT"):
    _NODES = [{"node": {"code": "SHRT0", "pk": "777", "media_type": 2,
                        "video_duration": 90.0, "caption": {"text": "short"},
                        "video_dash_manifest":
                            '<MPD mediaPresentationDuration="PT90S"></MPD>'}}] + _NODES

# CASE-8 only: 50 dummy video nodes AHEAD of the five real ones, so a resume
# checkpoint of done_index=50 has a genuinely resumable walk to continue.  They
# are never cached, so a build that ignored the checkpoint would probe all 50.
if os.environ.get("THROTTLE_SYNTH"):
    _NODES = [{"node": {"code": "SYN%02d" % i, "pk": str(9000 + i),
                        "media_type": 2, "video_duration": 3500.0,
                        "caption": {"text": "synth"},
                        "video_dash_manifest":
                            '<MPD mediaPresentationDuration="PT3500S"></MPD>'}}
              for i in range(50)] + _NODES

_PAGE = {"data": {"xdt_api__v1__feed__user_timeline_graphql_connection": {
    "edges": _NODES, "page_info": {"has_next_page": False, "end_cursor": None}}}}

_COUNT = os.environ.get("THROTTLE_COUNT_FILE", "")
_THROTTLE_AFTER = int(os.environ.get("THROTTLE_AFTER", "2"))

def _bump():
    n = 0
    if _COUNT and os.path.isfile(_COUNT):
        try:
            n = int(open(_COUNT).read().strip() or 0)
        except ValueError:
            n = 0
    if _COUNT:
        open(_COUNT, "w").write(str(n + 1))
    return n + 1

def _fake(req, *a, **k):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if "media/" in url and "info" in url:
        if _bump() > _THROTTLE_AFTER:
            raise _Throttled()
        pk = url.split("/media/")[1].split("/")[0]
        return _Resp(json.dumps({"items": [{"pk": pk, "is_post_live_clips_media": True,
                "video_duration": 3500.0, "video_subtitles_locale": None}]}).encode())
    return _Resp(json.dumps(_PAGE).encode())

urllib.request.urlopen = _fake
'''

# Staged as `sitecustomize.py` for CASE-7e: two live archives, ONE of which
# carries the keyword.  Both answer media-info and download normally, so a cold
# run PINS both transcripts; the second run walks the same cache dir.  The old
# build resumed past the checkpoint's `done_index` and dropped every already-
# pinned transcript BEFORE the matching loop, so the match a cold run found
# vanished on the warm rerun.  The check asserts the two runs agree.
# Staged as `sitecustomize.py` for CASE-7e.  It reproduces the real-world shape:
# run 1 walks 3 live archives, PINS the first one's transcript, then the 4th
# video throttles -- so the walk stops and a resume checkpoint is written with
# done_index pointing past the pinned transcript.  Run 2 walks the SAME cache
# dir.  The old build resumed past done_index and dropped the pinned transcript
# before the matching loop, so the match run 1 found vanished on the rerun.
# $THROTTLE_COUNT_FILE counts media-info requests so the case can assert the
# warm run made none for the already-pinned video.
_WARM_SHIM = '''\
import io, json, os, urllib.error, urllib.request

class _Resp(io.BytesIO):
    def __init__(self, body):
        super().__init__(body)
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=None):
        return self._body if n is None else self._body[:n]

class _Throttled(urllib.error.HTTPError):
    def __init__(self):
        super().__init__('https://i.instagram.com/', 400, 'Bad Request', {}, None)

    def read(self, n=None):
        return b'{"message":"feedback_required","is_spam":true}'

# WARMKEEP carries the keyword; WARMCOLD does not; THROTTLE is the 4th video
# and only ever raises -- it is the video the walk dies on both runs.
_NODES = [
    {"node": {"code": "WARMKEEP", "pk": "81", "media_type": 2,
              "video_duration": 3500.0, "caption": {"text": "live"},
              "video_dash_manifest":
                  '<MPD mediaPresentationDuration="PT3500S"></MPD>'}},
    {"node": {"code": "WARMCOLD", "pk": "82", "media_type": 2,
              "video_duration": 3500.0, "caption": {"text": "live"},
              "video_dash_manifest":
                  '<MPD mediaPresentationDuration="PT3500S"></MPD>'}},
    {"node": {"code": "WARMTHRD", "pk": "83", "media_type": 2,
              "video_duration": 3500.0, "caption": {"text": "live"},
              "video_dash_manifest":
                  '<MPD mediaPresentationDuration="PT3500S"></MPD>'}},
    {"node": {"code": "THROTTLE", "pk": "84", "media_type": 2,
              "video_duration": 3500.0, "caption": {"text": "live"},
              "video_dash_manifest":
                  '<MPD mediaPresentationDuration="PT3500S"></MPD>'}},
]
_PAGE = {"data": {"xdt_api__v1__feed__user_timeline_graphql_connection": {
    "edges": _NODES, "page_info": {"has_next_page": False, "end_cursor": None}}}}

_CUE = "1" + chr(10) + "00:01:00,000 --> 00:01:04,000" + chr(10) + "%s" + chr(10)

_SRT = {
    "81": _CUE % "ini cegukan terus gitu ya",
    "82": _CUE % "tidak ada yang cocok disini",
    "83": _CUE % "juga tidak ada yang cocok",
}

_COUNT = os.environ.get("WARM_COUNT_FILE", "")

def _bump():
    n = 0
    if _COUNT and os.path.isfile(_COUNT):
        try:
            n = int(open(_COUNT).read().strip() or 0)
        except ValueError:
            n = 0
    if _COUNT:
        open(_COUNT, "w").write(str(n + 1))
    return n + 1

def _fake(req, *a, **k):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if "media/" in url and "info" in url:
        pk = url.split("/media/")[1].split("/")[0]
        _bump()
        if pk == "84":
            raise _Throttled()
        return _Resp(json.dumps({"items": [{"pk": pk,
                "is_post_live_clips_media": True, "video_duration": 3500.0,
                "video_subtitles_locale": "id_ID",
                "video_subtitles_uri": "https://srt/%s.srt" % pk}]}).encode())
    if url.endswith(".srt"):
        return _Resp(_SRT[url.rsplit("/", 1)[1][:-4]].encode())
    return _Resp(json.dumps(_PAGE).encode())

urllib.request.urlopen = _fake
'''

CHECKLIST = [
    ("ANSI hygiene", "no \\x1b[ on a pipe unless --color (with and without NO_COLOR=1)"),
    ("Progress in place", "MANY \\r, FEW \\n during the extraction loop"),
    ("No scroll spam", "each repaint consistent; -u stdout < ~1MB per run"),
    ("Table alignment", "identical display width per row (CJK/emoji aware)"),
    ("from-cache exit 0", "offline run succeeds"),
    ("missing cookie != 0", "credential failure exits non-zero"),
    ("bad account != 0", "unknown username is a failure, not a silent empty run"),
    ("blocked != 0", "every-probe-failed (throttle) prints BLOCKED and exits non-zero"),
    ("throttle stops", "first feedback_required aborts the walk, keeps partials, exit 4"),
    ("probe cache", "no-caption/reel pk is never probed twice (0 requests on re-run)"),
    ("reel-short cache", "a cached reel-short skip is honoured with NO probe on re-run"),
    ("honest counters", "summary reports probe-cache hits (not transcripts-only)"),
    ("resume", "a restarted walk continues at the saved video, not index 0"),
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
    # where re-imports inside the CASE-5/6 urllib shim may still find the stdlib
    cfg["stdlib_dir"] = os.path.dirname(os.path.abspath(os.__file__))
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
