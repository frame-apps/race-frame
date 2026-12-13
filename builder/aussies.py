#!/usr/bin/env python3
"""Build docs/aussies.json: every Australian in the standings of every series in series.json.

No hand-kept rider list. Nationality comes from the data itself:
  * Formula 1   - Jolpica driver standings (nationality field)
  * MotoGP/Moto2/Moto3 - MotoGP results API (rider country)
  * everything else    - Wikipedia season page standings tables, where an Australian
                         is any row whose rider/driver has the Australian flag icon.

Uses the current season if it has standings yet, otherwise last season's final table.
Runs nightly after build.py. If a series fails, its entry from the previous file is kept.
"""
import datetime as dt
import json
import os
import re
import sys
import traceback
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build as B  # reuse http, Wikipedia search and table helpers
from bs4 import BeautifulSoup

OUT = os.path.join(B.ROOT, "docs", "aussies.json")
NOW = B.NOW
LOG = []

# Series where nearly everyone is Australian: only keep the top of the table.
DOMESTIC_TOP = 5
DOMESTIC = {"ASBK", "AUSMX", "Supercars", "Australian Supercross", "Australian Off Road"}
# One-off events with no points table worth showing.
SKIP = {"Isle of Man TT", "North West 200", "Ulster Grand Prix", "Macau Grand Prix", "Motocross des Nations",
        "Speedway of Nations", "Daytona 200", "Dakar Rally", "ISDE"}

POS_H = re.compile(r"(?i)^(pos\.?|position|rank|place)$")
NAME_H = re.compile(r"(?i)\b(rider|riders|driver|drivers|name|crew)\b")
PTS_H = re.compile(r"(?i)^(pts\.?|points|total|pts)$")
NOT_ROUND_H = re.compile(r"(?i)^(no\.?|#|team|teams|bike|motorcycle|manufacturer|make|car|entrant|class|nat\.?|nationality|pen\.?|gap|wins?)$")
GENERIC_HEAD = re.compile(r"(?i)standing|championship|classification|results|scoring|points|riders|drivers|overall")
WANT_HEAD = re.compile(r"(?i)standing|championship|classification")
FLAG = "Flag_of_Australia"
DEBUG_DONE = []


def log(m):
    print(m, flush=True)
    LOG.append(m)


def clean_name(s):
    s = re.sub(r"\[[^\]]*\]", "", s)
    s = re.sub(r"\(.*?\)", "", s)
    return " ".join(s.replace("†", "").replace("‡", "").split()).strip(" *")


def as_pos(s):
    m = re.match(r"^\s*(\d+)", s or "")
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- F1
def f1(series):
    j = B.get("https://api.jolpi.ca/ergast/f1/current/driverStandings.json")
    lists = j["MRData"]["StandingsTable"]["StandingsLists"]
    if not lists:
        return None
    season = lists[0]["season"]
    last = {}
    try:
        r = B.get("https://api.jolpi.ca/ergast/f1/current/last/results.json")["MRData"]["RaceTable"]["Races"]
        if r:
            gp = r[0]["raceName"].replace(" Grand Prix", " GP")
            for x in r[0]["Results"]:
                last[x["Driver"]["driverId"]] = f'{"P" + x["position"] if x.get("positionText", "").isdigit() else x.get("positionText") or x.get("status")} {gp}'
    except Exception as e:
        log(f"  f1 last results: {e}")
    riders = []
    for d in lists[0]["DriverStandings"]:
        drv = d["Driver"]
        if drv.get("nationality") == "Australian":
            riders.append({"name": f'{drv["givenName"]} {drv["familyName"]}', "pos": as_pos(d.get("position") or d.get("positionText")),
                           "pts": d.get("points"), "last": last.get(drv["driverId"], "")})
    return [{"cls": "", "season": season, "source": "Jolpica (Ergast)", "url": f"https://www.formula1.com/en/results/{season}/drivers", "riders": riders}]


# ---------------------------------------------------------------- MotoGP API (MotoGP, Moto2, Moto3)
def motogp(series):
    api = "https://api.motogp.pulselive.com/motogp/v1/results"
    seasons = B.get(f"{api}/seasons", pause=1.0)
    seasons = sorted([s for s in seasons if int(s.get("year", 0)) <= NOW.year], key=lambda s: -int(s["year"]))
    out = []
    for s in seasons[:2]:
        cats = B.get(f"{api}/categories?seasonUuid={s['id']}", pause=1.0)
        for c in cats:
            cname = (c.get("name") or "").replace("™", "").strip()
            if cname not in ("MotoGP", "Moto2", "Moto3"):
                continue
            st = B.get(f"{api}/standings?seasonUuid={s['id']}&categoryUuid={c['id']}", pause=1.0)
            rows = st.get("classification") or []
            if not rows:
                continue
            riders = []
            for row in rows:
                rd = row.get("rider") or {}
                iso = ((rd.get("country") or {}).get("iso") or "").upper()
                if iso == "AU":
                    riders.append({"name": rd.get("full_name") or rd.get("name", ""), "pos": row.get("position"),
                                   "pts": row.get("points"), "last": ""})
            out.append({"cls": cname, "season": str(s["year"]), "source": "MotoGP results",
                        "url": "https://www.motogp.com/en/world-standing", "riders": riders})
        if out:
            break
    return out or None


