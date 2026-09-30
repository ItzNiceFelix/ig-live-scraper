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
import random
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

# The names a full Instagram browser cookie carries. ONLY `csrftoken` is ever
# parsed by this script (csrf_token() below); the rest ride along verbatim in
# the raw `Cookie` header, and the SERVER is what enforces them. This tuple
# exists purely so the CLI can say WHICH name is missing instead of only how
# many pairs arrived -- names and PRESENCE only, never a value.
# `REQUIRED_COOKIE_NAMES` is the pair the GraphQL endpoint has been observed to
# reject a request for: no `csrftoken` -> no X-CSRFToken -> 403 (see csrf_token).
COOKIE_NAMES = ("sessionid", "csrftoken", "ds_user_id", "mid", "rur", "ig_did")
REQUIRED_COOKIE_NAMES = ("sessionid", "csrftoken")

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
SLEEP_PAGE = 1.5      # fallback delay between GraphQL pages (see DELAY_MIN/MAX)
SLEEP_ITEM = 1.2      # fallback delay between media-info calls (see DELAY_MIN/MAX)
DELAY_MIN = 2.0       # default --delay-min: the probe pace that avoids throttling
DELAY_MAX = 5.0       # default --delay-max
MAX_RETRY = 3

# keyword_match.py lives next to this script
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keyword_match import match_keywords, chunk_context  # noqa: E402
import ui as ui_mod  # noqa: E402

# The one UI object every function talks to. `main()`/`interactive()` replace it
# once the flags are parsed; the default keeps library use (import + call)
# completely silent on the terminal front and never raises.
UI = ui_mod.UI(stream=sys.stdout, color="auto", plain=True, verbose=1, is_tty=False)

# stdout is a TTY: the live bars only make sense there
_console_tty = sys.stdout.isatty() if hasattr(sys.stdout, "isatty") else False


def console_ui():
    """The UI object printed to (may be stdout or the tty twin of a pipe)."""
    return UI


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
                UI.skip("429 rate-limited, backoff %ds (try %d/%d)"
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

def cookie_report(cookie):
    """[(name, present)] for every name in COOKIE_NAMES -- NEVER a value.

    A name whose value is an empty string counts as absent (that is how a
    hand-edited `rur=` line reads). Names outside COOKIE_NAMES are ignored here;
    they still travel in the raw header, they are just not part of the report.
    """
    return [(name, _cookie_value(cookie, name) is not None) for name in COOKIE_NAMES]

def cookie_summary(cookie):
    """One-line, name-only verdict: which names arrived and which are missing.

    Never returns any part of a value -- only names, presence and the pair
    count, which is all a human needs to spot the `csrftoken` they forgot.
    """
    report = cookie_report(cookie)
    have = [n for n, ok in report if ok]
    missing = [n for n, ok in report if not ok]
    text = "%d/%d names (%s)" % (len(have), len(COOKIE_NAMES), ", ".join(have) or "none")
    if missing:
        text += " -- MISSING: %s" % ", ".join(missing)
    return text

def cookie_warnings(cookie):
    """Name-only warnings for a cookie that cannot work; [] when it looks usable.

    `sessionid` and `csrftoken` are the two the server enforces (only the
    latter is parsed here -- see COOKIE_NAMES). Reporting them BEFORE the first
    request turns a mystery `403` into a one-line fix.
    """
    report = dict(cookie_report(cookie))
    missing = [n for n in REQUIRED_COOKIE_NAMES if not report.get(n)]
    if not missing:
        return []
    return ["cookie: MISSING %s -- Instagram will answer 403; an absent"
            " csrftoken also leaves X-CSRFToken empty."
            % ", ".join(missing)]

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
    for lineno, line in enumerate(text.splitlines(), 1):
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
            # once ONE 7-field line has been seen the file is Netscape, so a
            # short line is a hand-edit (spaces instead of tabs is the common
            # one) and is dropped below. Say so by LINE NUMBER: silently losing
            # a cookie row is how a "loaded" cookie turns into a 403.
            UI.warn("%s:%d: not a Netscape row (found %d tab-separated field(s),"
                    " need 7) -- line SKIPPED; a Netscape row is"
                    " `domain\\tflag\\tpath\\tsecure\\texpiry\\tname\\tvalue`"
                    % (path, lineno, len(fields)))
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
# query/variables echo back the `username` we sent plus a code 4630001 and a
# human description such as "User lookup returned null".
_USER_NOT_FOUND_CODES = (4630001, 1554018, 100, 0)
_USER_NOT_FOUND_RE = re.compile(
    r"user\s+(not\s+found|lookup\s+returned\s+null|does\s+not\s+exist)"
    r"|userlookup|account\s+(not\s+found|does\s+not\s+exist)", re.I)


class AccountNotFound(Exception):
    """The GraphQL walk returned nothing because `username` does not exist."""


def _page_error_text(page):
    """Compact text of every `errors` entry a GraphQL page carried."""
    parts = []
    for err in (page.get("errors") or []):
        if isinstance(err, dict):
            parts.append("%s %s %s" % (err.get("code") or "", err.get("message") or "",
                                       err.get("description") or ""))
        else:
            parts.append(str(err))
    return " ".join(parts).strip()


def page_user_missing(page):
    """True when this GraphQL page says the account itself does not exist.

    Distinct from a rate-limit / dead-cookie failure (raised as RuntimeError by
    `_http`): here the request SUCCEEDED and Instagram answered "no such user",
    which is a user error and must not be reported as an empty successful run.
    """
    for err in (page.get("errors") or []):
        if not isinstance(err, dict):
            continue
        path = [str(p) for p in (err.get("path") or [])]
        desc = str(err.get("description") or "")
        msg = str(err.get("message") or "")
        if "user_timeline" in " ".join(path).lower():
            return True
        if err.get("code") in _USER_NOT_FOUND_CODES and (
                _USER_NOT_FOUND_RE.search(desc) or _USER_NOT_FOUND_RE.search(msg)):
            return True
    text = _page_error_text(page)
    return bool(text and _USER_NOT_FOUND_RE.search(text))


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


def enumerate_posts(username, max_pages, on_page=None, page_pace=(0.0, 0.0)):
    """Yield every post node, walking the cursor until has_next_page is false.

    `max_pages` <= 0 means UNBOUNDED: walk all pages (that is the default now,
    because live archives are buried deep in the timeline). The loop always
    terminates on `has_next_page` false, on empty edges, or when the cursor
    stops advancing -- an explicit cap is still honoured when max_pages > 0.

    `on_page(page, fresh_count, running_total, has_next)` drives the UI spinner:
    the total number of pages is unknown while walking, so the caller stays in
    its indeterminate phase.

    `page_pace` is the (min, max) delay between pages; `(0, 0)` never sleeps.
    """
    after = None
    seen = set()
    total = 0
    page = 0
    while True:
        if max_pages > 0 and page >= max_pages:
            UI.skip("page cap reached (--max-pages %d)" % max_pages)
            break
        page += 1
        data = fetch_posts_page(username, after)
        if data.get("errors"):
            UI.debug("GraphQL errors: %s" % json.dumps(data["errors"])[:200])
        if page_user_missing(data):
            raise AccountNotFound(_page_error_text(data))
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
        has_next = bool(pi.get("has_next_page"))
        if on_page:
            on_page(page, len(fresh), total, has_next)
        for node in fresh:
            yield node
        if not has_next or not edges:
            break
        cursor = pi.get("end_cursor")
        if not cursor or cursor == after:
            break
        after = cursor
        pace(*page_pace)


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


def resolve_subtitle(item, pk, lo=0.0, hi=0.0):
    """Return (srt_url, locale). Two-pass: read locale, then re-request with it.

    `lo`/`hi` are the probe delay budget; passing the cfg dict is accepted so
    callers can hand over the run config unchanged.
    """
    if isinstance(lo, dict):
        lo, hi = resolve_delay(lo)
    locale = item.get("video_subtitles_locale")
    if not locale:
        return None, None
    uri = item.get("video_subtitles_uri")
    if not uri:
        pace(lo / 2.0, hi / 2.0)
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
# THROTTLE detection + pacing + probe/resume markers
# ---------------------------------------------------------------------------
def is_throttle_error(e):
    """True when `e` is Instagram refusing to serve mobile media-info at all.

    `feedback_required` ("Coba Lagi Nanti" / `is_spam:true`) and a bare 429 are
    the account/session throttle: retrying the NEXT video is what turns a soft
    limit into a long one, so the probe loop stops on the first one.  Same
    message shape `describe_http_error()` classifies -- its wording is not
    touched here.
    """
    low = str(e).lower()
    if "http 429" in low:
        return True
    return "feedback_required" in low or ('"is_spam"' in low and "400" in low)

def resolve_delay(cfg):
    """(min, max) probe delay in seconds; `(0, 0)` disables sleeping entirely."""
    lo = cfg.get("delay_min")
    hi = cfg.get("delay_max")
    lo = SLEEP_ITEM if lo is None else float(lo)
    hi = SLEEP_ITEM if hi is None else float(hi)
    if lo > hi:
        lo, hi = hi, lo
    return max(0.0, lo), max(0.0, hi)

def pace(lo, hi):
    """Sleep `random.uniform(lo, hi)`; a (0, 0) budget never sleeps at all."""
    if lo <= 0 and hi <= 0:
        return 0.0
    wait = random.uniform(lo, hi)
    time.sleep(wait)
    return wait

def probe_path(cache_dir, code):
    """Negative-cache file: the probe VERDICT for `code` (never the .srt)."""
    return os.path.join(cache_dir, "%s.probe.json" % code)

def neg_lookup(cache_dir, code):
    """Cached probe verdict for `code`, or None when it was never probed."""
    path = probe_path(cache_dir, code)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            meta = json.load(fh) or {}
    except (OSError, ValueError):
        return None
    return meta if meta.get("verdict") else None

def neg_save(cache_dir, code, item, verdict, pk=None, duration=None):
    """Persist one probe verdict so a later run never re-probes the same pk.

    Records the live gate, the locale (absence = no caption track), the
    duration and the final verdict (`reel-short` / `normal-reel` /
    `live-nocaption` / `kept-with-transcript`).
    """
    item = item or {}
    meta = {
        "code": code,
        "pk": str(pk or item.get("pk") or item.get("id") or ""),
        "verdict": verdict,
        "is_post_live_clips_media": bool(item.get("is_post_live_clips_media")),
        "video_subtitles_locale": item.get("video_subtitles_locale"),
        "duration": round(duration, 3) if duration else None,
        "verdict_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(probe_path(cache_dir, code), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
    except OSError as e:
        UI.warn("%s: WARN could not write probe cache: %s" % (code, e))
    return meta

def progress_path(cache_dir, account):
    """Resume checkpoint for one account's walk."""
    return os.path.join(cache_dir, "%s.progress.json" % account)

def progress_load(cache_dir, account):
    """Checkpoint dict for `account`, or None when there is no usable one."""
    path = progress_path(cache_dir, account)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh) or {}
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("stats"), dict):
        return None
    return data

