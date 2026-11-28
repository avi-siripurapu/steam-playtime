// Netlify Function: GET /api/config -> tells the page which lookups the site has keys for.
export default async () =>
  new Response(JSON.stringify({
    server_has_key: Boolean(process.env.STEAM_API_KEY),
    xbox_enabled: Boolean(process.env.OPENXBL_KEY),
    psn_enabled: Boolean(process.env.PSN_NPSSO),
  }), {
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });

export const config = { path: "/api/config" };
