# SCSDI sitemap pipeline

Sibling of `../scsdi_rss` (Google News RSS). It collects article URLs from each outlet's own
**sitemaps** instead of Google. Same 47 outlets, same relevance rules, same layout. The
relevance code (`relevance.py`) and dictionary (`term_dictionary.csv`) are copied from `scsdi_rss`
so this repo stands alone; keep the dictionary in step with the original.
Built 2026-12-10 after the sitemap probe (`../rss_probe/`). Current status: collector and text
archiver work on a smoke test; nothing has been run at scale.

**Stages run separately.** Each reads and writes files and assumes nothing about the next:

| Stage | Script | Reads | Writes |
|---|---|---|---|
| 0. Config | `make_sources.py` | `../scsdi_rss/sources.json`, `../rss_probe/sitemap_probe.csv` | `sources.json` |
| 1. Collect URLs | `build_sitemap.py` | `sources.json`, sitemaps | `archive/all/urls-YYYY-MM.jsonl.gz` | **Full log**: every new URL seen, relevant or not, one gz shard per month, with `date`, `date_source`, title or slug, `relevant`, `tier` (about 45 bytes a row compressed). This is what comparisons and re-tagging read |
| `archive/urls.jsonl` | Working set: the relevant rows only (feed and stage 2 read this) |
| `archive/baseline_keys.txt.gz` | Keys of undated back-catalogue URLs from each outlet's first run, so they are never reported as new. Not rows, just keys |
| `archive/seeded.json` | Outlets whose first (baseline) run is done. Undated URLs on a first run are the back catalogue and are marked `baseline` |
| `public/feed.xml`, `public/feed.json` | RSS 2.0 and JSON of relevant, non-baseline URLs first seen in the last 7 days |
| `archive/text/*.txt` | Extracted body text, named by SHA-1 of the key |
| `reports/run-*.json` | One report per run: per-source requests, entries, in-window, new, relevant, errors |
| `public/status.json` | Latest report |

A `urls.jsonl` row: `key, title, title_source (sitemap|slug), url, lastmod, pub_date, date, date_source (pub|lastmod|none), outlet, country, domain, relevant, tier, first_seen, text_archived`.

`--store relevant` skips the full log (not recommended). `--out-dir DIR` writes everything to another folder, for one-off comparison runs.
Expect the log to grow by roughly 1 MB a day.

## Relevance

If the sitemap has a title (`news:title`) it is used; otherwise the **URL slug** stands in
(`title_source = slug`). The same `relevance()` and index-page rules as the RSS pipeline run on it.
Slug tagging is a weaker signal than a headline: slugs may be truncated, lack diacritics
(`bien dong` is in the dictionary for that reason), or be numeric ids, so `relevant` here
means "the slug matches", not "the article matches". 

## Limitations (read before trusting a count)

1. **`lastmod` is not the publication date.** Most sitemaps give the last modification time.
   An article published Feb 12 and edited Mar 2 shows `lastmod` Mar 2, so a backfill window
   filtered on `lastmod` drops it. Only `news:publication_date` (`date_source = pub`) is
   a true publication date. Backfill windows are therefore approximate; the first test on
   inquirer.net found 18 URLs for a week in which it publishes hundreds.
2. **Coverage per outlet varies.** 17 outlets reach into 2025; 18 hold only recent items;
   10 have no readable sitemap and Reuters disallows sitemaps in `robots.txt`. Philstar, ABC,
   SCMP, Straits Times, BBC and Reuters, which carried many incidents, do not reach 2025.
3. **Child-sitemap choice is a heuristic.** Children are filtered by year in the name or `lastmod`
   and read oldest-modified first (`--max-children`, default 200). Outlets with paginated
   WordPress sitemaps (inquirer `post-sitemapN.xml`) need per-source handling.
4. **tuoitre.vn** has some unparseable child sitemaps (`ParseError` is logged, run continues).
5. **No deduplication across rounds with the RSS archive.** Different key (publisher URL vs Google link).
6. For **live collection from 2027**, run stage 1 on a schedule (daily, or hourly for outlets whose
   sitemap holds only the last 24-48 hours); anything not snapshotted before it rolls off is lost.



Then check Actions is enabled and run the workflow once by hand. The first run in CI is a fresh baseline
only if `archive/seeded.json` is missing; this repo ships with it from the 2026-12-10 local run.
Text archiving (stage 2) is not part of the workflow; run `archive_text.py` locally or add a job.
Three outlets with some unparseable child sitemaps (scmp google-news, thanhnien, one abc file) log an error and continue.
