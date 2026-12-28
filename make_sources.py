#!/usr/bin/env python3
"""Build sources.json for the sitemap pipeline from the RSS pipeline's sources.json
plus the 2026-12-10 probe results (../rss_probe/sitemap_probe.csv). Rerun after re-probing."""
import csv, json
from pathlib import Path
HERE = Path(__file__).resolve().parent
src = json.loads((HERE.parent / "scsdi_rss" / "sources.json").read_text(encoding="utf-8"))
probe = {r["domain"]: r for r in csv.DictReader((HERE.parent / "rss_probe" / "sitemap_probe.csv").open(encoding="utf-8-sig"))}
# Hand-checked 2026-12-27, replacing what the probe picked (section menus, dead or wrong-edition files).
# Only what is listed here is changed; "feeds" are short RSS feeds that the hourly job reads.
OVERRIDES = {
    "philstar.com": dict(sitemap="", feeds=["https://www.philstar.com/rss/headlines", "https://www.philstar.com/rss/nation",
                                            "https://www.philstar.com/rss/world"]),
    "bbc.com": dict(sitemap="", feeds=["https://feeds.bbci.co.uk/indonesia/rss.xml"]),      # was BBC Afrique
    "mongabay.co.id": dict(sitemap="", feeds=["https://mongabay.co.id/feed/"], low_volume=True),
    "amti.csis.org": dict(sitemap="", feeds=["https://amti.csis.org/feed/"], low_volume=True),
    "cna.com.tw": dict(sitemap="", feeds=["https://feeds.feedburner.com/rsscna/politics", "https://feeds.feedburner.com/rsscna/intworld",
                                          "https://feeds.feedburner.com/rsscna/mainland"]),
    "antaranews.com": dict(sitemap="", feeds=["https://www.antaranews.com/rss/terkini.xml", "https://www.antaranews.com/rss/politik.xml",
                                              "https://en.antaranews.com/rss/news.xml"]),
    "nhk.or.jp": dict(sitemap="", feeds=["https://www.nhk.or.jp/rss/news/cat6.xml"]),
    "thesundaily.my": dict(sitemap="", feeds=["https://thesun.my/feed/"]),
    "channelnewsasia.com": dict(sitemap="", titles_in_sitemap=True,                       # holds only 50 items
                                feeds=["https://www.channelnewsasia.com/api/v1/sitemap-news-feed?_format=xml"]),
    "straitstimes.com": dict(sitemap="https://www.straitstimes.com/googlenews.xml", titles_in_sitemap=True),
    "vtc.vn": dict(sitemap="https://vtcnews.vn/news-sitemap.xml", titles_in_sitemap=True),
    "search.kompas.com": dict(sitemap=["https://nasional.kompas.com/sitemap.xml", "https://www.kompas.com/sitemap.xml"],
                              children=r"sitemap-news-(nasional|global|kalimantan|riau)", titles_in_sitemap=True),
    "detik.com": dict(sitemap=["https://news.detik.com/sitemap_news.xml", "https://www.detik.com/sitemap.xml"],
                      children=r"//news\.detik\.com/"),                                    # 536 files, mostly lifestyle
}
# Their sitemaps can be read but return no articles. Still crawled, in case that changes.
NO_RESULTS = {"chinadaily.com.cn", "en.people.cn", "thestar.com.my", "voatiengviet.com"}
NO_RESULTS_NOTE = "Sitemap returns no articles (checked 2026-12-27); covered by Google News only."
out, seen = [], set()
for s in src:
    d = s["domain"]
    if d in seen: continue          # bbc.com is listed twice in the RSS sources
    seen.add(d)
    p = probe.get(d, {})
    top = p.get("top", "")
    if not top:
        status = "blocked_robots" if "robots" in p.get("note", "") else "no_sitemap"
    elif int(p.get("child_2025") or 0) or int(p.get("sample_2025_urls") or 0):
        status = "reaches_2025"
    else:
        status = "recent_only"
    out.append(dict(name=s["name"], country=s["country"], domain=d, hl=s["hl"], status=status,
                    sitemap=top, titles_in_sitemap=int(p.get("sample_has_title") or 0) > 0,
                    probe_date="2026-12-10", note=s.get("note", "")))
    if d in NO_RESULTS: out[-1]["note"] = NO_RESULTS_NOTE
    if d in OVERRIDES:
        out[-1].update(OVERRIDES[d], probe_date="2026-12-27")
        if status not in ("reaches_2025", "recent_only"): out[-1]["status"] = "recent_only"
(HERE / "sources.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
import collections
print(len(out), "sources", dict(collections.Counter(o["status"] for o in out)))
