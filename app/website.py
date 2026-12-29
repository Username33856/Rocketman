#!/usr/bin/env python3
"""The website on its own Pi: website.py 192.168.1.20

Serves the pages itself and fetches the data from the recorder Pi at that address, so
visitors never reach the recorder directly. If the recorder is off, the site stays up and
still shows the captures it has already fetched. Needs only Python 3."""
import functools, gzip, http.client, json, os, sys, threading, time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
from space import Space

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = "text/html; charset=utf-8"
FILES = {"/": ("site.html", HTML), "/captures": ("site.html", HTML), "/about": ("site.html", HTML),
         "/alerts": ("site.html", HTML), "/sw.js": ("sw.js", "text/javascript"),
         "/live": ("index.html", HTML), "/land.json": ("land.json", "application/json"),
         "/map.json": ("map.json", "application/json"), "/faults.json": ("faults.json", "application/json"),
         "/icon.png": ("icon.png", "image/png"), "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json")}
# The home page has its own address. It shows only the front page, the launches page and the data drawn on them.
HOME = ("rocketman55.net", "www.rocketman55.net")
HOME_FILES = {"/": ("splash.html", HTML), "/launches": ("launches.html", HTML), "/land.json": FILES["/land.json"], "/icon.png": ("rocket.png", "image/png"),
              "/manifest.webmanifest": ("rocket.webmanifest", "application/manifest+json")}
HOME_DATA = ("/api/traces", "/api/quakes", "/api/space")
HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                      "connect-src 'self'; img-src 'self' data:; font-src data:; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'"}
# Only the launches page may show YouTube's player and the launch pictures of The Space Devs.
LAUNCH_POLICY = HEADERS["Content-Security-Policy"].replace("img-src 'self' data:", "img-src 'self' data: https://thespacedevs-prod.nyc3.digitaloceanspaces.com") \
    + "; frame-src https://www.youtube-nocookie.com"
# What may be asked of the recorder: the allowed settings and how many seconds an answer is reused.
ROUTES = {"/api/status": ((), 10), "/api/quakes": ((), 60), "/api/map": ((), 60), "/api/site": ((), 30), "/api/captures": ((), 30), "/api/alerts": ((), 10),
          "/api/capture": (("id",), 30), "/api/traces": (("start", "end", "filter", "spec"), 10)}
KEEP = ("/api/site", "/api/captures", "/api/capture")     # still shown while the recorder is off


@functools.lru_cache
def packed(name):
    """A page file and whether it is compressed. The map files are large, so they are."""
    with open(os.path.join(HERE, "web", name), "rb") as f:
        data = f.read()
    return (gzip.compress(data, 6), True) if name.endswith(".json") else (data, False)


class Pages(BaseHTTPRequestHandler):
    """The fixed pages. Subclasses supply data(path, settings) -> (code, gzipped JSON)."""
    timeout = 20
    server_version, sys_version = "Seismograph", ""

    def space(self, page="home"):
        """Only the website on its own Pi collects space data."""

    def log_message(self, *a):
        pass

    def send(self, code, body=b"", kind="text/plain", age=0, zipped=False, policy=None):
        self.send_response(code)
        for k, v in {**HEADERS, **({"Content-Security-Policy": policy} if policy else {})}.items():
            self.send_header(k, v)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", f"public, max-age={age}" if age else "no-store")
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            u = urlparse(self.path)
            home = (self.headers.get("Host") or "").split(":")[0].lower() in HOME
            files = HOME_FILES if home else FILES
            if u.path in files:
                body, zipped = packed(files[u.path][0])
                return self.send(200, body, files[u.path][1], 0 if u.path in ("/sw.js", "/alerts") else 300, zipped,
                                 LAUNCH_POLICY if files[u.path][0] == "launches.html" else None)
            if home and u.path in ("/api/space", "/api/launches"):
                body = self.space("launches" if u.path == "/api/launches" else "home")
                return self.send(200, body, "application/json", 60, True) if body else self.send(404)
            if u.path not in ROUTES or home and u.path not in HOME_DATA:
                return self.send(404)
            code, body = self.data(u.path, {k: v[0] for k, v in parse_qs(u.query).items() if k in ROUTES[u.path][0]})
            if code != 200:
                return self.send(code)
            self.send(200, body, "application/json", 10, True)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except ValueError:
            self.send(400)


    # The only thing a visitor can send: a phone signs up for alerts, with a code from the owner's own screen.
    # The recorder checks the code. Here it is only kept small, slow and from our own page.
    gate = threading.Lock()

    def join(self, body):
        return 404, b"{}"

    def do_POST(self):
        try:
            host, size = self.headers.get("Host") or "", self.headers.get("Content-Length") or ""
            if self.path != "/api/alerts/join" or host.split(":")[0].lower() in HOME:
                return self.send(404)
            if urlparse(self.headers.get("Origin") or "").netloc != host or not size.isdecimal() or int(size) > 3000:
                return self.send(403)
            body = self.rfile.read(int(size))
            with self.gate:
                soon, self.server.joined = time.time() - getattr(self.server, "joined", 0) < 1, time.time()
            if soon:
                return self.send(429, b'{"error":"Please wait a few seconds and try again."}', "application/json")
            code, body = self.join(body)
            self.send(code, body, "application/json")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


