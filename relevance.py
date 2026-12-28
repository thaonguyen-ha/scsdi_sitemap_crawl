"""Relevance rules for the sitemap pipeline.

Vendored from ../scsdi_rss/build_feed.py (the Google News pipeline) so this repo is
self-contained. The terms live in term_dictionary.csv, a copy of scsdi_rss/term_dictionary.csv taken
2026-12-15. Keep the two dictionaries in step (see CODEBOOK.md in scsdi_rss for what each tier and column means).

One deliberate difference from scsdi_rss: sea, feature and actor terms match WHOLE WORDS here, whatever the
dictionary's `match` column says. Slugs have no accents, so "hoang sa" (Paracels) also matched "khoang san"
(minerals). See _compile().
"""
import csv
import re
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent

DICTIONARY = HERE / "term_dictionary.csv"
_TIERS = ("sea", "feature", "actor", "exclude", "exclude_url")
_MATCHES = ("substring", "word", "prefix", "regex")
_FALSY = {"0", "false", "no", "off"}
_LANG_CODE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]+)?$")


def _parse_langs(raw, where):
    """'id|ms' -> ('id', 'ms'); blank or 'any' -> ('any',). Rejects typos/mixes."""
    codes = tuple(c.strip().lower() for c in (raw or "any").split("|") if c.strip()) or ("any",)
    if "any" in codes and len(codes) > 1:
        raise SystemExit(f"{where}: 'any' cannot be combined with other languages ({raw!r})")
    for c in codes:
        if c != "any" and not _LANG_CODE.match(c):
            raise SystemExit(f"{where}: bad language code {c!r} (use ISO 639-1 like en, vi, zh; "
                             f"join several with '|'; or 'any')")
    return codes


def load_dictionary(path=DICTIONARY):
    """Read term_dictionary.csv -> {tier: [(term, match, langs), ...]} (active rows only).

    Fails loudly: a missing/empty dictionary would otherwise silently mark every
    article as not relevant."""
    if not path.exists():
        raise SystemExit(f"term dictionary not found: {path}")
    out = {t: [] for t in _TIERS}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            term = (row.get("term") or "").strip().lower()
            if not term:
                continue
            if (row.get("active") or "1").strip().lower() in _FALSY:
                continue
            tier = (row.get("tier") or "").strip().lower()
            match = (row.get("match") or "substring").strip().lower()
            if tier not in _TIERS:
                raise SystemExit(f"{path.name} line {n}: bad tier {tier!r} (use {'/'.join(_TIERS)})")
            if match not in _MATCHES:
                raise SystemExit(f"{path.name} line {n}: bad match {match!r} (use {'/'.join(_MATCHES)})")
            if match in ("prefix", "regex") and tier != "exclude":
                raise SystemExit(f"{path.name} line {n}: match {match!r} is only for exclude rows")
            if match == "regex":
                try:
                    re.compile(term)
                except re.error as e:
                    raise SystemExit(f"{path.name} line {n}: bad regex {term!r}: {e}")
            langs = _parse_langs(row.get("language"), f"{path.name} line {n}")
            out[tier].append((term, match, langs))
    for t in ("sea", "feature", "actor"):
        if not out[t]:
            raise SystemExit(f"{path.name}: no active terms for tier {t!r}")
    return out


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")


def _compile(entries):
    """One compiled regex per tier, whole words only. English and any-language terms also match with a
    plural s (islands, Spratlys). Chinese and Japanese put no spaces between words, so those terms still
    match anywhere."""
    parts = []
    for term, _match, langs in entries:
        pat = re.escape(term)
        plural = "s?" if {"en", "any"} & set(langs) else ""
        parts.append(pat if _CJK.search(term) else rf"(?<!\w){pat}{plural}(?!\w)")
    return re.compile("|".join(parts)) if parts else None


_DICT = load_dictionary()

# Plain term lists (active rows), kept under the old names because archive_text.py
# imports them for the body-level text check.
REL_SEA = [e[0] for e in _DICT["sea"]]
REL_FEATURE = [e[0] for e in _DICT["feature"]]
REL_ACTOR = [e[0] for e in _DICT["actor"]]

# Google News mixes non-article index pages into results: tag / topic /
# author / section-archive pages and reporter article lists. They are never
# codeable events, and their "text" is a list of other headlines, so they are
# excluded before relevance (and skipped by the text/Wayback archiver).


def make_index_check(entries):
    """`is_index(title) -> bool` from the `exclude` rows (headline markers)."""
    subs, prefixes, regexes = [], [], []
    for term, match, _langs in entries:
        if match == "prefix":
            prefixes.append(term)
        elif match == "regex":
            regexes.append(re.compile(term))
        else:
            subs.append(term)

    def is_index(title):
        low = (title or "").strip().lower()
        return (low.startswith(tuple(prefixes)) if prefixes else False) \
            or any(s in low for s in subs) or any(r.search(low) for r in regexes)
    return is_index


def make_index_url_check(entries):
    """`is_index_url(url) -> bool` from the `exclude_url` rows (URL path markers)."""
    marks = [e[0] for e in entries]

    def is_index_url(url):
        if not url:
            return False
        path = urllib.parse.urlparse(url.lower()).path
        return any(m in path for m in marks)
    return is_index_url


is_index_title = make_index_check(_DICT["exclude"])
is_index_url = make_index_url_check(_DICT["exclude_url"])


def make_relevance(dictionary):
    """Build a `relevance(title) -> (is_relevant, tier)` function from a loaded
    dictionary (see load_dictionary). The live filter below is made from
    term_dictionary.csv; compare_filters.py calls this with other dictionaries to
    test them through the exact same matching code. Index pages return
    (False, "index")."""
    matchers = {t: _compile(dictionary[t]) for t in ("sea", "feature", "actor")}
    is_index = make_index_check(dictionary["exclude"])

    def relevance(title: str):
        t = (title or "").strip()
        if is_index(t):   # index pages, not articles
            return False, "index"
        # Term lists are lower-case; Unicode .lower() covers Vietnamese diacritics and
        # is a no-op for CJK, so one case-folded check works for every language.
        low = t.lower()
        for tier in ("sea", "feature", "actor"):   # first matching tier wins
            if matchers[tier].search(low):
                return True, tier
        return False, "none"

    return relevance


relevance = make_relevance(_DICT)   # the live filter
