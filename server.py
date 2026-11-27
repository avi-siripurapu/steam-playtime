"""Steam Playtime — a tiny local server that reads your Steam library and totals your hours.

Run:  python server.py        then open http://localhost:8765
Optional: set STEAM_API_KEY in your environment so you don't have to paste it in the page.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", "8765"))
HERE = Path(__file__).resolve().parent
API = "https://api.steampowered.com"


class SteamError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def steam_get(path, params):
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "steam-playtime-local/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise SteamError("Steam rejected the API key. Check that you copied it correctly.", 401)
        if e.code == 429:
            raise SteamError("Steam is rate-limiting requests. Wait a minute and try again.", 429)
        raise SteamError(f"Steam returned an error (HTTP {e.code}). Try again shortly.", 502)
    except urllib.error.URLError:
        raise SteamError("Couldn't reach Steam. Check your internet connection.", 502)


def resolve_steamid(raw, key):
    s = raw.strip().rstrip("/")
    if not s:
        raise SteamError("Enter your Steam profile URL, custom ID or SteamID64.")
    m = re.search(r"/profiles/(\d{17})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"7656\d{13}", s):
        return s
    m = re.search(r"/id/([^/?#]+)", s)
    vanity = m.group(1) if m else s
    data = steam_get("ISteamUser/ResolveVanityURL/v1/", {"key": key, "vanityurl": vanity})
    resp = data.get("response", {})
    if resp.get("success") != 1:
        raise SteamError(f'No Steam profile found for "{vanity}". Try your full profile URL instead.', 404)
    return resp["steamid"]


def get_library(profile, key):
    steamid = resolve_steamid(profile, key)

    summary = steam_get("ISteamUser/GetPlayerSummaries/v2/", {"key": key, "steamids": steamid})
    players = summary.get("response", {}).get("players", [])
    player = players[0] if players else {}

    owned = steam_get(
        "IPlayerService/GetOwnedGames/v1/",
        {
            "key": key,
            "steamid": steamid,
            "include_appinfo": 1,
            "include_played_free_games": 1,
            "format": "json",
        },
    )
    resp = owned.get("response", {})
    if "games" not in resp:
        raise SteamError(
            "This profile's game details are private. In Steam, open Profile → Edit Profile → "
            "Privacy Settings and set “Game details” to Public, then try again.",
            403,
        )

    games = [
        {
            "appid": g.get("appid"),
            "name": g.get("name") or f"App {g.get('appid')}",
            "minutes": int(g.get("playtime_forever", 0)),
            "minutes_2weeks": int(g.get("playtime_2weeks", 0)),
            "last_played": int(g.get("rtime_last_played", 0)),
            "icon": g.get("img_icon_url") or "",
        }
        for g in resp["games"]
    ]
    games.sort(key=lambda g: g["minutes"], reverse=True)

    return {
        "steamid": steamid,
        "player": {
            "name": player.get("personaname", ""),
            "avatar": player.get("avatarfull", ""),
            "profile_url": player.get("profileurl", ""),
            "created": int(player.get("timecreated", 0) or 0),
        },
        "games": games,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = (HERE / "public" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/favicon.svg":
            body = (HERE / "public" / "favicon.svg").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/config":
            self.send_json(200, {"server_has_key": bool(os.environ.get("STEAM_API_KEY"))})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api/library":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            key = (body.get("key") or os.environ.get("STEAM_API_KEY") or "").strip()
            if not key:
                raise SteamError("Paste your Steam Web API key first.")
            self.send_json(200, get_library(body.get("profile", ""), key))
        except SteamError as e:
            self.send_json(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self.send_json(500, {"error": f"Something went wrong: {e}"})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"Steam Playtime running at {url}  (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
