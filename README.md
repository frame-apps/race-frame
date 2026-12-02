# Race Frame

A motorsport schedule picture frame for an old Android tablet: every session across bikes and cars, in local time, with where to watch it in Australia.

- **Frame app:** https://liampwylie-wq.github.io/race-frame/ (open on the tablet, full screen in Fully Kiosk Browser)
- **Combined feed:** https://liampwylie-wq.github.io/race-frame/feed.json (rebuilt every night at about 1:17 am Brisbane time)

## How it works

`builder/build.py` runs nightly on GitHub Actions. It reads `series.json`, tries each series' sources in order, and writes `docs/feed.json`:

| Source | Used for | Detail |
|---|---|---|
| Jolpica F1 API | Formula 1 | Every session with exact times |
| MotoGP site data | MotoGP, Moto2, Moto3 and other classes | Every session with exact times |
| Wikipedia season pages | Everything else | Round dates and venues (times TBC) |
| TheSportsDB | Backup for some car series | Next event only |
| `data/manual.csv` | Anything else | Your own entries |

If a source fails one night, that series keeps its previous events.

## Common changes

- **Add or retag a series:** edit `series.json` (`group` = Bikes/Cars, `disc` = the filter chip, e.g. MX, SX, Circuit).
- **Add an event by hand:** add a line to `data/manual.csv`.
- **Rebuild now:** Actions tab → *Build race feed* → *Run workflow*.
- **See what worked:** the `sources` list at the top of `feed.json` shows each series as `ok`, `kept` (previous data reused) or `none`.
