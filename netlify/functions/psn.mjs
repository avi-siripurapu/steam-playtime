// Netlify Function: POST /api/psn  { onlineId }  ->  { player, games }
// Uses PlayStation Network's unofficial mobile-app endpoints (the same ones the psn-api library uses).
// Set PSN_NPSSO in Netlify → Site configuration → Environment variables. The NPSSO token expires about every 2 months.

const AUTH = "https://ca.account.sony.com/api/authz/v3/oauth";
const CLIENT_ID = "09515159-7237-4370-9b40-3806e67c0891";
const REDIRECT = "com.scee.psxandroid.scecompcall://redirect";
const BASIC = "Basic MDk1MTUxNTktNzIzNy00MzcwLTliNDAtMzgwNmU2N2MwODkxOnVjUGprYTV0bnRCMktxc1A=";
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) playtime-tracker/1.0";

class PsnError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}

// Access tokens last an hour; keep one per warm function instance.
let cached = { token: "", expires: 0 };

async function accessToken(npsso) {
  if (cached.token && Date.now() < cached.expires) return cached.token;
  const q = new URLSearchParams({
    access_type: "offline", client_id: CLIENT_ID, redirect_uri: REDIRECT,
    response_type: "code", scope: "psn:mobile.v2.core psn:clientapp",
  });
  let r;
  try {
    r = await fetch(`${AUTH}/authorize?${q}`, { redirect: "manual", headers: { Cookie: `npsso=${npsso}`, "User-Agent": UA } });
  } catch {
    throw new PsnError("Couldn't reach PlayStation Network. Try again shortly.", 502);
  }
  const code = (r.headers.get("location") || "").match(/[?&]code=([^&]+)/)?.[1];
  if (!code) throw new PsnError("The site's PlayStation sign-in has expired. The site owner needs to update PSN_NPSSO.", 503);

  const t = await fetch(`${AUTH}/token`, {
    method: "POST",
    headers: { Authorization: BASIC, "Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA },
    body: new URLSearchParams({ code: decodeURIComponent(code), redirect_uri: REDIRECT, grant_type: "authorization_code", token_format: "jwt" }),
  });
  if (!t.ok) throw new PsnError("PlayStation sign-in failed. The site owner needs to update PSN_NPSSO.", 503);
  const d = await t.json();
  cached = { token: d.access_token, expires: Date.now() + ((d.expires_in || 3600) - 120) * 1000 };
  return cached.token;
}

async function psnGet(url, token) {
  let r;
  try {
    r = await fetch(url, { headers: { Authorization: `Bearer ${token}`, "User-Agent": UA, "Accept-Language": "en-US" } });
  } catch {
    throw new PsnError("Couldn't reach PlayStation Network. Try again shortly.", 502);
  }
  if (r.status === 429) throw new PsnError("Too many PlayStation lookups right now. Wait a few minutes and try again.", 429);
  if (r.status === 401) { cached = { token: "", expires: 0 }; throw new PsnError("PlayStation sign-in expired. Try again.", 503); }
  return { status: r.status, data: await r.json().catch(() => ({})) };
}

// ISO 8601 duration like "PT228H56M33S" or "P1DT2H" -> minutes
function minutesOf(d) {
  const m = /^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?$/.exec(d || "");
  return m ? ((+(m[1] || 0)) * 24 + +(m[2] || 0)) * 60 + +(m[3] || 0) : 0;
}

const https = (u) => (typeof u === "string" && /^https:\/\//.test(u) ? u : "");

async function getPsn(onlineIdRaw, npsso) {
  const onlineId = String(onlineIdRaw || "").trim();
  if (!onlineId) throw new PsnError("Enter a PSN online ID.");
  if (!/^[A-Za-z0-9_-]{3,16}$/.test(onlineId)) throw new PsnError("PSN online IDs are 3–16 letters, numbers, hyphens or underscores.");

  const token = await accessToken(npsso);
  const prof = await psnGet(
    `https://us-prof.np.community.playstation.net/userProfile/v1/users/${encodeURIComponent(onlineId)}/profile2?fields=accountId,onlineId,avatarUrls`, token);
  if (prof.status === 404) throw new PsnError(`No PlayStation player found called "${onlineId}".`, 404);
  if (prof.status !== 200 || !prof.data.profile) throw new PsnError(`PlayStation returned an error (HTTP ${prof.status}). Try again shortly.`, 502);
  const p = prof.data.profile;
  const avatars = p.avatarUrls || [];

  const titles = [];
  let offset = 0;
  for (let page = 0; page < 10; page++) {
    const r = await psnGet(
      `https://m.np.playstation.com/api/gamelist/v2/users/${p.accountId}/titles?categories=ps4_game,ps5_native_game&limit=200&offset=${offset}`, token);
    if (r.status === 403) {
      throw new PsnError(
        `Found ${p.onlineId}, but their gaming history is private. On PS5: Settings → Users and Accounts → Privacy → ` +
        "View and Customize Your Privacy Settings → \"Gaming History\" must be set to Anyone.", 403);
    }
    if (r.status !== 200) throw new PsnError(`PlayStation returned an error (HTTP ${r.status}). Try again shortly.`, 502);
    titles.push(...(r.data.titles || []));
    if (!r.data.nextOffset) break;
    offset = r.data.nextOffset;
  }

  const games = titles.map(t => ({
    appid: `${t.titleId}`,
    name: t.localizedName || t.name || t.titleId,
    minutes: minutesOf(t.playDuration),
    minutes_2weeks: 0,
    last_played: Date.parse(t.lastPlayedDateTime || "") / 1000 | 0,
    icon_url: https(t.localizedImageUrl || t.imageUrl),
    console: t.category === "ps5_native_game" ? "PS5" : "PS4",
  })).sort((a, b) => b.minutes - a.minutes);

  if (!games.some(g => g.minutes > 0)) {
    throw new PsnError(`Found ${p.onlineId}, but no PS4 or PS5 playtime is visible on their account.`, 404);
  }

  return {
    player: { name: p.onlineId, avatar: https((avatars.find(a => a.size === "l") || avatars[0] || {}).avatarUrl), created: 0 },
    games,
  };
}

const json = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json; charset=utf-8" },
});

export default async (req) => {
  if (req.method !== "POST") return json(405, { error: "Use POST." });
  try {
    const npsso = process.env.PSN_NPSSO;
    if (!npsso) throw new PsnError("PlayStation lookups aren't set up on this site yet.", 503);
    const body = await req.json().catch(() => ({}));
    return json(200, await getPsn(body.onlineId, npsso));
  } catch (e) {
    if (e instanceof PsnError) return json(e.status, { error: e.message });
    return json(500, { error: "Something went wrong. Try again." });
  }
};

export const config = { path: "/api/psn" };
