#!/usr/bin/env python3
"""
AI software industry news: a weekly digest of short news stories.

Pulls RSS/Atom feeds, keeps stories about the AI software industry,
picks the best N (default 30) for the week, and writes an HTML page.

Standard library only (Python 3.9+). No API keys needed.

    python news_app.py            # build this week's digest
    python news_app.py --open     # build it and open it in your browser
    python news_app.py --help     # all options
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sqlite3
import sys
import time
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
USER_AGENT = "Mozilla/5.0 (compatible; AINewsDigest/1.0)"


# --------------------------------------------------------------------------
# Keyword rules: edit these to change what counts as "AI software industry"
# --------------------------------------------------------------------------
def rx(words: list[str]) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.I)


AI_RE = rx([
    r"ai", r"artificial intelligence", r"gen ?ai", r"generative", r"llms?",
    r"large language models?", r"machine learning", r"foundation models?",
    r"agentic", r"ai agents?", r"chatbots?", r"openai", r"anthropic", r"chatgpt",
    r"claude", r"gemini", r"copilot", r"mistral", r"deepmind", r"hugging ?face",
    r"perplexity", r"xai", r"grok", r"llama", r"deepseek", r"cohere", r"nvidia",
])

INDUSTRY_RE = rx([
    r"software", r"startups?", r"enterprises?", r"saas", r"platforms?",
    r"launch(?:es|ed|ing)?", r"releas(?:e|es|ed|ing)", r"unveil(?:s|ed)?",
    r"rolls? out", r"funding", r"rais(?:es|ed|ing)", r"series [a-f]",
    r"valuations?", r"acqui(?:re|res|red|sition|sitions)", r"mergers?",
    r"partner(?:s|ship|ships)?", r"revenue", r"ipo", r"investors?", r"investment",
    r"customers?", r"developers?", r"apis?", r"pricing", r"subscriptions?",
    r"market", r"earnings", r"layoffs?", r"hir(?:es|ed|ing)", r"ceo",
    r"products?", r"tools?", r"cloud", r"b2b", r"deals?", r"contracts?",
    r"regulat\w*", r"lawsuits?", r"sues?", r"antitrust", r"data cent(?:er|re)s?",
    r"chips?", r"gpus?", r"compan(?:y|ies)", r"business(?:es)?", r"industry",
])

# Shopping posts and other noise get pushed down.
NOISE_RE = rx([
    r"promo codes?", r"coupons?", r"discounts?", r"best deals?", r"on sale",
    r"black friday", r"cyber monday", r"prime day", r"gift guide", r"horoscope",
    # paid market-research press releases ("AI market to reach $X billion by 2035 at 30% CAGR")
    r"cagr", r"market size", r"market share", r"market (?:to|will|is expected to) (?:reach|hit|grow|surpass)",
    r"forecast(?:ed)? (?:to|by|through) 20\d\d", r"press release",
])

# Paid or sponsored posts are skipped entirely (checked on author, feed categories and URL).
SPONSORED_RE = re.compile(r"sponsored|partner content|paid (?:post|content)|brandvoice|advertorial"
                          r"|technology review insights", re.I)
SPONSORED_TITLE_RE = re.compile(r"^sponsored\b|[\[(]sponsored[\])]", re.I)

# Long reads are skipped: features, essays, opinion, reviews, podcasts, newsletters, and anything
# longer than max_words (feeds.json). These patterns spot the obvious ones without a word count.
LONGFORM_CATEGORY_RE = re.compile(
    r"\b(?:features?|long ?reads?|longform|opinions?|op-?eds?|essays?|reviews?|podcasts?|interviews?"
    r"|big story|backchannel|magazine|newsletters?|columns?|deep dives?|explainers?|ideas)\b", re.I)
LONGFORM_URL_RE = re.compile(
    r"/(?:features?|longform|long-reads?|opinion|op-ed|reviews?|podcasts?|magazine|interactive|newsletters?)/", re.I)
LONGFORM_TITLE_RE = re.compile(
    r"^(?:the download\b|opinion\b|review\b|podcast\b|interview\b|q&a\b)|(?:^|: )inside\b|week in review"
    r"|this week in\b|everything (?:we know|you need to know)|\bdeep dive\b|\bexplained\b|\bpodcast:", re.I)
WORDCOUNT_RE = re.compile(r'"wordCount"\s*:\s*"?(\d+)', re.I)
ARTICLE_RE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.S | re.I)
PARAGRAPH_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.S | re.I)
SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
WORDS_PER_MINUTE = 230

# First match wins, title checked before summary.
CATEGORIES = [
    ("Funding & deals", rx([r"funding", r"rais(?:es|ed)", r"series [a-f]", r"valuations?",
                            r"valued at", r"acqui(?:re|res|red|sition)", r"mergers?", r"ipo",
                            r"investors?", r"invests?", r"buys?"])),
    ("Policy & legal", rx([r"regulat\w*", r"laws?", r"lawsuits?", r"sues?", r"sued", r"courts?",
                           r"copyright", r"ftc", r"antitrust", r"ai act", r"polic(?:y|ies)",
                           r"governments?", r"bans?", r"export controls?", r"senate",
                           r"congress"])),
    ("Chips & infrastructure", rx([r"chips?", r"gpus?", r"data cent(?:er|re)s?",
                                   r"semiconductors?", r"compute", r"infrastructure",
                                   r"nvidia", r"tpus?", r"servers?"])),
    ("Launches & products", rx([r"launch(?:es|ed)?", r"unveil(?:s|ed)?", r"releas(?:e|es|ed)",
                                r"introduc(?:es|ed)", r"rolls? out", r"debuts?",
                                r"announc(?:es|ed)", r"new models?", r"updates?"])),
    ("Enterprise & work", rx([r"enterprises?", r"customers?", r"adopt\w*", r"deploy\w*",
                              r"workers?", r"jobs?", r"layoffs?", r"workforce", r"businesses",
                              r"saas", r"partner(?:s|ship|ships)?"])),
    ("Research & models", rx([r"research\w*", r"stud(?:y|ies)", r"benchmarks?", r"papers?",
                              r"open[- ]source", r"open[- ]weights?", r"reasoning",
                              r"scientists?"])),
]
DEFAULT_CATEGORY = "Industry news"

STOPWORDS = set("the a an and or of to in on for with at by from as is are was be its it this that "
                "new how why what after over into about says said will can has have".split())


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
TAG_RE = re.compile(r"<[^>]+>")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
BOILER_RE = re.compile(
    r"(The post .*? appeared first on .*$)|(Continue reading.*$)|(Read more.*$)|(Read the full.*$)"
    r"|(\[(?:…|\.\.\.|&#8230;)\])", re.I)
TRACKING_RE = re.compile(r"^(utm_|fbclid$|gclid$|mc_|cmpid$|ocid$|ref$|source$)", re.I)


def clean(text: str) -> str:
    text = html.unescape(text or "")
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)  # some feeds escape twice
    text = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def shorten(text: str, limit: int = 260) -> str:
    text = BOILER_RE.sub("", text).strip()
    if len(text) <= limit:
        return text
    out = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(sentence) + 1 > limit:
            break
        out = (out + " " + sentence).strip()
    return out or text[:limit].rsplit(" ", 1)[0] + "…"


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOPWORDS}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def norm_source(name: str) -> str:
    name = re.sub(r"\s+", " ", name.strip().lower())
    name = re.sub(r"^the ", "", name)
    return re.sub(r"\.com$", "", name)


def norm_url(url: str) -> str:
    p = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING_RE.match(k)]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", urlencode(query), ""))


def parse_date(value: str) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        d = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Feed fetching and parsing (RSS 2.0 and Atom)
# --------------------------------------------------------------------------
def local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def child_text(el, *names: str) -> str:
    found = {}
    for c in el:
        n = local(c.tag)
        if n not in found and (c.text or "").strip():
            found[n] = c.text.strip()
    for n in names:  # priority order
        if n in found:
            return found[n]
    return ""


def item_link(el) -> str:
    hrefs = []
    for c in el:
        if local(c.tag) != "link":
            continue
        if (c.text or "").strip():
            return c.text.strip()
        href = c.get("href")
        if href and c.get("rel", "alternate") == "alternate":
            return href
        if href:
            hrefs.append(href)
    guid = child_text(el, "guid", "id")
    if guid.startswith("http"):
        return guid
    return hrefs[0] if hrefs else ""


FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"


def fetch(url: str, timeout: int = 20, retries: int = 2, accept: str = FEED_ACCEPT) -> bytes:
    for attempt in range(retries + 1):
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        try:
            with urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except HTTPError as e:  # "too many requests" or a temporary outage: wait and try again
            if e.code in (429, 502, 503) and attempt < retries:
                time.sleep(10 * (attempt + 1))
                continue
            raise


def parse_feed(data: bytes, feed_name: str) -> list[dict]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        text = CTRL_RE.sub("", data.decode("utf-8", errors="replace"))
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
        root = ET.fromstring(text)

    items = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = clean(child_text(el, "title"))
        link = item_link(el)
        if not title or not link.startswith(("http://", "https://")):
            continue
        source = feed_name
        for c in el:  # Google News style: <source>Outlet name</source>
            if local(c.tag) == "source" and (c.text or "").strip():
                source = c.text.strip()
                if title.endswith(" - " + source):
                    title = title[: -len(source) - 3].strip()
        author = clean(child_text(el, "creator", "author"))
        if not author:
            for c in el:  # Atom: <author><name>...</name></author>
                if local(c.tag) == "author":
                    author = clean(child_text(c, "name"))
                    break
        categories = " ".join((c.text or c.get("term") or "") for c in el if local(c.tag) == "category")
        if (SPONSORED_RE.search(author + " " + categories) or SPONSORED_TITLE_RE.search(title)
                or "/sponsored" in link.lower()):
            continue
        summary = shorten(clean(child_text(el, "description", "summary", "encoded", "content")))
        if jaccard(tokens(summary), tokens(title + " " + source)) > 0.6:
            summary = ""  # summary only repeats the headline
        full_text = clean(child_text(el, "encoded", "content"))
        items.append({
            "title": title,
            "url": norm_url(link),
            "summary": summary,
            "source": source,
            "author": author,
            "feed": feed_name,
            "categories": categories,
            "feed_words": len(full_text.split()),
            "published_dt": parse_date(child_text(el, "pubdate", "published", "updated", "date", "issued")),
        })
    return items


# --------------------------------------------------------------------------
# Article length
# --------------------------------------------------------------------------
def is_longform(a: dict) -> bool:
    return bool(LONGFORM_CATEGORY_RE.search(a.get("categories") or "")
                or LONGFORM_URL_RE.search(urlsplit(a["url"]).path)
                or LONGFORM_TITLE_RE.search(a["title"]))


def article_text_words(page: str) -> int:
    page = SCRIPT_RE.sub(" ", page)
    best = 0
    for block in ARTICLE_RE.findall(page):
        best = max(best, sum(len(clean(p).split()) for p in PARAGRAPH_RE.findall(block)))
    return best


def measure(a: dict) -> tuple[int | None, str | None]:
    """Word count of an article: from the page's metadata, the page's text, or the feed's full text."""
    words, source = None, None
    if "news.google." not in a["url"]:  # Google News links are redirects, not the article
        try:
            page = fetch(a["url"], timeout=15, retries=0, accept="text/html,*/*;q=0.8")
            page = page[:4_000_000].decode("utf-8", errors="replace")
            m = WORDCOUNT_RE.search(page)
            if m and int(m.group(1)) >= 50:
                return int(m.group(1)), "page metadata"
            w = article_text_words(page)
            if w >= 100:
                words, source = w, "page text"
        except Exception:
            pass  # unknown length: the article is kept
    fw = a.get("feed_words") or 0
    if fw >= 150 and fw > (words or 0):
        words, source = fw, "feed text"
    return words, source


