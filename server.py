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
XBL = "https://xbl.io/api/v2"

# Load KEY=value lines from .env (kept out of git) without overriding real environment variables.
_env = HERE / ".env"
if _env.exists():
    for _line in _env.read_text(encoding="utf-8").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())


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


def xbl(path, key, body=None):
    req = urllib.request.Request(
        f"{XBL}/{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method="POST" if body is not None else "GET",
        headers={
            "X-Authorization": key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Language": "en-US",
            "User-Agent": "playtime-tracker/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise SteamError("Too many Xbox lookups right now. Wait a few minutes and try again.", 429)
        if e.code in (401, 403):
            raise SteamError("The Xbox key isn't working. Check OPENXBL_KEY in .env.", 502)
        raise SteamError(f"Xbox returned an error (HTTP {e.code}). Try again shortly.", 502)
    except urllib.error.URLError:
        raise SteamError("Couldn't reach Xbox. Check your internet connection.", 502)
    return data.get("content", data)


def _https(u):
    return u.replace("http://", "https://", 1) if isinstance(u, str) else ""


def get_xbox(gamertag, key):
    gamertag = (gamertag or "").strip()
    if not gamertag:
        raise SteamError("Enter an Xbox gamertag.")
    if len(gamertag) > 32:
        raise SteamError("That gamertag is too long.")
    people = xbl("search/" + urllib.parse.quote(gamertag), key).get("people") or []
    person = next((p for p in people if (p.get("gamertag") or "").lower() == gamertag.lower()), people[0] if people else None)
    if not person:
        raise SteamError(f'No Xbox player found called "{gamertag}".', 404)

    titles = xbl(f"titles/{person['xuid']}", key).get("titles") or []
    games = []
    for t in titles:
        if t.get("type") != "Game":
            continue
        games.append({
            "appid": str(t.get("titleId")),
            "name": t.get("name") or f"Title {t.get('titleId')}",
            "minutes": 0,
            "minutes_2weeks": 0,
            "last_played": 0,
            "icon_url": _https(t.get("displayImage")),
        })
    if games:
        stats = xbl("player/stats", key, {
            "xuids": [person["xuid"]],
            "stats": [{"name": "MinutesPlayed", "titleId": g["appid"]} for g in games],
        })
        minutes = {}
        for c in stats.get("statlistscollection") or []:
            for s in c.get("stats") or []:
                try:
                    minutes[str(s.get("titleid"))] = int(s.get("value") or 0)
                except ValueError:
                    pass
        for g in games:
            g["minutes"] = minutes.get(g["appid"], 0)
    games.sort(key=lambda g: g["minutes"], reverse=True)

    if not any(g["minutes"] > 0 for g in games):
        raise SteamError(
            f"Found {person.get('gamertag') or gamertag}, but no playtime is visible. Their game history may be private: "
            'on Xbox, Settings → Account → Privacy & online safety → "Others can see your game and app history" must be set to Everyone.',
            403,
        )
    return {
        "player": {"name": person.get("gamertag") or gamertag, "avatar": _https(person.get("displayPicRaw")), "created": 0},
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
            self.send_json(200, {
                "server_has_key": bool(os.environ.get("STEAM_API_KEY")),
                "xbox_enabled": bool(os.environ.get("OPENXBL_KEY")),
            })
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path not in ("/api/library", "/api/xbox"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/xbox":
                xkey = os.environ.get("OPENXBL_KEY", "").strip()
                if not xkey:
                    raise SteamError("Xbox lookups need OPENXBL_KEY in the .env file.", 503)
                self.send_json(200, get_xbox(body.get("gamertag", ""), xkey))
                return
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