# ---------------------------------------------------------------- Wikipedia standings tables
def heading_context(table):
    """Outline ancestry of the table: nearest heading, then each enclosing higher-level heading."""
    heads, level = [], 9
    for h in table.find_all_previous(["h2", "h3", "h4", "h5"], limit=12):
        lv = int(h.name[1])
        if lv < level:
            heads.append(" ".join(h.get_text(" ", strip=True).split()))
            level = lv
        if lv == 2:
            break
    return heads


def class_label(heads):
    """A class heading (MX2, Moto2, Enduro 1) only counts if it sits inside the standings section."""
    for i, h in enumerate(heads):
        if not GENERIC_HEAD.search(h):
            return h if len(h) < 30 and any(WANT_HEAD.search(x) for x in heads[i + 1:]) else ""
    return ""


def num(v):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*$", re.sub(r"\[.*?\]", "", v or ""))
    return float(m.group(1)) if m else None


def points_column(data, pts_c, ncols, name_c):
    """Pick the column whose numbers fall as position rises (the real points total)."""
    def score(c):
        vals = [num(r[c][0]) if c < len(r) else None for _, r in data]
        vals = [v for v in vals if v is not None]
        if len(vals) < max(3, len(data) * 0.6):
            return 0
        ok = sum(1 for a, b in zip(vals, vals[1:]) if a >= b)
        return ok / max(1, len(vals) - 1)
    best = pts_c
    if score(pts_c) >= 0.9:
        return pts_c
    for c in range(ncols - 1, name_c, -1):
        if score(c) >= 0.9:
            return c
    return best


def parse_standings(html):
    soup = BeautifulSoup(html, "html.parser")
    tables = []
    for t in soup.find_all("table", class_="wikitable"):
        heads = heading_context(t)
        if not any(WANT_HEAD.search(h) for h in heads[:3]):
            continue
        grid = B.table_grid(t)
        trs = [tr for tr in t.find_all("tr") if tr.find_parent("table") is t]
        hdr_i = None
        for i, row in enumerate(grid[:4]):
            texts = [c[0] for c in row]
            if any(POS_H.match(x) for x in texts) and any(NAME_H.search(x) for x in texts):
                hdr_i = i
                break
        if hdr_i is None:
            continue
        hdr = [c[0] for c in grid[hdr_i]]
        pos_c = next(i for i, x in enumerate(hdr) if POS_H.match(x))
        name_c = next(i for i, x in enumerate(hdr) if NAME_H.search(x))
        pts_c = max([i for i, x in enumerate(hdr) if PTS_H.match(x)] or [len(hdr) - 1])
        # header text per column: the deepest header row above the data (round codes sit on the last header row)
        last_hdr = hdr
        for row in grid[hdr_i + 1:hdr_i + 3]:
            if row and all(c[1] for c in row):
                last_hdr = [c[0] for c in row]
        round_cols = [i for i in range(name_c + 1, pts_c) if i < len(hdr) and not NOT_ROUND_H.match(hdr[i])]
        data = []
        for r, tr in enumerate(trs):
            if r <= hdr_i or r >= len(grid):
                continue
            row = grid[r]
            if len(row) <= max(pos_c, name_c) or all(c[1] for c in row) or as_pos(row[pos_c][0]) is None:
                continue
            data.append((as_pos(row[pos_c][0]), row))
        data.sort(key=lambda x: x[0])
        pts_c = points_column(data, pts_c, max(len(r) for _, r in data) if data else 0, name_c)
        round_cols = [i for i in round_cols if i < pts_c]
        rows, total = [], 0
        for r, tr in enumerate(trs):
            if r <= hdr_i or r >= len(grid):
                continue
            row = grid[r]
            if len(row) <= max(pos_c, name_c) or all(c[1] for c in row):
                continue
            pos = as_pos(row[pos_c][0])
            if pos is None:
                continue
            total += 1
            if FLAG not in str(tr):
                continue
            namecell = row[name_c][0]
            names = []
            for img in tr.find_all("img"):
                if FLAG not in (img.get("src") or "") + (img.get("srcset") or ""):
                    continue
                flag = img.find_parent("span", class_="flagicon") or img.find_parent("a") or img
                inside = set(id(x) for x in flag.find_all("a"))
                for a in flag.find_all_next("a", limit=5):
                    if id(a) in inside or a.find("img"):
                        continue
                    nm = clean_name(a.get_text(" ", strip=True))
                    if nm and nm in namecell:
                        names.append(nm)
                    break
            if not names and str(tr).count(FLAG) - str(tr).count(FLAG + "_%28converted%29.svg/") // 2 >= 1 and namecell.count(" ") <= 4:
                lone = clean_name(namecell)
                if lone and not re.search(r"\d", lone):
                    names.append(lone)
            if not names:
                if not DEBUG_DONE:
                    DEBUG_DONE.append(1)
                    log("  debug: AUS flag row without a name match: " + str(tr)[:600])
                continue
            pts = row[pts_c][0] if pts_c < len(row) else ""
            last = ""
            for i in reversed(round_cols):
                v = row[i][0].strip() if i < len(row) else ""
                v = v.split(" ")[0] if re.match(r"^\d+\s", v) else v
                if v and v not in ("-", "—", "–") and (v.isdigit() or re.fullmatch(r"(?i)ret|dns|dnf|dsq|dnq|nc|wd|ex|inj|c", v)):
                    top = hdr[i] if i < len(hdr) else ""
                    sub = last_hdr[i] if i < len(last_hdr) else ""
                    col = top if not sub or sub == top else (f"{top} {sub}" if len(top) <= 5 else sub)
                    last = (("P" + v) if v.isdigit() else v) + (f" ({col})" if col and len(col) <= 12 else "")
                    break
            for nm in dict.fromkeys(names):
                rows.append({"name": nm, "pos": pos, "pts": re.sub(r"\[.*?\]", "", pts).strip(), "last": last})
        if total:
            tables.append({"cls": class_label(heads), "riders": rows, "total": total})
    return tables


