#!/usr/bin/env python3
"""Instagram LIVE-ARCHIVE transcript scraper with fuzzy Indonesian keyword match.

Stdlib only (urllib, json, argparse, re, os, sys, time) -> runs on Termux with
nothing but `pkg install python`. `requests` is never imported.

WARNING / SECURITY
------------------
The `COOKIE` constant below is intentionally EMPTY and must stay that way: a
`sessionid` is a FULL-ACCOUNT CREDENTIAL — anyone holding it can act as that
Instagram account. Supply the cookie at run time instead, in this order of
precedence:

1. `--cookie "sessionid=...; ds_user_id=...; csrftoken=..."`
2. the `IG_COOKIE` environment variable
3. a `cookies.txt` file next to this script (or in the current directory),
   either Netscape/`yt-dlp` format or a raw one-line cookie string

Never commit a real cookie, never paste it in a screenshot, and rotate it
(change password / log out all sessions) if it leaks.

Pipeline
--------
1. Web GraphQL `PolarisProfilePostsQuery` enumerates all posts, paginated.
2. For every video node (media_type == 2), GET the mobile media-info endpoint.
3. Keep only `is_post_live_clips_media == true`  (the ONLY reliable
   live-archive discriminator; web GraphQL cannot tell them apart).
4. Read `video_subtitles_locale`, re-request with a MATCHING `Accept-Language`
   to unlock `video_subtitles_uri` (the locale gate).
5. Download the .srt, strip timestamps, fuzzy-match keywords, write .srt+.json.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# CONFIG — COOKIE IS A FULL-ACCOUNT CREDENTIAL, DO NOT COMMIT
# ---------------------------------------------------------------------------
COOKIE = ""   # keep empty; use --cookie, IG_COOKIE or cookies.txt (see above)

# Files probed for the cookie when neither --cookie nor IG_COOKIE is set.
COOKIE_FILES = ("cookies.txt", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "cookies.txt"))

WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WEB_APP_ID = "936619743392459"
# Optional explicit web `X-CSRFToken`. Leave empty: csrf_token() then derives it
# from the `csrftoken` inside the resolved cookie, which is the normal case.
CSRFTOKEN = os.environ.get("IG_CSRFTOKEN", "")

MOBILE_UA = ("Instagram 269.0.0.18.75 Android (30/11; 320dpi; 720x1440; samsung; "
             "SM-A205F; a20; qcom; en_US; 314665256)")
MOBILE_APP_ID = "1217981644879628"

GQL_URL = "https://www.instagram.com/graphql/query"
GQL_DOC_ID = "28570182382647478"
POSTS_PER_PAGE = 24
SLEEP_PAGE = 1.5      # polite delay between GraphQL pages
SLEEP_ITEM = 1.2      # polite delay between media-info calls
MAX_RETRY = 3

# keyword_match.py lives next to this script
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keyword_match import match_keywords, chunk_context  # noqa: E402


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
def _http(url, headers, data=None, timeout=40):
    """GET/POST with 429 + transient-error backoff. Returns bytes."""
    last = None
    for attempt in range(MAX_RETRY):
        req = urllib.request.Request(url, data=data)
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            body = b""
            try:
                body = e.read()[:300]
            except Exception:
                pass
            if e.code == 429:
                wait = 30 * (attempt + 1)
                print("    429 rate-limited, backoff %ds (try %d/%d)"
                      % (wait, attempt + 1, MAX_RETRY))
                time.sleep(wait)
                continue
            if e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError("HTTP %s %s :: %s"
                               % (e.code, e.reason, body.decode("utf-8", "replace")))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("failed after %d tries: %s" % (MAX_RETRY, last))


def _cookie_value(cookie, name):
    """Pull one `name=value` out of a cookie string (e.g. the csrftoken)."""
    if not cookie:
        return None
    for part in cookie.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name and v:
            return v.strip('"')
    return None

def csrf_token(cookie=None):
    """The web `X-CSRFToken` value.

    Precedence: IG_CSRFTOKEN env var > the `csrftoken` inside the resolved
    cookie. The GraphQL endpoint requires this header -- without it the server
    answers 403 with a 'Page Not Found' HTML page even for a perfectly valid
    cookie (verified: cookie+csrftoken 200, cookie-only 403).
    """
    return (os.environ.get("IG_CSRFTOKEN")
            or CSRFTOKEN
            or _cookie_value(cookie if cookie is not None else get_cookie(), "csrftoken")
            or "")

def web_headers(username):
    cookie = get_cookie()
    return {
        "User-Agent": WEB_UA,
        "X-IG-App-ID": WEB_APP_ID,
        "X-CSRFToken": csrf_token(cookie),
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://www.instagram.com/%s/" % username,
        "Cookie": cookie,
    }


def mobile_headers(locale=None):
    h = {
        "User-Agent": MOBILE_UA,
        "X-IG-App-ID": MOBILE_APP_ID,
        "Cookie": get_cookie(),
    }
    h["Accept-Language"] = locale if locale else "en-US,en;q=0.9"
    return h


_COOKIE = None
_COOKIE_PAIR = re.compile(r"[^\s;=]+=[^\s;]+")

def load_cookie_from_file(path):
    """Return a `name=value; name=value` cookie string from `path`, or None.

    Sniffs the format: a Netscape/`yt-dlp` cookie file (tab-separated, domain in
    field 0, name in field 5, value in field 6) contributes only lines whose
    domain contains `instagram.com`; anything else is read as a raw one-line
    cookie string. Raises ValueError when the file holds no usable cookie.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    pairs, seen = [], set()
    netscape = False
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) >= 7:
            netscape = True
            domain, name, value = fields[0], fields[5], fields[6]
            if "instagram.com" not in domain:
                continue
        elif netscape:
            continue
        else:                                   # raw one-line format
            fields = _COOKIE_PAIR.findall(line)
            if not fields:
                continue
            domain, name, value = "instagram.com", *fields[0].split("=", 1)
            for extra in fields[1:]:
                n2, _, v2 = extra.partition("=")
                if n2 and v2 and n2 not in seen:
                    seen.add(n2)
                    pairs.append("%s=%s" % (n2, v2))
        if name and value and name not in seen:
            seen.add(name)
            pairs.append("%s=%s" % (name, value))
    cookie = "; ".join(pairs)
    if not cookie:
        raise ValueError("%s: no instagram.com cookie found%s"
                         % (path, " (Netscape format)" if netscape else ""))
    return cookie

