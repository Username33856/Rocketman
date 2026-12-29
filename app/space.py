#!/usr/bin/env python3
"""Space data for the home page and the launches page: rocket launches, the space station's orbit, who is in space, and
the hourly weather for Albuquerque. The city centre is used, never the station's position.
Each source is asked on its own slow timer, so visitors cause no requests. Needs only Python 3."""
import gzip, json, re, threading, time, urllib.request

LL = "https://ll.thespacedevs.com/2.3.0/"                # allows 15 requests an hour
CITY = "latitude=35.084&longitude=-106.651"
NOT_CREW = "Non-Human"                                   # the list also counts a car's mannequin and a dog

WATCH = ("launches", "past", "earth", "nasa", "pads")      # only for the launches page, except the launches
BRIEF = ("name", "time", "near", "status")               # all that the home page needs of a launch
YOUTUBE = re.compile(r"https://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|live/|embed/)|youtu\.be/)([\w-]{11})(?![\w-])")


def dig(x, *keys):
    """A value deep inside the answer, or None. Many launches have no mission, picture or pad yet."""
    for k in keys:
        x = x.get(k) if isinstance(x, dict) else None
    return x


def link(x):
    return x if isinstance(x, str) and x.startswith("https://") else None


def videos(x):
    """Official streams first. Those on YouTube have an id and can play on the page; the others are only links."""
    found = []
    for v in sorted(x.get("vid_urls") or [], key=lambda v: ("Official" != (dig(v, "type", "name") or "")[:8], v.get("priority") or 0)):
        url = link(v.get("url"))
        tube = url and YOUTUBE.match(url)
        if url:
            found.append({"url": url, "id": tube and tube[1], "by": v.get("publisher") or v.get("source") or "Stream", "language": dig(v, "language", "code")})
    return found[:6]


def launches(d):
    return [{"name": x["name"], "time": x["net"], "near": {"SEC": "second", "MIN": "minute", "HR": "hour"}.get(dig(x, "net_precision", "abbrev")),
             "status": x["status"]["abbrev"], "id": x.get("id"), "precision": dig(x, "net_precision", "abbrev"), "says": x["status"].get("name"),
             "live": bool(x.get("webcast_live")), "by": dig(x, "launch_service_provider", "name"), "pad": dig(x, "pad", "name"),
             "place": dig(x, "pad", "location", "name"), "map": link(dig(x, "pad", "map_url")), "mission": dig(x, "mission", "description"),
             "kind": dig(x, "mission", "type"), "orbit": dig(x, "mission", "orbit", "name"), "picture": link(dig(x, "image", "thumbnail_url")),
             "credit": dig(x, "image", "credit"), "videos": videos(x)} for x in d["results"]]


def on_air(page):
    """The id of the video a YouTube channel is sending now, or None. A channel can send several, so its own link does not work in the player."""
    v = re.search(r'rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', page)
    return v[1] if v and '"isLiveNow":true' in page else None


def people(d):
    return [{"name": p["name"], "agency": p["agency"]["abbrev"]} for p in d["results"] if p["type"]["name"] != NOT_CREW]


def orbit(text):
    a, b = [x.strip() for x in text.splitlines() if x[:2] in ("1 ", "2 ")]
    if len(a) != 69 or len(b) != 69:
        raise ValueError("bad orbit")
    return [a, b]


def weather(d):
    h = d["hourly"]
    return {"time": h["time"], "cloud": h["cloud_cover"], "wind": h["wind_speed_10m"],
            "temp": h["temperature_2m"], "rain": h["precipitation_probability"]}


# name: (address, seconds between requests, what to keep of the answer, is it JSON)
SOURCES = {
    "launches": (LL + "launches/upcoming/?limit=12&mode=detailed", 600, launches, True),
    "past": (LL + "launches/previous/?limit=12&mode=detailed", 3600, launches, True),
    "earth": ("https://www.youtube.com/@Sen/live", 3600, on_air, False),
    "nasa": ("https://www.youtube.com/@NASA/live", 3600, on_air, False),
    "pads": ("https://www.youtube.com/@NASASpaceflight/live", 3600, on_air, False),
    "people": (LL + "astronauts/?in_space=true&limit=30&mode=list", 43200, people, True),
    "iss": ("https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE", 21600, orbit, False),
    "weather": (f"https://api.open-meteo.com/v1/forecast?{CITY}&hourly=cloud_cover,wind_speed_10m,temperature_2m,"
                "precipitation_probability&wind_speed_unit=mph&temperature_unit=fahrenheit&timeformat=unixtime&forecast_days=3",
                3600, weather, True)}


def get(url):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; home-page)", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(r, timeout=60) as f:
        zipped = f.headers.get("Content-Encoding") == "gzip"
        return (gzip.GzipFile(fileobj=f) if zipped else f).read(4_000_000).decode()


class Space:
    def __init__(self, get=get):
        self.get, self.have, self.due, self.lock = get, {}, dict.fromkeys(SOURCES, 0), threading.Lock()
        self.misses = 0                                  # failed weather requests in a row

    def refresh(self, now):
        for name, (url, every, keep, is_json) in SOURCES.items():
            if now < self.due[name]:
                continue
            try:
                text = self.get(url)
                got = {"at": now, "data": keep(json.loads(text) if is_json else text)}
                with self.lock:
                    self.have[name] = got
                self.due[name] = now + every
                if name == "weather":
                    self.misses = 0
            except Exception as e:                       # keep the last good answer and ask again later
                print("space data:", name, type(e).__name__, flush=True)
                wait = 900
                if name == "weather":                    # 2 minutes, then 4, 8 and 15
                    wait = min(900, 120 * 2 ** self.misses)
                    self.misses += 1
                self.due[name] = now + min(every, wait)

    def run(self):
        while True:
            self.refresh(time.time())
            time.sleep(30)

    def body(self, page="home"):
        with self.lock:
            have = dict(self.have)
        if page == "launches":
            have = {k: have[k] for k in WATCH if k in have}
        else:
            have = {k: v for k, v in have.items() if k == "launches" or k not in WATCH}
            if "launches" in have:
                have["launches"] = {**have["launches"], "data": [{k: x[k] for k in BRIEF} for x in have["launches"]["data"]]}
        return gzip.compress(json.dumps(have, separators=(",", ":")).encode(), 5)
