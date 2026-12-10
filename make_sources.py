#!/usr/bin/env python3
"""Build sources.json for the sitemap pipeline from the RSS pipeline's sources.json
plus the 2026-12-10 probe results (../rss_probe/sitemap_probe.csv). Rerun after re-probing."""
import csv, json
from pathlib import Path
HERE = Path(__file__).resolve().parent
src = json.loads((HERE.parent / "scsdi_rss" / "sources.json").read_text(encoding="utf-8"))
probe = {r["domain"]: r for r in csv.DictReader((HERE.parent / "rss_probe" / "sitemap_probe.csv").open(encoding="utf-8-sig"))}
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
(HERE / "sources.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
import collections
print(len(out), "sources", dict(collections.Counter(o["status"] for o in out)))
