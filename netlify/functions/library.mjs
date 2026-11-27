// Netlify Function: POST /api/library  { profile, key? }  ->  { steamid, player, games }
// Set STEAM_API_KEY in Netlify (Site configuration → Environment variables) so visitors don't need their own key.

const API = "https://api.steampowered.com";

class SteamError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}

async function steamGet(path, params) {
  const url = `${API}/${path}?${new URLSearchParams(params)}`;
  let r;
  try {
    r = await fetch(url, { headers: { "User-Agent": "steam-playtime/1.0" } });
  } catch {
    throw new SteamError("Couldn't reach Steam. Try again shortly.", 502);
  }
  if (r.status === 401 || r.status === 403) throw new SteamError("Steam rejected the API key. Check that it's correct.", 401);
  if (r.status === 429) throw new SteamError("Steam is rate-limiting requests. Wait a minute and try again.", 429);
  if (!r.ok) throw new SteamError(`Steam returned an error (HTTP ${r.status}). Try again shortly.`, 502);
  return r.json();
}

async function resolveSteamId(raw, key) {
  const s = String(raw || "").trim().replace(/\/+$/, "");
  if (!s) throw new SteamError("Enter your Steam profile URL, custom ID or SteamID64.");
  let m = s.match(/\/profiles\/(\d{17})/);
  if (m) return m[1];
  if (/^7656\d{13}$/.test(s)) return s;
  m = s.match(/\/id\/([^/?#]+)/);
  const vanity = m ? m[1] : s;
  const data = await steamGet("ISteamUser/ResolveVanityURL/v1/", { key, vanityurl: vanity });
  const resp = data.response || {};
  if (resp.success !== 1) throw new SteamError(`No Steam profile found for "${vanity}". Try your full profile URL instead.`, 404);
  return resp.steamid;
}

async function getLibrary(profile, key) {
  const steamid = await resolveSteamId(profile, key);
  const [summary, owned] = await Promise.all([
    steamGet("ISteamUser/GetPlayerSummaries/v2/", { key, steamids: steamid }),
    steamGet("IPlayerService/GetOwnedGames/v1/", {
      key, steamid, include_appinfo: 1, include_played_free_games: 1, format: "json",
    }),
  ]);
  const player = summary.response?.players?.[0] || {};
  const resp = owned.response || {};
  if (!resp.games) {
    throw new SteamError(
      "This profile's game details are private. In Steam, open Profile → Edit Profile → " +
      "Privacy Settings and set “Game details” to Public, then try again.", 403);
  }
  const games = resp.games.map(g => ({
    appid: g.appid,
    name: g.name || `App ${g.appid}`,
    minutes: g.playtime_forever | 0,
    minutes_2weeks: g.playtime_2weeks | 0,
    last_played: g.rtime_last_played | 0,
    icon: g.img_icon_url || "",
  })).sort((a, b) => b.minutes - a.minutes);

  return {
    steamid,
    player: {
      name: player.personaname || "",
      avatar: player.avatarfull || "",
      profile_url: player.profileurl || "",
      created: player.timecreated | 0,
    },
    games,
  };
}

const json = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json; charset=utf-8" },
});

export default async (req) => {
  if (req.method !== "POST") return json(405, { error: "Use POST." });
  try {
    const body = await req.json().catch(() => ({}));
    const key = String(body.key || process.env.STEAM_API_KEY || "").trim();
    if (!key) throw new SteamError("Paste a Steam Web API key first.");
    return json(200, await getLibrary(body.profile, key));
  } catch (e) {
    if (e instanceof SteamError) return json(e.status, { error: e.message });
    return json(500, { error: "Something went wrong. Try again." });
  }
};

export const config = { path: "/api/library" };
