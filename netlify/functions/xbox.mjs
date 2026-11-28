// Netlify Function: POST /api/xbox  { gamertag }  ->  { player, games }
// Uses OpenXBL (https://xbl.io). Set OPENXBL_KEY in Netlify → Site configuration → Environment variables.

const API = "https://xbl.io/api/v2";

class XboxError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}

async function xbl(path, key, body) {
  let r;
  try {
    r = await fetch(`${API}/${path}`, {
      method: body ? "POST" : "GET",
      headers: {
        "X-Authorization": key,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": "en-US",
        "User-Agent": "playtime-tracker/1.0",
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new XboxError("Couldn't reach Xbox. Try again shortly.", 502);
  }
  if (r.status === 429) throw new XboxError("Too many Xbox lookups right now. Wait a few minutes and try again.", 429);
  if (r.status === 401 || r.status === 403) throw new XboxError("The site's Xbox key isn't working. The site owner needs to check OPENXBL_KEY.", 502);
  if (!r.ok) throw new XboxError(`Xbox returned an error (HTTP ${r.status}). Try again shortly.`, 502);
  const data = await r.json();
  return data.content ?? data;
}

const https = (u) => (typeof u === "string" && u ? u.replace(/^http:\/\//, "https://") : "");

async function getXbox(gamertagRaw, key) {
  const gamertag = String(gamertagRaw || "").trim();
  if (!gamertag) throw new XboxError("Enter an Xbox gamertag.");
  if (gamertag.length > 32) throw new XboxError("That gamertag is too long.");

  const people = (await xbl(`search/${encodeURIComponent(gamertag)}`, key)).people || [];
  const lower = gamertag.toLowerCase();
  const person = people.find(p => (p.gamertag || "").toLowerCase() === lower) || people[0];
  if (!person) throw new XboxError(`No Xbox player found called "${gamertag}".`, 404);

  const titles = (await xbl(`titles/${person.xuid}`, key)).titles || [];
  const games = titles
    .filter(t => t.type === "Game")
    .map(t => ({
      appid: String(t.titleId),
      name: t.name || `Title ${t.titleId}`,
      minutes: 0,
      minutes_2weeks: 0,
      last_played: Date.parse(t.titleHistory?.lastTimePlayed || "") / 1000 | 0,
      icon_url: https(t.displayImage),
    }));

  if (games.length) {
    const stats = await xbl("player/stats", key, {
      xuids: [person.xuid],
      stats: games.map(g => ({ name: "MinutesPlayed", titleId: g.appid })),
    });
    const minutes = new Map();
    for (const c of stats.statlistscollection || []) {
      for (const s of c.stats || []) minutes.set(String(s.titleid), parseInt(s.value, 10) || 0);
    }
    for (const g of games) g.minutes = minutes.get(g.appid) || 0;
  }
  games.sort((a, b) => b.minutes - a.minutes);

  if (!games.some(g => g.minutes > 0)) {
    throw new XboxError(
      `Found ${person.gamertag || gamertag}, but no playtime is visible. Their game history may be private: ` +
      "on Xbox, Settings → Account → Privacy & online safety → \"Others can see your game and app history\" must be set to Everyone.", 403);
  }

  return {
    player: { name: person.gamertag || gamertag, avatar: https(person.displayPicRaw), created: 0 },
    games,
  };
}

const json = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json; charset=utf-8" },
});

export default async (req) => {
  if (req.method !== "POST") return json(405, { error: "Use POST." });
  try {
    const key = process.env.OPENXBL_KEY;
    if (!key) throw new XboxError("Xbox lookups aren't set up on this site yet.", 503);
    const body = await req.json().catch(() => ({}));
    return json(200, await getXbox(body.gamertag, key));
  } catch (e) {
    if (e instanceof XboxError) return json(e.status, { error: e.message });
    return json(500, { error: "Something went wrong. Try again." });
  }
};

export const config = { path: "/api/xbox" };
