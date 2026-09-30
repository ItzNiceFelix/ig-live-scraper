# ig_live_scraper.py

Scrape **Instagram LIVE-ARCHIVE** auto-captions from one public account, fuzzy-match
Indonesian keywords, and write the matching `.srt` + `.json` to an output dir.

Pure Python **standard library** (`urllib`, `json`, `argparse`, `re`, `os`, `sys`,
`time`). No `pip install`, no `requests` — it runs as-is on Termux/Android.
It imports the sibling `keyword_match.py` (must stay in the same directory).

---

## Security

This repository contains **no credentials** — `COOKIE` in the script is an empty
string and must stay that way. A `sessionid` is a **full-account credential**:
whoever holds it can act as that Instagram account. Never commit one, never share
screenshots of one, and rotate it (change password / log out all sessions) if it
leaks.

Supply your cookie at run time instead (see below). `cookies.txt` is gitignored.

Only scrape accounts/content you are allowed to access, and respect Instagram's
Terms of Service.

---

## Install (Termux)

```sh
pkg update && pkg install python
# no pip packages needed
cd ~/ig-live-scraper          # dir containing ig_live_scraper.py + keyword_match.py
```

Windows/Linux/macOS: any Python 3.8+ works, nothing to install.

---

## Put your cookie in

Four ways, in order of precedence:

