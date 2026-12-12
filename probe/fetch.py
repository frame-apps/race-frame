import os, time, urllib.request, urllib.parse
UA = "RaceFrame/1.0 (personal motorsport schedule frame; https://github.com/frame-apps/race-frame)"
pages = {
  "search_superbike.html": "https://racingcalendar.net/championships?" + urllib.parse.urlencode({"searchtext": "superbike", "discipline": "", "category": "", "region": "", "year": ""}),
  "search_supercross.html": "https://racingcalendar.net/championships?" + urllib.parse.urlencode({"searchtext": "supercross", "discipline": "", "category": "", "region": "", "year": ""}),
  "sportbike_2027.html": "https://racingcalendar.net/championship/fim-sportbike-world-championship/2027",
}
os.makedirs("probe/out", exist_ok=True)
for name, url in pages.items():
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        data = urllib.request.urlopen(req, timeout=40).read()
        open("probe/out/" + name, "wb").write(data)
        print(name, len(data))
    except Exception as e:
        print(name, "FAILED", e)
    time.sleep(2)