def progress_save(cache_dir, account, cursor, done_index, last_index, stats,
                  synth_posts=0):
    """Checkpoint the walk: page cursor, last completed video index, counters."""
    data = {
        "account": account,
        "pages_walked": cursor.get("pages", 0),
        "walked_all": bool(cursor.get("walked_all")),
        "max_pages": cursor.get("max_pages"),
        "posts": len(cursor.get("posts") or []),
        "videos": cursor.get("videos", 0),
        "synth_posts": synth_posts,
        "done_index": done_index,
        "last_index": last_index,
        "stats": {k: v for k, v in stats.items() if isinstance(v, (int, float))},
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(progress_path(cache_dir, account), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError as e:
        UI.warn("WARN could not write resume checkpoint: %s" % e)
    return data

def progress_clear(cache_dir, account):
    try:
        os.remove(progress_path(cache_dir, account))
    except OSError:
        pass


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
                UI.warn("cookie: %s" % e)
                continue
            if cookie:
                source = "%s (cookie file)" % os.path.abspath(path)
                break
    if cookie:
        # never echo the value itself, only where it came from and WHICH names arrived
        UI.ok("cookie: loaded from %s -- %s" % (source, cookie_summary(cookie)))
        for warning in cookie_warnings(cookie):
            UI.warn(warning)
        _COOKIE = cookie          # so get_cookie()/web_headers/mobile_headers see it
        return cookie, source
    return None, None

def cookie_help():
    for text in (
        "cookie: NONE found.",
        "  Provide one of these (a sessionid is a full-account credential,"
        " never commit it):",
        "    * --cookie \"sessionid=...; csrftoken=...; ds_user_id=...;"
        " mid=...; rur=...; ig_did=...\"",
        "    * set the IG_COOKIE environment variable",
        "    * create cookies.txt next to this script (Netscape/yt-dlp format,"
        " or one raw cookie line)",
        "  Grab the values from your browser's DevTools on instagram.com"
        " (Application -> Cookies).",
        "  Instagram's file has 6 names: %s." % ", ".join(COOKIE_NAMES),
        "  The server enforces %s; the other four ride along." % ", ".join(REQUIRED_COOKIE_NAMES),
        "  Copying a value by hand? In a yt-dlp / Netscape file a value may be"
        " wrapped in double quotes and contain \\054 escapes -- copy it WHOLE,"
        " quotes and backslashes included, or the session breaks.",
    ):
        print(text, file=sys.stderr)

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
        meta = cache_meta(cache_dir, code)
        meta.setdefault("code", code)
        meta.setdefault("url", "https://www.instagram.com/p/%s/" % code)
        meta["path"] = srt
        out.append({"code": code, "srt": raw, "meta": meta})
    return out

def cache_meta(cache_dir, code):
    """Sidecar meta for one cached transcript; {} when absent or malformed.

    The `.srt` alone is a valid cache entry (the metadata is optional), so a
    missing or unreadable sidecar must NEVER drop the entry.
    """
    mpath = os.path.join(cache_dir, "%s.json" % code)
    if not os.path.isfile(mpath):
        return {}
    try:
        with open(mpath, "r", encoding="utf-8", errors="replace") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}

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
        # Instagram's "Coba Lagi Nanti" / "Try Again Later" spam throttle. The
        # session is usually still VALID (web endpoints keep answering 200),
        # it is the mobile media-info endpoint that is limited -- so name the
        # throttle first and cookie death only as the fallback.
        return "%s [feedback_required: Instagram-side throttling/rate limit" \
               " (\"Coba Lagi Nanti\") -- wait a few hours, space the runs out;" \
               " only if it persists is the cookie dead]" % head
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
    min_duration_sec, from_cache, refresh, feed.

    Raises `AccountNotFound` when Instagram answers "User lookup returned null"
    -- the caller turns that into a non-zero exit, never an empty success.

    Every line goes through the module-level `UI`, so the whole run renders
    identically in a TTY (live single-line bar) and in a pipe/log (one line per
    event) -- see `ui.py`.
    """
    keywords = cfg["keywords"]
    outdir, cache_dir = cfg["out"], cfg["cache_dir"]
    os.makedirs(outdir, exist_ok=True)
    started = time.time()
    stats = {"posts": 0, "videos": 0, "inspected": 0, "live": 0, "kept": 0,
             "reel_skipped": 0, "short_skipped": 0, "no_caption_track": 0,
             "cached_skip": 0, "errors": 0, "cache_hits": 0, "cache_size": 0,
             "transcripts": 0, "matches": 0, "feed_lines": 0,
             "throttled": False, "throttle_at": 0}
    rows, work = [], []   # rows: kept table; work: (src, raw, item, dur, locale, caption)
    feed = cfg.get("feed", 3)      # inline hits printed per kept archive
    probe_lo, probe_hi = resolve_delay(cfg)
    page_lo, page_hi = probe_lo / 2.0, probe_hi
    # resume checkpoint: same account + same page cap, and not a forced restart
    resume = None
    if cfg.get("resume", True) and not cfg["from_cache"]:
        chk = progress_load(cache_dir, cfg["account"])
        if chk and (chk.get("max_pages") == cfg["max_pages"]
                    or chk.get("walked_all")):
            if 0 <= chk.get("done_index", -1) < chk.get("videos", 0):
                resume = chk
                # only the WALK counters carry over: the checkpoint's kept/
                # matches/cache_* describe the interrupted run, and restoring
                # them would overwrite this run's own (a stale cache_hits also
                # corrupts the `judged` blocked-check below)
                for key in ("inspected", "live", "reel_skipped", "short_skipped",
                            "no_caption_track", "cached_skip", "errors",
                            "throttled", "throttle_at"):
                    value = chk["stats"].get(key)
                    if isinstance(value, (int, float)):
                        stats[key] = value
                UI.ok("RESUMING %s: %d/%d video(s) already done -- continuing from"
                      " video %d (checkpoint %s)"
                      % (cfg["account"], chk["done_index"], chk["videos"],
                         chk["done_index"] + 1, chk.get("updated_at")))
            elif chk.get("walked_all"):
                UI.ok("RESUMING %s: the previous walk finished but was cut short --"
                      " re-walking it to rebuild the video list; every probe is a"
                      " cache hit and no media-info request is made" % cfg["account"])
                cfg["max_pages"] = 0

    UI.step("[cache] %s" % os.path.abspath(cache_dir),
            "%d transcript file(s) on disk" % _count_srts(cache_dir))
    if cfg["from_cache"]:
        entries = cache_load(cache_dir)
        stats["cache_size"] = len(entries)
        UI.ok("using %d cached transcript(s) -- no Instagram request is made"
              % len(entries))
        for ent in entries:
            meta = ent["meta"]
            work.append((meta, ent["srt"], None, meta.get("duration_seconds"),
                         meta.get("locale"), meta.get("caption") or ""))
    else:
        cursor = {"pages": 0, "walked_all": False, "max_pages": cfg["max_pages"],
                  "posts": [], "videos": 0}
        UI.step("[1/6] enumerating %s" % cfg["account"],
                "max-pages=%s" % (cfg["max_pages"] or "ALL"))

        def on_page(page, fresh, total, has_next):
            """Indeterminate phase: page count is unknown until has_next is false."""
            stats["posts"] = total
            cursor["pages"] = page
            UI.debug("page %d: %d post(s), running total %d, has_next=%s"
                     % (page, fresh, total, has_next))
            UI.tick("walking page %d\u2026 posts: %d" % (page + 1, total), 1, 0)

        video_count = [0]

        def count_videos():
            """Tee the generator so the post count is known once enumeration ends."""
            for node in enumerate_posts(cfg["account"], cfg["max_pages"], on_page,
                                        (page_lo, page_hi)):
                if node.get("media_type") == 2:
                    video_count[0] += 1
                yield node

        UI.start("walking pages\u2026 (total posts unknown)")
        try:
            posts = list(count_videos())
        except AccountNotFound:
            UI.stop()
            raise
        UI.stop()
        if not posts:
            # zero posts + no explicit GraphQL error still means "nothing to do",
            # but never claim keyword misses for an account we never read
            UI.fail("account '%s' returned 0 posts -- check the username (public"
                    " account?)" % cfg["account"])
            raise AccountNotFound("0 posts")
        UI.ok("enumerated %d post(s), %d video post(s)" % (len(posts), video_count[0]))
        videos = [p for p in posts if p.get("media_type") == 2]
        stats["posts"], stats["videos"] = len(posts), len(videos)
        cursor["posts"] = [p.get("code") for p in posts]
        cursor["videos"] = len(videos)
        # `has_next_page` false, or the page cap was reached with pages left over
        cursor["walked_all"] = (video_count[0] >= 0 and len(posts) > 0
                                and (cfg["max_pages"] <= 0
                                     or cursor["pages"] < cfg["max_pages"]))

        UI.step("[2-6/6] probing %d video post(s)" % len(videos),
                "cache=%s%s%s" % (os.path.abspath(cache_dir),
                                  ", refresh=on" if cfg["refresh"] else "",
                                  ", delay=%.1f-%.1fs" % (probe_lo, probe_hi)
                                  if (probe_lo or probe_hi) else ", delay=off"))
        # the raw .srt is cached for EVERY live archive, matched or not, so a
        # later --from-cache run with new keywords needs no network at all
        #
        # this is the long phase (one network round trip per video), so it keeps
        # the bar DETERMINATE from here on: done = inspected, total = videos.
        # The total is fixed while we walk `videos`, so the bar never rewinds.
        UI.tick("probing", 0, len(videos), force=True)
        # a checkpoint can legitimately point PAST this run's enumeration (the
        # walk was capped, or the account shrank since): the resume window then
        # covers only what was re-enumerated, and must never index out of range.
        skip_index = min(resume["done_index"], len(videos)) if resume else 0
        if skip_index:
            UI.ok("resume: skipping the first %d video(s), continuing at %s"
                  % (skip_index, videos[skip_index]["code"]
                     if skip_index < len(videos) else "the end of this walk"))
        if resume and skip_index >= len(videos):
            UI.warn("WARN resume checkpoint is at video %d but this run enumerated"
                    " only %d -- nothing left to probe. Use the same --max-pages as"
                    " the original walk, or --no-resume for a fresh walk."
                    % (resume["done_index"] + 1, len(videos)))
        for index, node in enumerate(videos):
            if index < skip_index:
                # the checkpoint says this video was already judged, but a warm
                # cache may still hold its transcript: skipping it outright would
                # drop a match the cold run found.  Serving it costs no request,
                # so a resumed run matches exactly what the cache contains.
                if not cfg["refresh"]:
                    cached = cache_path(cache_dir, node["code"])
                    if os.path.isfile(cached):
                        try:
                            with open(cached, "rb") as fh:
                                raw = fh.read()
                        except OSError:
                            raw = None
                        if raw is not None:
                            stats["cache_hits"] += 1
                            meta = cache_meta(cache_dir, node["code"])
                            work.append((node, raw, None,
                                         meta.get("duration_seconds")
                                         or page_duration(node),
                                         meta.get("locale"),
                                         meta.get("caption")
                                         or ((node.get("caption") or {}).get("text") or "")))
                continue
            if cfg["limit_videos"] and stats["inspected"] >= cfg["limit_videos"]:
                UI.skip("limit-videos reached (%d), stopping" % cfg["limit_videos"])
                break
            stats["inspected"] += 1
            code, pk = node["code"], str(node.get("pk"))
            mpd_dur = page_duration(node)
            UI.tick("probing %s" % code, 1, len(videos))

            cached = None if cfg["refresh"] else cache_path(cache_dir, code)
            if cached and os.path.isfile(cached):
                stats["cache_hits"] += 1
                UI.ok("%s: cache hit -- reusing %s" % (code, cached))
                try:
                    with open(cached, "rb") as fh:
                        raw = fh.read()
                except OSError as e:
                    UI.fail("%s: ERROR cache read: %s" % (code, describe_http_error(e)))
                    stats["errors"] += 1
                    continue
                meta = cache_meta(cache_dir, code)
                work.append((node, raw, None, meta.get("duration_seconds") or mpd_dur,
                             meta.get("locale"),
                             meta.get("caption")
                             or ((node.get("caption") or {}).get("text") or "")))
                continue

            # negative cache: a pk already judged "no caption track" / "reel" is
            # never probed twice -- the throttle is per-REQUEST, so the only way
            # to survive a long walk is to not repeat probes that end in a skip
            neg = None if cfg["refresh"] else neg_lookup(cache_dir, code)
            if neg:
                stats["cached_skip"] += 1
                verdict = neg.get("verdict")
                if verdict == "normal-reel":
                    stats["reel_skipped"] += 1
                elif verdict == "reel-short":
                    stats["short_skipped"] += 1
                else:
                    stats["no_caption_track"] += 1
                UI.skip("%s: SKIP cached (%s, probed %s) -- no probe sent"
                        % (code, verdict, neg.get("verdict_at") or "earlier"))
                continue

            # The cheap DASH duration pre-filter (manifest only, no request) runs
            # AFTER the probe cache so a `reel-short` verdict is honoured without
            # a probe; when there is NO cached verdict the outcome is identical
            # to filtering first -- a short video is still short-skipped here.
            if mpd_dur is not None and mpd_dur < cfg["min_duration_sec"]:
                stats["short_skipped"] += 1
                neg_save(cache_dir, code, {"pk": pk}, "reel-short", pk, mpd_dur)
                UI.skip("%s: SKIP reel (dash duration %.1fs < %.0fs)"
                        % (code, mpd_dur, cfg["min_duration_sec"]))
                continue

            pace(probe_lo, probe_hi)
            try:
                item = media_info(pk)
            except Exception as e:
                if is_throttle_error(e):
                    stats["errors"] += 1
                    stats["throttled"] = True
                    stats["throttle_at"] = stats["inspected"]
                    UI.fail("%s: ERROR media-info: %s" % (code, describe_http_error(e)))
                    break
                stats["errors"] += 1
                UI.fail("%s: ERROR media-info: %s" % (code, describe_http_error(e)))
                continue
            if not item:
                stats["errors"] += 1
                UI.fail("%s: ERROR empty media-info" % code)
                continue

            if not item.get("is_post_live_clips_media"):
                stats["reel_skipped"] += 1
                neg_save(cache_dir, code, item, "normal-reel", pk,
                         item.get("video_duration") or mpd_dur)
                UI.skip("%s: SKIP normal reel (is_post_live_clips_media=false, %.1fs)"
                        % (code, item.get("video_duration") or mpd_dur or 0.0))
            else:
                stats["live"] += 1
                try:
                    uri, locale = resolve_subtitle(item, pk, probe_lo, probe_hi)
                except Exception as e:
                    if is_throttle_error(e):
                        stats["errors"] += 1
                        stats["throttled"] = True
                        stats["throttle_at"] = stats["inspected"]
                        UI.fail("%s: ERROR subtitle lookup: %s"
                                % (code, describe_http_error(e)))
                        break
                    stats["errors"] += 1
                    UI.fail("%s: ERROR subtitle lookup: %s"
                            % (code, describe_http_error(e)))
                    continue
                if not locale:
                    stats["no_caption_track"] += 1
                    neg_save(cache_dir, code, item, "live-nocaption", pk,
                             item.get("video_duration") or mpd_dur)
                    UI.skip("%s: SKIP live archive, no video_subtitles_locale"
                            " (no caption track)" % code)
                elif not uri:
                    stats["no_caption_track"] += 1
                    neg_save(cache_dir, code, item, "live-nocaption", pk,
                             item.get("video_duration") or mpd_dur)
                    UI.skip("%s: SKIP live archive, locale=%s but no subtitle track"
                            % (code, locale))
                else:
                    duration = item.get("video_duration") or mpd_dur or 0.0
                    UI.ok("%s: LIVE, locale=%s, uri found, duration=%.1fs"
                          % (code, locale, duration))
                    try:
                        UI.tick("downloading subtitle %s" % code, 0)
                        raw = download_srt(uri)
                    except Exception as e:
                        stats["errors"] += 1
                        UI.fail("%s: ERROR srt download: %s"
                                % (code, describe_http_error(e)))
                        continue
                    caption = (node.get("caption") or {}).get("text") or ""
                    try:
                        cache_save(cache_dir, code, raw, node, item, duration,
                                   locale, caption)
                    except OSError as e:
                        UI.warn("%s: WARN could not write cache: %s" % (code, e))
                    neg_save(cache_dir, code, item, "kept-with-transcript", pk, duration)
                    work.append((node, raw, item, duration, locale, caption))

            # checkpoint the walk every 50 videos so an interrupted (or
            # throttled) run continues here instead of from video 1
            if stats["inspected"] % 50 == 0:
                progress_save(cache_dir, cfg["account"], cursor, index + 1, index,
                              stats)
                UI.info("[resume] %d/%d done (at %s) -- re-run to continue here"
                        % (stats["inspected"], len(videos), code))

    total = len(work)
    stats["transcripts"] = total
    UI.step("[matching] %d transcript(s)" % total, "keywords: %s" % ", ".join(keywords))
    if not total:
        UI.skip("nothing to match (empty cache or no caption tracks found)")

    UI.start("matching\u2026")
    for i, (src, raw, item, duration, locale, caption) in enumerate(work, 1):
        code = src["code"] if isinstance(src, dict) else src["code"]
        UI.tick("matching %s" % code, 1, total)
        try:
            cues, text = prep_cues(raw)
            matches = match_keywords(text, keywords)
        except Exception as e:
            stats["errors"] += 1
            UI.fail("%s: ERROR parse/match: %s" % (code, e))
            continue
        chars = "%.1fk chars of transcript" % (len(text) / 1000.0)
        if not matches:
            UI.debug("%s: no keyword match (%s)" % (code, chars))
            # a scraped archive with no hit is STILL cached, so a later
            # --from-cache run with other keywords needs no re-download
            if not cfg["from_cache"]:
                try:
                    cache_save(cache_dir, code, raw, src, item, duration, locale, caption)
                except OSError as e:
                    UI.warn("%s: WARN could not write cache: %s" % (code, e))
                neg_save(cache_dir, code, item, "kept-with-transcript",
                         src.get("pk") if isinstance(src, dict) else None, duration)
            continue
        try:
            payload = write_result(outdir, src, item, raw, cues, matches, duration)
            payload["cached"] = bool(cfg["from_cache"])
            with open(os.path.join(outdir, "%s.json" % code), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception as e:
            stats["errors"] += 1
            UI.fail("%s: ERROR writing output: %s" % (code, e))
            continue
        stats["kept"] += 1
        hits = payload["matches"]
        stats["matches"] += len(hits)
        stats["feed_lines"] += 1
        kws = ", ".join("%s(%s)x%d" % (m["keyword"], m["matched"], m["count"]) for m in matches)
        n_ctx = sum(len(v) for v in payload["contexts"].values())
        UI.ok("%s: KEPT -- %s | contexts=%d | %s"
              % (code, kws, n_ctx, chars))
        # the live match feed: hits as they land, timestamp + post URL
        if feed and hits:
            for hit in hits[:feed]:
                UI.match_line(code, hit["time"], hit["text"], hit["url"])
            if len(hits) > feed:
                UI.info("... %d more hit(s) for %s in %s.json"
                        % (len(hits) - feed, code, code))
        rows.append((code, duration or 0.0, kws, n_ctx))
    UI.stop()

    elapsed = time.time() - started
    UI.step("[summary]")
    if rows:
        UI.table(
            ["code", "duration", "length", "matched keywords", "hits"],
            [(code, ui_mod.hms(dur), ui_mod.human_dur(dur),
              kws, str(n_ctx)) for code, dur, kws, n_ctx in rows],
            aligns=["left", "right", "right", "left", "right"],
            title="%d live archive(s) matched -- output in %s"
                  % (len(rows), os.path.abspath(outdir)))
    else:
        UI.skip("no live archive matched any keyword")

    UI.line()
    UI.kv("mode", "cache" if cfg["from_cache"] else "scrape", 13)
    UI.kv("posts", "%d (videos: %d)" % (stats["posts"], stats["videos"]), 13)
    UI.kv("inspected", "%d | live_archives=%d | kept=%d"
          % (stats["inspected"], stats["live"], stats["kept"]), 13)
    UI.kv("keywords", "%d hit(s) across %d transcript(s)"
          % (stats["matches"], stats["kept"]), 13)
    UI.kv("skipped", "reel=%d short=%d no_caption=%d cached=%d"
          % (stats["reel_skipped"], stats["short_skipped"],
             stats["no_caption_track"], stats["cached_skip"]),
          13, value_style="yellow" if (stats["reel_skipped"] + stats["short_skipped"]
                                       + stats["no_caption_track"]) else None)
    UI.kv("errors", str(stats["errors"]), 13,
          value_style="red" if stats["errors"] else None)
    # a throttle is NOT the same failure as "every probe errored": it stops a
    # walk that was otherwise succeeding, so it gets its own line and its own
    # actionable message (re-run resumes at the same video).
    if not cfg["from_cache"]:
        UI.kv("throttle", "yes at video %d/%d" % (stats["throttle_at"], stats["videos"])
              if stats["throttled"] else "no", 13,
              value_style="red" if stats["throttled"] else None)
    # `skipped cached=` above counts PROBE-cache hits (a verdict served from
    # `*.probe.json` with no media-info request); the transcript queue has its
    # own hit count, so both numbers are labelled here instead of printing the
    # transcript-only pair as if it described the whole cache.
    UI.kv("cache", "probe hits=%d | transcript hits=%d | transcripts=%d"
          % (stats["cached_skip"], stats["cache_hits"], stats["transcripts"]), 13)
    UI.kv("elapsed", "%s -> %s" % (ui_mod.human_dur(elapsed), os.path.abspath(outdir)), 13)

    if stats["throttled"] and not cfg["from_cache"]:
        left = max(0, stats["videos"] - stats["inspected"])
        mids = (probe_lo + probe_hi) / 2.0 if (probe_lo or probe_hi) else 0.0
        UI.line()
        UI.fail("THROTTLE: Instagram refused the mobile media-info endpoint"
                " (feedback_required) at video %d/%d -- the walk STOPPED there"
                " instead of retry-hammering the rest."
                % (stats["throttle_at"], stats["videos"]))
        UI.info("  everything already downloaded is kept; %d video(s) were not"
                " inspected." % left)
        if mids:
            UI.info("  wait several hours (the cookie is alive; only this endpoint"
                    " is limited), then re-run: at --delay-min %.1f/--delay-max %.1f"
                    " the %d remaining probe(s) cost ~%s, and the cached probes"
                    " are free."
                    % (probe_lo, probe_hi, left,
                       ui_mod.human_dur(left * mids) if left else "0s"))
        else:
            UI.info("  wait several hours, then re-run with a real --delay-min/"
                    "--delay-max (pacing is currently OFF: --delay-min 0"
                    " --delay-max 0).")
        if not cfg["refresh"]:
            progress_save(cache_dir, cfg["account"], cursor,
                          min(stats["inspected"], stats["videos"]) - 1,
                          min(stats["inspected"], stats["videos"]) - 1, stats)
            UI.info("  resume point saved: re-running the same command continues"
                    " at video %d (--no-resume forces a fresh start)."
                    % max(1, stats["inspected"]))

    if not cfg["from_cache"] and not stats["throttled"] and not rows:
        # the walk finished; nothing left to resume
        progress_clear(cache_dir, cfg["account"])

    # Every video that could have been judged failed: the ones that were not
    # skipped on the cheap DASH pre-filter (those never reach the network, so
    # they belong on neither side of the comparison) ALL errored.  Nothing was
    # actually inspected, so this is a failed run, NOT a clean "no keyword
    # matched".  `main()` keys the non-zero exit off `stats["blocked"]`.
    judged = (stats["inspected"] - stats["short_skipped"] - stats["cache_hits"]
              - stats["cached_skip"])
    if rows or not stats["errors"] or judged != stats["errors"]:
        stats["blocked"] = False
    else:
        stats["blocked"] = True
        UI.line()
        UI.fail("BLOCKED: all %d inspected video(s) failed -- see the error lines above;"
                " no transcript was downloaded, so 'no match' is NOT a result."
                % stats["errors"])
    # a stopped walk is never a completed walk (see the README exit table)
    stats["incomplete"] = bool(stats["throttled"])
    return stats


def _count_srts(directory):
    """How many cached transcripts are on disk (0 when the dir is missing)."""
    try:
        return len([n for n in os.listdir(directory) if n.endswith(".srt")])
    except OSError:
        return 0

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
    try:
        return UI.ask(prompt, default)
    except EOFError:
        raise StdinClosed()

def ask_yes(prompt, default=False):
    try:
        return UI.ask_yes(prompt, default)
    except EOFError:
        raise StdinClosed()

def ask_int(prompt, default):
    try:
        return UI.ask_int(prompt, default, 0, hint="0 = unlimited")
    except EOFError:
        raise StdinClosed()

def ask_float(prompt, default):
    try:
        return UI.ask_float(prompt, default, 0.0)
    except EOFError:
        raise StdinClosed()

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

def _ask_username():
    def check(raw):
        if not raw.lstrip("@"):
            return False, "username cannot be empty"
        if any(c.isspace() for c in raw):
            return False, "username cannot contain spaces"
        return True, ""
    return UI.ask("Instagram username (leading @ is stripped)",
                  validate=check).lstrip("@")

def _ask_keywords(default_raw=""):
    UI.line(UI.c("   keywords are comma-separated; matching is a SUBSTRING inside a",
                 "grey"))
    UI.line(UI.c("   word, so `cekuk,ceguk` also finds `cegukan`/`nyeguk` -- and", "grey"))
    UI.line(UI.c("   `mas` also matches `emas`. Use short stems to catch more forms.", "grey"))

    def check(raw):
        return (bool(parse_keywords(raw)), "need at least one keyword")
    return parse_keywords(UI.ask("keywords (comma-separated)", default_raw or None, check))

def _ask_cookie(allow_prompt):
    """Returns the cookie string, or None when the user cannot supply one."""
    cookie, _ = resolve_cookie(allow_prompt=allow_prompt)
    if cookie:
        return cookie
    cookie_help()
    if not allow_prompt or not ask_yes("Paste a cookie string now?", default=False):
        return None
    return _paste_cookie(None)

def _cookie_row(cookie):
    """One review row describing the cookie WITHOUT its value."""
    if not cookie:
        return "(not needed)"
    report = cookie_report(cookie)
    missing = [n for n, ok in report if not ok]
    if not missing:
        return UI.c("%d/%d names, value never shown"
                    % (len(COOKIE_NAMES), len(COOKIE_NAMES)), "green")
    return UI.c("%d/%d names -- missing %s"
                % (len(report) - len(missing), len(COOKIE_NAMES), ", ".join(missing)),
                "yellow")

def _pacing_label(lo, hi):
    """'3.0-8.0s between probes' / 'off (no delay)' -- never a bare number pair."""
    if not (lo or hi):
        return "off (no delay -- expect feedback_required on a long walk)"
    return "%s-%ss between probes" % (_fmt_num(lo), _fmt_num(hi))

def _resume_label(cache_dir, account, resume, max_pages):
    """Resume state, read from the checkpoint WS-A already writes.

    Read-only: `progress_load` (:546) is the same loader `run_pipeline` uses, so
    the screen can never disagree with what the walk will actually do.
    """
    if not resume:
        return "off (start from video 1)"
    chk = progress_load(cache_dir, account)
    if not chk:
        return "ON (no checkpoint yet -- nothing to resume)"
    if not (chk.get("max_pages") == max_pages or chk.get("walked_all")):
        # run_pipeline() refuses a checkpoint whose page cap differs; say so here
        # rather than let the user believe Enter will resume.
        return "ON (checkpoint ignored: it was made with max-pages=%s)" % chk.get("max_pages")
    return "ON (%d/%s video(s) done, %s)" % (chk.get("done_index", 0),
                                             chk.get("videos", "?"),
                                             chk.get("updated_at") or "earlier")

def _settings_pacing(cfg):
    """Pace sub-menu. Writes cfg delay_min/delay_max; returns nothing."""
    lo, hi = cfg.get("delay_min"), cfg.get("delay_max")
    same = (lo, hi) == (DELAY_MIN, DELAY_MAX)
    options = [
        ("default", "%s-%ss (default)" % (_fmt_num(DELAY_MIN), _fmt_num(DELAY_MAX)),
         "the pace that avoids Instagram's throttle"),
        ("off", "0-0s (no delay)", "fast; expect feedback_required on a long walk"),
        ("custom", "custom\u2026", "two numbers, min and max"),
    ]
    choice, _ = UI.menu("pacing -- seconds to wait between media-info probes", options,
                        default="default" if same else ("off" if not (lo or hi) else "custom"))
    if choice == "default":
        cfg["delay_min"], cfg["delay_max"] = DELAY_MIN, DELAY_MAX
    elif choice == "off":
        cfg["delay_min"] = cfg["delay_max"] = 0.0
    else:
        cfg["delay_min"] = ask_float("min delay seconds", cfg.get("delay_min") or 0.0)
        cfg["delay_max"] = ask_float("max delay seconds", cfg.get("delay_max") or 0.0)
    lo, hi = cfg["delay_min"], cfg["delay_max"]
    if lo > hi:                      # resolve_delay() would swap silently; say it
        UI.warn("pacing: min %s > max %s -- swapped to %s-%s"
                % (_fmt_num(lo), _fmt_num(hi), _fmt_num(min(lo, hi)), _fmt_num(max(lo, hi))))

def _settings_cookie(cfg, cookie):
    """Cookie sub-menu: inspect / re-paste / re-read / how-to. Never shows a value."""
    options = [
        ("keep", "keep it as is", ""),
        ("paste", "paste a new cookie string", "overwrites what is in memory"),
        ("reread", "re-read cookies.txt from disk", "after fixing it in an editor"),
        ("help", "show how to copy these values from the browser", "never shows values"),
    ]
    choice, _ = UI.menu("cookie -- names only, values are never shown", options,
                        default="keep")
    if choice == "reread":
        for path in COOKIE_FILES:
            try:
                fresh = load_cookie_from_file(path)
            except ValueError as e:
                UI.warn("cookie: %s" % e)
                continue
            if fresh:
                return fresh
        UI.fail("cookie: still nothing usable in %s" % ", ".join(COOKIE_FILES))
    elif choice == "paste":
        # structure-only validation (ui.ask_secret validate hook): >=1 name=value
        return _paste_cookie(cfg)
    elif choice == "help":
        cookie_help()
    # "keep" and "help" both leave the cookie untouched
    for name, present in cookie_report(cookie):
        UI.kv(name, "present" if present else UI.c("MISSING", "yellow"), 12)
    return cookie

def _settings_menu(cfg, cookie):
    """One menu for the knobs the interactive flow used to hide behind flags.

    WS-A owns the BEHAVIOUR of delay_min/delay_max/resume (resolve_delay :487,
    pace :497, the resume gate :822). This screen only edits the cfg values the
    prompts would otherwise never reach.
    """
    while True:
        lo, hi = cfg.get("delay_min") or 0.0, cfg.get("delay_max") or 0.0
        options = [
            ("pacing", _pacing_label(lo, hi),
             "safe: avoids feedback_required" if (lo or hi) else "unthrottled"),
            # default comes from cfg, so --no-resume survives "just press Enter"
            ("resume", _resume_label(cfg["cache_dir"], cfg["account"],
                                     cfg.get("resume"), cfg.get("max_pages", 0)),
             "checkpoint is written every 50 videos"),
            ("cookie", cookie_summary(cookie) if cookie else "none loaded",
             "names only, never values"),
            ("back", "return without changing anything", ""),
        ]
        default = "resume" if cfg.get("resume") else "back"
        choice, _ = UI.menu("settings (Enter accepts every default, nothing to memorise)",
                            options, default=default)
        if choice == "pacing":
            _settings_pacing(cfg)
        elif choice == "resume":
            # cfg_defaults seeded `resume` from --no-resume/--refresh
            # (main(): "resume": not (args.no_resume or args.refresh)). Entering
            # this branch is the ONLY way it flips, so a bare Enter on the menu
            # above can never override --no-resume.
            cfg["resume"] = not cfg.get("resume", True)
        elif choice == "cookie":
            if cookie:
                cookie = _settings_cookie(cfg, cookie)
                cfg["_cookie"] = cookie
            else:
                UI.skip("cookie: none loaded -- the paste prompt comes first")
        else:
            return cookie

def _paste_cookie(cfg):
    """Paste + optional write-back. Returns the cookie string, or None."""
    try:
        pasted = UI.ask_secret("cookie string (all names, or one raw line)",
                              validate=_cookie_structure_check)
    except EOFError:
        raise StdinClosed()
    if not pasted:
        return None
    UI.ok("cookie: accepted from prompt (%d names, value not shown)" % pasted.count("="))
    for warning in cookie_warnings(pasted):
        UI.warn(warning)
    _save_cookie(pasted)
    return pasted

def _cookie_structure_check(raw):
    """Structure ONLY: does this parse into >= 1 `name=value` pair?

    Never looks at a value, never validates a name against Instagram -- the
    server is what judges a cookie. This only catches a paste that is obviously
    not a cookie (a URL, a single word, a stray newline).
    """
    pairs = _COOKIE_PAIR.findall(raw or "")
    if not pairs:
        return False, "that does not look like a cookie (need at least one name=value)"
    return True, ""

def _save_cookie(pasted):
    """Write the pasted cookie to cookies.txt WITHOUT destroying a Netscape file.

    The old code overwrote unconditionally with a single raw line (:1310),
    which silently threw away the rur/mid/ig_did rows and the browser's escape
    encoding. Now: a Netscape file is preserved (the pasted line is UPDATED in
    place, or appended), and "overwrite with the one-liner" is an explicit choice.
    """
    target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            existing = fh.read()
    except OSError:
        existing = ""
    is_netscape = any(len(ln.split("\t")) >= 7 for ln in existing.splitlines()
                      if ln.strip() and not ln.strip().startswith("#"))
    if not is_netscape:
        _write_cookie_file(target, pasted + "\n")
        return
    options = [
        ("update", "keep the Netscape file and update/write those name(s)",
         "everything else in the file is left alone"),
        ("replace", "replace the whole file with this raw one-liner",
         "loses the other names and the escape encoding"),
        ("skip", "do not write anything", "keeps the paste in memory only"),
    ]
    choice, _ = UI.menu("cookies.txt is a Netscape/yt-dlp file -- what should I write?",
                        options, default="update")
    if choice == "skip":
        return
    if choice == "replace":
        _write_cookie_file(target, pasted + "\n")
        return
    pairs = dict(p.split("=", 1) for p in _COOKIE_PAIR.findall(pasted))
    seen = set()
    out = []
    for line in existing.splitlines():
        fields = line.split("\t")
        if len(fields) >= 7 and "instagram.com" in fields[0] and fields[5] in pairs:
            seen.add(fields[5])
            fields[6] = pairs[fields[5]]
            line = "\t".join(fields)
        out.append(line)
    for name, value in pairs.items():
        if name not in seen:
            out.append(".instagram.com\tTRUE\t/\tTRUE\t0\t%s\t%s" % (name, value))
    _write_cookie_file(target, "\n".join(out).rstrip("\n") + "\n")

def _write_cookie_file(target, text):
    try:
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text)
        UI.warn("cookie: written to %s -- it is a credential, keep it gitignored"
                " and never commit it" % target)
    except OSError as e:
        UI.fail("cookie: could not write %s: %s" % (target, e))

def _settings_step(cfg, cookie):
    """Build the settings review rows for `cfg` after `_settings_menu` ran."""
    lo, hi = cfg.get("delay_min") or 0.0, cfg.get("delay_max") or 0.0
    return [
        ("pacing", _pacing_label(lo, hi)),
        ("resume", _resume_label(cfg["cache_dir"], cfg["account"],
                                 cfg.get("resume"), cfg.get("max_pages", 0))),
    ]

def _choose_source(cfg_defaults, cfg):
    """Numbered menu for the search mode. Returns (label, cache_dir)."""
    cached = cache_load(cfg_defaults["cache_dir"])
    cache_dir = cfg_defaults["cache_dir"]
    if not cached:
        UI.skip("no cache at %s yet -- this run will scrape Instagram"
                % os.path.abspath(cache_dir))
        cache_dir = UI.ask("cache dir (raw .srt kept here)", cache_dir)
        return "full scrape (all posts)", cache_dir, False, False
    options = [
        ("cache", "use the %d cached transcript(s)" % len(cached),
         "no Instagram request, seconds"),
        ("scrape", "scrape Instagram, keep whatever is already cached", "resumes where it stopped"),
        ("refresh", "scrape Instagram and re-download everything", "ignores the cache"),
    ]
    choice, label = UI.menu("source", options, default="cache",
                            note="cache: %s" % os.path.abspath(cache_dir))
    if choice == "cache":
        return label, cache_dir, True, False
    cache_dir = UI.ask("cache dir (raw .srt kept here)", cache_dir)
    return label, cache_dir, False, choice == "refresh"

def _interactive(cfg_defaults):
    UI.banner(cfg_defaults.get("account") or "?", cfg_defaults.get("keywords") or ["?"],
              "interactive setup", "checking\u2026")
    UI.line(UI.c("   Enter accepts the [default]. Ctrl-C aborts at any time.", "grey"))

    account = cfg_defaults.get("account") or _ask_username()
    cookie, _ = resolve_cookie(allow_prompt=False)
    need_cookie = not cfg_defaults.get("from_cache")
    if not cookie and need_cookie:
        cookie = _ask_cookie(allow_prompt=True)
        if not cookie:
            print("no cookie -> cannot continue", file=sys.stderr)
            return 2

    cfg = dict(cfg_defaults)
    cfg["account"] = account
    first = True
    while True:
        UI.step("- %s -" % ("search" if first else "search again"))
        cfg["keywords"] = _ask_keywords(",".join(cfg_defaults.get("keywords") or []))
        if first:
            cfg["out"] = UI.ask("output dir", cfg_defaults["out"])
            source, cache_dir, from_cache, refresh = _choose_source(cfg_defaults, cfg)
            cfg["cache_dir"], cfg["from_cache"], cfg["refresh"] = cache_dir, from_cache, refresh
            if not from_cache:
                cfg["max_pages"] = UI.ask_int(
                    "max GraphQL pages to walk (0 = ALL pages until has_next_page is false)",
                    cfg_defaults["max_pages"], 0, hint="24 posts per page")
                cfg["min_duration_sec"] = UI.ask_float(
                    "min duration seconds (shorter videos are skipped)",
                    cfg_defaults["min_duration_sec"], 0.0,
                    hint="live archives are usually 3000s+")
                # Settings screen. GATED on `first` and NOT from_cache: pacing and
                # resume only mean anything when this run will actually probe
                # Instagram, so the "search again" pass (the else below) must not
                # reach it. `delay_min`/`delay_max`/`resume` were seeded in main()
                # from --delay-min/--delay-max/--no-resume, so defaults shown here
                # ARE the flags; pressing Enter changes nothing.
                cookie = _settings_menu(cfg, cookie)
                cookie = cfg.pop("_cookie", cookie)
                source = "%s (pacing %s, resume %s)" % (
                    source, _pacing_label(cfg.get("delay_min") or 0.0,
                                          cfg.get("delay_max") or 0.0),
                    "on" if cfg.get("resume") else "off")
        else:
            source = "cached transcripts only (no Instagram request)"
            cfg["from_cache"], cfg["refresh"] = True, False

        review = [
            ("account", cfg["account"]),
            ("keywords", ", ".join(cfg["keywords"])),
            ("out dir", os.path.abspath(cfg["out"])),
            ("cache dir", os.path.abspath(cfg["cache_dir"])),
            ("source", source),
        ]
        if not cfg["from_cache"]:
            review.append(("max pages", str(cfg["max_pages"] or "ALL")))
            review.append(("min duration", "%gs" % cfg["min_duration_sec"]))
            review.extend(_settings_step(cfg, cookie))
        review.append(("cookie", _cookie_row(cookie)))
        UI.review(review, "review -- run this?")

        if not ask_yes("run this?", default=True):
            UI.warn("aborted -- nothing was run")
            if first:
                return 0
            if not ask_yes("search again?", default=False):
                return 0
            continue

        try:
            stats = run_pipeline(cfg)
        except AccountNotFound as e:
            # a bad username is the user's typo, not a crash: re-ask on the spot
            UI.fail("error: %s" % _account_error_msg(cfg["account"], str(e)))
            if cfg["from_cache"] or not ask_yes("try another username?", default=True):
                return 2
            cfg["account"] = _ask_username()
            continue
        first = False
        UI.next_steps([
            "%d transcript file(s) + .json in %s" % (stats["kept"],
                                                     os.path.abspath(cfg["out"])),
            UI.c("python ig_live_scraper.py --from-cache --account %s --keywords %s --out %s"
                 % (cfg["account"], ",".join(cfg["keywords"]), cfg["out"]), "grey"),
        ])
        if not ask_yes("\nsearch AGAIN with different keywords (re-uses the local cache,"
                       " no re-download)?", default=False):
            return 4 if (stats.get("blocked") or stats.get("incomplete")) else 0

def main(argv=None):
    global _COOKIE, UI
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
                    help="ignore the cache and re-download every subtitle"
                         " (also forces a fresh walk: implies --no-resume)")
    ap.add_argument("--delay-min", type=float, default=DELAY_MIN, metavar="SEC",
                    help="min seconds to wait between media-info probes"
                         " (default %.1f; 0 with --delay-max 0 disables pacing)"
                         % DELAY_MIN)
    ap.add_argument("--delay-max", type=float, default=DELAY_MAX, metavar="SEC",
                    help="max seconds to wait between media-info probes"
                         " (default %.1f; delay is a random uniform in"
                         " [min,max])" % DELAY_MAX)
    ap.add_argument("--no-resume", action="store_true",
                    help="ignore the saved walk checkpoint and start from video 1"
                         " (--refresh implies this)")
    ap.add_argument("--feed", type=int, default=3, metavar="N",
                    help="inline match lines printed per kept archive, 0 = none (default 3)")
    ui_group = ap.add_argument_group("terminal UI")
    ui_group.add_argument("--no-color", action="store_true",
                          help="disable ANSI colour (also: NO_COLOR env, TERM=dumb)")
    ui_group.add_argument("--color", action="store_true",
                          help="force ANSI colour even when stdout is not a TTY")
    ui_group.add_argument("--quiet", action="store_true",
                          help="print only the final results (implies --plain)")
    ui_group.add_argument("--plain", action="store_true",
                          help="no bars/spinners/cursor tricks: one line per event"
                               " (logs, CI, redirects)")
    ap.add_argument("--force-progress", action="store_true",
                    help="emit the live single-line bar even when stdout is not a TTY"
                         " (for tools/tests that consume the CR stream)")

    args = ap.parse_args(argv)

    _COOKIE = args.cookie or None
    interactive_mode = args.interactive or (args.account is None and args.keywords is None)
    color = "off" if (args.no_color or args.plain or args.quiet) else \
            ("on" if args.color else "auto")
    UI = _make_ui(color=color, plain=args.plain or args.quiet, quiet=args.quiet,
                  force_progress=args.force_progress, force_color=args.color)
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
        "feed": args.feed,
        "delay_min": args.delay_min,
        "delay_max": args.delay_max,
        "resume": not (args.no_resume or args.refresh),
    }
    if interactive_mode:
        defaults["account"] = args.account.lstrip("@") if args.account else None
        defaults["keywords"] = parse_keywords(args.keywords)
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
            UI.skip("cookie: none -- not needed for --from-cache (cached .srt only)")
        else:
            cookie_help()
            return 2
    elif args.from_cache:
        # the flag/env/constant path is reported by resolve_cookie() above; the
        # banner would only repeat it, so the name-level verdict goes to the
        # banner row. Never a value, only names and presence.
        pass
    else:
        UI.ok("cookie: --cookie/IG_COOKIE -- %s" % cookie_summary(cookie))
        for warning in cookie_warnings(cookie):
            UI.warn(warning)

    defaults["account"] = args.account.lstrip("@")
    defaults["keywords"] = keywords
    if not args.quiet:
        UI.banner(defaults["account"], keywords,
                  "cache only (%s)" % os.path.abspath(args.cache_dir) if args.from_cache
                  else "scrape Instagram%s" % (", refresh" if args.refresh else ""),
                  cookie_summary(cookie) if cookie else "not needed",
                  extra=["output   %s" % os.path.abspath(args.out)])
    try:
        stats = run_pipeline(defaults)
    except AccountNotFound as e:
        UI.fail("error: %s" % _account_error_msg(defaults["account"], str(e)))
        return 3
    return 4 if (stats.get("blocked") or stats.get("incomplete")) else 0

def _account_error_msg(account, detail):
    """One actionable line for `AccountNotFound`."""
    reason = detail.strip() or "no such user"
    return "account '%s' not found (%s)" % (account, reason[:200])


def _make_ui(color="auto", plain=False, quiet=False, force_progress=False,
             force_color=False):
    """Build the UI object for this run.

    stdout not a TTY (pipe/redirect/CI): the bar would only ever be truncated
    ANSI soup, so `plain` is forced -- same events, one line each, ASCII only.
    `--force-progress` overrides that for tests/tools that DO consume the CR
    stream (the single-line bar is then emitted into the pipe verbatim).
    (Writing the live bar to the console handle instead was tried and is a trap:
    on Windows `open("CONOUT$")` hands back a handle that swallows the data.)

    `--color` is NOT swallowed by the pipe guard: a consumer that handles ANSI
    (`less -R`, CI log viewers) asks for it explicitly.
    """
    is_tty = bool(_console_tty) or force_progress
    ui = ui_mod.UI(stream=sys.stdout, color=color,
                   plain=plain or not is_tty,
                   verbose=0 if quiet else 1, is_tty=is_tty)
    if force_color and not (plain or quiet):
        # `--color` is explicit: ui.color_enabled(..., "on") already honours
        # --plain/--quiet/--no-color by having been passed "off" for those.
        ui.color_on = ui_mod.color_enabled(sys.stdout, "on")
    return ui

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
    except StdinClosed:
        print("\nstdin closed -- nothing was run", file=sys.stderr)
        sys.exit(0)
    except AccountNotFound as e:
        # reached when the interactive flow re-raises instead of re-asking
        print("error: %s" % _account_error_msg("?", str(e)), file=sys.stderr)
        sys.exit(3)
    except Exception as e:
        msg = str(e)
        if "::" in msg:          # HTTP error bodies can carry a whole HTML page
            msg = msg.split("::", 1)[0].strip() + " (server returned an error page)"
        print("error: %s" % msg.strip()[:400], file=sys.stderr)
        sys.exit(1)