def pass_on(host, port, path, body):
    """Hands a sign-up to the next Pi or program."""
    c = http.client.HTTPConnection(host, port, timeout=40)
    try:
        c.request("POST", path, body, {"Content-Type": "application/json", "Origin": f"http://{host}:{port}"})
        r = c.getresponse()
        return r.status, r.read()
    except (OSError, http.client.HTTPException):
        return 503, b'{"error":"The seismograph is not answering. Please try again later."}'
    finally:
        c.close()


class Relay:
    def __init__(self, host, port=8081):
        self.host, self.port = host, port
        self.recent, self.kept = OrderedDict(), OrderedDict()
        self.lock, self.slots = threading.Lock(), threading.Semaphore(6)

    def fetch(self, path, q):
        c = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            c.request("GET", path + ("?" + urlencode(q) if q else ""))
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def fresh(self, key, seconds):
        with self.lock:
            hit = self.recent.get(key)
            return hit[1] if hit and time.time() - hit[0] < seconds else None

    def data(self, path, q):
        key, seconds = (path, *sorted(q.items())), ROUTES[path][1]
        if path == "/api/traces" and q.get("end", "").isdecimal() and int(q["end"]) < time.time() - 120:
            seconds = 3600                               # finished recordings do not change
        got = self.fresh(key, seconds)
        if got:
            return 200, got
        if not self.slots.acquire(timeout=8):
            return 503, b""
        try:
            got = self.fresh(key, seconds)               # another visitor may have just fetched it
            if got:
                return 200, got
            try:
                code, body = self.fetch(path, q)
            except (OSError, http.client.HTTPException):
                code, body = 503, b""
            with self.lock:
                if code == 200:
                    self.recent[key] = (time.time(), body)
                    self.recent.move_to_end(key)
                    while len(self.recent) > 200:
                        self.recent.popitem(last=False)
                    if path in KEEP:
                        self.kept[key] = body
                        self.kept.move_to_end(key)
                        while len(self.kept) > 500:
                            self.kept.popitem(last=False)
                    if path == "/api/captures":          # forget captures that were made private again
                        ids = {c["id"] for c in json.loads(gzip.decompress(body))}
                        for d in (self.recent, self.kept):
                            for k in [k for k in d if k[0] == "/api/capture" and dict(k[1:]).get("id") not in ids]:
                                del d[k]
                elif code == 404:
                    self.kept.pop(key, None)
                elif code >= 500 and key in self.kept:
                    return 200, self.kept[key]
            return code, body
        finally:
            self.slots.release()


def handler(relay, space=None):
    return type("Website", (Pages,), {"data": lambda self, path, q: relay.data(path, q),
                                      "join": lambda self, body: pass_on(relay.host, relay.port, "/api/alerts/join", body),
                                      "space": lambda self, page="home": space and space.body(page)})


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    space = Space()
    threading.Thread(target=space.run, daemon=True).start()
    # Only this Pi can reach the port; the Cloudflare tunnel connects from here.
    ThreadingHTTPServer(("127.0.0.1", 8081), handler(Relay(sys.argv[1]), space)).serve_forever()


if __name__ == "__main__":
    main()
