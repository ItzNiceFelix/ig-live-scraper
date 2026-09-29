#!/usr/bin/env python3
"""One-time helper: seed the `cache/` dir from .srt files already on disk.

Earlier runs left `out*/` dirs full of `<code>.srt` files. Copying them into
the cache lets `--from-cache` re-match new keywords with ZERO Instagram
requests. Safe to re-run: existing cache entries are kept unless --force.

    python seed_cache.py                 # scan ./out, ./out_*, ./verify_out ...
    python seed_cache.py out out_tscheck  # or explicit dirs
    python seed_cache.py --force          # overwrite existing cache entries

The .json sidecars in those dirs are only used to recover pk/url/duration;
the .srt itself is what matching needs.
"""

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ig_live_scraper import cache_path, cache_save  # noqa: E402

SKIP_DIRS = {"cache", "__pycache__", ".git", "nocachetest"}

def find_out_dirs(explicit):
    if explicit:
        return [d for d in explicit if os.path.isdir(d)]
    dirs = []
    for name in sorted(os.listdir(HERE)):
        path = os.path.join(HERE, name)
        if not os.path.isdir(path) or name in SKIP_DIRS:
            continue
        if name == "out" or name.startswith("out_") or name.endswith("_out"):
            dirs.append(path)
    return dirs

def main():
    argv = sys.argv[1:]
    force = "--force" in argv
    dirs = find_out_dirs([a for a in argv if not a.startswith("-")])
    if not dirs:
        print("no output dirs found (looked for ./out, ./out_*, ./*_out)")
        return 1

    cache_dir = os.path.join(HERE, "cache")
    printed = False
    seeded = kept = 0
    for src_dir in dirs:
        for name in sorted(os.listdir(src_dir)):
            if not name.endswith(".srt"):
                continue
            code = name[:-4]
            dest = cache_path(cache_dir, code)
            if os.path.isfile(dest) and not force:
                kept += 1
                continue
            srt = os.path.join(src_dir, name)
            with open(srt, "rb") as fh:
                raw = fh.read()
            meta = {}
            side = os.path.join(src_dir, "%s.json" % code)
            if os.path.isfile(side):
                try:
                    with open(side, "r", encoding="utf-8", errors="replace") as fh:
                        meta = json.load(fh) or {}
                except (OSError, ValueError):
                    meta = {}
            node = {"code": code, "pk": meta.get("pk"), "caption": {"text": meta.get("caption") or ""}}
            cache_save(cache_dir, code, raw, node, None,
                       meta.get("duration_seconds"), meta.get("locale"), meta.get("caption"))
            if not printed:
                print("seeding %s -> %s" % (", ".join(os.path.basename(d) for d in dirs), cache_dir))
                printed = True
            print("  %s <- %s" % (code, os.path.relpath(srt, HERE)))
            seeded += 1

    total = len([f for f in os.listdir(cache_dir) if f.endswith(".srt")]) if os.path.isdir(cache_dir) else 0
    print("\nseeded=%d already_cached=%d cache_total=%d" % (seeded, kept, total))
    if kept and not seeded:
        print("nothing to do -- pass --force to overwrite existing entries")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
