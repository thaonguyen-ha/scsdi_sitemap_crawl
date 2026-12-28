#!/usr/bin/env python3
"""Stage 1 of the SCSDI sitemap pipeline: collect article URLs from each outlet's sitemaps.

Sibling of ../scsdi_rss/build_feed.py (Google News RSS). Same relevance dictionary and
matching code (imported from build_feed, database stubbed out); different source of URLs.
Stdlib only. Stages are separate: this one only collects and tags URLs; it never fetches
article pages (that is archive_text.py).

For each outlet in sources.json it reads the sitemap index, picks child sitemaps that can
hold the requested dates, collects every URL with whatever the sitemap offers (lastmod,
news:publication_date, news:title), tags relevance from the title if present, else from the
URL slug, and appends URLs not seen before to archive/urls.jsonl.

Usage:
    python build_sitemap.py                          # rolling: last 2 days, all usable sources
    python build_sitemap.py --since 2025-02-10 --until 2025-02-16 --skip-undated   # backfill a window
    python build_sitemap.py --only inquirer.net,rappler.com --dry-run
    python build_sitemap.py --feeds-only             # only the short RSS feeds (run hourly)

Outlets are read in parallel (--workers), but each outlet gets one request at a time.
A source's "sitemap" is a URL or a list of URLs; "feeds" lists RSS/Atom feeds, for outlets without a
usable sitemap; "children" is a regex that limits which child sitemaps are read.
"""
import argparse, datetime as dt, email.utils, gzip, hashlib, http.client, json, os, re, time
import urllib.error, urllib.parse, urllib.request, urllib.robotparser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
import relevance as bf                           # noqa: E402  (vendored from ../scsdi_rss/build_feed.py)

SOURCES = HERE / "sources.json"
ARCHIVE = HERE / "archive" / "urls.jsonl"
SEEDED = HERE / "archive" / "seeded.json"   # domains whose first (baseline) run is done
ALL_DIR = HERE / "archive" / "all"          # every non-baseline URL seen, relevant or not: urls-YYYY-MM.jsonl.gz
BASE_KEYS = HERE / "archive" / "baseline_keys.txt.gz"   # keys of undated back-catalogue URLs (first run per outlet)
SHARD_FIELDS = ("key", "domain", "outlet", "country", "date", "date_source", "title", "title_source", "url",
                "relevant", "tier", "first_seen")
REPORTS = HERE / "reports"
PUBLIC = HERE / "public"
UA = "Mozilla/5.0 (compatible; scsdi-sitemap/0.1; research)"
USABLE = ("reaches_2025", "recent_only")


def fetch(url, timeout=30, limit=40_000_000, total=120):
    """`timeout` covers a stalled connection, `total` a server that keeps trickling bytes."""
    req = urllib.request.Request(url.replace(" ", "%20"), headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    t_end, buf = time.monotonic() + total, bytearray()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while len(buf) < limit:
            chunk = r.read1(1 << 16)
            if not chunk: break
            buf += chunk
            if time.monotonic() > t_end: raise TimeoutError("download too slow")
        else:
            raise ValueError("file over size limit")
        if r.length: raise http.client.IncompleteRead(bytes(buf), r.length)
    b = bytes(buf)
    return gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b


_ID_MONTHS = {"mei": "May", "agu": "Aug", "agt": "Aug", "okt": "Oct", "des": "Dec"}   # Indonesian feeds


def feed_date(text):
    """RSS/Atom date -> YYYY-MM-DD in the outlet's own time zone, or ''."""
    text = (text or "").strip()
    if re.match(r"\d{4}-\d\d-\d\d", text): return text[:10]
    text = re.sub(r"[A-Za-z]+", lambda m: _ID_MONTHS.get(m[0].lower(), m[0]), text)
    try:
        return email.utils.parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError):
        return ""


