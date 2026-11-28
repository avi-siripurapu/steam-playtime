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


# ---- PlayStation (unofficial PSN mobile-app endpoints, same as the psn-api library) ----
PSN_AUTH = "https://ca.account.sony.com/api/authz/v3/oauth"
PSN_CLIENT = "09515159-7237-4370-9b40-3806e67c0891"
PSN_REDIRECT = "com.scee.psxandroid.scecompcall://redirect"
PSN_BASIC = "Basic MDk1MTUxNTktNzIzNy00MzcwLTliNDAtMzgwNmU2N2MwODkxOnVjUGprYTV0bnRCMktxc1A="
PSN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) playtime-tracker/1.0"
_psn_cache = {"token": "", "expires": 0.0}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def psn_token(npsso):
    import time
    if _psn_cache["token"] and time.time() < _psn_cache["expires"]:
        return _psn_cache["token"]
    q = urllib.parse.urlencode({
        "access_type": "offline", "client_id": PSN_CLIENT, "redirect_uri": PSN_REDIRECT,
        "response_type": "code", "scope": "psn:mobile.v2.core psn:clientapp",
    })
    req = urllib.request.Request(f"{PSN_AUTH}/authorize?{q}", headers={"Cookie": f"npsso={npsso}", "User-Agent": PSN_UA})
    code = None
    try:
        urllib.request.build_opener(_NoRedirect).open(req, timeout=20)
    except urllib.error.HTTPError as e:
        m = re.search(r"[?&]code=([^&]+)", e.headers.get("Location", ""))
        code = m.group(1) if m else None
    except urllib.error.URLError:
        raise SteamError("Couldn't reach PlayStation Network. Check your internet connection.", 502)
    if not code:
        raise SteamError("The PlayStation sign-in has expired. Get a new NPSSO token and update PSN_NPSSO in .env.", 503)
    body = urllib.parse.urlencode({
        "code": urllib.parse.unquote(code), "redirect_uri": PSN_REDIRECT,
        "grant_type": "authorization_code", "token_format": "jwt",
    }).encode()
    req = urllib.request.Request(f"{PSN_AUTH}/token", data=body, headers={
        "Authorization": PSN_BASIC, "Content-Type": "application/x-www-form-urlencoded", "User-Agent": PSN_UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError:
        raise SteamError("PlayStation sign-in failed. Update PSN_NPSSO in .env.", 503)
    _psn_cache.update(token=d["access_token"], expires=time.time() + int(d.get("expires_in", 3600)) - 120)
    return _psn_cache["token"]


def psn_get(url, token):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": PSN_UA, "Accept-Language": "en-US"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise SteamError("Too many PlayStation lookups right now. Wait a few minutes and try again.", 429)
        if e.code == 401:
            _psn_cache.update(token="", expires=0)
            raise SteamError("PlayStation sign-in expired. Try again.", 503)
        return e.code, {}
    except urllib.error.URLError:
        raise SteamError("Couldn't reach PlayStation Network. Check your internet connection.", 502)


def _iso_minutes(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", d or "")
    return ((int(m[1] or 0) * 24 + int(m[2] or 0)) * 60 + int(m[3] or 0)) if m else 0


def _iso_time(s):
    from datetime import datetime
    try:
        return int(datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def get_psn(online_id, npsso):
    online_id = (online_id or "").strip()
    if not online_id:
        raise SteamError("Enter a PSN online ID.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,16}", online_id):
        raise SteamError("PSN online IDs are 3–16 letters, numbers, hyphens or underscores.")
    token = psn_token(npsso)
    status, prof = psn_get(
        f"https://us-prof.np.community.playstation.net/userProfile/v1/users/{urllib.parse.quote(online_id)}/profile2"
        "?fields=accountId,onlineId,avatarUrls", token)
    if status == 404:
        raise SteamError(f'No PlayStation player found called "{online_id}".', 404)
    if status != 200 or "profile" not in prof:
        raise SteamError(f"PlayStation returned an error (HTTP {status}). Try again shortly.", 502)
    p = prof["profile"]

    titles, offset = [], 0
    for _ in range(10):
        status, d = psn_get(
            f"https://m.np.playstation.com/api/gamelist/v2/users/{p['accountId']}/titles"
            f"?categories=ps4_game,ps5_native_game&limit=200&offset={offset}", token)
        if status == 403:
            raise SteamError(
                f"Found {p['onlineId']}, but their gaming history is private. On PS5: Settings → Users and Accounts → "
                'Privacy → View and Customize Your Privacy Settings → "Gaming History" must be set to Anyone.', 403)
        if status != 200:
            raise SteamError(f"PlayStation returned an error (HTTP {status}). Try again shortly.", 502)
        titles += d.get("titles") or []
        if not d.get("nextOffset"):
            break
        offset = d["nextOffset"]

    games = [{
        "appid": str(t.get("titleId")),
        "name": t.get("localizedName") or t.get("name") or t.get("titleId"),
        "minutes": _iso_minutes(t.get("playDuration")),
        "minutes_2weeks": 0,
        "last_played": _iso_time(t.get("lastPlayedDateTime")),
        "icon_url": (t.get("localizedImageUrl") or t.get("imageUrl") or "") if str(t.get("localizedImageUrl") or t.get("imageUrl") or "").startswith("https://") else "",
        "console": "PS5" if t.get("category") == "ps5_native_game" else "PS4",
    } for t in titles]
    games.sort(key=lambda g: g["minutes"], reverse=True)
    if not any(g["minutes"] > 0 for g in games):
        raise SteamError(f"Found {p['onlineId']}, but no PS4 or PS5 playtime is visible on their account.", 404)

    avatars = p.get("avatarUrls") or []
    av = next((a for a in avatars if a.get("size") == "l"), avatars[0] if avatars else {})
    return {
        "player": {"name": p["onlineId"], "avatar": _https(av.get("avatarUrl", "")), "created": 0},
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
                "psn_enabled": bool(os.environ.get("PSN_NPSSO")),
            })
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path not in ("/api/library", "/api/xbox", "/api/psn"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/psn":
                npsso = os.environ.get("PSN_NPSSO", "").strip()
                if not npsso:
                    raise SteamError("PlayStation lookups need PSN_NPSSO in the .env file.", 503)
                self.send_json(200, get_psn(body.get("onlineId", ""), npsso))
                return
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