1. `--cookie "sessionid=...; csrftoken=...; ds_user_id=...; mid=...; rur=...; ig_did=..."`
2. `export IG_COOKIE="sessionid=...; csrftoken=...; ds_user_id=...; mid=...; rur=...; ig_did=..."` (Termux-friendly)
3. Fill in the `COOKIE = ""` constant at the top of `ig_live_scraper.py`.
4. Create a `cookies.txt` next to the script (or in the current directory). Both
   formats are auto-detected:
   * **Netscape / `yt-dlp` format** — tab-separated lines
     `domain  flag  path  secure  expiry  name  value`; only the
     `instagram.com` lines are used:
     ```
     # Netscape HTTP Cookie File
     .instagram.com	TRUE	/	TRUE	1820000000	sessionid	<value>
     .instagram.com	TRUE	/	TRUE	1820000000	csrftoken	<value>
     .instagram.com	TRUE	/	TRUE	1820000000	ds_user_id	<value>
     .instagram.com	TRUE	/	TRUE	0	mid	<value>
     .instagram.com	TRUE	/	TRUE	0	rur	<value>
     .instagram.com	TRUE	/	TRUE	1820000000	ig_did	<value>
     ```
     (Get one with `yt-dlp --cookies-from-browser chrome --cookies cookies.txt`
     or export it from your browser's cookie store.)
   * **raw one-line cookie string** — the same thing you would paste into
     `--cookie`, e.g. `sessionid=...; csrftoken=...; ds_user_id=...`

The script prints which source it used (never the value). It also prints **which
names it found and which are missing**, by name only — so a cookie that is
missing `csrftoken` is reported before the first request instead of surfacing as
a bare `403`. If nothing is found it exits with code 2 and tells you how to set
one. In **interactive mode** you are offered the chance to paste a cookie on the
spot (and optionally save it to `cookies.txt` — it is a credential, keep it
gitignored).

Get the cookie string from your browser's DevTools on instagram.com
(Application → Cookies). A full Instagram cookie has six names:

| Name | Needed? | Why |
|---|---|---|
| `sessionid` | **yes** | the account credential; the server rejects a request without it |
| `csrftoken` | **yes** | becomes the `X-CSRFToken` header (see below); a missing one is a `403` |
| `ds_user_id` | carried along | sent in the `Cookie` header; the script never reads it by name |
| `mid` | carried along | same |
| `rur` | carried along | same |
| `ig_did` | carried along | same |

Only `sessionid` and `csrftoken` are enforced by Instagram for these endpoints.
The other four are **carried along**: they travel in the raw `Cookie` header but
nothing in this script parses them. Keep them anyway — they are part of what the
browser sends, and a hand-edited file that drops or corrupts one is a common way
to break a working session.

### Copying a value by hand — quotes and `\054` (read this)

In a `yt-dlp` / Netscape file a value is **not always** the plain text you see in
DevTools. Cookies frequently contain characters that cannot sit raw in a
tab-separated line, and they are escaped:

* the whole value may be wrapped in **double quotes** — `"value"`;
* a literal comma is written as the three characters **`\054`**;
* a literal newline may be written as **`\n`**.

The script takes field 6 of the line **verbatim** and sends it unchanged, so
whatever escaping the browser/`yt-dlp` wrote is exactly what Instagram expects.

**Copy the WHOLE `name=value`, quotes and backslashes included.** Dropping the
surrounding quotes, or "tidying up" `\054` into a bare comma, produces a value
that *looks* right and does not authenticate. In the example file above, `rur`
is the name most likely to carry both — it is normally longer than the others
for exactly this reason.

If in doubt, do not retype a value: copy it whole from the file, or re-export
`cookies.txt` with `yt-dlp --cookies-from-browser`.

`X-CSRFToken` is taken from the `csrftoken` inside your cookie (override with
the `IG_CSRFTOKEN` env var if you ever need a different one). This header is
**required**: the GraphQL endpoint answers `403` with a "Page Not Found" HTML
page when it is missing, even for a perfectly valid cookie. Measured on the same
cookie: cookie + csrftoken → `200`, cookie without csrftoken → `403`.

---

## Run

Interactive (no arguments — the recommended way, nothing to memorise):

```sh
python ig_live_scraper.py          # or: -i / --interactive
```

It asks for the username, keywords, output dir, page cap and minimum duration,
shows a summary, and after the run offers to **search again with new keywords
over the local cache** (no re-download). Ctrl-C aborts cleanly.

Scripted:

```sh
python ig_live_scraper.py --account tokomasdamaicantik \
    --keywords "makan,cincin,emas,mbak" --out ./out
```

Any flag switches it back to the non-interactive path (fully backward compatible).

### Which account is which (measured — do not confuse them)

Two accounts appear throughout this repo's notes; they are **different accounts
with different corpora**, and pointing a keyword at the wrong one wastes a full
walk:

| account | posts | videos | notes |
|---|---|---|---|
| `tokomasdamaicantik` | ~2303 (page-capped walk; the account has more) | ~1081 | owns the `cekuk/ceguk` transcript corpus (205 live archives) and the `DSwmDTNEQ3i` hit; its live archives carry `Daily Live Streaming` captions in `id_ID` |
| `babykids_bjstore.pky` | ~2901 | ~672 | its own, smaller live-archive set; a `cekuk`/`ceguk` search over it returns **0 matches** |

A `--cache-dir` belongs to one account (see below), so `cache_ceguk/` is
`tokomasdamaicantik`'s data — running it against `babykids_bjstore.pky` finds
nothing, which is correct, not a bug.

A walk that was throttled **resumes by re-running the same command**:

```sh
# first attempt: THROTTLE at video 640, exit 4, partial results kept
python ig_live_scraper.py --account tokomasdamaicantik \
    --keywords "cekuk,ceguk" --out ./out_ceguk --cache-dir ./cache_ceguk --plain
# ... wait a few hours ...
# second attempt: prints RESUMING ..., continues at video 641, and the videos
# already judged (no caption track / reel-short / normal reel) are answered from
# the probe cache (no request)
python ig_live_scraper.py --account tokomasdamaicantik \
    --keywords "cekuk,ceguk" --out ./out_ceguk --cache-dir ./cache_ceguk --plain
```

`--cache-dir` is **per account**: a cache holds the probe verdicts for ONE
account's videos, so mixing accounts in one dir makes the counters meaningless.
Keep one cache dir per account (e.g. `cache_<account>`).

### Flags

| Flag | Default | Meaning |
|---|---|---|
| `--account` | *(required unless `-i`)* | Instagram username (public, a leading `@` is stripped) |
| `--keywords` | *(required unless `-i`)* | Comma-separated keywords, e.g. `"makan,cincin,emas"` |
| `--out` | `./out` | Output directory (created if missing) |
| `--cache-dir` | `./cache` | Raw `.srt` cache, reused by `--from-cache` |
| `--max-pages` | **`0` = ALL** | GraphQL pages of 24 posts to walk; `0` walks until `has_next_page` is false |
| `--limit-videos` | `0` | Stop after N video posts inspected, `0` = all |
| `--min-duration-sec` | `1200` | Skip videos shorter than this (DASH manifest); live archives are 3000s+ |
| `--cookie` | — | Session cookie string, overrides env/constant/file |
| `-i`, `--interactive` | off | Force the prompt flow |
| `--from-cache` | off | Match the cached `.srt` files only — **no Instagram request at all** |
| `--refresh` | off | Ignore the cache and re-download every subtitle (also implies `--no-resume`) |
| `--delay-min` | `2.0` | Min seconds between media-info probes (`random.uniform(min,max)`) |
| `--delay-max` | `5.0` | Max seconds between media-info probes; **`0 0` disables pacing** |
| `--no-resume` | off | Ignore the saved walk checkpoint and start from video 1 |
| `--feed N` | `3` | Inline match lines printed per kept archive, `0` = none |

Terminal UI (see [Terminal UI](#terminal-ui)):

| Flag | Default | Meaning |
|---|---|---|
| `--no-color` | off | Disable ANSI colour (same as `NO_COLOR=1` / `TERM=dumb`) |
| `--color` | off | Force colour even when stdout is not a TTY |
| `--quiet` | off | Print only the final results (implies `--plain`) |
| `--plain` | off | No bars/spinners/cursor games: one line per event (logs, CI) |
| `--force-progress` | off | Emit the single-line bar even into a pipe (tools reading the CR stream) |

> **Why `--max-pages 0` matters.** A big account has thousands of posts
> (~2399 for `tokomasdamaicantik`, not 240) and live archives are buried deep in
> the timeline. The old default of `10` pages (240 posts) silently missed most
> of them. The default is now "walk everything".

---

## Terminal UI

`ui.py` (next to the scraper, imported as `ui`) owns every byte the CLI prints.
Pure **stdlib** — `unicodedata`, `threading`, `os` — so Termux needs nothing new.
Three renderings of the same events:

| Mode | When | Looks like |
|---|---|---|
| **live** | stdout is a TTY | one-line progress bar + spinner, colour, box-drawn tables |
| **plain** | `--plain`, `--quiet`, or stdout is a pipe/redirect | one line per event, no cursor tricks |
| **quiet** | `--quiet` | only the final results |

```text
╭────────────────────────────────────────────────────────────────────────────╮
│ ig-live-scraper · LIVE-ARCHIVE transcript search                           │
├────────────────────────────────────────────────────────────────────────────┤
│ account  tokomasdamaicantik                                                │
│ keywords cincin, emas, ceguk                                               │
│ source   cache only (...\testcache)                                        │
│ cookie   loaded (6 names, value hidden)                                    │
╰────────────────────────────────────────────────────────────────────────────╯

[matching] 12 transcript(s)  keywords: cincin, emas, ceguk
  ✓ DSwmDTNEQ3i: KEPT -- cincin(cincin)x55, emas(emas)x22, ceguk(cegukan)x1 | contexts=41
    [03:43:30,545] DSwmDTNEQ3i  Memang kalau cegukan tambah gede gitu?  https://www.instagram.com/p/DSwmDTNEQ3i/
```

* **Progress bar** — one line, repainted with `\r` (never a newline):
  percentage, `12/12`, elapsed and ETA. While enumerating pages the total is
  unknown, so it runs as a *spinner* and flips to determinate as soon as the
  video count is known. `--force-progress` emits it even into a pipe.
* **Status/spinner** — the current step with the active item (`probing <code>…`,
  `downloading subtitle…`, `matching <code>`).
* **Colour + symbols** — green `✓` kept, red `✗` error, yellow `!` skipped, cyan
  step headers. Auto-off when stdout is not a TTY, `NO_COLOR` is set
  ([no-color.org](https://no-color.org)) or `TERM=dumb`; `--color` forces it on.
* **Summary table** — box-drawn, padded by **display width**
  (`unicodedata.east_asian_width` plus an emoji-range table), so CJK captions and
  emoji stay aligned instead of drifting.
* **Match feed** — hits print inline as they are found, with the SRT timestamp,
  the post code and the URL (`--feed N`, default 3 per archive).
* **Failures never destroy the display** — the live line is cleared, the error is
  written on its own line, and the bar is repainted underneath.
* **Interactive prompts** — numbered menus, visible `[default: ./out]`, inline
  validation with a re-ask, a boxed review screen before the run, and a
  "what next" screen with a copy-pasteable follow-up command.

`--quiet` / `--plain` are what make the tool scriptable: a piped run carries no
`\x1b[` escapes and no cursor games, so CI logs stay readable.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | run finished (matches found, or none — see the summary) |
| `2` | no usable cookie, or the user aborted the prompt flow |
| `3` | `--account` does not exist (Instagram answered `User lookup returned null`) |
| `4` | **the run did not complete its walk**: either a `feedback_required` throttle stopped it mid-walk (partial results kept, `THROTTLE: …` line, `throttle yes at video N/M` in the summary), or every inspected video errored (`BLOCKED: …`) |
| `130` | interrupted with Ctrl-C |

An unknown username is a **failure**: exit `3` with
`error: account 'X' not found (...)`, never a silent "no keyword matched" run.
In interactive mode the username is re-asked instead of aborting.

### Cache — search again without re-scraping

Every downloaded live-archive `.srt` is saved to `--cache-dir` (`./cache` by
default) together with a small `<code>.json` (code, pk, url, duration, caption,
locale). A later run with `--from-cache` re-runs the matcher over those files
only, so trying new keyword stems costs zero requests:

```sh
python ig_live_scraper.py --from-cache --account tokomasdamaicantik \
    --keywords "cekuk,ceguk" --out ./out_cekuk
```

`--refresh` forces a fresh download (ignores the cache in both directions, and
implies `--no-resume`).

**Probe cache (the negative cache).** Every probed pk also gets a
`<code>.probe.json` in the same dir recording the verdict
(`reel-short` / `normal-reel` / `live-nocaption` / `kept-with-transcript`), the
live-archive flag, the subtitle locale — or its absence, i.e. no caption track —
and the duration. This is what makes a long walk survivable: a re-walk reports
each one as `SKIP cached (<verdict>, probed …) -- no probe sent` and never asks
Instagram about that pk again. All three skip verdicts are honoured, measured on
`babykids_bjstore.pky` (672 videos, warm cache):

| verdict | what it means | re-run cost |
|---|---|---|
| `live-nocaption` | live archive with no caption track (228) | none |
| `reel-short` | shorter than `--min-duration-sec` on the DASH manifest (440) | none |
| `normal-reel` | not a live archive (`is_post_live_clips_media=false`, 4) | none |

A cached skip is a *cached* skip, not a fresh one: the summary counts them as
`skipped … cached=N` and the `cache` line reports the same number as
`probe hits=N` (the transcript cache is counted separately). `--refresh`
bypasses the probe cache and re-judges from scratch.

**Resume checkpoint.** Each walk writes `<account>.progress.json` (page cursor,
last completed video index, counters) into `--cache-dir`, updating it every 50
videos and whenever a throttle stops the run. Re-running the same command
announces `RESUMING <account>: N/M video(s) already done` and continues at that
video instead of re-probing from the start. `--no-resume` (or `--refresh`) forces
a fresh walk; the checkpoint is deleted once a walk completes normally.

The checkpoint is keyed to the **same `--max-pages`** it was written with. A
checkpoint that points past a shorter later enumeration (a smaller `--max-pages`,
or a shrunken account) is clamped, and the run warns instead of probing nothing —
re-run with the original `--max-pages`, or pass `--no-resume`.

### Pacing and throttling

The mobile probe (`i.instagram.com/api/v1/media/{pk}/info/`) is the endpoint
Instagram rate-limits: sustained probing makes it answer
`400 {"message":"feedback_required", …}` while the *cookie stays valid* (the web
endpoints keep answering `200`). Three things keep a long walk inside the limit:

1. **Pacing** — `--delay-min`/`--delay-max` (default `2.0`/`5.0`) sleep
   `random.uniform(min, max)` before every probe; the second (locale) probe of a
   video waits half that. `--delay-min 0 --delay-max 0` disables pacing entirely
   (offline tests, or your own measurements). `--delay-min`/`--delay-max` are
   therefore the *fallback* for the old `SLEEP_ITEM` constant.
2. **Stop on the first throttle** — the run does **not** continue to the next
   video. It prints `THROTTLE: … at video N/M`, keeps everything already
   downloaded/cached, saves the resume point, and exits **4**. Tell it apart from
   `BLOCKED:` (every probe failed) in the summary: `throttle yes at video N/M`.
3. **Never ask twice** — the probe cache above.

A stopped run's advice: wait a few hours (only this endpoint is limited), then
re-run the *same* command — pacing is now on by default and the resumed walk only
probes the video(s) it had not reached.

`cache/` is gitignored — it is derived data and must never be committed.

**Seeding the cache from old output dirs.** If you already have `out*/` folders
full of `.srt` files from earlier runs, import them once:

```sh
python seed_cache.py                 # scans ./out, ./out_*, ./*_out
python seed_cache.py out out_tscheck # or explicit dirs
python seed_cache.py --force         # overwrite existing cache entries
```

### Output

For every matching live archive, in `--out`:

* `<code>.srt` — the original subtitle file
* `<code>.json` — `{code, pk, url, duration_seconds, caption, keywords, matches, contexts}`

```
{ "code": "DSwmDTNEQ3i", "pk": "3749081334074552738",
  "url": "https://www.instagram.com/p/DSwmDTNEQ3i/",
  "duration_seconds": 14078.4,
  "caption": "Daily Live Streaming ...",
  "keywords": [{"keyword":"ceguk","matched":"cegukan","count":1}],
  "matches": [
    { "keyword": "ceguk",
      "time": "03:43:30,545", "start_sec": 13410.545, "end_sec": 13417.045,
      "text": "Memang kalau cegukan tambah gede gitu? Iya kalau anak kecil",
      "url": "https://www.instagram.com/p/DSwmDTNEQ3i/" }
  ],
  "contexts": {"ceguk": [ ... same cue dicts ... ]} }
```

`matches` is the flat list: one entry per keyword hit **with its SRT timestamp**,
so `cekuk` / `ceguk` also surface `cegukan` via the substring rule.

A summary table is printed to stdout at the end:
`code | duration | matched keywords | #contexts`, plus counters for live archives
found, kept, skipped (no caption track, plus `cached=N` for skips answered from
the probe cache), reels skipped and errors. A `throttle` row appears only on a
scrape; `throttle no` means the walk ran to its end.

### Error handling

* **Cookie missing** → prints exactly where a cookie came from (source only,
  never the value) or how to set one; exits **2**.
* **Unknown account** → Instagram answers `User lookup returned null`; the run
  exits **3** with `error: account 'X' not found (...)` instead of reporting an
  empty, successful-looking run. Interactive mode re-asks for the username.
* **`401`/`403`/`feedback_required`** → "cookie is dead or the account is
  rate-limited", with the refresh/wait advice. HTTP error bodies are truncated
  to one line instead of dumping the whole HTML page.
  `feedback_required` (`Coba Lagi Nanti` / "Try Again Later", `is_spam:true`)
  is usually an **Instagram-side throttle on the mobile media-info endpoint**,
  not a dead cookie — the web endpoints keep answering `200` for the same
  session.
  * **Mid-walk**: the *first* one **stops the walk** (it does not retry the
    remaining videos), prints
    `THROTTLE: Instagram refused … at video N/M …`, keeps the partial results,
    saves the resume point and exits **4**.
  * **Every inspected video failing** (e.g. already throttled when the run
    started) prints `BLOCKED: all N inspected video(s) failed` and exits **4**.
  Both are non-zero, so neither a stopped nor a throttled run can be mistaken
  for a clean "no keyword matched" — and the summary tells them apart
  (`throttle yes at video N/M` vs `BLOCKED`).
* **`429`** → the retry backoff is surfaced (30/60/90 s, 3 tries).
* **Network/timeout** → retried with backoff, then reported per item.
* A single failing item never aborts the run (a *throttle* deliberately does —
  that is the difference between "this item is bad" and "the endpoint is done
  with us").

---

## How it works

1. **Enumerate** — web GraphQL `PolarisProfilePostsQuery` (doc_id
   `28570182382647478`), paginated via `page_info.end_cursor` until
   `has_next_page` is false (that is what `--max-pages 0`, the default, does).
2. **Probe** — `GET https://i.instagram.com/api/v1/media/{pk}/info/` with the
   Android UA + `X-IG-App-ID: 1217981644879628`.
3. **Live gate** — keep only `items[0].is_post_live_clips_media == true`. Web
   GraphQL cannot distinguish live archives from reels (`product_type` is
   `"clips"` for both); this mobile boolean is the only reliable discriminator.
4. **Locale gate** — read `video_subtitles_locale` (e.g. `id_ID`), then
   re-request the same URL with `Accept-Language: id-ID,id;q=0.9`. The server
   emits `video_subtitles_uri` **only** when the request locale matches. Without
   it: 0/10 success; with it: 10/10.
5. **Download** — plain GET of the `.fbcdn.net` `.srt` (no cookie needed), keep
   the raw bytes in the cache and strip index/timestamp lines for matching.
6. **Match** — `keyword_match.match_keywords()` over `parse_srt_cues()` output,
   substring-in-token, so `makan` catches `dimakan` / `memakan` / `makannya` and
   `ceguk` catches `cegukan`.
7. **Write** — `.srt` copy + `.json` with per-keyword counts, per-hit timestamps
   and context snippets.

Timing note: a full account walk costs the `--delay-min`/`--delay-max` pause per
video (default 2–5 s) plus the media-info round trip, plus ~1.5 s per page, so a
2900-post account takes a couple of hours the first time.

**What the probe cache actually removes on a re-run** (measured on
`babykids_bjstore.pky`, 672 videos, warm cache): every video is skipped with
**no media-info request at all**, in three buckets —

| verdict | what it covers | re-run cost |
|---|---|---|
| `live-nocaption` | live archive with no caption track (228) | none |
| `reel-short` | reel shorter than `--min-duration-sec` on the DASH manifest (440) | none |
| `normal-reel` | not a live archive (`is_post_live_clips_media=false`, 4) | none |

So a warm re-run costs the page walk (~1.5 s/page) plus the pacing, not the
per-video probes; `--from-cache` skips even the walk and re-searches the local
transcripts in seconds. Lower the delays at your own risk: Instagram's
`feedback_required` limit is the thing pacing exists to stay under, and a stopped
walk costs a re-run plus a wait.

See `FINDINGS.md` for the reverse-engineering notes behind steps 3 and 4.

---

## Files

| File | Role |
|---|---|
| `ig_live_scraper.py` | the scraper CLI + interactive mode + cache |
| `ui.py` | stdlib terminal UI: colour, progress bar, spinner, tables, menus |
| `keyword_match.py` | stdlib fuzzy matcher (sibling import, keep together) |
| `seed_cache.py` | one-time helper: import old `out*/` `.srt` files into `cache/` |
| `FINDINGS.md` | reverse-engineering notes |

### Dev tooling

Not needed to run the scraper; they exist to prove the UI behaves.

| File | Role |
|---|---|
| `ui_harness.py` | offline acceptance harness: ANSI hygiene, single-line progress, table alignment, exit codes, `--help` surface |
| `tty_demo.py` | renders the UI with `is_tty=True` into a pipe, so the `\r` bar bytes can be measured deterministically |
| `conpty_run.py` | runs a child under a real Windows pseudoconsole (ConPTY) to verify the live TTY path |
| `ui_baseline.txt` | saved harness output — **regenerate with `python ui_harness.py --report ui_baseline.txt`**; the tally is whatever that run printed (the file records its own `TALLY:` line) |

```sh
python ui_harness.py --color-keys cekuk --progress-extra=--force-progress --cache-dir ./cache
python tty_demo.py > tty_demo.bin            # then count \r vs \n
python conpty_run.py --cols 110 -- python ig_live_scraper.py --from-cache ...
```

---

## Known limitations

* **The cookie expires.** `sessionid` is short-lived; a dead cookie yields
  `403` / `feedback_required`. Re-copy it from the browser.
* **Rate limits.** Heavy use triggers `429` / `400 feedback_required`. The script
  backs off (30/60/90 s) and retries 3 times, then skips that item; space out runs.
* **Only videos with an auto-caption track work.** Many posts (30/43 reels and
  1/14 live archives in testing) never expose `video_subtitles_uri` no matter
  what locale you send — Instagram simply has no transcript for them.
* **Cookie = account credential.** See Security above.
* Public accounts only; private/non-followed accounts return nothing.
* Duration pre-filter uses the DASH manifest string, so a video with a missing
  manifest is always probed.
* Matching is a **substring** rule, so short stems over-match (`mas` also hits
  `emas`). Use longer stems when precision matters.
