// Netlify Function: GET /api/config -> tells the page whether the site already has a Steam key.
export default async () =>
  new Response(JSON.stringify({ server_has_key: Boolean(process.env.STEAM_API_KEY) }), {
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });

export const config = { path: "/api/config" };
