# AI software news: weekly digest

Collects short news about the AI software industry from news feeds, keeps the best 30 stories each week, and builds a web page you can read in your browser.

It uses only Python's standard library, so there is nothing to install and no API key is needed.

## Run it

You need Python 3.9 or newer. Keep `news_app.py` and `feeds.json` in the same folder, then run:

```
python news_app.py --open
```

The app fetches the feeds, picks this week's stories, and opens the digest. Files are written to the `digests/` folder:

- `index.html` always shows the latest week: one lead story, then a list of titles. Tap a title to open the article, or tap the arrow (or anywhere on the row) to see its summary, topic and reading time. Use the topic filters or "Expand all" to scan faster
- `weeks.html` lists every week
- `2026-W49.html` is the digest for that week, kept as an archive
- `2026-W49.json` is the same stories as data, if you want to use them in another app
- `ai-news-2026-W49.zip` holds the same week as text files, one per story, with the title, link, source, date, topic, reading time and the publisher's summary. The links on `weeks.html` download it
- `news.db` remembers what was already picked, so stories never repeat across weeks

Running it again in the same week only tops the digest up to 30; it never adds duplicates.

## Put it online for free (GitHub Pages)

GitHub runs the app every Monday on its own servers and publishes the page at `https://YOUR-USERNAME.github.io/REPOSITORY-NAME/`. Your computer doesn't need to be on.

1. Sign up at github.com (free) and create a new **public** repository, for example `ai-news`.
2. On the repository page, click "uploading an existing file", drag in `news_app.py`, `feeds.json` and `README.md`, then click "Commit changes".
3. Go to Settings, then Pages, and under "Build and deployment" set Source to **GitHub Actions**.
4. Back on the repository page, click Add file, then Create new file. Name it exactly `.github/workflows/weekly-digest.yml`, paste in the contents of `weekly-digest.yml`, and click "Commit changes".
5. Saving that file starts the first build. Watch it in the Actions tab; it takes about a minute. Your page is then live at the address above.

After that, it updates every Monday at 07:00 UTC. To rebuild now, open the Actions tab, choose "Weekly AI news digest", and click "Run workflow". Editing `feeds.json` on GitHub also triggers a rebuild.

The page is public, which is required for free GitHub Pages. To see whether every feed is working, open `data/feed-status.json` in the repository after a run. GitHub can pause scheduled runs in a repository with no activity for 60 days; the weekly update normally prevents that, but if it happens, the Actions tab shows a button to turn it back on.

## Run it automatically on your own computer

macOS or Linux: run `crontab -e` and add this line (every Monday at 8:00):

```
0 8 * * 1 cd /path/to/ai-news-digest && /usr/bin/python3 news_app.py
```

Windows: open Task Scheduler, choose "Create Basic Task", pick "Weekly", and set the action to start `python` with the argument `news_app.py` and "Start in" set to this folder.

## Change what it collects

Everything common is in `feeds.json`:

- `articles_per_week`: how many stories per week (30)
- `days`: how far back to look (7)
- `max_per_source`: limit per outlet, so one site can't fill the whole digest (8)
- `min_score`: raise it for stricter filtering, lower it for more stories
- `max_words`: the longest article to include (1000 words, about a 4-minute read). Lower it for shorter news; set it to 0 to allow any length
- `feeds`: add or remove any RSS or Atom feed; set `"enabled": false` to pause one; add `"max_items": 6` to a feed to limit how many stories it can contribute (used for Google News, which mixes in many small sites)
- `allowed_sources` (on the Google News feed): only these outlets are used from Google News. It is set to US news outlets, so the digest only contains news from the USA; add or remove names to change that
- `blocked_sources`: outlets that are never used, such as press-release sites
- `archive`: your private full-text archive (`repo` and `workflow`). When it's set, the page shows an **Upload to Git** button that saves the week's full articles to that private repository. The first click asks for a GitHub key with access to only that repository and Actions set to "Read and write"; the key is kept in that browser only. Remove `archive` to show a "Download this week (.zip)" button instead

Changes to `feeds.json` apply to the current week on the next run: earlier picks that no longer match are removed and replaced.

Long reads are skipped: articles over `max_words`, plus features, essays, opinion pieces, reviews, podcasts and newsletters. Each story shows its reading time when its length is known. Sponsored or paid posts are skipped automatically, and market-research press releases ("market to reach $X billion at Y% CAGR") are filtered out.

To change which topics count as "AI software industry", edit the word lists near the top of `news_app.py` (`AI_RE`, `INDUSTRY_RE`, `NOISE_RE`, and `CATEGORIES`).

## If a feed fails

The app prints each feed that failed, writes the same report to `feed-status.json` (next to `news.db`), and carries on with the rest. News sites sometimes move their feed address or block automated readers; if one keeps failing, remove it or replace it with a working address in `feeds.json`.