def too_long(a: dict, max_words: int) -> bool:
    return is_longform(a) or bool(a.get("words") and a["words"] > max_words)


def read_time(a: dict) -> str:
    words = a.get("words")
    return f"{max(1, round(words / WORDS_PER_MINUTE))} min read" if words else ""


# --------------------------------------------------------------------------
# Scoring and selection
# --------------------------------------------------------------------------
def score(a: dict, now: datetime, days: int) -> float:
    title, summary = a["title"], a["summary"]
    ai = 2 * len(AI_RE.findall(title)) + len(AI_RE.findall(summary))
    if ai == 0:
        return 0.0
    industry = 2 * len(INDUSTRY_RE.findall(title)) + len(INDUSTRY_RE.findall(summary))
    noise = len(NOISE_RE.findall(title + " " + summary))
    age_days = max(0.0, (now - a["published_dt"]).total_seconds() / 86400)
    fresh = max(0.0, 1 - age_days / days) * 2
    value = min(ai, 6) + min(industry, 6) * 1.2 + fresh - noise * 4
    if industry == 0:
        value -= 3
    if a.get("undated"):
        value -= 1
    return round(value, 2)


def categorize(a: dict) -> str:
    for text in (a["title"], a["summary"]):
        for name, pattern in CATEGORIES:
            if pattern.search(text):
                return name
    return DEFAULT_CATEGORY


