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
# CSRFTOKEN doubles as the web `csrftoken` cookie value; override with
# IG_CSRFTOKEN or by passing it inside --cookie/IG_COOKIE/cookies.txt.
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


def web_headers(username):
    return {
        "User-Agent": WEB_UA,
        "X-IG-App-ID": WEB_APP_ID,
        "X-CSRFToken": CSRFTOKEN,
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://www.instagram.com/%s/" % username,
        "Cookie": get_cookie(),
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
    """Yield every post node, walking the cursor until has_next_page is false."""
    after = None
    seen = set()
    total = 0
    for page in range(1, max_pages + 1):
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
        after = pi.get("end_cursor")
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
def write_result(outdir, node, item, srt_bytes, text, matches, duration):
    code = node["code"]
    contexts = {}
    for m in matches:
        ctx = []
        seen = set()
        for line in text.splitlines():
            if not line.strip():
                continue
            if match_keywords(line, [m["keyword"]]):
                if line not in seen:
                    seen.add(line)
                    ctx.append(chunk_context(line, m["keyword"]) or line.strip())
            if len(ctx) >= 20:
                break
        contexts[m["keyword"]] = ctx

    with open(os.path.join(outdir, "%s.srt" % code), "wb") as fh:
        fh.write(srt_bytes)

    payload = {
        "code": code,
        "pk": str(node.get("pk")),
        "url": "https://www.instagram.com/p/%s/" % code,
        "duration_seconds": round(duration, 3) if duration else None,
        "caption": ((node.get("caption") or {}).get("text") or ""),
        "keywords": matches,
        "contexts": contexts,
    }
    with open(os.path.join(outdir, "%s.json" % code), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload


def main():
    global _COOKIE
    ap = argparse.ArgumentParser(
        description="Scrape Instagram LIVE-ARCHIVE transcripts and fuzzy-match keywords.")
    ap.add_argument("--account", required=True, help="public IG username")
    ap.add_argument("--keywords", required=True, help="comma-separated keywords")
    ap.add_argument("--out", default="./out", help="output dir (default ./out)")
    ap.add_argument("--max-pages", type=int, default=10, help="GraphQL pages (default 10)")
    ap.add_argument("--limit-videos", type=int, default=0,
                    help="max videos to inspect, 0 = all (default 0)")
    ap.add_argument("--min-duration-sec", type=float, default=1200.0,
                    help="skip videos shorter than this from the DASH manifest (default 1200)")
    ap.add_argument("--cookie", default=None, help="session cookie string (overrides env/file)")
    args = ap.parse_args()

    _COOKIE, source = args.cookie or os.environ.get("IG_COOKIE"), None
    if _COOKIE:
        source = "--cookie flag" if args.cookie else "IG_COOKIE env var"
    elif COOKIE:
        _COOKIE, source = COOKIE, "COOKIE constant (in-file)"
    else:
        for path in COOKIE_FILES:
            try:
                _COOKIE = load_cookie_from_file(path)
            except ValueError as e:
                print("cookie: %s" % e)
                continue
            if _COOKIE:
                source = "%s (cookie file)" % os.path.abspath(path)
                break
    if _COOKIE:
        # never echo the value itself, only where it came from
        print("cookie: loaded from %s (%d names)" % (source, _COOKIE.count("=")))
    else:
        print("cookie: NONE found.", file=sys.stderr)
        print("  Provide one with --cookie \"sessionid=...; csrftoken=...\","
              " set IG_COOKIE, or create cookies.txt next to this script"
              " (Netscape/yt-dlp format or one raw cookie line).", file=sys.stderr)
        return 2

    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    if not keywords:
        ap.error("--keywords is empty")

    os.makedirs(args.out, exist_ok=True)
    started = time.time()
    print("account=%s keywords=%s out=%s" % (args.account, keywords, args.out))
    print("\n[STEP 1] enumerating posts")
    posts = list(enumerate_posts(args.account, args.max_pages))
    videos = [p for p in posts if p.get("media_type") == 2]
    print("  total posts: %d, video posts: %d" % (len(posts), len(videos)))

    print("\n[STEP 2-6] probing videos")
    rows = []
    kept = skipped_live = inspected = skipped_short = no_track = 0

    for node in videos:
        if args.limit_videos and inspected >= args.limit_videos:
            print("  limit-videos reached (%d), stopping" % args.limit_videos)
            break
        inspected += 1
        code, pk = node["code"], str(node.get("pk"))
        mpd_dur = page_duration(node)

        if mpd_dur is not None and mpd_dur < args.min_duration_sec:
            skipped_short += 1
            print("  %s: SKIP reel (dash duration %.1fs < %.0fs)"
                  % (code, mpd_dur, args.min_duration_sec))
            continue

        time.sleep(SLEEP_ITEM)
        try:
            item = media_info(pk)
        except Exception as e:
            print("  %s: ERROR media-info: %s" % (code, e))
            continue
        if not item:
            print("  %s: ERROR empty media-info" % code)
            continue

        if not item.get("is_post_live_clips_media"):
            skipped_live += 1
            print("  %s: SKIP normal reel (is_post_live_clips_media=false, %.1fs)"
                  % (code, item.get("video_duration") or mpd_dur or 0.0))
            continue

        try:
            uri, locale = resolve_subtitle(item, pk)
        except Exception as e:
            print("  %s: ERROR subtitle lookup: %s" % (code, e))
            continue
        if not locale:
            no_track += 1
            print("  %s: SKIP live archive, no video_subtitles_locale (no caption track)" % code)
            continue
        if not uri:
            no_track += 1
            print("  %s: SKIP live archive, locale=%s but no subtitle track" % (code, locale))
            continue

        duration = item.get("video_duration") or mpd_dur or 0.0
        print("  %s: LIVE \u2713, locale=%s, uri found, duration=%.1fs" % (code, locale, duration))

        try:
            raw = download_srt(uri)
        except Exception as e:
            print("  %s: ERROR srt download: %s" % (code, e))
            continue
        text = strip_srt(raw)
        matches = match_keywords(text, keywords)
        if not matches:
            print("  %s: no keyword match (%.1fk chars of transcript)" % (code, len(text) / 1000.0))
            continue

        payload = write_result(args.out, node, item, raw, text, matches, duration)
        kept += 1
        kws = ", ".join("%s(%s)x%d" % (m["keyword"], m["matched"], m["count"]) for m in matches)
        n_ctx = sum(len(v) for v in payload["contexts"].values())
        print("  %s: KEPT \u2014 %s | contexts=%d" % (code, kws, n_ctx))
        rows.append((code, duration, kws, n_ctx))

    elapsed = time.time() - started
    print("\n[SUMMARY]")
    if rows:
        w = max(len(r[0]) for r in rows + [("code",)]) + 2
        print("  %-*s | %10s | %-40s | %s" % (w, "code", "duration", "matched keywords", "contexts"))
        print("  " + "-" * (w + 70))
        for code, dur, kws, n_ctx in rows:
            print("  %-*s | %9.0fs | %-40s | %d" % (w, code, dur, kws[:40], n_ctx))
    else:
        print("  no live archive matched any keyword")

    print("\n  posts=%d videos=%d inspected=%d live_kept=%d "
          "reel_skipped=%d short_skipped=%d no_caption_track=%d"
          % (len(posts), len(videos), inspected, kept, skipped_live, skipped_short, no_track))
    print("  elapsed %.1fs -> output in %s" % (elapsed, os.path.abspath(args.out)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        msg = str(e)
        if "::" in msg:          # HTTP error bodies can carry a whole HTML page
            msg = msg.split("::", 1)[0].strip() + " (server returned an error page)"
        print("error: %s" % msg.strip()[:400], file=sys.stderr)
        sys.exit(1)
