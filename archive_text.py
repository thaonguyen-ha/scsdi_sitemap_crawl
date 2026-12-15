#!/usr/bin/env python3
"""Stage 2 of the SCSDI sitemap pipeline: fetch and archive article text.

Reads archive/urls.jsonl (written by build_sitemap.py), and for each relevant URL that is not
yet archived fetches the page, extracts the body with trafilatura, and stores it in
archive/text/<sha1 of key>.txt. Sitemap URLs are already publisher URLs, so there is no
Google redirect to resolve (unlike ../scsdi_rss/archive_text.py). Runs incrementally and politely.

Usage:
    python archive_text.py --limit 25
    python archive_text.py --only-domain rappler.com --limit 10
    python archive_text.py --all-tiers        # also non-relevant URLs (large)
Needs: pip install trafilatura
"""
import argparse, hashlib, json, os, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "archive" / "urls.jsonl"
TEXT = HERE / "archive" / "text"
UA = "Mozilla/5.0 (compatible; scsdi-sitemap/0.1; research)"


def main():
    try:
        import trafilatura
    except ImportError:
        sys.exit("pip install trafilatura")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=25); ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--only-domain"); ap.add_argument("--all-tiers", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in ARCHIVE.open(encoding="utf-8") if l.strip()]
    todo = [r for r in rows if not r.get("text_archived") and not r.get("baseline") and (a.all_tiers or r["relevant"])
            and (not a.only_domain or r["domain"] == a.only_domain)][:a.limit]
    print(f"{len(todo)} to archive (limit {a.limit})")
    TEXT.mkdir(parents=True, exist_ok=True)
    by_key = {r["key"]: r for r in rows}
    done = 0
    for r in todo:
        r["archive_attempts"] = r.get("archive_attempts", 0) + 1
        try:
            req = urllib.request.Request(r["url"], headers={"User-Agent": UA})
            html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
            text = trafilatura.extract(html) or ""
            if text:
                fn = hashlib.sha1(r["key"].encode()).hexdigest() + ".txt"
                (TEXT / fn).write_text(text, encoding="utf-8")
                r.update(text_archived=True, text_file=fn, text_chars=len(text))
                done += 1
            else:
                r["archive_error"] = "empty extraction"
        except Exception as e:
            r["archive_error"] = type(e).__name__
        print(f"  {r['domain']:20} {'ok ' if r.get('text_archived') else 'FAIL'} {r.get('archive_error','')} {r['url'][:80]}")
        time.sleep(a.delay)
    tmp = ARCHIVE.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(by_key[r["key"]], ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, ARCHIVE)
    print(f"archived {done} of {len(todo)}")


if __name__ == "__main__":
    main()
