#!/usr/bin/env python3
"""Build docs/feed.json: one combined motorsport schedule for Race Frame.

Runs nightly on GitHub Actions. Each series in series.json is tried against its
sources in order; the first source that returns events wins. If every source for
a series fails, the events from the previous feed are kept so one bad night
never empties the frame.
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEED = os.path.join(ROOT, "docs", "feed.json")
UA = "RaceFrame/1.0 (personal motorsport schedule frame; https://github.com/frame-apps/race-frame)"
UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)
YEARS = [NOW.year, NOW.year + 1]
KEEP_PAST_DAYS = 3          # drop events that ended before this
LOG = []


def log(msg):
    print(msg, flush=True)
    LOG.append(msg)


# ---------------------------------------------------------------- http
_last_call = {}


def get(url, kind="json", pause=0.4):
    host = urllib.parse.urlparse(url).netloc
    wait = pause - (time.time() - _last_call.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.5"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                data = r.read()
            _last_call[host] = time.time()
            text = data.decode("utf-8", "replace")
            return json.loads(text) if kind == "json" else text
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            if attempt == 2:
                raise
        except Exception:
            if attempt == 2:
                raise
        time.sleep(2 * (attempt + 1))


# ---------------------------------------------------------------- event helpers
def iso(d):
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ev_timed(series, title, start, end=None, location="", session=""):
    return {"series": series, "title": title, "start": iso(start),
            "end": iso(end) if end else None, "location": location, "session": session}


def ev_dated(series, title, d1, d2=None, location=""):
    return {"series": series, "title": title, "date": d1.isoformat(),
            "endDate": (d2 or d1).isoformat(), "location": location}


def ev_end(e):
    if e.get("end"):
        return dt.datetime.fromisoformat(e["end"].replace("Z", "+00:00"))
    if e.get("start"):
        return dt.datetime.fromisoformat(e["start"].replace("Z", "+00:00")) + dt.timedelta(hours=3)
    return dt.datetime.combine(dt.date.fromisoformat(e["endDate"]), dt.time(23, 59), UTC) + dt.timedelta(hours=14)


# ---------------------------------------------------------------- source: Jolpica (F1)
def src_jolpica(series, cfg):
    out = []
    sess = [("FirstPractice", "Practice 1"), ("SecondPractice", "Practice 2"), ("ThirdPractice", "Practice 3"),
            ("SprintQualifying", "Sprint Qualifying"), ("SprintShootout", "Sprint Shootout"),
            ("Sprint", "Sprint"), ("Qualifying", "Qualifying")]
    for y in YEARS:
        try:
            j = get(f"https://api.jolpi.ca/ergast/f1/{y}.json?limit=100")
        except Exception as e:
            log(f"  jolpica {y}: {e}")
            continue
        for race in j["MRData"]["RaceTable"]["Races"]:
            gp = race["raceName"].replace(" Grand Prix", " GP")
            c = race.get("Circuit", {})
            loc = ", ".join(x for x in [c.get("circuitName"), c.get("Location", {}).get("country")] if x)
            items = [(lbl, race.get(k)) for k, lbl in sess] + [("Race", {"date": race["date"], "time": race.get("time")})]
            for lbl, o in items:
                if not o or not o.get("date"):
                    continue
                if o.get("time"):
                    st = dt.datetime.fromisoformat(f'{o["date"]}T{o["time"].replace("Z", "+00:00")}')
                    dur = 2 if lbl == "Race" else 1
                    out.append(ev_timed(series["name"], f"{gp} – {lbl}", st, st + dt.timedelta(hours=dur), loc,
                                        "race" if lbl in ("Race", "Sprint") else "practice" if "Practice" in lbl else "qualifying"))
                else:
                    d = dt.date.fromisoformat(o["date"])
                    out.append(ev_dated(series["name"], f"{gp} – {lbl}", d, d, loc))
    return out


# ---------------------------------------------------------------- source: MotoGP official site data
MOTOGP_SESSION = {"FP1": "Free Practice 1", "FP2": "Free Practice 2", "FP3": "Free Practice 3", "PR": "Practice",
                  "Q1": "Qualifying 1", "Q2": "Qualifying 2", "Q": "Qualifying", "SPR": "Sprint", "RAC": "Race",
                  "RAC1": "Race 1", "RAC2": "Race 2", "WUP": "Warm Up"}


def _mgp_time(s):
    s = s.strip()
    m = re.match(r"(.*[T ]\d\d:\d\d(?::\d\d)?)([+-]\d\d):?(\d\d)$", s)
    if m:
        s = f"{m.group(1)}{m.group(2)}:{m.group(3)}"
    return dt.datetime.fromisoformat(s.replace(" ", "T").replace("Z", "+00:00"))


def src_motogp(series, cfg):
    out = []
    for y in YEARS:
        try:
            events = get(f"https://api.motogp.pulselive.com/motogp/v1/events?seasonYear={y}", pause=1.0)
        except Exception as e:
            log(f"  motogp {y}: {e}")
            continue
        for ev in events:
            if (ev.get("type") or "").upper() != "SPORT":
                continue
            name = (ev.get("name") or ev.get("shortname") or "Grand Prix").strip()
            m = re.search(r"(?i)grand prix of (the )?(.+)$", name) or re.search(r"(?i)gran premi[oi] (?:de |del |della |di |d')?(.+)$", name)
            if m:
                name = m.group(m.lastindex) + " GP"
            if name.isupper():
                name = name.title().replace(" Gp", " GP")
            name = name if len(name) < 40 else name[:40]
            circ = ev.get("circuit") or {}
            ctry = ev.get("country")
            ctry = ctry.get("name") if isinstance(ctry, dict) else ctry
            loc = ", ".join(x for x in [circ.get("name"), circ.get("country") or ctry] if isinstance(x, str) and x)
            is_test = (ev.get("kind") or "").upper() == "TEST"
            got = 0
            for b in ev.get("broadcasts") or []:
                if (b.get("type") or "").upper() != "SESSION":
                    continue
                kind = (b.get("kind") or "").upper()
                if kind == "WARM_UP":
                    continue
                cat = (b.get("category") or {}).get("name") or "MotoGP"
                cat = cat.replace("™", "").strip()
                try:
                    st = _mgp_time(b["date_start"])
                    en = _mgp_time(b["date_end"]) if b.get("date_end") else None
                except Exception:
                    continue
                sn = (b.get("shortname") or "").upper()
                label = MOTOGP_SESSION.get(sn) or b.get("name") or sn
                if is_test:
                    label = {"FP1": "Day 1", "FP2": "Day 2", "FP3": "Day 3"}.get(sn, label)
                session = "race" if kind == "RACE" else "qualifying" if kind == "QUALIFYING" else "practice"
                out.append(ev_timed(cat, f"{name} – {label}", st, en, loc, session))
                got += 1
            if not got and ev.get("date_start") and not is_test:
                try:
                    d1 = _mgp_time(ev["date_start"]).date()
                    d2 = _mgp_time(ev["date_end"]).date() if ev.get("date_end") else d1
                    out.append(ev_dated(series["name"], name, d1, d2, loc))
                except Exception:
                    pass
    return out


# ---------------------------------------------------------------- source: TheSportsDB (free key: next event only)
def src_tsdb(series, cfg):
    j = get(f"https://www.thesportsdb.com/api/v1/json/123/eventsnextleague.php?id={cfg['id']}", pause=2.5)
    out = []
    for e in (j or {}).get("events") or []:
        t = e.get("strTime") or ""
        loc = ", ".join(x for x in [e.get("strVenue"), e.get("strCountry")] if x)
        if t and t != "00:00:00" and e.get("strTimestamp"):
            st = dt.datetime.fromisoformat(e["strTimestamp"].replace("Z", "") + "+00:00")
            out.append(ev_timed(series["name"], e.get("strEvent") or "Event", st, None, loc))
        elif e.get("dateEvent"):
            d = dt.date.fromisoformat(e["dateEvent"])
            out.append(ev_dated(series["name"], e.get("strEvent") or "Event", d, d, loc))
    return out


# ---------------------------------------------------------------- source: Wikipedia season pages
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
TOKEN = re.compile(r"(\d{4})|(\d{1,2})(?:st|nd|rd|th)?\b|([A-Za-z]+)")


def parse_date_range(text, season_years):
    """'19–21 February', 'Feb 28 – Mar 1, 2027', '9 January 2027' -> (date, date) or None."""
    text = re.sub(r"\[[^\]]*\]", " ", text).replace("\xa0", " ")
    if re.search(r"(?i)\b(cancel+ed|postponed|withdrawn)\b", text):
        return None
    days, months, years = [], [], []
    order = []
    for m in TOKEN.finditer(text):
        if m.group(1):
            years.append(int(m.group(1))); order.append("y")
        elif m.group(2):
            n = int(m.group(2))
            if 1 <= n <= 31:
                days.append(n); order.append("d")
        else:
            w = m.group(3).lower()
            if w in MONTHS:
                months.append(MONTHS[w]); order.append("m")
    if not days or not months:
        return None
    m1 = months[0]
    m2 = months[1] if len(months) > 1 else months[0]
    d1, d2 = days[0], (days[1] if len(days) > 1 else days[0])
    if len(years) >= 2:
        y1, y2 = years[0], years[1]
    elif len(years) == 1:
        y2 = years[0]
        y1 = y2 - 1 if (m1, d1) > (m2, d2) else y2
    else:
        y1 = season_year_for(m1, season_years)
        y2 = y1 + 1 if (m2, d2) < (m1, d1) else y1
    try:
        a, b = dt.date(y1, m1, d1), dt.date(y2, m2, d2)
    except ValueError:
        return None
    if b < a or (b - a).days > 40:
        b = a
    return a, b


def season_year_for(month, season_years):
    if len(season_years) == 1:
        return season_years[0]
    return season_years[0] if month >= 7 else season_years[1]


def table_grid(table):
    """Expand a wikitable into a grid of cell texts, honouring rowspan/colspan."""
    grid, pending = [], {}
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is not table:
            continue
        row, col = [], 0
        cells = tr.find_all(["td", "th"], recursive=False)
        ci = 0
        while ci < len(cells) or col in pending:
            if col in pending:
                txt, left, is_h = pending[col]
                row.append((txt, is_h))
                if left <= 1:
                    del pending[col]
                else:
                    pending[col] = (txt, left - 1, is_h)
                col += 1
                continue
            c = cells[ci]; ci += 1
            for s in c.find_all(["sup", "style"]):
                s.decompose()
            txt = " ".join(c.get_text(" ", strip=True).split())
            rs = int(re.sub(r"\D", "", c.get("rowspan", "1")) or 1)
            cs = int(re.sub(r"\D", "", c.get("colspan", "1")) or 1)
            for _ in range(min(cs, 20)):
                row.append((txt, c.name == "th"))
                if rs > 1:
                    pending[col] = (txt, rs - 1, c.name == "th")
                col += 1
        grid.append(row)
    return grid


HDR_DATE = re.compile(r"(?i)\bdates?\b")
HDR_VENUE = re.compile(r"(?i)circuit|venue|track|stadium|location|city|course|host")
HDR_NAME = re.compile(r"(?i)event|grand prix|race name|^race$|rally|name|round name|^gp$|title")
HDR_SKIP = re.compile(r"(?i)winner|pole|fastest|report|result|laps|distance|surface|ref")


def parse_calendar_tables(soup, series, season_years):
    for table in soup.select("table.wikitable"):
        grid = table_grid(table)
        if len(grid) < 3:
            continue
        hdr_i = next((i for i, r in enumerate(grid[:3]) if r and sum(h for _, h in r) >= max(2, len(r) // 2)), None)
        if hdr_i is None:
            continue
        hdr = [t for t, _ in grid[hdr_i]]
        dcol = next((i for i, h in enumerate(hdr) if HDR_DATE.search(h)), None)
        if dcol is None:  # e.g. F2: "Sprint race" / "Feature race" columns hold the dates
            rows = grid[hdr_i + 1:]
            for i in range(len(hdr)):
                vals = [r[i][0] for r in rows if len(r) > i]
                if vals and sum(1 for v in vals if parse_date_range(v, season_years)) >= max(2, 0.6 * len(vals)):
                    dcol = i
                    break
        if dcol is None:
            continue
        vcol = next((i for i, h in enumerate(hdr) if HDR_VENUE.search(h) and not HDR_SKIP.search(h)), None)
        ncol = next((i for i, h in enumerate(hdr) if HDR_NAME.search(h) and not HDR_SKIP.search(h) and i not in (dcol, vcol)), None)
        lcol = next((i for i, h in enumerate(hdr) if re.search(r"(?i)country|location|city", h) and i not in (dcol, vcol, ncol)), None)
        out, seen = [], set()
        for r in grid[hdr_i + 1:]:
            if len(r) <= dcol:
                continue
            rng = parse_date_range(r[dcol][0], season_years)
            if not rng:
                continue
            venue = r[vcol][0] if vcol is not None and vcol < len(r) else ""
            name = r[ncol][0] if ncol is not None and ncol < len(r) else ""
            place = r[lcol][0] if lcol is not None and lcol < len(r) else ""
            title = name if name and not re.fullmatch(r"[\d\s.#R-]+", name) else (venue or name or "Round")
            title = re.sub(r"\s+", " ", title)[:80]
            loc = ", ".join(x for x in [venue if venue != title else "", place] if x)[:100]
            key = (rng[0], title)
            if key in seen:
                continue
            seen.add(key)
            out.append(ev_dated(series["name"], title, rng[0], rng[1], loc))
        if len(out) >= 2:
            return out
    return []


def parse_infobox(soup, series, season_years, page_title):
    box = soup.select_one("table.infobox")
    if not box:
        return []
    rng, loc = None, ""
    for tr in box.find_all("tr"):
        th, td = tr.find("th"), tr.find("td")
        if not th or not td:
            continue
        label = th.get_text(" ", strip=True).lower()
        val = " ".join(td.get_text(" ", strip=True).split())
        if rng is None and re.search(r"\bdates?\b", label):
            rng = parse_date_range(val, season_years)
        elif not loc and re.search(r"venue|location|circuit|course|host", label):
            loc = val[:100]
    if not rng:
        return []
    title = re.sub(r"^\d{4}(–\d{2,4})?\s+", "", page_title)
    return [ev_dated(series["name"], title, rng[0], rng[1], loc)]


GENERIC = {"the", "of", "and", "s", "season", "series"}


def _words(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", text)


def title_matches(query, title):
    """Every distinctive word of the query must appear in the page title (stops '2027 NASCAR …' matching 'North West 200')."""
    need = [w for w in _words(query) if w not in GENERIC and not re.fullmatch(r"\d{2}|\d{4}", w)]
    have = set(_words(title))
    return all(w in have for w in need)


def wiki_exact(title):
    """Return the real page title if a page with exactly this title (or a redirect to it) exists."""
    j = get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "titles": title, "redirects": 1, "format": "json", "formatversion": 2}))
    pages = j.get("query", {}).get("pages", [])
    if pages and not pages[0].get("missing") and not pages[0].get("invalid"):
        return pages[0]["title"]
    return None


def wiki_find(query, year_tokens):
    exact = wiki_exact(query)
    if exact and any(exact.startswith(y) for y in year_tokens):
        return exact
    j = get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": query, "srlimit": 8, "format": "json", "formatversion": 2}))
    titles = [hit["title"] for hit in j.get("query", {}).get("search", [])]
    for t in titles:
        if any(t.startswith(y) for y in year_tokens) and "(" not in t and title_matches(query, t):
            return t
    log(f"  wiki search '{query}': no match in {titles[:5]}")
    return None


def src_wiki(series, cfg):
    out = []
    for y in YEARS:
        y2 = str(y + 1)[2:]
        for q in cfg["q"]:
            query = q.format(y=y, y2=y2, yn=y + 1)
            spans = "–" in query or "-" in query[:9]
            tokens = [f"{y}–{y2}", f"{y}-{y2}", f"{y}–{y + 1}"] if spans else [str(y)]
            try:
                title = wiki_find(query, tokens)
            except Exception as e:
                log(f"  wiki search '{query}': {e}")
                continue
            if not title:
                continue
            season_years = [y, y + 1] if spans else [y]
            try:
                html = get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                    {"action": "parse", "page": title, "prop": "text", "format": "json", "formatversion": 2, "redirects": 1}))["parse"]["text"]
            except Exception as e:
                log(f"  wiki page '{title}': {e}")
                continue
            soup = BeautifulSoup(html, "html.parser")
            evs = parse_calendar_tables(soup, series, season_years) or parse_infobox(soup, series, season_years, title)
            log(f"  wiki '{title}': {len(evs)} events")
            if evs:
                out += evs
                break
    return out


# ---------------------------------------------------------------- manual events
def load_manual():
    path = os.path.join(ROOT, "data", "manual.csv")
    if not os.path.exists(path):
        return []
    lines = [l for l in open(path, encoding="utf-8") if l.strip() and not l.lstrip().startswith("#")]
    out = []
    for r in csv.DictReader(io.StringIO("".join(lines))):
        try:
            d1 = dt.date.fromisoformat(r["date"].strip())
            d2 = dt.date.fromisoformat(r["end_date"].strip()) if (r.get("end_date") or "").strip() else d1
            if (r.get("time") or "").strip():
                tz = ZoneInfo((r.get("timezone") or "UTC").strip())
                hh, mm = map(int, r["time"].strip().split(":"))
                st = dt.datetime(d1.year, d1.month, d1.day, hh, mm, tzinfo=tz)
                out.append(ev_timed(r["series"].strip(), r["title"].strip(), st, None, (r.get("location") or "").strip()))
            else:
                out.append(ev_dated(r["series"].strip(), r["title"].strip(), d1, d2, (r.get("location") or "").strip()))
        except Exception as e:
            log(f"  manual row skipped ({e}): {r}")
    return out


# ---------------------------------------------------------------- main
SOURCES = {"jolpica": src_jolpica, "motogp": src_motogp, "tsdb": src_tsdb, "wiki": src_wiki}


def main():
    cfg = json.load(open(os.path.join(ROOT, "series.json"), encoding="utf-8"))
    old = {}
    if os.path.exists(FEED):
        try:
            for e in json.load(open(FEED, encoding="utf-8")).get("events", []):
                old.setdefault(e.get("source_series"), []).append(e)
        except Exception:
            pass

    meta = {s["name"]: s for s in cfg["series"]}
    events, report = [], []
    for s in cfg["series"]:
        log(f"{s['name']}")
        got, used, err = [], None, None
        for src in s.get("sources", []):
            try:
                got = SOURCES[src["type"]](s, src)
            except Exception as e:
                err = f"{src['type']}: {e}"
                log("  " + err)
                traceback.print_exc()
                got = []
            if got:
                used = src["type"]
                break
        status = "ok" if got else "kept" if old.get(s["name"]) else "none"
        if not got and old.get(s["name"]):
            got = old[s["name"]]
        for e in got:
            e["source_series"] = s["name"]
        events += got
        report.append({"series": s["name"], "status": status, "source": used, "events": len(got), "error": err})
        log(f"  -> {status} ({len(got)})")

    # manual rows are dropped once an automatic source has any event for that series inside the row's dates
    manual = load_manual()
    auto_days = {}
    for e in events:
        auto_days.setdefault(e["series"], set()).add(e.get("date") or (e.get("start") or "")[:10])
    for e in manual:
        d1 = e.get("date") or e["start"][:10]
        d2 = e.get("endDate") or d1
        days = auto_days.get(e["series"], set())
        if not any(d1 <= d <= d2 for d in days):
            e["source_series"] = e["series"]
            events.append(e)

    # tag group + discipline; MotoGP API produces Moto2/Moto3/etc under the MotoGP entry
    for e in events:
        m = meta.get(e["series"]) or meta.get(e["source_series"]) or {}
        g = m.get("group", "Other")
        e["groups"] = g if isinstance(g, list) else [g]
        e["disc"] = m.get("disc", "Other")

    cutoff = NOW - dt.timedelta(days=KEEP_PAST_DAYS)
    events = [e for e in events if ev_end(e) >= cutoff]
    seen, uniq = set(), []
    for e in events:
        k = (e["series"], e["title"], e.get("start") or e.get("date"))
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    uniq.sort(key=lambda e: e.get("start") or (e["date"] + "T00:00:00Z"))

    # coverage: how many upcoming events each series has, so gaps are easy to spot (and to fill)
    upcoming = {}
    for e in uniq:
        if ev_end(e) >= NOW:
            upcoming[e["source_series"]] = upcoming.get(e["source_series"], 0) + 1
    for r in report:
        r["upcoming"] = upcoming.get(r["series"], 0)
    needs = [r["series"] for r in report if not r["upcoming"]]

    os.makedirs(os.path.dirname(FEED), exist_ok=True)
    feed = {"generated": iso(NOW), "count": len(uniq), "needs_dates": needs, "sources": report, "events": uniq}
    with open(FEED, "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, indent=0, separators=(",", ":"))
    ok = sum(1 for r in report if r["status"] == "ok")
    log(f"\nWrote {len(uniq)} events; {ok}/{len(report)} series refreshed.")
    log(f"Series with no upcoming events ({len(needs)}): {', '.join(needs)}")
    for r in report:
        if r["status"] != "ok":
            log(f"  {r['status']:5} {r['series']}  {r['error'] or ''}")
    with open(os.path.join(ROOT, "docs", "build-log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(LOG) + "\n")


if __name__ == "__main__":
    sys.exit(main())