def get_cookie():
    """--cookie flag > IG_COOKIE env var > COOKIE constant."""
    return _COOKIE or COOKIE


# ---------------------------------------------------------------------------
# STEP 1 — enumerate all posts (paginated)
# ---------------------------------------------------------------------------
def fetch_posts_page(username, after=None):
    variables = {
        "after": after,
        "before": None,
        "data": {
            "count": POSTS_PER_PAGE,
            "include_reel_media_seen_timestamp": True,
            "include_relationship_info": True,
            "latest_besties_reel_media": True,
            "latest_reel_media": True,
        },
        "first": POSTS_PER_PAGE,
        "last": None,
        "username": username,
        "__relay_internal__pv__PolarisMultiCaptionCarouselEnabledrelayprovider": False,
        "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": False,
        "__relay_internal__pv__PolarisReelsRecoDebugOverlayEnabledrelayprovider": False,
    }
    body = urllib.parse.urlencode({
        "doc_id": GQL_DOC_ID,
        "variables": json.dumps(variables),
        "server_timestamps": "true",
        "fb_api_caller_class": "RelayModern",
        "fb_api_req_friendly_name": "PolarisProfilePostsQuery",
        "__a": "1",
        "__req": "a",
        "__hs": "1",
    }).encode()
    raw = _http(GQL_URL, web_headers(username), data=body)
    return json.loads(raw.decode("utf-8", "replace"))


def page_duration(node):
    """Cheap duration pre-filter from the DASH manifest (ISO-8601 -> seconds)."""
    manifest = node.get("video_dash_manifest") or ""
    m = re.search(r'mediaPresentationDuration="([^"]+)"', manifest)
    if not m:
        return None
    d = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", m.group(1))
    if not d:
        return None
    days, hours, mins, secs = (float(x) if x else 0.0 for x in d.groups())
    return days * 86400 + hours * 3600 + mins * 60 + secs


def enumerate_posts(username, max_pages):
    """Yield every post node, walking the cursor until has_next_page is false.

    `max_pages` <= 0 means UNBOUNDED: walk all pages (that is the default now,
    because live archives are buried deep in the timeline). The loop always
    terminates on `has_next_page` false, on empty edges, or when the cursor
    stops advancing -- an explicit cap is still honoured when max_pages > 0.
    """
    after = None
    seen = set()
    total = 0
    page = 0
    while True:
        if max_pages > 0 and page >= max_pages:
            print("  page cap reached (--max-pages %d)" % max_pages)
            break
        page += 1
        data = fetch_posts_page(username, after)
        if data.get("errors"):
            print("    GraphQL errors: %s" % json.dumps(data["errors"])[:200])
        conn = (data.get("data") or {}).get(
            "xdt_api__v1__feed__user_timeline_graphql_connection") or {}
        edges = conn.get("edges") or []
        fresh = []
        for edge in edges:
            node = edge.get("node") or {}
            if node.get("code") and node["code"] not in seen:
                seen.add(node["code"])
                fresh.append(node)
        total += len(fresh)
        pi = conn.get("page_info") or {}
        print("  page %d: %d posts (running total %d), has_next=%s"
              % (page, len(fresh), total, pi.get("has_next_page")))
        for node in fresh:
            yield node
        if not pi.get("has_next_page") or not edges:
            break
        cursor = pi.get("end_cursor")
        if not cursor or cursor == after:
            break
        after = cursor
        time.sleep(SLEEP_PAGE)


