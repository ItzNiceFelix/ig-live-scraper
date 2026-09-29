"""Fuzzy keyword matching for Indonesian text. Stdlib only."""

import re
import unicodedata

MIN_LEN = 3

PREFIXES = ["meng", "meny", "mem", "men", "me", "peng", "peny", "pem", "pen", "pe",
            "ber", "be", "ter", "di", "ke", "se"]
SUFFIXES = ["kannya", "annya", "nya", "kan", "lah", "an", "i"]


def _norm(s):
    """Lowercase + NFC so accented chars compare consistently."""
    return unicodedata.normalize("NFC", s.lower())


def _variants(keyword):
    """Keyword + common affix variants. Superset; matching is substring-based,
    so extra variants are harmless — they only widen the net."""
    k = _norm(keyword)
    out = {k}
    for p in PREFIXES:
        out.add(p + k)
        # me-/di-/ber- drop the leading consonant of the root (me+makan -> memakan)
        out.add(p + "-" + k)
    for s in SUFFIXES:
        out.add(k + s)
        for p in PREFIXES:
            out.add(p + k + s)
    return out


def match_keywords(text, keywords):
    """Return one dict per keyword that matched.

    Matching: keyword (or an affixed variant) appears as a SUBSTRING of a
    whitespace-delimited token of the lowercased text. This naturally covers
    "dimakan"/"memakan"/"makannya" for "makan".
    """
    if not text or not keywords:
        return []

    norm_text = _norm(text)
    tokens = re.findall(r"[^\W_]+", norm_text, flags=re.UNICODE)

    results = []
    for kw in keywords:
        if not kw or not kw.strip():
            continue
        vs = _variants(kw)
        count = 0
        first_matched = None
        for tok in tokens:
            for v in vs:
                if v in tok:
                    count += 1
                    if first_matched is None:
                        first_matched = tok
                    break
        if count:
            results.append({"keyword": kw, "matched": first_matched, "count": count})
    return results


def chunk_context(text, keyword, window=120):
    """Return the matched substring plus `window` chars of surrounding context.
    Returns None if nothing matches."""
    if not text or not keyword:
        return None
    norm_text = _norm(text)
    vs = sorted(_variants(keyword), key=len, reverse=True)
    best = None
    for v in vs:
        i = norm_text.find(v)
        if i != -1 and (best is None or i < best[0]):
            best = (i, v)
    if best is None:
        return None
    i, v = best
    start = max(0, i - window)
    end = min(len(text), i + len(v) + window)
    prefix = "..." if start > 0 else ""
    ellipsis = "..." if end < len(text) else ""
    return prefix + text[start:end] + ellipsis


if __name__ == "__main__":
    # 1. basic
    r = match_keywords("saya makan nasi", ["makan"])
    assert r and r[0]["keyword"] == "makan" and r[0]["count"] == 1, r

    # 2. di-
    r = match_keywords("dia dimakan singa", ["makan"])
    assert r and r[0]["matched"] == "dimakan", r

    # 3. me-
    r = match_keywords("mereka memakan roti", ["makan"])
    assert r and r[0]["matched"] == "memakan", r

    # 4. -nya
    r = match_keywords("makannya enak", ["makan"])
    assert r and r[0]["matched"] == "makannya", r

    # 5. substring behaviour documented: "mas" IS inside "emas"
    r = match_keywords("cincin emas", ["mas"])
    assert r and r[0]["matched"] == "emas", r

    # 6. but "emas" is NOT inside "mas"
    r = match_keywords("cincin emas", ["makan"])
    assert r == [], r

    # 7. multiple keywords
    r = match_keywords("saya makan pakai cincin emas", ["makan", "cincin"])
    assert len(r) == 2, r

    # 8. case insensitive
    r = match_keywords("MAKAN", ["makan"])
    assert r and r[0]["count"] == 1 and r[0]["matched"] == "makan", r

    # 9. count across variants
    r = match_keywords("dia memakan makanannya lalu dimakan", ["makan"])
    assert r[0]["count"] == 3, r

    # 10. empty inputs
    assert match_keywords("", ["makan"]) == []
    assert match_keywords("saya makan", []) == []
    assert match_keywords("saya makan", [""]) == []

    # 11. punctuation / unicode
    r = match_keywords("Kafe itu, namanya Kafé Makanan!", ["makan"])
    assert r and r[0]["count"] == 1, r

    # 12. context window
    c = chunk_context("pagi pagi saya makan nasi goreng di warung depan", "makan", window=10)
    assert "makan" in c, c

    print("ALL ASSERTS PASSED")
    for kw in ["makan", "cincin", "mas"]:
        print(kw, "->", match_keywords("saya makan pakai cincin emas, makannya enak", [kw]))
    print("context:", repr(chunk_context("pagi pagi saya makan nasi goreng di warung depan", "makan", window=10)))
