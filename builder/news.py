#!/usr/bin/env python3
"""Build docs/news.json: recent motorsport headlines tagged by series.

Runs hourly on GitHub Actions. Only headlines, source, time and link are kept;
article text is never stored.
"""
import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "news.json")
UA = "Mozilla/5.0 (compatible; RaceFrame/1.0; +https://github.com/liampwylie-wq/race-frame)"
NOW = dt.datetime.now(dt.timezone.utc)
MAX_AGE = dt.timedelta(days=4)
MAX_ITEMS = 200


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def parse_time(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return " ".join(s.split())


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        # common publisher mistakes: bare ampersands, control characters, leading junk
        text = raw.decode("utf-8", "replace")
        text = re.sub(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
        text = text[text.find("<"):]
        root = ET.fromstring(text.encode("utf-8"))
    items = []
    for el in root.iter():
        name = local(el.tag)
        if name not in ("item", "entry"):
            continue
        title, link, when = "", "", None
        for c in el:
            cn = local(c.tag)
            if cn == "title":
                title = clean(c.text)
            elif cn == "link":
                href = c.get("href")
                if href and (c.get("rel") in (None, "alternate")):
                    link = href
                elif c.text and not link:
                    link = c.text.strip()
            elif cn in ("pubDate", "published", "updated", "date") and when is None:
                when = parse_time(c.text)
        if title and link:
            items.append({"title": title, "url": link, "time": when})
    return items


def build_matchers(series_cfg, aliases):
    out = []
    for s in series_cfg["series"]:
        names = set(aliases.get(s["name"], [])) | {s["name"]}
        g = s.get("group", "Other")
        meta = {"series": s["name"], "groups": g if isinstance(g, list) else [g], "disc": s.get("disc", "Other")}
        for n in names:
            # whole-word match; short all-caps aliases (F1, SX, AFT) must match case-sensitively
            flags = 0 if (n.isupper() and len(n) <= 4) else re.I
            out.append((re.compile(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", flags), meta))
    for extra in ("Moto2", "Moto3"):
        if not any(m[1]["series"] == extra for m in out):
            out.append((re.compile(r"\b" + extra + r"\b"), {"series": extra, "groups": ["Bikes"], "disc": "Circuit"}))
    return out


def tag(title, matchers):
    tags, seen = [], set()
    for rx, meta in matchers:
        if meta["series"] not in seen and rx.search(title):
            seen.add(meta["series"])
            tags.append(meta)
    return tags


def norm(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def main():
    cfg = json.load(open(os.path.join(ROOT, "news-sources.json"), encoding="utf-8"))
    series_cfg = json.load(open(os.path.join(ROOT, "series.json"), encoding="utf-8"))
    matchers = build_matchers(series_cfg, cfg.get("aliases", {}))

    items, report = [], []
    for f in cfg["feeds"]:
        try:
            got = parse_feed(fetch(f["url"]))
            fresh = 0
            for it in got:
                if it["time"] and NOW - it["time"] > MAX_AGE:
                    continue
                it["source"] = f["name"]
                it["group"] = f.get("group")
                items.append(it)
                fresh += 1
            report.append({"name": f["name"], "ok": True, "items": fresh})
            print(f"{f['name']}: {len(got)} items, {fresh} recent")
        except Exception as e:
            report.append({"name": f["name"], "ok": False, "error": str(e)[:150]})
            print(f"{f['name']}: FAILED {e}")

    seen_url, seen_title, out = set(), set(), []
    for it in sorted(items, key=lambda x: x["time"] or NOW, reverse=True):
        k = norm(it["title"])
        if it["url"] in seen_url or k in seen_title:
            continue
        seen_url.add(it["url"]); seen_title.add(k)
        out.append({"title": it["title"], "url": it["url"], "source": it["source"],
                    "time": (it["time"] or NOW).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "tags": tag(it["title"], matchers) or ([{"series": "", "groups": [it["group"]], "disc": ""}] if it.get("group") else [])})
        if len(out) >= MAX_ITEMS:
            break

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump({"generated": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "sources": report, "items": out},
                  fh, ensure_ascii=False, separators=(",", ":"))
    ok = sum(1 for r in report if r["ok"])
    print(f"\nWrote {len(out)} headlines from {ok}/{len(report)} feeds.")


if __name__ == "__main__":
    sys.exit(main())