def select(candidates: list[dict], existing: list[dict], limit: int, max_per_source: int,
           recent_titles: list[str] = (), feed_caps: dict | None = None) -> list[dict]:
    feed_caps = feed_caps or {}
    picked = list(existing)
    seen_ids = {a["id"] for a in picked}
    # Compare against this week's picks and recent weeks' picks, so a story
    # covered by a second outlet a few days later is not repeated.
    title_sets = [tokens(t) for t in recent_titles] + [tokens(a["title"]) for a in picked]
    per_source = Counter(a["source"] for a in picked)
    per_feed = Counter(a.get("feed") for a in picked)

    for enforce_cap in (True, False):  # second pass relaxes the per-source cap
        for a in candidates:
            if len(picked) >= limit:
                return picked
            if a["id"] in seen_ids:
                continue
            if enforce_cap and per_source[a["source"]] >= max_per_source:
                continue
            if a.get("feed") in feed_caps and per_feed[a["feed"]] >= feed_caps[a["feed"]]:
                continue  # per-feed caps always hold
            t = tokens(a["title"])
            if any(jaccard(t, other) >= 0.5 for other in title_sets):
                continue  # same story from another outlet
            picked.append(a)
            seen_ids.add(a["id"])
            title_sets.append(t)
            per_source[a["source"]] += 1
            per_feed[a.get("feed")] += 1
    return picked


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles(
  id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, summary TEXT,
  source TEXT, published TEXT, fetched TEXT, category TEXT, score REAL);
CREATE TABLE IF NOT EXISTS picks(
  week TEXT NOT NULL, article_id TEXT NOT NULL, PRIMARY KEY(week, article_id));