def parse(b):
    """-> (kind, [dict(loc, lastmod, pub, title)]); kind is index, urlset or feed"""
    b = b.strip()
    b = re.sub(rb"encoding=([\"'])utf8\1", rb'encoding="utf-8"', b[:200], flags=re.I) + b[200:]   # scmp.com
    root = ET.fromstring(b)
    name = lambda e: e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""
    out = []
    if name(root) in ("rss", "RDF", "feed"):
        for e in root.iter():
            if name(e) not in ("item", "entry"): continue
            d = {}
            for c in e:
                tag, val = name(c), (c.text or "").strip()
                if tag == "link" and not val and c.get("rel", "alternate") == "alternate": val = c.get("href", "")
                if val and tag not in d: d[tag] = val
            when = d.get("pubDate") or d.get("published") or d.get("date") or d.get("updated")
            if d.get("link"):
                out.append(dict(loc=d["link"], lastmod="", pub=feed_date(when), title=d.get("title", "")))
        return "feed", out
    kind = "index" if name(root) == "sitemapindex" else "urlset"
    for e in root:
        d = {}
        for c in e.iter():
            tag = name(c)
            if tag in ("loc", "lastmod", "publication_date", "title") and c.text and tag not in d:
                d[tag] = c.text.strip()
        if "loc" in d:
            out.append(dict(loc=d["loc"], lastmod=d.get("lastmod", "")[:10],
                            pub=d.get("publication_date", "")[:10], title=d.get("title", "")))
    return kind, out


def norm_key(url):
    p = urllib.parse.urlparse(urllib.parse.unquote(url.strip()))
    host = re.sub(r"^(www\d?|m|amp)\.", "", p.netloc.lower())
    return host + re.sub(r"/amp/?$|\.amp$", "", p.path.lower()).rstrip("/")


def slug_title(url):
    """Headline stand-in for outlets whose sitemap has no title: the last path segment."""
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path).rstrip("/")
    seg = path.rsplit("/", 1)[-1]
    seg = re.sub(r"\.(html?|php|aspx?|shtml)$", "", seg, flags=re.I)
    seg = re.sub(r"^\d+[-_]", "", seg)                       # leading article id
    return re.sub(r"[-_+]+", " ", seg).strip()


def child_wanted(child, since, until):
    lm = child["lastmod"]
    if lm and lm < since.isoformat():          # last changed before the window opened
        return False
    years = {int(y) for y in re.findall(r"(?<!\d)(20[12]\d)(?!\d)", child["loc"])}
    if years and not any(since.year <= y <= until.year for y in years):
        return False
    return True


def entry_points(src, feeds_only=False):
    maps = src.get("sitemap") or []
    return ([] if feeds_only else [maps] if isinstance(maps, str) else list(maps)) + list(src.get("feeds") or [])


def collect(src, since, until, a, deadline=0):
    """All entries one outlet offers for [since, until]. Returns (entries, stats)."""
    stats = dict(requests=0, children_total=0, children_read=0, entries=0, errors=[], truncated=False)
    t_end = min([t for t in (time.monotonic() + a.source_budget if a.source_budget else 0, deadline) if t] or [0])
    robots = {}
    def allowed(url):
        p = urllib.parse.urlparse(url)
        if p.netloc not in robots:
            rp = urllib.robotparser.RobotFileParser()
            try: rp.parse(fetch(f"{p.scheme}://{p.netloc}/robots.txt", 15).decode("utf-8", "ignore").splitlines())
            except Exception: rp = None
            robots[p.netloc] = rp
        return robots[p.netloc] is None or robots[p.netloc].can_fetch("*", url)
    def get(url):
        if not allowed(url): raise PermissionError("robots disallow")
        for attempt in (1, 2):                 # one retry: many failures are a cut-off or garbled reply
            time.sleep(a.delay * attempt); stats["requests"] += 1
            try:
                return parse(fetch(url))
            except urllib.error.HTTPError as e:
                if attempt == 2 or e.code < 500: raise
            except (OSError, ET.ParseError, http.client.HTTPException):
                if attempt == 2: raise
    out, queue = [], [(u, 0) for u in entry_points(src, a.feeds_only)]
    while queue:
        if len(out) >= a.max_urls:
            stats["truncated"] = True; stats["errors"].append(f"URL cap reached: {len(queue)} files not read"); break
        if t_end and time.monotonic() > t_end:
            stats["truncated"] = True; stats["errors"].append(f"time budget exceeded: {len(queue)} files not read"); break
        url, depth = queue.pop(0)
        try:
            kind, ents = get(url)
        except Exception as e:
            stats["errors"].append(f"{url}: {type(e).__name__}"); continue
        if kind == "index" and depth < 2:
            stats["children_total"] += len(ents)
            want = [c for c in ents if child_wanted(c, since, until) and re.search(src.get("children", ""), c["loc"])]
            if a.since:   # backfill: a child last changed soon after the window opened is the one that holds it
                want.sort(key=lambda c: (not c["lastmod"], c["lastmod"]))
            else:         # rolling: newest first, so a cap or time limit never costs the latest news
                want.sort(key=lambda c: c["lastmod"], reverse=True)
            if len(want) > a.max_children:
                stats["errors"].append(f"child cap reached: {len(want) - a.max_children} files not read")
            queue += [(c["loc"], depth + 1) for c in want[:a.max_children]]
        elif kind != "index":
            stats["children_read"] += 1
            out += ents
    stats["entries"] = len(out)
    return out, stats


