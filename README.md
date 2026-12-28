# SCSDI sitemap pipeline

Sibling of `../scsdi_rss` (Google News RSS). It collects article URLs from each outlet's own
**sitemaps** instead of Google. Same 47 outlets, same dictionary (matched as whole words here), same layout. The
relevance code (`relevance.py`) and dictionary (`term_dictionary.csv`) are copied from `scsdi_rss`
so this repo stands alone; keep the dictionary in step with the original.
Built 2026-12-10 after the sitemap probe (`../rss_probe/`). The collector has run on GitHub Actions since
2026-12-15; the text archiver has only been smoke-tested.

**Schedule** (`.github/workflows/build-sitemap.yml`): a full run every 6 hours, plus an hourly `--feeds-only` run
for outlets that only offer a short RSS feed. Outlets are read in parallel, one request at a time each.
Every run lists `silent_outlets` in its report and as a warning on the Actions page: outlets with no new
URL in 7 days, which usually means the source is dead or misconfigured. Fix those in `OVERRIDES` in
`make_sources.py`, then rerun it.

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

Terms match **whole words** here (since 2026-12-28), unlike the RSS pipeline, which matches anywhere in the headline.
Accent-free slugs made `hoang sa` match `khoang san` (minerals) and `truong sa` match `thi truong sach`. A plural s
still counts (`islands`, `Spratlys`). Chinese and Japanese terms still match anywhere, since those languages have no
spaces between words. Each run re-applies the rule to `archive/urls.jsonl`; the full log keeps the tag from the day it was collected.

## Outlets that return nothing

**China Daily, People's Daily, The Star and VOA Vietnam**: their sitemaps can be read but return no articles
(checked 2026-12-27). Only the Google News pipeline covers them, so a zero here says nothing about their coverage.
They are still crawled in case that changes, and are marked in the `note` field of `sources.json`.

## Limitations (read before trusting a count)

1. **`lastmod` is not the publication date.** Most sitemaps give the last modification time.
   An article published Feb 12 and edited Mar 2 shows `lastmod` Mar 2, so a backfill window
   filtered on `lastmod` drops it. Only `news:publication_date` (`date_source = pub`) is
   a true publication date. Backfill windows are therefore approximate; the first test on
   inquirer.net found 18 URLs for a week in which it publishes hundreds.
2. **Coverage per outlet varies.** 17 outlets reach into 2025; 18 hold only recent items;
   several were switched to RSS or a different sitemap on 2026-12-27 (`OVERRIDES` in `make_sources.py`).
   Not collected: Tempo, PNA, RFI, Gatra, Takungpao (nothing readable) and Reuters (`robots.txt`). Read but
   yielding no articles: the four outlets above. Use the Google News pipeline for these. Philstar, ABC,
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
