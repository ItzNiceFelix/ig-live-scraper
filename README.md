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
exits with code 2 and tells you how to set one.

Get the cookie string from your browser's DevTools on instagram.com
(Application → Cookies), keeping at least `sessionid`, `ds_user_id`, `csrftoken`.

---

## Run

```sh
python ig_live_scraper.py --account tokomasdamaicantik \
    --keywords "makan,cincin,emas,mbak" --out ./out
```

### Flags

| Flag | Default | Meaning |
|---|---|---|
| `--account` | *(required)* | Instagram username (public, no `@`) |
| `--keywords` | *(required)* | Comma-separated keywords, e.g. `"makan,cincin,emas"` |
| `--out` | `./out` | Output directory (created if missing) |
| `--max-pages` | `10` | Max GraphQL pages to walk (24 posts each) |
| `--limit-videos` | `0` | Stop after N video posts inspected, `0` = all |
| `--min-duration-sec` | `1200` | Skip videos shorter than this (DASH manifest); live archives are 3000s+ |
| `--cookie` | — | Session cookie string, overrides env/constant/file |

### Output

For every matching live archive, in `--out`:

* `<code>.srt` — the original subtitle file
* `<code>.json` — `{code, pk, url, duration_seconds, caption, keywords, contexts}`

```
{ "code": "Dd3RbhJEdjv", "pk": "3996739852116809967",
  "url": "https://www.instagram.com/p/Dd3RbhJEdjv/",
  "duration_seconds": 13339.42,
  "caption": "Daily Live Streaming ...",
  "keywords": [{"keyword":"makan","matched":"dimakan","count":7}],
  "contexts": {"makan": ["..."]} }
```

A summary table is printed to stdout at the end:
`code | duration | matched keywords | #contexts`.

---

## How it works

1. **Enumerate** — web GraphQL `PolarisProfilePostsQuery` (doc_id
   `28570182382647478`), paginated via `page_info.end_cursor`.
2. **Probe** — `GET https://i.instagram.com/api/v1/media/{pk}/info/` with the
   Android UA + `X-IG-App-ID: 1217981644879628`.
3. **Live gate** — keep only `items[0].is_post_live_clips_media == true`. Web
   GraphQL cannot distinguish live archives from reels (`product_type` is
   `"clips"` for both); this mobile boolean is the only reliable discriminator.
4. **Locale gate** — read `video_subtitles_locale` (e.g. `id_ID`), then
   re-request the same URL with `Accept-Language: id-ID,id;q=0.9`. The server
   emits `video_subtitles_uri` **only** when the request locale matches. Without
   it: 0/10 success; with it: 10/10.
5. **Download** — plain GET of the `.fbcdn.net` `.srt` (no cookie needed), strip
   index/timestamp lines to get clean text.
6. **Match** — `keyword_match.match_keywords()`, substring-in-token matching, so
   `makan` catches `dimakan` / `memakan` / `makannya`.
7. **Write** — `.srt` copy + `.json` with counts and context snippets.

Timing note: a full account walk costs ~1.2 s per video (media info + possible
locale re-request) plus ~1.5 s per page. 57 videos ≈ 3–5 minutes.

See `FINDINGS.md` for the reverse-engineering notes behind steps 3 and 4.

---

## Known limitations

* **The cookie expires.** `sessionid` is short-lived; a dead cookie yields errors
  or `400 feedback_required`. Re-copy it from the browser.
* **Rate limits.** Heavy use triggers `429` / `400 feedback_required`. The script
  backs off (30/60/90 s) and retries 3 times, then skips that item; space out runs.
* **Only videos with an auto-caption track work.** Many posts (30/43 reels and
  1/14 live archives in testing) never expose `video_subtitles_uri` no matter
  what locale you send — Instagram simply has no transcript for them.
* **Cookie = account credential.** See Security above.
* Public accounts only; private/non-followed accounts return nothing.
* Duration pre-filter uses the DASH manifest string, so a video with a missing
  manifest is always probed.
