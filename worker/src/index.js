/**
 * Cloudflare Worker — Telemetria de IA em tempo real (@eitotavs)
 *
 * Rotas públicas:
 *   GET  /                           -> Página de status (esmeralda & ouro) + preview ao vivo
 *   GET  /svg/ai-telemetry-dark.svg  -> Card SVG dark (usado no README do GitHub)
 *   GET  /svg/ai-telemetry-light.svg -> Card SVG light (usado no README do GitHub)
 *   GET  /api/telemetry              -> JSON público agregado (CORS liberado p/ futuro site)
 *   GET  /health                     -> Status JSON do Worker
 *
 * Rota privada (protegida por Worker Secret INGEST_TOKEN):
 *   POST /api/ingest                 -> Recebe { telemetry, svg_dark, svg_light } do coletor local
 */

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
};

const NO_CACHE_SVG_HEADERS = {
  "Content-Type": "image/svg+xml; charset=utf-8",
  "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
  "CDN-Cache-Control": "no-store",
  "Pragma": "no-cache",
  "Expires": "0",
  "X-Content-Type-Options": "nosniff",
};

function timingSafeEqual(a, b) {
  const enc = new TextEncoder();
  const ba = enc.encode(a || "");
  const bb = enc.encode(b || "");
  if (ba.length !== bb.length || ba.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < ba.length; i++) {
    diff |= ba[i] ^ bb[i];
  }
  return diff === 0;
}

