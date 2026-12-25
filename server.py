#!/usr/bin/env python3
"""Crosswind: NFL game weather and what it means for your fantasy roster.

Run `python3 server.py` and open http://localhost:8000. No dependencies.
"""
import argparse
import base64
import json
import os
import sys
import traceback
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from crosswind import alerts, fantasy, nfl
from crosswind.http import UpstreamError

STATIC = Path(__file__).resolve().parent / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
    **{f"/{name}.png": (f"{name}.png", "image/png")
       for name in ("icon-192", "icon-512", "icon-maskable", "icon-apple")},
    "/archivo.woff2": ("archivo.woff2", "font/woff2"),
}
COOKIE = "crosswind_espn"
# Vercel runs this only while answering a request and keeps no files, so nothing
# there can watch forecasts or remember alert settings.
ON_VERCEL = bool(os.environ.get("VERCEL"))
MAX_BODY = 1_000_000
MAX_PASTE = 12_000_000  # a whole ESPN league page


def number(params, name, low, high):
    value = params.get(name)
    if value is None:
        return None
    if not (isinstance(value, str) and value.isascii() and value.isdigit() and low <= int(value) <= high):
        raise nfl.BadRequest(f"Invalid {name}.")
    return int(value)


def required(params, name):
    value = params.get(name)
    if not isinstance(value, str) or not value.strip():
        raise nfl.BadRequest(f"Missing {name}.")
    return value.strip()


