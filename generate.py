#!/usr/bin/env python3
"""
Build an RSS feed of Corey McLaughlin's Stansberry Digest issues for
JournoPortfolio's "Article Feeds" importer.

Steps:
  1. Read the Digest sitemap(s) for the current (and, in January, previous) year.
  2. Open each recent article and keep the ones whose byline is the configured author.
  3. Clean the title, take the Digest subtitle as the excerpt, and pick tags.
  4. Make a thumbnail: Cloudflare Workers AI (free tier) if keys are set,
     otherwise a branded title card made locally with Pillow.
  5. Write docs/feed.xml (served by GitHub Pages) and remember what was done
     in data/articles.json so nothing is processed twice.

No paid services. Standard library + Pillow only.
"""
import base64
import datetime as dt
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
TOPICS = json.loads((ROOT / "topics.json").read_text())
STATE_FILE = ROOT / "data" / "articles.json"
DOCS = ROOT / "docs"
IMAGES = DOCS / "images"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


# ---------------------------------------------------------------- helpers
def get(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"GET failed {url}: {last}")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- 1. find
def recent_urls(today):
    years = {today.year}
    if today.month == 1:
        years.add(today.year - 1)
    cutoff = today - dt.timedelta(days=CONFIG["lookback_days"])
    start = dt.date.fromisoformat(CONFIG["start_date"])
    out = []
    for y in sorted(years):
        xml = get(f"https://stansberryresearch.com/stansberry-digest/{y}/sitemap.xml")
        for loc, lastmod in re.findall(r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", xml):
            d = dt.date.fromisoformat(lastmod[:10])
            if d >= cutoff and d >= start:
                out.append(loc.strip())
    return out


# ---------------------------------------------------------------- 2. parse
def parse_article(url):
    page = get(url)
    data = None
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            obj = json.loads(block)
        except json.JSONDecodeError:
            continue
        for o in obj if isinstance(obj, list) else [obj]:
            if isinstance(o, dict) and o.get("@type") in ("Article", "NewsArticle"):
                data = o
                break
        if data:
            break
    if not data:
        return None

    authors = data.get("author") or []
    if isinstance(authors, dict):
        authors = [authors]
    names = [a.get("name", "") for a in authors if isinstance(a, dict)]

    m = re.search(r'<meta name="description" content="([^"]*)"', page) or \
        re.search(r'<meta property="og:description" content="([^"]*)"', page)
    excerpt = html.unescape(m.group(1)).strip() if m else ""

    # article body text (rough, good enough for tagging and image prompts)
    body_html = page
    am = re.search(r"<article.*?</article>", page, re.S)
    if am:
        body_html = am.group(0)
    paras = []
    for p in re.findall(r"<p[^>]*>(.*?)</p>", body_html, re.S):
        t = html.unescape(re.sub(r"<[^>]+>", "", p)).strip()
        if len(t) > 40 and "@context" not in t:
            paras.append(t)

    return {
        "url": url,
        "authors": names,
        "title": clean_title(data.get("headline", "")),
        "date": (data.get("datePublished") or "")[:10],
        "excerpt": excerpt,
        "body": "\n".join(paras),
    }


def clean_title(t):
    t = html.unescape(t or "")
    t = re.sub(r"\s*\|\s*Stansberry Research\s*$", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if t.isupper():  # SHOUTING HEADLINE -> Title Case
        t = t.title()
    return t


# ---------------------------------------------------------------- 3. tags
TICKER_RE = re.compile(
    r"\b((?:[A-Z][\w&.'’-]*\s+){0,3}[A-Z][\w&.'’-]*)\s+\((?:NYSE:\s*|Nasdaq:\s*)?([A-Z]{1,5}(?:\.[A-Z])?)\)")
LEADING_JUNK = {"The", "And", "Or", "But", "Shares", "Like", "Of", "In", "On", "With", "From", "As", "At", "By", "For", "To"}


def companies(text):
    found = []
    for name, _ticker in TICKER_RE.findall(text):
        words = name.split()
        while words and words[0] in LEADING_JUNK:
            words = words[1:]
        n = re.sub(r"['’]s?$", "", " ".join(words)).strip()
        if 2 < len(n) < 40 and n not in found:
            found.append(n)
    return found


def pick_tags(a):
    tags = list(CONFIG["always_tags"])
    head = f"{a['title']}\n{a['excerpt']}"
    body = a["body"]
    scored = []
    for tag, keywords in TOPICS.items():
        hits_head = hits_body = 0
        for kw in keywords:
            flags = 0 if kw.isupper() or any(c.isupper() for c in kw[1:]) else re.I
            pat = re.compile(r"(?<![\w-])" + re.escape(kw) + r"(?![\w-])", flags)
            hits_head += len(pat.findall(head))
            hits_body += len(pat.findall(body))
        score = hits_head * 5 + hits_body
        if hits_head or hits_body >= 3:
            scored.append((score, tag))
    for _, tag in sorted(scored, reverse=True):
        if tag not in tags:
            tags.append(tag)
    # companies mentioned with a ticker, most-mentioned first
    comp = companies(body)
    comp.sort(key=lambda c: -(head.count(c) * 5 + body.count(c)))
    for c in comp:
        if c not in tags and not any(c.lower() == t.lower() for t in tags):
            tags.append(c)
    return tags[: CONFIG["max_tags"]]


# ---------------------------------------------------------------- 4. images
MOTIFS = [
    "a lone ship on a stormy sea", "a city skyline at dusk", "a vast chessboard", "a balance scale",
    "a lighthouse in fog", "a winding mountain road", "a glowing circuit-board landscape",
    "a stormy sky over open plains", "a bridge under construction", "an ornate clock mechanism",
    "a desert with long shadows", "a rocket launch", "a frozen lake cracking", "a vintage trading floor, empty",
    "a garden in different seasons", "a tightrope stretched between towers", "an ocean wave cresting",
    "a maze seen from above", "a forest at sunrise", "stacked gold bars in dramatic light",
]
PALETTES = ["deep blues and gold", "teal and orange", "emerald and black", "crimson and charcoal",
            "soft dawn pastels", "silver and midnight blue", "warm amber and brown"]


def image_prompt(a):
    # only conceptual topics go into the picture -- no company or person names (avoids logos/likenesses)
    named = {"Nvidia", "Jensen Huang", "Apple", "Microsoft", "Alphabet", "Amazon", "Meta", "Tesla", "OpenAI",
             "Anthropic", "Oracle", "Berkshire Hathaway", "Donald Trump", "Dan Ferris", "Mailbag",
             "Stansberry Investor Hour", "Federal Reserve"}
    topics = [t for t in a.get("tags", []) if t in TOPICS and t not in named
              and t not in CONFIG["always_tags"]][:4]
    if "Federal Reserve" in a.get("tags", []):
        topics.insert(0, "central banking")
    topic_txt = ", ".join(topics) if topics else "the stock market"
    h = sum(ord(c) for c in a.get("url", a.get("title", "")))
    motif = MOTIFS[h % len(MOTIFS)]
    palette = PALETTES[(h // len(MOTIFS)) % len(PALETTES)]
    return (f"{CONFIG['image_style']} Scene: {motif}, as a symbolic visual metaphor for "
            f"{topic_txt}. Color palette: {palette}. "
            "No people, no faces, no human figures. "
            "Purely visual: no text, no words, no letters, no numbers, no logos, no signs, no captions.")


def cloudflare_image(prompt):
    acct = os.environ.get("CF_ACCOUNT_ID", "").strip()
    token = os.environ.get("CF_API_TOKEN", "").strip()
    if not (acct and token):
        return None
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    body = json.dumps({"prompt": prompt[:2000], "steps": 6}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read())
        b64 = (res.get("result") or {}).get("image")
        return base64.b64decode(b64) if b64 else None
    except urllib.error.HTTPError as e:
        log("Cloudflare error", e.code, e.read()[:300])
    except Exception as e:  # noqa: BLE001
        log("Cloudflare error", e)
    return None


def to_landscape_jpeg(raw, w=1200, h=675):
    from PIL import Image
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    r = max(w / im.width, h / im.height)
    im = im.resize((round(im.width * r), round(im.height * r)), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    im = im.crop((left, top, left + w, top + h))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85, optimize=True)
    return buf.getvalue()


def _font(size, bold=True):
    from PIL import ImageFont
    names = (["DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf"] if bold
             else ["DejaVuSans.ttf", "LiberationSans-Regular.ttf"])
    for base in ["/usr/share/fonts/truetype/dejavu/", "/usr/share/fonts/truetype/liberation/", ""]:
        for n in names:
            try:
                return ImageFont.truetype(base + n, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def title_card(a, w=1200, h=675):
    from PIL import Image, ImageDraw
    c1, c2 = CONFIG["card_colors"]
    c1 = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    c2 = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):  # vertical gradient
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    accent = CONFIG["card_accent"]
    d.rectangle([70, 90, 190, 98], fill=accent)
    small = _font(28, bold=False)
    d.text((70, 120), CONFIG["card_label"].upper(), font=small, fill=(220, 225, 235))

    size = 72
    while size > 34:
        f = _font(size)
        lines, line = [], ""
        for word in a["title"].split():
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=f) <= w - 140:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
        if len(lines) * size * 1.2 <= h - 300:
            break
        size -= 4
    y = 200
    for ln in lines:
        d.text((70, y), ln, font=f, fill="white")
        y += int(size * 1.2)
    try:
        when = dt.date.fromisoformat(a["date"]).strftime("%B %-d, %Y")
    except ValueError:
        when = a["date"]
    d.text((70, h - 80), f"{CONFIG['author']}  ·  {when}", font=small, fill=(200, 205, 215))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88, optimize=True)
    return buf.getvalue()


def make_image(a, slug):
    IMAGES.mkdir(parents=True, exist_ok=True)
    raw = cloudflare_image(image_prompt(a))
    if raw:
        data, source = to_landscape_jpeg(raw), "cloudflare"
    else:
        data, source = title_card(a), "card"
    name = f"{slug}.jpg"
    (IMAGES / name).write_bytes(data)
    return name, source


# ---------------------------------------------------------------- 5. feed
def write_feed(state):
    base = CONFIG["site_url"].rstrip("/")
    items = sorted(state.values(), key=lambda x: x["date"], reverse=True)[: CONFIG["feed_size"]]
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">',
        "<channel>",
        f"<title>{escape(CONFIG['author'])} – Stansberry Digest</title>",
        "<link>https://stansberryresearch.com/stansberry-digest/archive</link>",
        f"<description>Stansberry Digest issues by {escape(CONFIG['author'])}</description>",
        "<language>en-us</language>",
        f"<lastBuildDate>{format_datetime(dt.datetime.now(dt.timezone.utc))}</lastBuildDate>",
    ]
    for it in items:
        img = f"{base}/images/{it['image']}"
        y, m, d = (int(x) for x in it["date"].split("-"))
        pub = format_datetime(dt.datetime(y, m, d, 17, 0, tzinfo=dt.timezone.utc))
        out += [
            "<item>",
            f"<title>{escape(it['title'])}</title>",
            f"<link>{escape(it['url'])}</link>",
            f'<guid isPermaLink="true">{escape(it["url"])}</guid>',
            f"<pubDate>{pub}</pubDate>",
            f"<dc:creator>{escape(CONFIG['author'])}</dc:creator>",
            f"<description>{escape(it['excerpt'])}</description>",
            f"<content:encoded><![CDATA[<p><img src=\"{img}\" alt=\"\" /></p><p>{html.escape(it['excerpt'])}</p>]]></content:encoded>",
            *[f"<category>{escape(t)}</category>" for t in it["tags"]],
            f'<enclosure url="{escape(img)}" type="image/jpeg" length="{it.get("image_bytes", 0)}" />',
            f'<media:content url="{escape(img)}" medium="image" type="image/jpeg" width="1200" height="675" />',
            f'<media:thumbnail url="{escape(img)}" width="1200" height="675" />',
            "</item>",
        ]
    out += ["</channel>", "</rss>", ""]
    (DOCS / "feed.xml").write_text("\n".join(out), encoding="utf-8")


# ---------------------------------------------------------------- main
def main():
    today = dt.datetime.now(dt.timezone.utc).date()
    state = load_state()
    cf_ready = bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))
    changed = False

    urls = recent_urls(today)
    log(f"{len(urls)} recent Digest URLs in sitemap")
    for url in urls:
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        if slug in state:
            continue
        if slug in CONFIG.get("skip_slugs", []):
            continue
        try:
            a = parse_article(url)
        except Exception as e:  # noqa: BLE001
            log("skip (fetch error)", url, e)
            continue
        if not a or CONFIG["author"] not in a["authors"]:
            continue
        a["tags"] = pick_tags(a)
        name, source = make_image(a, slug)
        a.pop("body")
        a.update(image=name, image_source=source, image_bytes=(IMAGES / name).stat().st_size, image_version=1,
                 prompt_version=CONFIG.get("image_prompt_version", 1))
        state[slug] = a
        changed = True
        log(f"+ {a['date']}  {a['title']}  [{source}]  tags={a['tags']}")

    # upgrade title cards to AI images once Cloudflare keys exist, and redo recent
    # AI images when the image style changes (bump image_prompt_version in config.json)
    if cf_ready:
        pv = CONFIG.get("image_prompt_version", 1)
        recent = (today - dt.timedelta(days=CONFIG.get("regenerate_days", 7))).isoformat()
        for slug, a in state.items():
            if a.get("prompt_version") != pv and a["date"] >= recent:
                a["image_source"] = "card"
                a["prompt_version"] = pv
            if a.get("image_source") == "card":
                raw = cloudflare_image(image_prompt(a))
                if raw:
                    v = a.get("image_version", 1) + 1
                    (IMAGES / a["image"]).unlink(missing_ok=True)
                    a["image"] = f"{slug}-v{v}.jpg"
                    (IMAGES / a["image"]).write_bytes(to_landscape_jpeg(raw))
                    a.update(image_source="cloudflare", image_bytes=(IMAGES / a["image"]).stat().st_size,
                             image_version=v)
                    changed = True
                    log(f"~ upgraded image for {a['title']}")

    if changed or not (DOCS / "feed.xml").exists():
        save_state(state)
        write_feed(state)
        log("feed written")
    else:
        log("no changes")


if __name__ == "__main__":
    main()