async function sha256Hex(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

function jsonResponse(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data, null, 2), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

function fallbackSvg(theme) {
  const bg = theme === "light" ? "#FAF8F2" : "#071C13";
  const stroke = theme === "light" ? "#B8933A" : "#C8A44D";
  const fg = theme === "light" ? "#0B2418" : "#F2EAD5";
  const muted = theme === "light" ? "#5A6B60" : "#8FA597";
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 120" width="860" height="120">
  <rect width="860" height="120" rx="10" fill="${bg}" stroke="${stroke}" stroke-width="1"/>
  <text x="32" y="54" font-family="ui-monospace,Consolas,monospace" font-size="13" font-weight="700" fill="${fg}">I · TELEMETRIA DE IA — AGUARDANDO PRIMEIRO ENVIO</text>
  <text x="32" y="80" font-family="ui-monospace,Consolas,monospace" font-size="11" fill="${muted}">Worker Cloudflare ativo. Rode scripts/collect_ai_usage.py --cloudflare no PC para publicar os dados.</text>
</svg>`;
}

function formatCompact(n) {
  const num = Number(n || 0);
  if (num >= 1e9) return `${(num / 1e9).toFixed(2)}B`;
  if (num >= 1e6) return `${(num / 1e6).toFixed(1)}M`;
  if (num >= 1e3) return `${(num / 1e3).toFixed(1)}K`;
  return String(Math.round(num));
}

function statusHtml(meta, telemetry) {
  const s = telemetry?.summary || {};
  const updated = meta?.updated_at || telemetry?.generated_at || "ainda não sincronizado";
  const totalTok = formatCompact(s.total_tokens);
  const cost = s.estimated_cost_usd != null ? `$${Math.round(s.estimated_cost_usd).toLocaleString("en-US")}` : "—";
  const models = s.models_count ?? "—";
  const days = s.active_days ?? "—";

  return `<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>EitoTavs · Telemetria de IA (Cloudflare Worker)</title>
  <style>
    :root { color-scheme: dark; }
    body {
      margin: 0; padding: 32px 20px; background: #05140D; color: #F2EAD5;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      display: flex; justify-content: center;
    }
    main { width: 100%; max-width: 900px; }
    header {
      display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 12px;
      border-bottom: 1px solid rgba(200,164,77,.35); padding-bottom: 14px; margin-bottom: 24px;
    }
    h1 { margin: 0; font-size: 16px; letter-spacing: .12em; color: #E5C165; }
    .pill { font-size: 11px; color: #56D38C; }
    .kpis {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px; margin-bottom: 24px;
    }
    .kpi {
      background: #081E15; border: 1px solid rgba(200,164,77,.28); border-radius: 8px; padding: 14px 16px;
    }
    .kpi label { display: block; font-size: 10px; letter-spacing: .12em; color: #8FA597; margin-bottom: 6px; }
    .kpi strong { font-size: 22px; color: #F2EAD5; }
    .card-wrap {
      border: 1px solid rgba(200,164,77,.32); border-radius: 10px; overflow: hidden; margin-bottom: 20px;
      background: #071C13;
    }
    .card-wrap img { display: block; width: 100%; height: auto; }
    .links { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; }
    a { color: #E5C165; text-decoration: none; }
    a:hover { text-decoration: underline; }
    footer { margin-top: 24px; font-size: 11px; color: #8FA597; }
  </style>
</head>
<body>
  <main>
    <header>
      <h1>EITOTAVS · TELEMETRIA DE IA</h1>
      <span class="pill">● LIVE EDGE · atualizado em ${updated}</span>
    </header>
    <section class="kpis">
      <div class="kpi"><label>TOKENS</label><strong>${totalTok}</strong></div>
      <div class="kpi"><label>CUSTO EST. API</label><strong>${cost}</strong></div>
      <div class="kpi"><label>MODELOS</label><strong>${models}</strong></div>
      <div class="kpi"><label>DIAS ATIVOS</label><strong>${days}</strong></div>
    </section>
    <div class="card-wrap">
      <img src="/svg/ai-telemetry-dark.svg" alt="Telemetria de IA — EitoTavs" />
    </div>
    <div class="links">
      <a href="/svg/ai-telemetry-dark.svg">SVG Dark</a>
      <a href="/svg/ai-telemetry-light.svg">SVG Light</a>
      <a href="/api/telemetry">JSON API (/api/telemetry)</a>
      <a href="/health">Health (/health)</a>
      <a href="https://github.com/eitotavs">GitHub @eitotavs</a>
    </div>
    <footer>Servido na borda via Cloudflare Workers + KV · Teresina, PI</footer>
  </main>
</body>
</html>`;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    // 1. POST /api/ingest — recebe atualização autenticada do coletor local do PC
    if (path === "/api/ingest" && request.method === "POST") {
      if (!env.INGEST_TOKEN) {
        return jsonResponse({ ok: false, error: "INGEST_TOKEN secret not configured" }, 500);
      }
      const auth = request.headers.get("Authorization") || "";
      const token = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
      if (!timingSafeEqual(token, env.INGEST_TOKEN)) {
        return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
      }

      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ ok: false, error: "Invalid JSON payload" }, 400);
      }

      const { telemetry, svg_dark, svg_light } = body || {};
      if (typeof svg_dark !== "string" || !svg_dark.includes("<svg")) {
        return jsonResponse({ ok: false, error: "Missing valid svg_dark" }, 400);
      }
      if (typeof svg_light !== "string" || !svg_light.includes("<svg")) {
        return jsonResponse({ ok: false, error: "Missing valid svg_light" }, 400);
      }
      if (!telemetry || typeof telemetry !== "object") {
        return jsonResponse({ ok: false, error: "Missing telemetry JSON object" }, 400);
      }

      const updatedAt = telemetry.generated_at || new Date().toISOString();
      const etag = await sha256Hex(`${updatedAt}:${svg_dark.length}:${telemetry?.summary?.total_tokens ?? 0}`);
      const meta = {
        updated_at: updatedAt,
        received_at: new Date().toISOString(),
        etag,
        total_tokens: telemetry?.summary?.total_tokens ?? 0,
        estimated_cost_usd: telemetry?.summary?.estimated_cost_usd ?? 0,
      };

      await Promise.all([
        env.TELEMETRY_KV.put("svg:dark", svg_dark),
        env.TELEMETRY_KV.put("svg:light", svg_light),
        env.TELEMETRY_KV.put("telemetry:json", JSON.stringify(telemetry)),
        env.TELEMETRY_KV.put("meta", JSON.stringify(meta)),
      ]);

      return jsonResponse({ ok: true, ...meta }, 200);
    }

    // 2. GET /svg/ai-telemetry-{dark,light}.svg — usado diretamente no README do GitHub
    if (
      request.method === "GET" &&
      (path === "/svg/ai-telemetry-dark.svg" || path === "/svg/ai-telemetry-light.svg")
    ) {
      const theme = path.includes("light") ? "light" : "dark";
      const [svg, metaRaw] = await Promise.all([
        env.TELEMETRY_KV.get(`svg:${theme}`),
        env.TELEMETRY_KV.get("meta"),
      ]);
      const meta = metaRaw ? JSON.parse(metaRaw) : null;
      const etag = meta?.etag ? `"${meta.etag}-${theme}"` : undefined;

      if (etag && request.headers.get("If-None-Match") === etag) {
        return new Response(null, {
          status: 304,
          headers: { ...NO_CACHE_SVG_HEADERS, ETag: etag },
        });
      }

      const headers = { ...NO_CACHE_SVG_HEADERS };
      if (etag) headers.ETag = etag;
      return new Response(svg || fallbackSvg(theme), { status: 200, headers });
    }

    // 3. GET /api/telemetry — API pública JSON (para futuro site pessoal / integrações)
    if (request.method === "GET" && path === "/api/telemetry") {
      const raw = await env.TELEMETRY_KV.get("telemetry:json");
      if (!raw) {
        return jsonResponse({ ok: false, error: "No telemetry uploaded yet" }, 404);
      }
      return new Response(raw, {
        status: 200,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-cache, max-age=30",
          ...CORS_HEADERS,
        },
      });
    }

    // 4. GET /health — diagnóstico rápido
    if (request.method === "GET" && path === "/health") {
      const metaRaw = await env.TELEMETRY_KV.get("meta");
      const meta = metaRaw ? JSON.parse(metaRaw) : null;
      return jsonResponse({ ok: true, synced: Boolean(meta), meta });
    }

    // 5. GET / — página de status ao vivo
    if (request.method === "GET" && path === "/") {
      const [metaRaw, telRaw] = await Promise.all([
        env.TELEMETRY_KV.get("meta"),
        env.TELEMETRY_KV.get("telemetry:json"),
      ]);
      const meta = metaRaw ? JSON.parse(metaRaw) : null;
      const telemetry = telRaw ? JSON.parse(telRaw) : null;
      return new Response(statusHtml(meta, telemetry), {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "no-cache, max-age=30",
        },
      });
    }

    return jsonResponse({ ok: false, error: "Not found" }, 404);
  },
};
