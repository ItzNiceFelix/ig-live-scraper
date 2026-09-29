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

1. `--cookie "sessionid=...; ds_user_id=...; csrftoken=..."`
2. `export IG_COOKIE="sessionid=...; ds_user_id=...; csrftoken=..."` (Termux-friendly)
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
     ```
     (Get one with `yt-dlp --cookies-from-browser chrome --cookies cookies.txt`
     or export it from your browser's cookie store.)
   * **raw one-line cookie string** — the same thing you would paste into
     `--cookie`, e.g. `sessionid=...; ds_user_id=...; csrftoken=...`

The script prints which source it used (never the value). If nothing is found it
exits with code 2 and tells you how to set one. In **interactive mode** you are
offered the chance to paste a cookie on the spot (and optionally save it to
`cookies.txt` — it is a credential, keep it gitignored).

Get the cookie string from your browser's DevTools on instagram.com
(Application → Cookies), keeping at least `sessionid`, `ds_user_id`, `csrftoken`.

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
| `--refresh` | off | Ignore the cache and re-download every subtitle |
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

`--refresh` forces a fresh download (ignores the cache in both directions).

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
found, kept, skipped (no caption track), reels skipped and errors.

### Error handling

* **Cookie missing** → prints exactly where a cookie came from (source only,
  never the value) or how to set one; exits **2**.
* **Unknown account** → Instagram answers `User lookup returned null`; the run
  exits **3** with `error: account 'X' not found (...)` instead of reporting an
  empty, successful-looking run. Interactive mode re-asks for the username.
* **`401`/`403`/`feedback_required`** → "cookie is dead or the account is
  rate-limited", with the refresh/wait advice. HTTP error bodies are truncated
  to one line instead of dumping the whole HTML page.
* **`429`** → the retry backoff is surfaced (30/60/90 s, 3 tries).
* **Network/timeout** → retried with backoff, then reported per item.
* A single failing item never aborts the run.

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

Timing note: a full account walk costs ~1.2 s per video (media info + possible
locale re-request) plus ~1.5 s per page, so a 2399-post account takes tens of
minutes the first time — after that, `--from-cache` re-searches in seconds.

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
| `ui_baseline.txt` | saved harness output (PASS=9, FAIL=0, SKIP=0) |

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