def silent_outlets(report, days=7, min_runs=3):
    """Outlets that produced no new URL in any run of the last `days`: the source is probably dead or
    misconfigured. Sources marked low_volume are skipped."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y%m%dT%H%M%SZ")
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in REPORTS.glob("run-*.json") if p.stem[4:] >= cutoff]
    new, n = {}, {}
    for s in (s for r in runs + [report] for s in r["sources"]):
        new[s["domain"]] = new.get(s["domain"], 0) + s["new"]; n[s["domain"]] = n.get(s["domain"], 0) + 1
    current = {s["domain"] for s in json.loads(SOURCES.read_text(encoding="utf-8")) if s["status"] in USABLE and not s.get("low_volume")}
    return sorted(d for d in new if d in current and new[d] == 0 and n[d] >= min_runs)


def entry_date(e):
    return e["pub"] or e["lastmod"]


def load_seen():
    """(keys already archived, domains already baselined). A domain's first run is its
    baseline: undated URLs then are the whole back catalogue, not current news."""
    seen = set()
    if ARCHIVE.exists():
        for line in ARCHIVE.open(encoding="utf-8"):
            if line.strip(): seen.add(json.loads(line)["key"])
    for p in sorted(ALL_DIR.glob("urls-*.jsonl.gz")) if ALL_DIR.exists() else []:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip(): seen.add(json.loads(line)["key"])
    if BASE_KEYS.exists():
        with gzip.open(BASE_KEYS, "rt", encoding="utf-8") as f:
            seen.update(k.rstrip("\n") for k in f if k.strip())
    seeded = set(json.loads(SEEDED.read_text(encoding="utf-8"))) if SEEDED.exists() else set()
    return seen, seeded


def save_rows(rows):
    """Relevant rows -> urls.jsonl (working set for the feed and stage 2); every non-baseline row ->
    monthly gz shard (full log); baseline keys -> baseline_keys.txt.gz. gzip appends as extra members."""
    with ARCHIVE.open("a", encoding="utf-8") as f:
        for r in rows:
            if r["relevant"] is True: f.write(json.dumps(r, ensure_ascii=False) + "\n")
    ALL_DIR.mkdir(parents=True, exist_ok=True)
    by_month = {}
    for r in rows:
        if not r.get("baseline"):
            by_month.setdefault(r["first_seen"][:7], []).append(r)
    for month, rs in by_month.items():
        with gzip.open(ALL_DIR / f"urls-{month}.jsonl.gz", "at", encoding="utf-8") as f:
            for r in rs: f.write(json.dumps({k: r[k] for k in SHARD_FIELDS}, ensure_ascii=False) + "\n")
    base = [r["key"] for r in rows if r.get("baseline")]
    if base:
        with gzip.open(BASE_KEYS, "at", encoding="utf-8") as f: f.write("".join(k + "\n" for k in base))


def tag(title, url):
    """(relevant, tier) for one article, index pages excluded."""
    relevant, tier = bf.relevance(title)
    return (False, "index") if tier != "index" and bf.is_index_url(url) else (relevant, tier)


def retag_archive():
    """Apply the current matching rules to rows already in urls.jsonl, so a rule change also reaches the feed
    and stage 2. Rows are kept, only `relevant` and `tier` change. The gz shards keep their original tags."""
    if not ARCHIVE.exists(): return
    rows = [json.loads(line) for line in ARCHIVE.open(encoding="utf-8") if line.strip()]
    changed = 0
    for r in rows:
        new = tag(r["title"], r["url"])
        if new != (r["relevant"], r["tier"]):
            r["relevant"], r["tier"] = new; changed += 1
    if changed:
        ARCHIVE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")
        print(f"re-tagged {changed} stored rows with the current matching rules")


def write_feeds(days=7):
    """public/feed.json + feed.xml: relevant, non-baseline URLs first seen in the last `days`."""
    import html
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
    items = [r for r in map(json.loads, filter(str.strip, ARCHIVE.open(encoding="utf-8")))
             if r["relevant"] is True and not r.get("baseline") and r["first_seen"] >= cutoff]
    items.sort(key=lambda r: r["first_seen"], reverse=True)
    (PUBLIC / "feed.json").write_text(json.dumps(dict(generated=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        window_days=days, items=items), ensure_ascii=False, indent=1), encoding="utf-8")
    esc = lambda x: html.escape(x or "", quote=False)
    rows = []
    for r in items:
        when = dt.datetime.fromisoformat(r["first_seen"])
        rows.append(f"<item><title>{esc(r['title'])}</title><link>{esc(r['url'])}</link>"
                    f"<guid isPermaLink=\"false\">{esc(r['key'])}</guid><source url=\"https://{esc(r['domain'])}\">{esc(r['outlet'])}</source>"
                    f"<category>{esc(r['tier'])}</category><pubDate>{email.utils.format_datetime(when)}</pubDate></item>")
    (PUBLIC / "feed.xml").write_text('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        "<title>SCSDI sitemap feed (relevant URLs)</title><link>https://github.com/</link>"
        "<description>URLs from outlet sitemaps whose headline or slug matches the SCSDI term dictionary. "
        "Relevance is a slug/title match, not a judgment.</description>" + "".join(rows) + "</channel></rss>", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=2, help="rolling window ending today (default 2)")
    ap.add_argument("--since"); ap.add_argument("--until")
    ap.add_argument("--only", help="comma-separated domains")
    ap.add_argument("--status", default=",".join(USABLE), help="source statuses to crawl")
    ap.add_argument("--skip-undated", action="store_true", help="drop entries with no date")
    ap.add_argument("--max-children", type=int, default=200)
    ap.add_argument("--max-urls", type=int, default=500_000, help="per outlet")
    ap.add_argument("--delay", type=float, default=0.7)
    ap.add_argument("--workers", type=int, default=6, help="outlets read at the same time")
    ap.add_argument("--feeds-only", action="store_true", help="read only the RSS feeds, skip sitemaps")
    ap.add_argument("--source-budget", type=int, default=0, help="seconds allowed per outlet, then keep what was read (0 = no limit)")
    ap.add_argument("--deadline", type=int, default=0, help="seconds allowed for the whole run; remaining outlets are skipped and results are still written (0 = no limit)")
    ap.add_argument("--store", choices=("relevant", "all"), default="all",
                    help="all (default): keep every new URL in the gz shards; relevant: keep only relevant ones")
    ap.add_argument("--out-dir", help="write archive, seeded.json, reports and public here instead of the repo folders "
                    "(for one-off comparison runs that must not touch the committed archive)")
    ap.add_argument("--dry-run", action="store_true", help="do not write the archive")
    a = ap.parse_args()
    if a.out_dir:
        global ARCHIVE, SEEDED, REPORTS, PUBLIC
        global ALL_DIR, BASE_KEYS
        out = Path(a.out_dir); ARCHIVE, SEEDED = out / "urls.jsonl", out / "seeded.json"
        ALL_DIR, BASE_KEYS = out / "all", out / "baseline_keys.txt.gz"
        REPORTS, PUBLIC = out / "reports", out / "public"; out.mkdir(parents=True, exist_ok=True)
    today = dt.datetime.now(dt.timezone.utc).date()
    until = dt.date.fromisoformat(a.until) if a.until else today
    since = dt.date.fromisoformat(a.since) if a.since else until - dt.timedelta(days=a.days)
    # Outlets date articles in local time, which in Asia can already be tomorrow in UTC.
    last = until if a.until else until + dt.timedelta(days=1)
    sources = json.loads(SOURCES.read_text(encoding="utf-8"))
    sources = [s for s in sources if s["status"] in a.status.split(",") and entry_points(s, a.feeds_only)]
    if a.only:
        want = set(a.only.split(",")); sources = [s for s in sources if s["domain"] in want]
    seen, seeded = load_seen()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    report = dict(run_utc=now, since=since.isoformat(), until=until.isoformat(), feeds_only=a.feeds_only,
                  dict_sha=hashlib.sha256(bf.DICTIONARY.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:12], sources=[])
    new_rows = []
    t0 = time.monotonic(); deadline = t0 + a.deadline if a.deadline else 0
    print(f"{len(sources)} sources, window {since}..{until}, {len(seen)} URLs already archived")
    def work(s):
        if deadline and time.monotonic() > deadline: return None
        try:
            return collect(s, since, last, a, deadline)
        except Exception as e:
            return [], dict(requests=0, children_total=0, children_read=0, entries=0, errors=[repr(e)], truncated=False)
    skipped_outlets = []
    pool = ThreadPoolExecutor(max(1, a.workers))
    jobs = [pool.submit(work, s) for s in sources]
    for i, s in enumerate(sources, 1):
        res = jobs[i-1].result(); jobs[i-1] = None      # drop the reference: some lists are very large
        if res is None:
            skipped_outlets.append(s["domain"]); continue
        ents, st = res
        kept = new = rel = undated = skipped = 0
        for e in ents:
            d = entry_date(e)
            if d:
                if not (since.isoformat() <= d <= last.isoformat()): continue
            else:
                undated += 1
                if a.skip_undated: continue
            kept += 1
            key = norm_key(e["loc"])
            if key in seen: continue
            title, tsrc = (e["title"], "sitemap") if e["title"] else (slug_title(e["loc"]), "slug")
            relevant, tier = tag(title, e["loc"])
            if a.store == "relevant" and not relevant:
                skipped += 1; continue          # irrelevant URLs are counted, not stored
            seen.add(key); new += 1
            rel += relevant
            new_rows.append(dict(key=key, title=title, title_source=tsrc, url=e["loc"], lastmod=e["lastmod"],
                                 pub_date=e["pub"], date=d, date_source=("pub" if e["pub"] else "lastmod" if e["lastmod"] else "none"),
                                 outlet=s["name"], country=s["country"], domain=s["domain"], relevant=relevant,
                                 tier=tier, first_seen=now, text_archived=False,
                                 baseline=(not d and s["domain"] not in seeded)))
        report["sources"].append(dict(domain=s["domain"], status=s["status"], requests=st["requests"],
                                      children_total=st["children_total"], children_read=st["children_read"],
                                      entries=st["entries"], in_window=kept, undated=undated, new=new,
                                      irrelevant_not_stored=skipped, new_relevant=rel, errors=st["errors"][:3], truncated=st["truncated"]))
        print(f"[{i:2}/{len(sources)}] {s['domain']:22} req={st['requests']:<3} entries={st['entries']:<7} in_window={kept:<6} new={new:<6} relevant={rel:<4} {'ERR ' + st['errors'][0] if st['errors'] else ''}")
    if skipped_outlets: print(f"run deadline reached: skipped {len(skipped_outlets)} outlets: {skipped_outlets}")
    report["skipped_outlets"] = skipped_outlets
    report["silent_outlets"] = silent_outlets(report)
    if report["silent_outlets"]:
        print(("::warning title=Silent outlets::" if os.environ.get("GITHUB_ACTIONS") else "WARNING: ")
              + "no new URLs in 7 days: " + ", ".join(report["silent_outlets"]))
    report["totals"] = {k: sum(x[k] for x in report["sources"]) for k in ("requests", "entries", "in_window", "new", "new_relevant")}
    print("totals", report["totals"])
    if a.dry_run:
        print("dry run: nothing written"); return
    REPORTS.mkdir(exist_ok=True); PUBLIC.mkdir(exist_ok=True)
    retag_archive()
    save_rows(new_rows)
    ok_doms = {x["domain"] for x in report["sources"] if x["entries"] > 0 and not x.get("truncated")}
    SEEDED.write_text(json.dumps(sorted(seeded | ok_doms), indent=0), encoding="utf-8")
    write_feeds()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (REPORTS / f"run-{stamp}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if not a.feeds_only: (PUBLIC / "status.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"stored {len(new_rows)} new URLs ({sum(r['relevant'] is True for r in new_rows)} relevant, "
          f"{sum(bool(r.get('baseline')) for r in new_rows)} baseline)")


if __name__ == "__main__":
    main()