def wiki_standings(series, cfg):
    for y in (NOW.year, NOW.year - 1):
        y2 = str(y + 1)[2:]
        for q in cfg["q"]:
            query = q.format(y=y, y2=y2, yn=y + 1)
            spans = "–" in query or "-" in query[:9]
            tokens = [f"{y}–{y2}", f"{y}-{y2}", f"{y}–{y + 1}"] if spans else [str(y)]
            try:
                title = B.wiki_find(query, tokens)
            except Exception as e:
                log(f"  search '{query}': {e}")
                continue
            if not title:
                continue
            html = B.get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {"action": "parse", "page": title, "prop": "text", "format": "json", "formatversion": 2, "redirects": 1}))["parse"]["text"]
            tabs = parse_standings(html)
            log(f"  '{title}': {len(tabs)} standings tables, {sum(len(t['riders']) for t in tabs)} Aussie rows")
            if tabs:
                url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
                seen, out = set(), []
                for t in tabs:
                    key = t["cls"]
                    if key in seen:      # keep the first table per class (skip rookie/independent cups)
                        continue
                    seen.add(key)
                    out.append({"cls": t["cls"], "season": str(y) if not spans else f"{y}–{y2}",
                                "source": "Wikipedia", "url": url, "riders": t["riders"]})
                return out
    return None


# ---------------------------------------------------------------- main
def main():
    cfg = json.load(open(os.path.join(B.ROOT, "series.json"), encoding="utf-8"))
    try:
        prev = {s["series"]: s for s in json.load(open(OUT, encoding="utf-8")).get("series", [])}
    except Exception:
        prev = {}
    out, report = [], []
    for s in cfg["series"]:
        name = s["name"]
        if name in SKIP:
            continue
        log(f"{name}")
        g = s.get("group", "Other")
        meta = {"series": name, "groups": g if isinstance(g, list) else [g], "disc": s.get("disc", "Other")}
        res = None
        try:
            types = [x["type"] for x in s.get("sources", [])]
            if "jolpica" in types:
                res = f1(s)
            elif "motogp" in types:
                try:
                    res = motogp(s)
                except Exception as e:
                    log(f"  motogp api: {e}; using Wikipedia")
                    res = []
                    for cls in ("MotoGP", "Moto2", "Moto3"):
                        r = wiki_standings(s, {"q": ["{y} " + cls + " World Championship"]}) or []
                        for t in r[:1]:
                            t["cls"] = cls
                            res.append(t)
                    res = res or None
            else:
                wcfg = next((x for x in s.get("sources", []) if x["type"] == "wiki"), None)
                if wcfg:
                    res = wiki_standings(s, wcfg)
        except Exception as e:
            log(f"  FAILED: {e}")
            traceback.print_exc()
        if res is None:
            if name in prev:
                out.append(prev[name])
                report.append({"series": name, "status": "kept"})
                log("  kept previous")
            else:
                report.append({"series": name, "status": "none"})
            continue
        for t in res:
            t["riders"].sort(key=lambda r: (r["pos"] is None, r["pos"] or 0))
            vals = [num(str(r.get("pts", ""))) for r in t["riders"]]
            for i, r in enumerate(t["riders"]):   # a points value that breaks the order is a misread cell: hide it
                v = vals[i]
                if v is not None and any(w is not None and w > v for w in vals[i + 1:]):
                    r["pts"] = ""
            if name in DOMESTIC:
                t["riders"] = t["riders"][:DOMESTIC_TOP]
                t["top_only"] = True
        res = [t for t in res if t["riders"]]
        n = sum(len(t["riders"]) for t in res)
        report.append({"series": name, "status": "ok", "aussies": n})
        log(f"  -> {n} Aussies")
        if res:
            out.append({**meta, "tables": res})
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump({"generated": B.iso(NOW), "series": out, "report": report}, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(B.ROOT, "docs", "aussies-log.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(LOG) + "\n")
    print(f"\nWrote {sum(len(t['riders']) for s in out for t in s['tables'])} rider entries across {len(out)} series.")


if __name__ == "__main__":
    sys.exit(main())
