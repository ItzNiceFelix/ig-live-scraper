#!/usr/bin/env python3
"""Fake-TTY demo: renders the UI exactly as a live terminal would.

`is_tty=True` + `width=100` make every render decision identical to a real
console, but the bytes land on stdout so a pipe can measure them
(`\\r` count, longest CR segment, ANSI escapes, table alignment).

    python tty_demo.py > tty_demo.bin
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui  # noqa: E402

WIDTH = 100
ui_mod = ui


def main():
    u = ui.UI(stream=sys.stdout, color="on", plain=False, verbose=1,
              is_tty=True, width=WIDTH)

    u.banner("tokomasdamaicantik", ["cincin", "emas", "ceguk"],
             "cache only (...\\testcache)", "loaded (6 names, value hidden)",
             extra=["output   C:\\Temp\\igscrub\\out_ui"])

    # --- indeterminate phase: page walk (spinner, no known total)
    u.step("[1/6] enumerating tokomasdamaicantik", "max-pages=ALL")
    u.start("walking pages\u2026 (total posts unknown)")
    for page, posts in ((1, 24), (2, 24), (3, 24), (4, 12)):
        u.tick("walking page %d\u2026 posts: %d" % (page, page * 24 - (0 if page < 4 else 0)), 1, 0)
        time.sleep(0.12)
    u.stop()
    u.ok("enumerated 84 post(s), 29 video post(s)")

    # --- determinate phase: the probe loop, one line, 29 steps
    u.step("[2-6/6] probing 29 video post(s)", "cache=...\\testcache")
    total = 29
    u.tick("probing", 0, total, force=True)
    start = time.time()
    for i in range(1, total + 1):
        code = "Dd%08d" % i
        if i in (4, 11, 19):
            u.skip("%s: SKIP normal reel (is_post_live_clips_media=false, 42.0s)" % code)
        elif i == 23:
            u.fail("%s: ERROR media-info: HTTP 429 rate limited [rate limited]" % code)
        u.tick("probing %s" % code, 1, total,
               elapsed=time.time() - start, rate=i / max(1e-6, time.time() - start))
        time.sleep(0.35)

    # --- match loop: the inline feed
    u.step("[matching] 12 transcript(s)", "keywords: cincin, emas, ceguk")
    for i, (code, ts, text) in enumerate((
            ("DSwmDTNEQ3i", "03:43:30,545", "Memang kalau cegukan tambah gede gitu? Iya kalau anak kecil"),
            ("Dd0stBfka_F", "00:08:12,700", "cincin emas 💍💗 banget ya kakak"),
    ), 1):
        u.tick("matching %s" % code, 1, 12)
        u.ok("%s: KEPT -- cincin(cincin)x55 | contexts=41 | 101.9k chars" % code)
        u.match_line(code, ts, text, "https://www.instagram.com/p/%s/" % code)
        time.sleep(0.3)
    u.tick(force=True)
    u.stop()

    # --- summary table with wide/emoji content
    u.step("[summary]")
    u.table(
        ["code", "duration", "length", "matched keywords", "hits"],
        [("DSwmDTNEQ3i", "3:54:38", "3h54m", "cincin(cincin)x55, emas(emas)x22, ceguk(cegukan)x1", "41"),
         ("Dd0stBfka_F", "3:52:25", "3h52m", "cincin(cincin)x70, emas(emas)x53", "40"),
         ("DdvITqbEd03", "0:59:44", "59m44s", " sehari 🛍️🛒💖 cincin(cincin)x37", "38")],
        aligns=["left", "right", "right", "left", "right"],
        title="3 live archive(s) matched -- output in C:\\Temp\\igscrub\\out_ui")
    u.line()
    u.kv("mode", "cache", 13)
    u.kv("elapsed", "3s -> C:\\Temp\\igscrub\\out_ui", 13)
    return 0


if __name__ == "__main__":
    sys.exit(main())