"""


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for column, kind in (("author", "TEXT"), ("feed", "TEXT"), ("words", "INTEGER"), ("length_from", "TEXT")):
        try:
            con.execute(f"ALTER TABLE articles ADD COLUMN {column} {kind}")
        except sqlite3.OperationalError:
            pass  # already there
    return con


def row_to_article(r: sqlite3.Row) -> dict:
    a = dict(r)
    a["published_dt"] = datetime.fromisoformat(a["published"])
    return a


def load_week(con, week: str) -> list[dict]:
    rows = con.execute(
        "SELECT a.* FROM picks p JOIN articles a ON a.id = p.article_id WHERE p.week = ?", (week,))
    return [row_to_article(r) for r in rows]


# --------------------------------------------------------------------------
# HTML output
# --------------------------------------------------------------------------
CSS = """
:root{--bg:#F2F4F1;--surface:#FFFFFF;--ink:#16201C;--muted:#59645F;--line:#D7DDD8;
--accent:#1E6B57;--accent-soft:#DCEBE4;
--display:"Bricolage Grotesque","Segoe UI",system-ui,sans-serif;
--body:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#111714;--surface:#18201C;--ink:#E6ECE8;
--muted:#98A49E;--line:#29332E;--accent:#7ACAB2;--accent-soft:#1F3A31;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 var(--body)}
a{color:inherit}
a:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:4px}
.wrap{max-width:780px;margin:0 auto;padding:36px 20px 80px}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:12px 20px;flex-wrap:wrap;
color:var(--muted);font-size:14px;margin-bottom:56px}
.brand{color:var(--ink);font-family:var(--display);font-size:19px;font-weight:700;text-decoration:none}
.top nav{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px}
.download{display:inline-flex;align-items:center;gap:7px;font-size:14px;font-weight:600;color:var(--accent);
text-decoration:none;border:1px solid var(--accent);border-radius:999px;padding:5px 13px}
.download:hover{background:var(--accent-soft)}
button.download{font-family:inherit;background:none;cursor:pointer}
button.download:disabled{opacity:.6;cursor:progress}
.upload-panel{margin:-32px 0 44px;padding:16px 18px;border:1px solid var(--line);border-radius:12px;background:var(--surface);max-width:64ch}
.upload-panel p{margin:0}
.upload-panel p+*{margin-top:12px}
.upload-panel a{color:var(--accent);font-weight:600;text-underline-offset:3px}
.upload-form{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.upload-form label{width:100%;font-size:14px;font-weight:600}
.upload-form input{flex:1 1 240px;min-width:0;font:inherit;font-size:15px;padding:8px 12px;border:1px solid var(--line);
border-radius:8px;background:var(--bg);color:var(--ink)}
.upload-go{font:inherit;font-size:14px;font-weight:600;padding:9px 16px;border:0;border-radius:999px;background:var(--accent);
color:var(--surface);cursor:pointer}
.upload-note{font-size:14px;color:var(--muted)}
.linkish{font:inherit;font-size:14px;color:var(--muted);background:none;border:0;padding:0;text-decoration:underline;
text-underline-offset:3px;cursor:pointer}
.weeks .download{font-family:var(--body);font-size:14px;font-weight:600}
.weeks .info{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px}
.lead{margin-bottom:64px}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;font-size:14px;color:var(--muted)}
.lead h1{font-family:var(--display);font-weight:700;font-size:clamp(30px,5.4vw,50px);line-height:1.06;
letter-spacing:-.018em;margin:14px 0 18px;text-wrap:balance}
.lead h1 a,.item h2 a{text-decoration:none}
.lead h1 a:hover{text-decoration:underline;text-decoration-thickness:3px;text-underline-offset:6px}
.lead p{font-size:19px;line-height:1.5;margin:0;max-width:60ch}
.tag{display:inline-block;font-size:12.5px;font-weight:600;padding:2px 9px;border-radius:999px;
background:var(--accent-soft);color:var(--accent)}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px;padding:0;list-style:none}
.filters button{font:inherit;font-size:14px;border:1px solid var(--line);background:var(--surface);
color:var(--ink);padding:6px 13px;border-radius:999px;cursor:pointer}
.filters button span{color:var(--muted);margin-left:4px}
.filters button[aria-pressed="true"]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.filters button[aria-pressed="true"] span{color:inherit;opacity:.7}
.list{list-style:none;margin:0;padding:0}
.item{display:grid;grid-template-columns:150px 1fr;gap:6px 28px;padding:18px 0;border-top:1px solid var(--line);cursor:pointer}
.side{display:flex;flex-direction:column;gap:2px}
.src{font-size:14px;font-weight:600}
.date{font-size:13px;color:var(--muted)}
.item h2{font-family:var(--display);font-weight:600;font-size:20px;line-height:1.25;margin:0;text-wrap:pretty}
.head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px}
.toggle{flex:none;display:grid;place-items:center;width:36px;height:36px;margin-top:-5px;padding:0;
border:1px solid var(--line);border-radius:999px;background:var(--surface);color:var(--ink);cursor:pointer}
.toggle:hover{border-color:var(--ink)}
.toggle svg{transition:transform .2s ease}
.toggle[aria-expanded="true"]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.toggle[aria-expanded="true"] svg{transform:rotate(180deg)}
.panel{padding-top:12px}
.panel-foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px 18px}
.more{font-size:14px;font-weight:600;color:var(--accent);text-underline-offset:3px}
.list-tools{display:flex;justify-content:flex-end;margin:0 0 4px}
.expand-all{font:inherit;font-size:14px;color:var(--muted);background:none;border:0;padding:8px 0;
text-decoration:underline;text-underline-offset:3px;cursor:pointer}
.expand-all:hover{color:var(--ink)}
@media (prefers-reduced-motion:reduce){.toggle svg{transition:none}}
.item h2 a:hover{text-decoration:underline;text-underline-offset:3px}
.item p{margin:0 0 10px;color:var(--muted);max-width:64ch}
.weeks{list-style:none;margin:0;padding:0}
.weeks li{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;padding:18px 0;border-top:1px solid var(--line)}
.weeks a{font-family:var(--display);font-size:22px;font-weight:600;text-decoration:none}
.weeks a:hover{text-decoration:underline;text-underline-offset:4px}
.foot{margin-top:48px;font-size:13px;color:var(--muted)}
.empty{font-size:18px;color:var(--muted)}
[hidden]{display:none!important}
@media (max-width:620px){.item{grid-template-columns:1fr}.side{flex-direction:row;gap:10px;align-items:baseline}}
"""

FILTER_JS = """
const buttons=[...document.querySelectorAll('.filters button')];
const items=[...document.querySelectorAll('.list .item')];
buttons.forEach(b=>b.addEventListener('click',()=>{
  const cat=b.dataset.cat;
  buttons.forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
  items.forEach(i=>{i.hidden=cat!=='all'&&i.dataset.cat!==cat;});
}));
const setOpen=(t,open)=>{
  t.setAttribute('aria-expanded',String(open));
  t.setAttribute('aria-label',(open?'Hide':'Show')+' summary');
  document.getElementById(t.getAttribute('aria-controls')).hidden=!open;
};
const toggles=[...document.querySelectorAll('.list .toggle')];
toggles.forEach(t=>t.addEventListener('click',()=>setOpen(t,t.getAttribute('aria-expanded')!=='true')));
items.forEach(i=>i.addEventListener('click',e=>{
  if(e.target.closest('a,button')||String(window.getSelection())) return;  // links open the article
  i.querySelector('.toggle').click();
}));
const all=document.querySelector('.expand-all');
if(all) all.addEventListener('click',()=>{
  const open=all.dataset.open!=='true';
  all.dataset.open=String(open);
  all.textContent=open?'Collapse all':'Expand all';
  toggles.forEach(t=>setOpen(t,open));
});
"""

UPLOAD_JS = """
(()=>{
const btn=document.getElementById('upload-btn'); if(!btn) return;
const panel=document.getElementById('upload-panel');
const {repo,workflow,week,label}=btn.dataset;
const STORE='ai-news-archive-key';
const api='https://api.github.com/repos/'+repo;
const runsPage='https://github.com/'+repo+'/actions/workflows/'+workflow;
const zipUrl='https://github.com/'+repo+'/blob/main/archive/ai-news-'+week+'-full-text.zip';
const getKey=()=>{try{return localStorage.getItem(STORE)||'';}catch(e){return '';}};
const setKey=v=>{try{v?localStorage.setItem(STORE,v):localStorage.removeItem(STORE);}catch(e){}};
const el=(tag,attrs,text)=>{const n=document.createElement(tag);for(const k in attrs||{})n.setAttribute(k,attrs[k]);if(text)n.textContent=text;return n;};
const link=(href,text)=>el('a',{href:href,target:'_blank',rel:'noopener'},text);
const para=(...parts)=>{const p=el('p');p.append(...parts);return p;};
const show=(...nodes)=>{panel.replaceChildren(...nodes);panel.hidden=false;};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
let busy=false;
const forget=()=>{const b=el('button',{type:'button',class:'linkish'},'Remove the saved key from this browser');
  b.addEventListener('click',()=>{setKey('');show(para('The key was removed from this browser.'));});return b;};
const retry=()=>{const b=el('button',{type:'button',class:'upload-go'},'Try again');b.addEventListener('click',upload);return b;};
function askForKey(note){
  const form=el('form',{class:'upload-form'});
  const input=el('input',{id:'upload-key',type:'password',autocomplete:'off',spellcheck:'false',placeholder:'github_pat_…',required:''});
  form.append(el('label',{for:'upload-key'},'GitHub key for '+repo),input,el('button',{type:'submit',class:'upload-go'},'Save key and upload'));
  form.addEventListener('submit',e=>{e.preventDefault();const v=input.value.trim();if(v){setKey(v);upload();}});
  show(para(note||('Upload the full articles for '+label+' to your private archive on GitHub. Paste your GitHub key once; it stays in this browser only.')),
       form, para(el('span',{class:'upload-note'},'Or '),link(runsPage,'start the upload on GitHub'),el('span',{class:'upload-note'},' and click “Run workflow”.')));
  input.focus();
}
const gh=(path,opts)=>fetch(api+path,Object.assign({},opts,{headers:{'Accept':'application/vnd.github+json',
  'Authorization':'Bearer '+getKey(),'X-GitHub-Api-Version':'2022-11-28'}}));
function refused(r){
  if(r.status===401) return askForKey('GitHub didn’t accept the saved key. It may have expired. Paste a new key to continue.');
  if(r.status===403||r.status===404) return askForKey('This key can’t start uploads in '+repo+'. Use a key for that repository with Actions set to “Read and write”.');
  show(para('GitHub returned an error ('+r.status+'). Wait a minute, then try again.'),retry());
}
async function upload(){
  if(busy) return; busy=true; btn.disabled=true;
  try{
    show(para('Starting the upload…'));
    const started=Date.now();
    let r=await gh('/actions/workflows/'+workflow+'/dispatches',{method:'POST',body:JSON.stringify({ref:'main',inputs:{week:week}})});
    if(r.status!==204) return refused(r);
    show(para('Uploading the full articles for '+label+'. This takes about a minute.'));
    let run=null;
    for(let i=0;i<60&&!(run&&run.status==='completed');i++){
      await sleep(5000);
      r=await gh('/actions/workflows/'+workflow+'/runs?event=workflow_dispatch&per_page=5');
      if(!r.ok) return refused(r);
      const runs=(await r.json()).workflow_runs||[];
      run=runs.find(x=>Date.parse(x.created_at)>=started-60000)||null;
    }
    if(run&&run.status==='completed'&&run.conclusion==='success'){
      show(para('Uploaded. The full articles for '+label+' are saved in your private archive.'),para(link(zipUrl,'Open the zip on GitHub')),forget());
    }else if(run&&run.status==='completed'){
      const where=String(run.html_url||'').startsWith('https://github.com/')?run.html_url:runsPage;
      show(para('The upload didn’t finish.'),para(link(where,'See what happened on GitHub')),retry());
    }else{
      show(para('Still uploading. Check your archive on GitHub in a few minutes.'),para(link(runsPage,'Open the archive’s uploads on GitHub')));
    }
  }catch(e){
    show(para('Couldn’t reach GitHub. Check your internet connection, then try again.'),retry());
  }finally{busy=false;btn.disabled=false;}
}
btn.addEventListener('click',()=>{ if(busy) return; getKey()?upload():askForKey(); });
})();
"""

UPLOAD_ICON = ('<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 11V3m0 0L4.5 6.5M8 3l3.5 '
               '3.5M3 13.5h10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
               'stroke-linejoin="round"/></svg>')

CHEVRON = ('<svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">'
           '<path d="M3.5 6l4.5 4.5L12.5 6" fill="none" stroke="currentColor" stroke-width="1.8" '
           'stroke-linecap="round" stroke-linejoin="round"/></svg>')


# --------------------------------------------------------------------------
# Weekly zip: one text file per story (title, link, details, publisher's summary)
# --------------------------------------------------------------------------
def zip_name(week: str) -> str:
    return f"ai-news-{week}.zip"


def story_text(a: dict) -> str:
    lines = [
        f"Title: {a['title']}",
        f"Link: {a['url']}",
        f"Source: {a['source']}",
        f"Published: {a['published_dt']:%b} {a['published_dt'].day}, {a['published_dt'].year}",
        f"Topic: {a['category']}",
    ]
    if read_time(a):
        lines.append(f"Reading time: {read_time(a)}")
    lines += ["", "Summary:", a["summary"] or "The publisher didn't include a summary. Open the link to read the article."]
    return "\n".join(lines) + "\n"


def write_zip(path: Path, week: str, picks: list[dict]) -> None:
    year, num = week.split("-W")
    monday = datetime.fromisocalendar(int(year), int(num), 1)
    stamp = (monday.year, monday.month, monday.day, 0, 0, 0)  # fixed date: same stories give the same file
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w") as z:
        for n, a in enumerate(picks, 1):
            name = re.sub(r"[^a-z0-9]+", "-", a["title"].lower())[:60].strip("-") or "story"
            info = zipfile.ZipInfo(f"ai-news-{week}/{n:02d}-{name}.txt", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, story_text(a).encode("utf-8"))
    tmp.replace(path)


DOWNLOAD_ICON = ('<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2.5v8m0 0L4.5 7M8 10.5 '
                 '11.5 7M3 13.5h10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
                 'stroke-linejoin="round"/></svg>')


def esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def day(d: datetime) -> str:
    return f"{d:%b} {d.day}"


def date_range(dates: list[datetime]) -> str:
    lo, hi = min(dates), max(dates)
    if lo.date() == hi.date():
        return f"{day(hi)}, {hi.year}"
    return f"{day(lo)} – {day(hi)}, {hi.year}"


def week_label(week: str) -> str:
    year, num = week.split("-W")
    return f"Week {int(num)}, {year}"


def page(title: str, body: str, script: str = "") -> str:
    fonts = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
             '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:'
             'opsz,wght@12..96,500;12..96,600;12..96,700&display=swap">')
    js = f"<script>{script}</script>" if script else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{esc(title)}</title>{fonts}<style>{CSS}</style></head>"
            f'<body><div class="wrap">{body}</div>{js}</body></html>')


def render_week(week: str, picks: list[dict], n_sources: int, built: datetime, archive: dict | None = None) -> str:
    year, num = week.split("-W")
    if picks and archive:
        action = (f'<button type="button" class="download" id="upload-btn" data-repo="{esc(archive["repo"])}" '
                  f'data-workflow="{esc(archive["workflow"])}" data-week="{esc(week)}" data-label="Week {int(num)}" '
                  f'aria-controls="upload-panel">{UPLOAD_ICON}Upload to Git</button>')
        panel = '<div class="upload-panel" id="upload-panel" hidden aria-live="polite"></div>'
    else:
        action = (f'<a class="download" href="{zip_name(week)}" download>{DOWNLOAD_ICON}Download this week (.zip)</a>'
                  if picks else "")
        panel = ""
    top = (f'<header class="top"><a class="brand" href="index.html">AI software news</a>'
           f'<nav><span>{esc(week_label(week))}</span><a href="weeks.html">All weeks</a>{action}</nav></header>{panel}')
    if not picks:
        body = top + '<p class="empty">No stories matched this week. Check the feed list in feeds.json and run the app again.</p>'
        return page(f"AI software news, {week_label(week)}", body)

    lead, rest = picks[0], picks[1:]
    lead_summary = f"<p>{esc(lead['summary'])}</p>" if lead["summary"] else ""
    lead_minutes = ", " + read_time(lead) if read_time(lead) else ""
    lead_html = (f'<article class="lead"><div class="meta"><span class="tag">{esc(lead["category"])}</span>'
                 f'<span>{esc(lead["source"])}, {day(lead["published_dt"])}{lead_minutes}</span></div>'
                 f'<h1><a href="{esc(lead["url"])}" target="_blank" rel="noopener">{esc(lead["title"])}</a></h1>'
                 f"{lead_summary}</article>")

    counts = Counter(a["category"] for a in rest)
    buttons = ['<li><button type="button" data-cat="all" aria-pressed="true">All'
               f"<span>{len(rest)}</span></button></li>"]
    for name, _ in CATEGORIES + [(DEFAULT_CATEGORY, None)]:
        if counts[name]:
            buttons.append(f'<li><button type="button" data-cat="{slug(name)}" aria-pressed="false">'
                           f"{esc(name)}<span>{counts[name]}</span></button></li>")

    rows = []
    for n, a in enumerate(rest, 1):
        summary = f"<p>{esc(a['summary'])}</p>" if a["summary"] else ""
        minutes = f'<span class="date">{read_time(a)}</span>' if read_time(a) else ""
        link = f'href="{esc(a["url"])}" target="_blank" rel="noopener"'
        rows.append(
            f'<li class="item" data-cat="{slug(a["category"])}">'
            f'<div class="side"><span class="src">{esc(a["source"])}</span>'
            f'<span class="date">{day(a["published_dt"])}</span>{minutes}</div>'
            f'<div class="main"><div class="head"><h2><a {link}>{esc(a["title"])}</a></h2>'
            f'<button type="button" class="toggle" aria-expanded="false" aria-controls="story-{n}" '
            f'aria-label="Show summary">{CHEVRON}</button></div>'
            f'<div class="panel" id="story-{n}" hidden>{summary}<div class="panel-foot">'
            f'<span class="tag">{esc(a["category"])}</span>'
            f'<a class="more" {link}>Read the full article on {esc(a["source"])}</a></div></div></div></li>')

    span = date_range([a["published_dt"] for a in picks])
    foot = (f'<p class="foot">{len(picks)} stories published {span}, chosen from {n_sources} feeds. '
            f"Updated {day(built)}, {built:%H:%M} UTC.</p>")
    body = (top + lead_html + f'<ul class="filters" aria-label="Filter by topic">{"".join(buttons)}</ul>'
            + '<div class="list-tools"><button type="button" class="expand-all">Expand all</button></div>'
            + f'<ul class="list">{"".join(rows)}</ul>' + foot)
    return page(f"AI software news, {week_label(week)}", body, FILTER_JS + (UPLOAD_JS if archive else ""))


def render_archive(con, out: Path) -> str:
    weeks = con.execute("""
        SELECT p.week, COUNT(*) AS n, MIN(a.published) AS lo, MAX(a.published) AS hi
        FROM picks p JOIN articles a ON a.id = p.article_id
        GROUP BY p.week ORDER BY p.week DESC""").fetchall()
    top = '<header class="top"><a class="brand" href="index.html">AI software news</a><span>All weeks</span></header>'
    if not weeks:
        return page("AI software news", top + '<p class="empty">No digests yet. Run news_app.py to build the first one.</p>')
    rows = []
    for w in weeks:
        span = date_range([datetime.fromisoformat(w["lo"]), datetime.fromisoformat(w["hi"])])
        zip_link = (f'<a class="download" href="{zip_name(w["week"])}" download>{DOWNLOAD_ICON}Download (.zip)</a>'
                    if (out / zip_name(w["week"])).exists() else "")
        rows.append(f'<li><a href="{esc(w["week"])}.html">{esc(week_label(w["week"]))}</a>'
                    f'<span class="info"><span class="date">{w["n"]} stories, {span}</span>{zip_link}</span></li>')
    return page("AI software news", top + f'<ul class="weeks">{"".join(rows)}</ul>')


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    ap = argparse.ArgumentParser(description="Build a weekly digest of AI software industry news.")
    ap.add_argument("--feeds", default=str(HERE / "feeds.json"), help="feed list (default: feeds.json)")
    ap.add_argument("--out", default=str(HERE / "digests"), help="output folder (default: digests/)")
    ap.add_argument("--db", default=None, help="SQLite file (default: <out>/news.db)")
    ap.add_argument("--limit", type=int, help="stories per week (default from feeds.json, else 30)")
    ap.add_argument("--days", type=int, help="look back this many days (default 7)")
    ap.add_argument("--open", action="store_true", help="open the digest in your browser when done")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.feeds).read_text(encoding="utf-8"))
    limit = args.limit or cfg.get("articles_per_week", 30)
    days = args.days or cfg.get("days", 7)
    max_per_source = cfg.get("max_per_source", 8)
    min_score = cfg.get("min_score", 2.0)
    max_words = cfg.get("max_words", 1000)  # 0 turns the length limit off
    archive = cfg.get("archive")  # {"repo": "owner/name", "workflow": "file.yml"}: shows the Upload to Git button
    feeds = [f for f in cfg["feeds"] if f.get("enabled", True)]
    blocked = [b.lower() for b in cfg.get("blocked_sources", [])]
    feed_caps = {f["name"]: f["max_items"] for f in feeds if "max_items" in f}
    allowed = {f["name"]: {norm_source(x) for x in f["allowed_sources"]} for f in feeds if "allowed_sources" in f}
    feed_names = {f["name"] for f in feeds}

    def source_ok(a: dict) -> bool:
        if any(b in a["source"].lower() for b in blocked):
            return False
        if a.get("feed") in allowed and norm_source(a["source"]) not in allowed[a["feed"]]:
            return False  # e.g. Google News: only the outlets listed in allowed_sources
        return True

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    con = open_db(Path(args.db) if args.db else out / "news.db")

    now = datetime.now(timezone.utc)
    iso = now.isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    print(f"AI software news, {week_label(week)}")
    print(f"Fetching {len(feeds)} feeds...")

    def work(feed):
        try:
            return feed, parse_feed(fetch(feed["url"]), feed["name"]), None
        except Exception as e:  # one broken feed must not stop the rest
            return feed, [], f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, feeds))

    ok = [r for r in results if not r[2]]
    print(f"  {len(ok)} feeds ok, {len(results) - len(ok)} failed")
    for feed, _, err in results:
        if err:
            print(f"  ! {feed['name']}: {err[:140]}")

    window_start = now - timedelta(days=days)
    fresh: dict[str, dict] = {}
    report = []
    for feed, items, err in results:
        recent = 0
        for a in items:
            if not source_ok(a):
                continue
            if a["published_dt"] is None:
                a["published_dt"], a["undated"] = now, True
            if not (window_start <= a["published_dt"] <= now + timedelta(days=1)):
                continue
            recent += 1
            a["id"] = hashlib.sha1(a["url"].encode()).hexdigest()[:16]
            a["score"] = score(a, now, days)
            a["category"] = categorize(a)
            if a["id"] not in fresh or a["score"] > fresh[a["id"]]["score"]:
                fresh[a["id"]] = a
        report.append({"name": feed["name"], "ok": err is None, "error": err,
                       "items": len(items), f"last_{days}_days": recent})

    with con:
        con.executemany("""
            INSERT INTO articles(id,url,title,summary,source,published,fetched,category,score,author,feed)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, summary=excluded.summary,
              category=excluded.category, score=excluded.score, author=excluded.author, feed=excluded.feed""",
            [(a["id"], a["url"], a["title"], a["summary"], a["source"], a["published_dt"].isoformat(),
              now.isoformat(), a["category"], a["score"], a["author"], a["feed"]) for a in fresh.values()])

    used_before = {r[0] for r in con.execute("SELECT article_id FROM picks WHERE week != ?", (week,))}
    recent_titles = [r[0] for r in con.execute("""
        SELECT a.title FROM picks p JOIN articles a ON a.id = p.article_id
        WHERE p.week != ? AND a.published >= ?""", (week, (now - timedelta(days=21)).isoformat()))]
    candidates = sorted(
        (a for a in fresh.values() if a["score"] >= min_score and a["id"] not in used_before),
        key=lambda a: (a["score"], a["published_dt"]), reverse=True)
    existing, dropped = [], []
    for a in load_week(con, week):
        keep = a.get("feed") in feed_names and source_ok(a) and (a["score"] or 0) >= min_score
        (existing if keep else dropped).append(a)

    if max_words:  # short news only
        to_check = existing + candidates[: limit * 3]
        for a in existing:
            if a["id"] in fresh:
                a.setdefault("feed_words", fresh[a["id"]].get("feed_words"))
                a.setdefault("categories", fresh[a["id"]].get("categories"))
        stored = {r[0]: (r[1], r[2]) for r in con.execute(
            "SELECT id, words, length_from FROM articles WHERE words IS NOT NULL")}
        for a in to_check:
            if a["id"] in stored:
                a["words"], a["length_from"] = stored[a["id"]]
        need = list({a["id"]: a for a in to_check if not a.get("words") and not is_longform(a)}.values())
        if need:
            print(f"Checking the length of {len(need)} articles...")
            with ThreadPoolExecutor(max_workers=8) as pool:
                measured = {a["id"]: result for a, result in zip(need, pool.map(measure, need))}
            for a in to_check:  # the same story can be both an earlier pick and a candidate
                if a["id"] in measured:
                    a["words"], a["length_from"] = measured[a["id"]]
            with con:
                con.executemany("UPDATE articles SET words = ?, length_from = ? WHERE id = ?",
                                [(w, how, i) for i, (w, how) in measured.items() if w])
        dropped += [a for a in existing if too_long(a, max_words)]
        existing = [a for a in existing if not too_long(a, max_words)]
        before = len(candidates)
        candidates = [a for a in candidates if not too_long(a, max_words)]
        print(f"Skipped {before - len(candidates)} long reads (over {max_words} words, or features, "
              f"opinion, reviews, podcasts and newsletters)")

    if dropped:
        with con:
            con.executemany("DELETE FROM picks WHERE week = ? AND article_id = ?", [(week, a["id"]) for a in dropped])
        print(f"Removed {len(dropped)} earlier picks this week that no longer match feeds.json")
    print(f"Stories from the last {days} days: {len(fresh)}, about the AI software industry: {len(candidates)}")

    picks = select(candidates, existing, limit, max_per_source, recent_titles, feed_caps)
    new_ids = [a["id"] for a in picks if a["id"] not in {e["id"] for e in existing}]
    with con:
        con.executemany("INSERT OR IGNORE INTO picks(week, article_id) VALUES(?, ?)", [(week, i) for i in new_ids])

    picks.sort(key=lambda a: (a["score"], a["published_dt"]), reverse=True)
    print(f"This week's digest: {len(picks)} of {limit} stories ({len(new_ids)} added this run)\n")
    for i, a in enumerate(picks, 1):
        print(f"{i:>3}. [{a['source']}] {a['title']}")

    if picks:
        write_zip(out / zip_name(week), week, picks)
    week_file = out / f"{week}.html"
    week_file.write_text(render_week(week, picks, len(ok), now, archive), encoding="utf-8")
    status_file = (Path(args.db) if args.db else out / "news.db").parent / "feed-status.json"
    status_file.write_text(json.dumps({"checked": now.isoformat(timespec="seconds"), "feeds": report},
                                      indent=2), encoding="utf-8")
    (out / f"{week}.json").write_text(json.dumps(
        [{k: a.get(k, "") for k in ("title", "url", "summary", "source", "author", "feed", "category", "score",
                                    "words", "length_from")}
         | {"published": a["published_dt"].isoformat()} for a in picks], indent=2), encoding="utf-8")
    (out / "index.html").write_text(render_week(week, picks, len(ok), now, archive), encoding="utf-8")  # latest week
    (out / "weeks.html").write_text(render_archive(con, out), encoding="utf-8")
    print(f"\nDigest:  {week_file}\nLatest:  {out / 'index.html'}\nArchive: {out / 'weeks.html'}"
          + (f"\nZip:     {out / zip_name(week)}" if picks else ""))

    if args.open:
        webbrowser.open(week_file.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