class Handler(BaseHTTPRequestHandler):
    server_version = "Crosswind"
    protocol_version = "HTTP/1.1"
    timeout = 60
    caching = None

    # --- API ---

    def api_week(self, q):
        view = nfl.week_view(number(q, "type", 1, 4), number(q, "week", 1, 25))
        if all(g["weather"]["status"] != "error" for g in view["games"]):
            self.share(60, 240)
        return {**view, "alerts": not ON_VERCEL}

    def api_trends(self, q):
        changes = nfl.trends(number(q, "type", 1, 4), number(q, "week", 1, 25))
        if changes:  # also empty when the slow feed behind it fails
            self.share(1800, 3600)
        return changes

    def share(self, fresh, stale):
        """Lets Vercel's network reuse an answer that is the same for everyone,
        which spares the free weather services."""
        if ON_VERCEL:
            self.caching = f"public, max-age=0, s-maxage={fresh}, stale-while-revalidate={stale}"

    def api_sleeper_leagues(self, q):
        return fantasy.sleeper_leagues(required(q, "username"), nfl.season())

    def api_sleeper_roster(self, q):
        return fantasy.sleeper_roster(
            required(q, "league"), required(q, "user"), number(q, "week", 1, 18))

    def api_sleeper_waivers(self, q):
        return fantasy.sleeper_waivers(required(q, "league"), self.week(q))

    def api_espn_waivers(self, q):
        return fantasy.espn_waivers(required(q, "league"), nfl.season(), self.week(q), self.espn_auth())

    @staticmethod
    def week(q):
        required(q, "week")
        return number(q, "week", 1, 18)

    def api_espn_status(self, q):
        auth = self.espn_auth()
        if auth:
            self.save_espn(auth)  # keeps an active sign-in from expiring
        return {"signedIn": auth is not None}

    def api_espn_league(self, q):
        return fantasy.espn_league(required(q, "league"), nfl.season(), self.espn_auth())

    def api_espn_roster(self, q):
        return fantasy.espn_roster(required(q, "league"), required(q, "team"), nfl.season(),
                                   number(q, "week", 1, 18), self.espn_auth())

    def post_espn_paste(self, body):
        return fantasy.espn_paste(required(body, "text"), nfl.season(), body.get("league"))

    def post_espn_pasted_roster(self, body):
        return fantasy.pasted_roster(body.get("copy"), required(body, "team"), nfl.season(),
                                     number(body, "week", 1, 18))

    def post_espn_pasted_waivers(self, body):
        return fantasy.pasted_waivers(body.get("copy"), nfl.season(), self.week(body))

    def post_espn_login(self, body):
        auth = fantasy.espn_credentials(required(body, "swid"), required(body, "s2"))
        leagues = fantasy.espn_my_leagues(auth, nfl.season())
        self.save_espn(auth)
        return {"leagues": leagues}

    def post_espn_logout(self, body):
        self.set_cookie("", 0)
        alerts.forget_espn(body.get("alerts"))
        return {}

    def post_alerts_save(self, body):
        return alerts.save(body, self.espn_auth())

    def post_alerts_status(self, body):
        return alerts.status(body.get("id"))

    def post_alerts_test(self, body):
        return alerts.send_test(body.get("id"))

    def post_alerts_off(self, body):
        return alerts.remove(body.get("id"))

    GET = {
        "/api/week": api_week,
        "/api/trends": api_trends,
        "/api/sleeper/leagues": api_sleeper_leagues,
        "/api/sleeper/roster": api_sleeper_roster,
        "/api/sleeper/waivers": api_sleeper_waivers,
        "/api/espn/waivers": api_espn_waivers,
        "/api/espn/status": api_espn_status,
        "/api/espn/league": api_espn_league,
        "/api/espn/roster": api_espn_roster,
    }
    POST = {
        "/api/espn/paste": post_espn_paste,
        "/api/espn/pasted/roster": post_espn_pasted_roster,
        "/api/espn/pasted/waivers": post_espn_pasted_waivers,
        "/api/espn/login": post_espn_login,
        "/api/espn/logout": post_espn_logout,
        "/api/alerts/save": post_alerts_save,
        "/api/alerts/status": post_alerts_status,
        "/api/alerts/test": post_alerts_test,
        "/api/alerts/off": post_alerts_off,
    }

    # --- ESPN sign-in: kept in the browser's HttpOnly cookie. The server only
    # keeps a copy if the person opts in when setting up alerts. ---

    def espn_auth(self):
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
            if COOKIE not in jar:
                return None
            saved = json.loads(base64.urlsafe_b64decode(jar[COOKIE].value))
            return fantasy.espn_credentials(saved["swid"], saved["s2"])
        except (CookieError, ValueError, KeyError, TypeError, AttributeError, fantasy.FantasyError):
            return None

    def save_espn(self, auth):
        self.set_cookie(base64.urlsafe_b64encode(json.dumps(auth).encode()).decode(), 60 * 60 * 24 * 180)

    def set_cookie(self, value, max_age):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        # The first version used the narrower path, so clear that copy too.
        for path, content, age in (("/api/espn", "", 0), ("/api", value, max_age)):
            self.extra_headers.append((
                "Set-Cookie",
                f"{COOKIE}={content}; Path={path}; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"))

    # --- Plumbing ---

    def do_GET(self):
        self.extra_headers, self.caching = [], None
        url = urlsplit(self.path)
        if url.path in self.GET:
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            return self.answer(self.GET[url.path], params)
        if url.path in FILES:
            name, kind = FILES[url.path]
            return self.send(200, (STATIC / name).read_bytes(), kind)
        self.send_json(404, {"error": "Not found."})

    def do_POST(self):
        self.extra_headers, self.caching = [], None
        path = urlsplit(self.path).path
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > (MAX_PASTE if path == "/api/espn/paste" else MAX_BODY):
            self.close_connection = True
            return self.send_json(413, {"error": "Request too large."})
        raw = self.rfile.read(int(length))
        route = self.POST.get(path)
        if not route or (ON_VERCEL and path.startswith("/api/alerts/")):
            return self.send_json(404, {"error": "Not found."})
        # Other sites can't send this content type here without CORS approval.
        if self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"error": "Send JSON."})
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self.send_json(400, {"error": "Send a JSON object."})
        self.answer(route, body)

    def answer(self, route, params):
        try:
            self.send_json(200, route(self, params))
        except (nfl.BadRequest, alerts.AlertError) as error:
            self.send_json(400, {"error": str(error)})
        except fantasy.FantasyError as error:
            self.send_json(error.status, {"error": str(error), "code": error.code})
        except UpstreamError as error:
            self.send_json(502, {"error": f"{error}. Try again in a minute."})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            self.send_json(500, {"error": "Something went wrong on the server."})

    def send_json(self, status, data):
        self.send(status, json.dumps(data).encode(), "application/json")

    def send(self, status, body, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", 
                         (status == 200 and self.caching) or ("no-store" if kind == "application/json" else "no-cache"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for name, value in self.extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description="NFL weather for fantasy rosters")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    try:
        server = ThreadingHTTPServer((options.host, options.port), Handler)
    except OSError as error:
        sys.exit(f"Can't listen on port {options.port}: {error.strerror}. Try --port 8001.")
    alerts.start()
    print(f"Crosswind is running at http://localhost:{options.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