# ---------------------------------------------------------------------------
# STEP 2-4 — mobile media info, live-archive gate, locale gate
# ---------------------------------------------------------------------------
def media_info(pk, locale=None):
    url = "https://i.instagram.com/api/v1/media/%s/info/" % pk
    raw = _http(url, mobile_headers(locale), timeout=30)
    items = json.loads(raw.decode("utf-8", "replace")).get("items") or []
    return items[0] if items else None


def locale_header(locale):
    """'id_ID' -> 'id-ID,id;q=0.9' (the header the server needs to emit the URI)."""
    lang = locale.replace("_", "-")
    return "%s,%s;q=0.9" % (lang, lang.split("-")[0])


def resolve_subtitle(item, pk):
    """Return (srt_url, locale). Two-pass: read locale, then re-request with it."""
    locale = item.get("video_subtitles_locale")
    if not locale:
        return None, None
    uri = item.get("video_subtitles_uri")
    if not uri:
        time.sleep(SLEEP_ITEM)
        item = media_info(pk, locale_header(locale))
        uri = (item or {}).get("video_subtitles_uri")
    return uri, locale


# ---------------------------------------------------------------------------
# STEP 5 — download + parse .srt into plain text
# ---------------------------------------------------------------------------
_CUE_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")

def _to_sec(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0

def parse_srt_cues(raw):
    """Parse SRT bytes into cues: [{start,end,start_sec,end_sec,text}].

    Instagram auto-caption SRT: index line, 'HH:MM:SS,mmm --> HH:MM:SS,mmm',
    then one or more text lines. Robust to BOM and CRLF. The cue text is what
    the per-match `time`/`text` fields in the JSON are built from.
    """
    text = raw.decode("utf-8", "replace").lstrip("\ufeff").replace("\r\n", "\n")
    cues = []
    cur = None
    for line in text.split("\n"):
        s = line.strip()
        m = _CUE_RE.match(s)
        if m:
            if cur and cur["text"]:
                cues.append(cur)
            g = m.groups()
            cur = {
                "start": "%s:%s:%s,%s" % (g[0].zfill(2), g[1], g[2], g[3].ljust(3, "0")),
                "end": "%s:%s:%s,%s" % (g[4].zfill(2), g[5], g[6], g[7].ljust(3, "0")),
                "start_sec": round(_to_sec(*g[0:4]), 3),
                "end_sec": round(_to_sec(*g[4:8]), 3),
                "text": "",
            }
            continue
        if not s or s.isdigit():
            continue
        if cur is not None:
            cur["text"] = (cur["text"] + " " + s).strip() if cur["text"] else s
    if cur and cur["text"]:
        cues.append(cur)
    return cues

def strip_srt(raw):
    """Drop index lines and timestamp lines; return cleaned transcript text."""
    text = raw.decode("utf-8", "replace").lstrip("\ufeff")
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.isdigit() or "-->" in s:
            continue
        if re.fullmatch(r"\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}", s):
            continue
        lines.append(s)
    return "\n".join(lines)


def download_srt(url):
    return _http(url, {"User-Agent": WEB_UA}, timeout=120)


# ---------------------------------------------------------------------------
# STEP 7 — output
# ---------------------------------------------------------------------------
def _src_meta(src, item, caption):
    """Normalise a post node / cache entry / item dict into (pk, caption)."""
    if not isinstance(src, dict):
        src = {}
    cap = src.get("caption")
    if isinstance(cap, dict):
        cap = cap.get("text")
    pk = src.get("pk")
    if pk is None and isinstance(item, dict):
        pk = item.get("pk") or item.get("id")
    return pk, (cap if cap is not None else (caption or ""))

def write_result(outdir, src, item, srt_bytes, cues, matches, duration):
    """Write `<code>.srt` + `<code>.json` to `outdir` and return the payload.

    `matches` is per keyword; for each one every CUE whose text matches is kept
    (with its timestamp), so the JSON carries `time`/`text` per hit. `src` may
    be a GraphQL post node or a cache metadata dict.
    """
    code = src["code"]
    pk, caption = _src_meta(src, item, None)
    contexts = {}
    for m in matches:
        entries = []
        for cue in cues:
            if match_keywords(cue["text"], [m["keyword"]]):
                entries.append({
                    "keyword": m["keyword"],
                    "matched": cue["text"],
                    "time": cue["start"],
                    "start_sec": cue["start_sec"],
                    "end_sec": cue["end_sec"],
                    "text": cue["text"],
                })
            if len(entries) >= 20:
                break
        contexts[m["keyword"]] = entries

    with open(os.path.join(outdir, "%s.srt" % code), "wb") as fh:
        fh.write(srt_bytes)

    payload = {
        "code": code,
        "pk": str(pk) if pk else None,
        "url": "https://www.instagram.com/p/%s/" % code,
        "duration_seconds": round(duration, 3) if duration else None,
        "caption": caption,
        "keywords": matches,
        "matches": [
            {
                "keyword": m["keyword"],
                "time": e["time"],
                "start_sec": e["start_sec"],
                "end_sec": e["end_sec"],
                "text": e["text"],
                "url": "https://www.instagram.com/p/%s/" % code,
            }
            for m in matches for e in contexts.get(m["keyword"], [])
        ],
        "contexts": contexts,
    }
    with open(os.path.join(outdir, "%s.json" % code), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload


def resolve_cookie(allow_prompt=False):
    """Find the cookie (flag > env > in-file constant > cookie file).

    Returns (cookie, source). Prints only WHERE it came from, never the value.
    `allow_prompt` (interactive mode) offers to paste one when nothing is found.
    """
    global _COOKIE
    cookie, source = _COOKIE or os.environ.get("IG_COOKIE"), None
    if cookie:
        source = "--cookie flag" if _COOKIE else "IG_COOKIE env var"
    elif COOKIE.strip():
        cookie, source = COOKIE, "COOKIE constant (in-file)"
    else:
        for path in COOKIE_FILES:
            try:
                cookie = load_cookie_from_file(path)
            except ValueError as e:
                print("cookie: %s" % e)
                continue
            if cookie:
                source = "%s (cookie file)" % os.path.abspath(path)
                break
    if cookie:
        # never echo the value itself, only where it came from
        print("cookie: loaded from %s (%d names)" % (source, cookie.count("=")))
        _COOKIE = cookie          # so get_cookie()/web_headers/mobile_headers see it
        return cookie, source
    return None, None

def cookie_help():
    print("cookie: NONE found.", file=sys.stderr)
    print("  Provide one of these (a sessionid is a full-account credential,"
          " never commit it):", file=sys.stderr)
    print("    * --cookie \"sessionid=...; ds_user_id=...; csrftoken=...\"", file=sys.stderr)
    print("    * set the IG_COOKIE environment variable", file=sys.stderr)
    print("    * create cookies.txt next to this script (Netscape/yt-dlp format,"
          " or one raw cookie line)", file=sys.stderr)
    print("  Grab the values from your browser's DevTools on instagram.com"
          " (Application -> Cookies).", file=sys.stderr)

def cache_path(cache_dir, code):
    """Path of the cached raw .srt for `code` (the file's content is the srt)."""
    return os.path.join(cache_dir, "%s.srt" % code)

def cache_save(cache_dir, code, raw, node, item, duration, locale, caption):
    """Persist the raw .srt + minimal metadata so later runs need no network."""
    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path(cache_dir, code), "wb") as fh:
        fh.write(raw)
    node = node or {}
    item = item or {}
    meta = {
        "code": code,
        "pk": str(node.get("pk") or item.get("pk") or item.get("id") or ""),
        "url": "https://www.instagram.com/p/%s/" % code,
        "duration_seconds": round(duration, 3) if duration else None,
        "caption": caption if caption is not None
                   else ((node.get("caption") or {}).get("text") or ""),
        "locale": locale,
        "cached_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(os.path.join(cache_dir, "%s.json" % code), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    return meta

def cache_load(cache_dir):
    """Return cached entries [{code, srt (bytes), meta, path}], sorted by code.

    The .srt is the source of truth (timestamps live there); the .json metadata
    is optional, so a cache seeded from old `out_*` dirs still works.
    """
    out = []
    if not os.path.isdir(cache_dir):
        return out
    for name in sorted(os.listdir(cache_dir)):
        if not name.endswith(".srt"):
            continue
        code = name[:-4]
        srt = os.path.join(cache_dir, name)
        try:
            with open(srt, "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        meta = {}
        mpath = os.path.join(cache_dir, "%s.json" % code)
        if os.path.isfile(mpath):
            try:
                with open(mpath, "r", encoding="utf-8", errors="replace") as fh:
                    meta = json.load(fh) or {}
            except (OSError, ValueError):
                meta = {}
        meta.setdefault("code", code)
        meta.setdefault("url", "https://www.instagram.com/p/%s/" % code)
        meta["path"] = srt
        out.append({"code": code, "srt": raw, "meta": meta})
    return out

def prep_cues(raw):
    """(cues, text) for one .srt — parsed once, shared by all keywords."""
    return parse_srt_cues(raw), strip_srt(raw)

def describe_http_error(e):
    """One-line, actionable classification of a network failure."""
    msg = str(e)
    body = msg.split("::", 1)[1] if "::" in msg else ""
    head = msg.split("::", 1)[0].strip()
    low = (head + " " + body).lower()
    if "feedback_required" in low:
        return "%s [feedback_required: cookie is dead or the account is rate-limited" \
               " -- refresh the cookie from the browser, or wait a few hours]" % head
    if "http 429" in low:
        return "%s [rate limited: wait, then lower --max-pages / space runs out]" % head
    if "http 401" in low or "http 403" in low:
        return "%s [cookie expired or rejected -- refresh sessionid/csrftoken]" % head
    if "::" in msg:
        return "%s (server returned an error page)" % head
    return head[:300]

# ---------------------------------------------------------------------------
# PIPELINE — one run (flag mode or one interactive round); never returns early
# ---------------------------------------------------------------------------
def run_pipeline(cfg):
    """Scrape or re-match, then print the summary. Returns the stats dict.

    cfg keys: account, keywords, out, cache_dir, max_pages, limit_videos,
    min_duration_sec, from_cache, refresh.
    """
    keywords = cfg["keywords"]
    outdir, cache_dir = cfg["out"], cfg["cache_dir"]
    os.makedirs(outdir, exist_ok=True)
    started = time.time()
    stats = {"posts": 0, "videos": 0, "inspected": 0, "live": 0, "kept": 0,
             "reel_skipped": 0, "short_skipped": 0, "no_caption_track": 0,
             "errors": 0, "cache_hits": 0, "cache_size": 0}
    rows = []

    work = []          # [(node_or_None, raw, item, duration, locale, caption)]
    if cfg["from_cache"]:
        entries = cache_load(cache_dir)
        stats["cache_size"] = len(entries)
        print("[CACHE] %s: %d cached transcript(s) -- no Instagram request is made"
              % (os.path.abspath(cache_dir), len(entries)))
        for ent in entries:
            meta = ent["meta"]
            work.append((meta, ent["srt"], None, meta.get("duration_seconds"),
                         meta.get("locale"), meta.get("caption") or ""))
    else:
        print("\n[STEP 1] enumerating posts (max-pages=%s)"
              % (cfg["max_pages"] or "all"))
        posts = list(enumerate_posts(cfg["account"], cfg["max_pages"]))
        videos = [p for p in posts if p.get("media_type") == 2]
        stats["posts"], stats["videos"] = len(posts), len(videos)
        print("  total posts: %d, video posts: %d" % (len(posts), len(videos)))

        print("\n[STEP 2-6] probing videos (cache=%s%s)"
              % (os.path.abspath(cache_dir), ", refresh=on" if cfg["refresh"] else ""))
        # the raw .srt is cached for EVERY live archive, matched or not, so a
        # later --from-cache run with new keywords needs no network at all
        for node in videos:
            if cfg["limit_videos"] and stats["inspected"] >= cfg["limit_videos"]:
                print("  limit-videos reached (%d), stopping" % cfg["limit_videos"])
                break
            stats["inspected"] += 1
            code, pk = node["code"], str(node.get("pk"))
            mpd_dur = page_duration(node)

            if mpd_dur is not None and mpd_dur < cfg["min_duration_sec"]:
                stats["short_skipped"] += 1
                print("  %s: SKIP reel (dash duration %.1fs < %.0fs)"
                      % (code, mpd_dur, cfg["min_duration_sec"]))
                continue

            cached = None if cfg["refresh"] else cache_path(cache_dir, code)
            if cached and os.path.isfile(cached):
                stats["cache_hits"] += 1
                print("  %s: cache hit -- reusing %s" % (code, cached))
                try:
                    with open(cached, "rb") as fh:
                        raw = fh.read()
                except OSError as e:
                    print("  %s: ERROR cache read: %s" % (code, describe_http_error(e)))
                    stats["errors"] += 1
                    continue
                mpath = os.path.join(cache_dir, "%s.json" % code)
                meta = {}
                if os.path.isfile(mpath):
                    try:
                        with open(mpath, "r", encoding="utf-8", errors="replace") as fh:
                            meta = json.load(fh) or {}
                    except (OSError, ValueError):
                        meta = {}
                work.append((node, raw, None, meta.get("duration_seconds") or mpd_dur,
                             meta.get("locale"),
                             meta.get("caption")
                             or ((node.get("caption") or {}).get("text") or "")))
                continue

            time.sleep(SLEEP_ITEM)
            try:
                item = media_info(pk)
            except Exception as e:
                stats["errors"] += 1
                print("  %s: ERROR media-info: %s" % (code, describe_http_error(e)))
                continue
            if not item:
                stats["errors"] += 1
                print("  %s: ERROR empty media-info" % code)
                continue

            if not item.get("is_post_live_clips_media"):
                stats["reel_skipped"] += 1
                print("  %s: SKIP normal reel (is_post_live_clips_media=false, %.1fs)"
                      % (code, item.get("video_duration") or mpd_dur or 0.0))
                continue

            stats["live"] += 1
            try:
                uri, locale = resolve_subtitle(item, pk)
            except Exception as e:
                stats["errors"] += 1
                print("  %s: ERROR subtitle lookup: %s" % (code, describe_http_error(e)))
                continue
            if not locale:
                stats["no_caption_track"] += 1
                print("  %s: SKIP live archive, no video_subtitles_locale (no caption track)"
                      % code)
                continue
            if not uri:
                stats["no_caption_track"] += 1
                print("  %s: SKIP live archive, locale=%s but no subtitle track" % (code, locale))
                continue

            duration = item.get("video_duration") or mpd_dur or 0.0
            print("  %s: LIVE \u2713, locale=%s, uri found, duration=%.1fs"
                  % (code, locale, duration))

            try:
                raw = download_srt(uri)
            except Exception as e:
                stats["errors"] += 1
                print("  %s: ERROR srt download: %s" % (code, describe_http_error(e)))
                continue
            caption = (node.get("caption") or {}).get("text") or ""
            try:
                cache_save(cache_dir, code, raw, node, item, duration, locale, caption)
            except OSError as e:
                print("  %s: WARN could not write cache: %s" % (code, e))
            work.append((node, raw, item, duration, locale, caption))

    total = len(work)
    print("\n[MATCH] %d transcript(s) against %s" % (total, keywords))
    if not total:
        print("  nothing to match (empty cache or no caption tracks found)")

    for i, (src, raw, item, duration, locale, caption) in enumerate(work, 1):
        code = src["code"] if isinstance(src, dict) else src["code"]
        try:
            cues, text = prep_cues(raw)
            matches = match_keywords(text, keywords)
        except Exception as e:
            stats["errors"] += 1
            print("  %s: ERROR parse/match: %s" % (code, e))
            continue
        if not matches:
            print("  [%d/%d] %s: no keyword match (%.1fk chars of transcript)"
                  % (i, total, code, len(text) / 1000.0))
            # a scraped archive with no hit is STILL cached, so a later
            # --from-cache run with other keywords needs no re-download
            if not cfg["from_cache"]:
                try:
                    cache_save(cache_dir, code, raw, src, item, duration, locale, caption)
                except OSError as e:
                    print("  %s: WARN could not write cache: %s" % (code, e))
            continue
        try:
            payload = write_result(outdir, src, item, raw, cues, matches, duration)
            payload["cached"] = bool(cfg["from_cache"])
            with open(os.path.join(outdir, "%s.json" % code), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception as e:
            stats["errors"] += 1
            print("  %s: ERROR writing output: %s" % (code, e))
            continue
        stats["kept"] += 1
        kws = ", ".join("%s(%s)x%d" % (m["keyword"], m["matched"], m["count"]) for m in matches)
        n_ctx = sum(len(v) for v in payload["contexts"].values())
        print("  [%d/%d] %s: KEPT \u2014 %s | contexts=%d" % (i, total, code, kws, n_ctx))
        rows.append((code, duration or 0.0, kws, n_ctx))

    elapsed = time.time() - started
    print("\n[SUMMARY]")
    if rows:
        w = max(len(r[0]) for r in rows + [("code",)]) + 2
        print("  %-*s | %10s | %-40s | %s"
              % (w, "code", "duration", "matched keywords", "contexts"))
        print("  " + "-" * (w + 70))
        for code, dur, kws, n_ctx in rows:
            print("  %-*s | %9.0fs | %-40s | %d" % (w, code, dur, kws[:40], n_ctx))
    else:
        print("  no live archive matched any keyword")

    print("\n  mode=%s posts=%d videos=%d inspected=%d live_archives=%d kept=%d"
          % ("cache" if cfg["from_cache"] else "scrape", stats["posts"], stats["videos"],
             stats["inspected"], stats["live"], stats["kept"]))
    print("  reel_skipped=%d short_skipped=%d no_caption_track=%d errors=%d"
          " cache_hits=%d cache_size=%d"
          % (stats["reel_skipped"], stats["short_skipped"], stats["no_caption_track"],
             stats["errors"], stats["cache_hits"], stats["cache_size"]))
    print("  elapsed %.1fs -> output in %s" % (elapsed, os.path.abspath(outdir)))
    return stats

# ---------------------------------------------------------------------------
# INTERACTIVE MODE
# ---------------------------------------------------------------------------
class StdinClosed(Exception):
    """Raised when stdin is exhausted (piped input ran out) or EOF is hit."""

def ask(prompt, default=None):
    """input() wrapper: Enter accepts the default, EOF aborts the flow.

    A piped stdin that runs dry MUST NOT spin: EOFError is normalised into
    StdinClosed and handled once, at the top of interactive()/main().
    """
    suffix = " [%s]" % default if default not in (None, "") else ""
    while True:
        try:
            raw = input("%s%s: " % (prompt, suffix)).strip()
        except EOFError:
            raise StdinClosed()
        if raw:
            return raw
        if default is not None:
            return default
        print("  cannot be empty -- try again")

def ask_yes(prompt, default=False):
    while True:
        try:
            raw = input("%s [%s]: " % (prompt, "Y/n" if default else "y/N")).strip().lower()
        except EOFError:
            raise StdinClosed()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("  please answer y or n")

def ask_int(prompt, default):
    while True:
        raw = ask(prompt, _fmt_num(default))
        try:
            value = int(raw)
        except (TypeError, ValueError):
            print("  not a number -- try again")
            continue
        if value < 0:
            print("  must be >= 0 (0 = unlimited)")
            continue
        return value

def ask_float(prompt, default):
    while True:
        raw = ask(prompt, _fmt_num(default))
        try:
            return float(raw)
        except (TypeError, ValueError):
            print("  not a number -- try again")

def _fmt_num(value):
    """1200.0 -> '1200', 1200.5 -> '1200.5' (defaults stay typeable as shown)."""
    return ("%g" % value) if isinstance(value, float) else str(value)

def parse_keywords(raw):
    return [k.strip() for k in (raw or "").split(",") if k.strip()]

def interactive(cfg_defaults):
    """Step-by-step prompt flow; loops for extra keyword searches over the cache.

    Ctrl-C (KeyboardInterrupt) and a stdin that runs dry are both normalised to
    a clean `return 130` / `return 0` here, so neither spins nor leaves a
    traceback, whichever caller runs this.
    """
    try:
        return _interactive(cfg_defaults)
    except KeyboardInterrupt:
        print("\ninterrupted -- nothing was run", file=sys.stderr)
        return 130
    except StdinClosed:
        print("\nstdin closed -- nothing was run", file=sys.stderr)
        return 0

def _interactive(cfg_defaults):
    print("=" * 64)
    print("Instagram LIVE-ARCHIVE transcript scraper -- interactive mode")
    print("Enter accepts the [default]. Ctrl-C aborts at any time.")
    print("=" * 64)

    account = ask("Instagram username (leading @ is stripped)")
    account = account.lstrip("@") if account else account
    while not account:
        print("  username cannot be empty")
        account = ask("Instagram username (leading @ is stripped)")
        account = account.lstrip("@") if account else account

    cookie, _ = resolve_cookie(allow_prompt=True)
    if not cookie:
        cookie_help()
        if not ask_yes("Paste a cookie string now?", default=False):
            print("no cookie -> cannot continue", file=sys.stderr)
            return 2
        try:
            pasted = input("cookie (paste, then Enter): ").strip()
        except EOFError:
            print()
            pasted = ""
        if not pasted:
            print("no cookie -> cannot continue", file=sys.stderr)
            return 2
        _COOKIE = pasted
        print("cookie: accepted from prompt (%d names, value not shown)" % pasted.count("="))
        if ask_yes("Write it to cookies.txt? (plaintext account credential!)", default=False):
            target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")
            try:
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(pasted + "\n")
                print("cookie: written to %s -- it is a credential, keep it gitignored and"
                      " never commit it" % target)
            except OSError as e:
                print("cookie: could not write %s: %s" % (target, e))

    cfg = dict(cfg_defaults)
    cfg["account"] = account
    first = True
    while True:
        print("\n--- %s ---" % ("search" if first else "search again"))
        print("keywords: comma-separated. Matching is SUBSTRING inside a word, so")
        print("`cekuk,ceguk` also finds `cegukan` / `nyeguk` -- add a shorter stem")
        print("to catch more forms. Keep matching semantics in mind: `mas` also")
        print("matches `emas`.")
        raw_kw = ask("keywords (comma-separated)")
        keywords = parse_keywords(raw_kw)
        while not keywords:
            print("  need at least one keyword")
            keywords = parse_keywords(ask("keywords (comma-separated)"))
        cfg["keywords"] = keywords

        if first:
            cfg["out"] = ask("output dir", cfg_defaults["out"]) or cfg_defaults["out"]
            cfg["max_pages"] = ask_int(
                "max GraphQL pages to walk (0 = ALL PAGES until has_next_page is false)",
                cfg_defaults["max_pages"])
            cfg["min_duration_sec"] = ask_float(
                "min duration seconds (shorter videos are skipped)",
                cfg_defaults["min_duration_sec"])
            cached = cache_load(cfg["cache_dir"])
            mode = "all scraped posts"
            if cached:
                choice = ask("search mode: c=re-use the %d cached transcript(s) in %s,"
                             " s=scrape Instagram, r=re-download everything"
                             " (ignores cache)" % (len(cached), os.path.abspath(cfg["cache_dir"])),
                             "c")
                if choice.lower().startswith("c"):
                    mode, cfg["from_cache"], cfg["refresh"] = "cached transcripts only", True, False
                elif choice.lower().startswith("r"):
                    mode, cfg["from_cache"], cfg["refresh"] = "full re-download", False, True
                else:
                    mode, cfg["from_cache"], cfg["refresh"] = "full scrape", False, False
                    cfg["cache_dir"] = ask("cache dir (raw .srt kept here)",
                                           cfg_defaults["cache_dir"]) or cfg_defaults["cache_dir"]
            else:
                print("  no cache at %s yet -- first run will scrape Instagram"
                      % os.path.abspath(cfg["cache_dir"]))
                cfg["cache_dir"] = ask("cache dir (raw .srt kept here)",
                                       cfg_defaults["cache_dir"]) or cfg_defaults["cache_dir"]
                cfg["from_cache"], cfg["refresh"] = False, False
        else:
            cfg["from_cache"], cfg["refresh"] = True, False
            mode = "cached transcripts only (no Instagram request)"

        print("\n" + "-" * 64)
        print("  account     : %s" % cfg["account"])
        print("  keywords    : %s" % ", ".join(cfg["keywords"]))
        print("  out dir     : %s" % os.path.abspath(cfg["out"]))
        print("  cache dir   : %s" % os.path.abspath(cfg["cache_dir"]))
        print("  source      : %s" % mode)
        if not cfg["from_cache"]:
            print("  max pages   : %s" % (cfg["max_pages"] or "ALL"))
            print("  min duration: %gs" % cfg["min_duration_sec"])
        print("-" * 64)
        if not ask_yes("run this?", default=True):
            print("aborted -- nothing was run")
            if first:
                return 0
            if not ask_yes("search again?", default=False):
                return 0
            continue

        run_pipeline(cfg)
        first = False
        if not ask_yes("\nsearch AGAIN with different keywords (re-uses the local cache,"
                       " no re-download)?", default=False):
            return 0

def main():
    global _COOKIE
    ap = argparse.ArgumentParser(
        description="Scrape Instagram LIVE-ARCHIVE transcripts and fuzzy-match keywords."
                    " Run with no arguments for the interactive prompt.")
    ap.add_argument("--account", help="public IG username (no @)")
    ap.add_argument("--keywords", help="comma-separated keywords")
    ap.add_argument("--out", default="./out", help="output dir (default ./out)")
    ap.add_argument("--cache-dir", default="./cache",
                    help="raw .srt cache dir, reused by --from-cache (default ./cache)")
    ap.add_argument("--max-pages", type=int, default=0,
                    help="max GraphQL pages of 24 posts to walk."
                         " 0 = all pages until has_next_page is false (default 0)")
    ap.add_argument("--limit-videos", type=int, default=0,
                    help="max videos to inspect, 0 = all (default 0)")
    ap.add_argument("--min-duration-sec", type=float, default=1200.0,
                    help="skip videos shorter than this from the DASH manifest (default 1200)")
    ap.add_argument("--cookie", default=None, help="session cookie string (overrides env/file)")
    ap.add_argument("-i", "--interactive", action="store_true",
                    help="force the interactive prompt even with flags")
    ap.add_argument("--from-cache", action="store_true",
                    help="match the cached .srt files only; never touch Instagram")
    ap.add_argument("--refresh", action="store_true",
                    help="ignore the cache and re-download every subtitle")
    args = ap.parse_args()

    _COOKIE = args.cookie or None
    defaults = {
        "account": None,
        "keywords": [],
        "out": args.out,
        "cache_dir": args.cache_dir,
        "max_pages": args.max_pages,
        "limit_videos": args.limit_videos,
        "min_duration_sec": args.min_duration_sec,
        "from_cache": args.from_cache,
        "refresh": args.refresh,
    }
    if args.interactive or (args.account is None and args.keywords is None):
        try:
            return interactive(defaults)
        except StdinClosed:
            print("\nstdin closed -- nothing was run", file=sys.stderr)
            return 0

    if not args.account:
        ap.error("--account is required (or run with no arguments for interactive mode)")
    keywords = parse_keywords(args.keywords)
    if not keywords:
        ap.error("--keywords is empty")

    cookie, _ = resolve_cookie()
    if not cookie:
        if args.from_cache:
            # --from-cache never touches Instagram, so a cookie is optional
            print("cookie: none -- not needed for --from-cache (cached .srt only)")
        else:
            cookie_help()
            return 2

    defaults["account"] = args.account.lstrip("@")
    defaults["keywords"] = keywords
    run_pipeline(defaults)
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
    except StdinClosed:
        print("\nstdin closed -- nothing was run", file=sys.stderr)
        sys.exit(0)
    except Exception as e:
        msg = str(e)
        if "::" in msg:          # HTTP error bodies can carry a whole HTML page
            msg = msg.split("::", 1)[0].strip() + " (server returned an error page)"
        print("error: %s" % msg.strip()[:400], file=sys.stderr)
        sys.exit(1)
