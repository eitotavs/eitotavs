#!/usr/bin/env python3
"""
Atualizador dinâmico do perfil GitHub (@eitotavs).
Consulta a API oficial do GitHub, atualiza automaticamente:
  1. hero.svg (ticker animado com linguagens/stack reais + avatar atual no medalhão + ano)
  2. README.md (projetos públicos mais recentes + linguagens/stack + ficha técnica)
"""

import base64
import datetime
import html
import io
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ai_telemetry_svg import build_ai_telemetry_svg

ROOT = SCRIPTS_DIR.parent
CONFIG_PATH = ROOT / "profile.config.json"
PLATES_DIR = ROOT / "assets" / "plates"
HERO_SVG_PATH = ROOT / "hero.svg"
README_PATH = ROOT / "README.md"
AI_USAGE_PATH = ROOT / "data" / "ai-usage.json"

TOPIC_TOOL_MAP = {
    "nextjs": "Next.js",
    "next-js": "Next.js",
    "react": "React",
    "nodejs": "Node.js",
    "node": "Node.js",
    "mcp": "MCP",
    "mcp-apps": "MCP",
    "tailwindcss": "Tailwind",
    "tailwind": "Tailwind",
    "docker": "Docker",
    "postgres": "Postgres",
    "postgresql": "Postgres",
    "supabase": "Supabase",
    "fastapi": "FastAPI",
    "django": "Django",
    "flask": "Flask",
    "vue": "Vue",
    "svelte": "Svelte",
    "astro": "Astro",
    "ibge": "IBGE",
    "landsat": "Landsat 9",
}


def get_github_token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    try:
        res = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=8, check=False)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return None


def gh_request(url: str, accept_json: bool = True, post_body: dict | None = None):
    headers = {
        "User-Agent": "eitotavs-profile-updater",
    }
    if accept_json:
        headers["Accept"] = "application/vnd.github+json"
    token = get_github_token()
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"

    data = None
    if post_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(post_body).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if accept_json else raw


def fetch_commit_activity(username: str, tz_offset_hours: int = -3) -> dict[str, int]:
    """Busca contribuições/commits diários dos últimos 30 dias via GitHub GraphQL (fallback REST)."""
    tz = datetime.timezone(datetime.timedelta(hours=tz_offset_hours))
    today = datetime.datetime.now(tz).date()
    start_date = today - datetime.timedelta(days=29)

    from_iso = f"{start_date.isoformat()}T00:00:00Z"
    to_iso = f"{today.isoformat()}T23:59:59Z"

    token = get_github_token()
    if token:
        query = (
            "query($login:String!,$from:DateTime!,$to:DateTime!){"
            " user(login:$login){"
            "  contributionsCollection(from:$from,to:$to){"
            "   contributionCalendar{ weeks{ contributionDays{ date contributionCount } } }"
            "  }"
            " }"
            "}"
        )
        try:
            resp = gh_request(
                "https://api.github.com/graphql",
                post_body={"query": query, "variables": {"login": username, "from": from_iso, "to": to_iso}},
            )
            weeks = (
                resp.get("data", {})
                .get("user", {})
                .get("contributionsCollection", {})
                .get("contributionCalendar", {})
                .get("weeks", [])
            )
            daily: dict[str, int] = {}
            for w in weeks:
                for day in w.get("contributionDays", []):
                    dkey = day.get("date")
                    if dkey:
                        daily[dkey] = int(day.get("contributionCount") or 0)
            if daily:
                return daily
        except Exception as exc:
            print(f"      Aviso GraphQL contributions: {exc}")

    # Fallback público via REST events (sem token)
    daily_rest: dict[str, int] = {}
    try:
        events = gh_request(f"https://api.github.com/users/{username}/events/public?per_page=100")
        for ev in events:
            if ev.get("type") != "PushEvent":
                continue
            ts = ev.get("created_at") or ""
            if not ts:
                continue
            dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz)
            dk = dt.strftime("%Y-%m-%d")
            commits = ev.get("payload", {}).get("size") or len(ev.get("payload", {}).get("commits") or []) or 1
            daily_rest[dk] = daily_rest.get(dk, 0) + int(commits)
    except Exception as exc:
        print(f"      Aviso REST events fallback: {exc}")
    return daily_rest


def compose_crest_with_avatar(avatar_bytes: bytes) -> str:
    """Compoe o avatar atual do GitHub no centro do medalhao da placa crest_ring.png."""
    ring = Image.open(PLATES_DIR / "crest_ring.png").convert("RGBA")
    rw, rh = ring.size  # 520 x 556

    # Centro e raio interno exatos do medalhao na placa 520x556
    cx = 359.5 * (rw / 720.0)
    cy = 387.5 * (rh / 770.0)
    inner_r = 194.0 * (rw / 720.0)

    av = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    # Crop quadrado central caso o avatar nao seja 1:1
    min_side = min(av.size)
    left = (av.width - min_side) // 2
    top = (av.height - min_side) // 2
    av = av.crop((left, top, left + min_side, top + min_side))

    av_size = int(round(inner_r * 2.0 * 1.04))
    av_rs = av.resize((av_size, av_size), Image.Resampling.LANCZOS)
    av_arr = np.array(av_rs, dtype=np.float32)

    # Detecta automaticamente se o avatar e um desenho P&B (como o stick figure) ou foto colorida
    rgb_spread = np.max(av_arr, axis=2) - np.min(av_arr, axis=2)
    is_monochrome = float(np.mean(rgb_spread)) < 14.0

    if is_monochrome:
        # Harmoniza desenho P&B com pergaminho marfim quente + tinta verde-carvao
        gray = (0.299 * av_arr[:, :, 0] + 0.587 * av_arr[:, :, 1] + 0.114 * av_arr[:, :, 2]) / 255.0
        ink = np.array([15.0, 24.0, 20.0], dtype=np.float32)
        paper = np.array([242.0, 236.0, 218.0], dtype=np.float32)
        tinted = ink[None, None, :] * (1.0 - gray[:, :, None]) + paper[None, None, :] * gray[:, :, None]
    else:
        # Preserva cores naturais de foto real com levissimo ajuste de vinheta de camafeu
        tinted = av_arr.copy()

    # Sombra interna suave junto a borda do aro dourado
    ay, ax = np.ogrid[:av_size, :av_size]
    ac = av_size / 2.0
    dist_px = np.sqrt((ax - ac) ** 2 + (ay - ac) ** 2)
    ar = dist_px / inner_r
    rim_shadow = 1.0 - 0.18 * np.clip((ar - 0.72) / 0.28, 0.0, 1.0) ** 1.8
    tinted *= rim_shadow[:, :, None]

    # Mascara circular encaixando logo atras do aro dourado
    clip_r = inner_r - 0.8
    av_alpha = np.clip((clip_r - dist_px) / 2.2, 0.0, 1.0) * 255.0
    av_medallion = np.zeros((av_size, av_size, 4), dtype=np.uint8)
    av_medallion[:, :, :3] = np.clip(tinted, 0, 255).astype(np.uint8)
    av_medallion[:, :, 3] = np.clip(av_alpha, 0, 255).astype(np.uint8)

    canvas = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
    paste_x = int(round(cx - av_size / 2.0))
    paste_y = int(round(cy - av_size / 2.0))
    canvas.alpha_composite(Image.fromarray(av_medallion), (paste_x, paste_y))
    canvas.alpha_composite(ring, (0, 0))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def build_hero_svg(cfg: dict, crest_b64: str, ticker_items: list[str], year: int) -> str:
    frame_b64 = base64.b64encode((PLATES_DIR / "frame.jpg").read_bytes()).decode("ascii")

    nb = "&#160;"
    sep = f"{nb}{nb}·{nb}{nb}"
    ticker_block = sep.join(html.escape(item.upper()) for item in ticker_items) + sep
    # Estima largura visual exata em px (monoespacada ~9.5px/char + espaco do tracking 2.2px)
    plain_len = sum(len(item) + 5 for item in ticker_items)
    block_w = max(720, int(round(plain_len * 10.6)))

    bio_lines = cfg["banner_bio_lines"]
    bio_svg = "\n".join(
        f'    <text x="120" y="{294 + idx * 25}" class="sans" font-size="15" fill="#ECE7DA" opacity="0.88">{html.escape(line)}</text>'
        for idx, line in enumerate(bio_lines[:3])
    )

    display_name = html.escape(cfg["display_name"])
    username = html.escape(cfg["username"])
    masthead_right = html.escape(cfg["masthead_right"].upper())
    role_upper = html.escape(cfg["role"].upper())
    focus_label = html.escape(cfg["focus_label"])
    city = html.escape(cfg["city"])
    coords = html.escape(cfg["coords"])

    # Posicao do losango dourado proporcional ao tamanho do texto no topo direito
    est_corte_w = len(cfg["masthead_right"]) * 10.5
    diamond_x = round(1134 - est_corte_w - 13, 1)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1344 600" width="1344" height="600" role="img" aria-label="{display_name} — {masthead_right}">
  <defs>
    <!-- Gradiente Metálico Ouro Folha para Tipografia -->
    <linearGradient id="goldText" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#FCF1C8" />
      <stop offset="38%" stop-color="#EACC7E" />
      <stop offset="76%" stop-color="#C79E46" />
      <stop offset="100%" stop-color="#A87F2E" />
    </linearGradient>

    <!-- Filete Vertical Suíço com Fade -->
    <linearGradient id="vRuleGrad" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#D6B362" stop-opacity="0" />
      <stop offset="15%" stop-color="#D6B362" stop-opacity="0.36" />
      <stop offset="85%" stop-color="#D6B362" stop-opacity="0.36" />
      <stop offset="100%" stop-color="#D6B362" stop-opacity="0" />
    </linearGradient>

    <!-- Reflexo Sutil de Folha de Ouro -->
    <linearGradient id="goldSheen" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#F8E49C" stop-opacity="0" />
      <stop offset="48%" stop-color="#F8E49C" stop-opacity="0.085" />
      <stop offset="52%" stop-color="#FFF5D6" stop-opacity="0.11" />
      <stop offset="100%" stop-color="#F8E49C" stop-opacity="0" />
    </linearGradient>

    <!-- Fade suave nas extremidades da faixa do ticker -->
    <linearGradient id="tickerFadeL" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#030F0B" stop-opacity="1" />
      <stop offset="100%" stop-color="#030F0B" stop-opacity="0" />
    </linearGradient>
    <linearGradient id="tickerFadeR" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#030F0B" stop-opacity="0" />
      <stop offset="100%" stop-color="#030F0B" stop-opacity="1" />
    </linearGradient>

    <!-- Halo Suave do Status -->
    <radialGradient id="statusGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#5EDA96" stop-opacity="0.65" />
      <stop offset="100%" stop-color="#5EDA96" stop-opacity="0" />
    </radialGradient>

    <!-- Sombra suave para o nome e brasão -->
    <filter id="softShadow" x="-10%" y="-10%" width="120%" height="125%">
      <feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#010A07" flood-opacity="0.52" />
    </filter>

    <clipPath id="posterClip">
      <rect x="44" y="44" width="1256" height="512" />
    </clipPath>

    <clipPath id="tickerClip">
      <rect x="218" y="478" width="908" height="40" />
    </clipPath>
  </defs>

  <style>
    .serif {{ font-family: Georgia, 'Palatino Linotype', 'Book Antiqua', 'Times New Roman', serif; }}
    .sans  {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
    .mono  {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace; }}

    .sheen {{ animation: foilSweep 8.5s ease-in-out infinite; }}
    .ticker-track {{ animation: marquee 22s linear infinite; }}
    .m1 {{ animation: morse 2.2s ease-in-out infinite; }}
    .m2 {{ animation: morse 2.2s ease-in-out 0.45s infinite; }}
    .m3 {{ animation: morse 2.2s ease-in-out 0.9s infinite; }}
    .status-pulse {{ animation: pulseDot 2.8s ease-in-out infinite; }}
    .crest-breath {{ animation: crestGlow 5.5s ease-in-out infinite; }}
    .glint-a {{ animation: twinkle 3.8s ease-in-out infinite; }}
    .glint-b {{ animation: twinkle 3.8s ease-in-out 1.9s infinite; }}

    @keyframes foilSweep {{
      0%   {{ transform: translateX(-380px) skewX(-22deg); }}
      48%  {{ transform: translateX(1620px) skewX(-22deg); }}
      100% {{ transform: translateX(1620px) skewX(-22deg); }}
    }}
    @keyframes marquee {{
      from {{ transform: translateX(0px); }}
      to   {{ transform: translateX(-{block_w}px); }}
    }}
    @keyframes morse {{
      0%, 100% {{ opacity: 1; }}
      50%      {{ opacity: 0.24; }}
    }}
    @keyframes pulseDot {{
      0%, 100% {{ opacity: 1; }}
      50%      {{ opacity: 0.35; }}
    }}
    @keyframes crestGlow {{
      0%, 100% {{ opacity: 1; }}
      50%      {{ opacity: 0.92; }}
    }}
    @keyframes twinkle {{
      0%, 100% {{ opacity: 0.15; }}
      50%      {{ opacity: 0.9; }}
    }}
  </style>

  <!-- Base: Papel/Veludo Verde-Esmeralda + Moldura Dupla e Filigranas Gravadas em Folha de Ouro -->
  <image href="data:image/jpeg;base64,{frame_b64}" x="0" y="0" width="1344" height="600" preserveAspectRatio="none" />

  <!-- Reflexo Dourado Suave Passando pela Placa -->
  <g clip-path="url(#posterClip)">
    <rect x="0" y="36" width="260" height="530" fill="url(#goldSheen)" class="sheen" />
  </g>

  <!-- TOPO: MASTHEAD EDITORIAL -->
  <g transform="translate(210, 74)">
    <rect x="0"  y="0" width="24" height="2.4" rx="1" fill="#E8C97A" class="m1" />
    <circle cx="33" cy="1.2" r="1.8" fill="#5EDA96" class="m2" />
    <rect x="42" y="0" width="14" height="2.4" rx="1" fill="#E8C97A" class="m3" />
    <circle cx="65" cy="1.2" r="1.8" fill="#5EDA96" class="m1" />
    <circle cx="74" cy="1.2" r="1.8" fill="#E8C97A" class="m2" />
    <line x1="86" y1="1.2" x2="128" y2="1.2" stroke="#D6B362" stroke-width="1" opacity="0.4" />
  </g>

  <text x="210" y="96" class="mono" font-size="11.5" letter-spacing="2.4" fill="#DFC37E">DEV <tspan fill="#D6B362" opacity="0.55">·</tspan> <tspan fill="#F2ECE0" letter-spacing="1.4">@{username}</tspan></text>

  <g>
    <polygon points="{diamond_x},88 {diamond_x + 3.2},91.2 {diamond_x},94.4 {diamond_x - 3.2},91.2" fill="#D8B662" opacity="0.88" />
    <text x="1134" y="95" text-anchor="end" class="sans" font-size="11.5" font-weight="600" letter-spacing="3.6" fill="#EBD293">{masthead_right}</text>
  </g>

  <line x1="208" y1="109" x2="1136" y2="109" stroke="#D6B362" stroke-width="0.9" opacity="0.38" />
  <line x1="208" y1="113" x2="1136" y2="113" stroke="#D6B362" stroke-width="0.5" opacity="0.16" />

  <!-- GRID SUÍÇO EM 3 COLUNAS -->
  <g>
    <text x="118" y="206" class="serif" font-size="68" font-weight="700" fill="url(#goldText)" letter-spacing="0.4" filter="url(#softShadow)">{display_name}</text>
    <line x1="120" y1="228" x2="182" y2="228" stroke="#DFBF70" stroke-width="1.3" opacity="0.85" />

    <text x="120" y="256" class="sans" font-size="12" font-weight="600" letter-spacing="2.2" fill="#DFC37E">{role_upper}</text>

{bio_svg}

    <line x1="120" y1="382" x2="550" y2="382" stroke="#D6B362" stroke-width="0.9" opacity="0.28" />

    <circle cx="126" cy="410" r="9" fill="url(#statusGlow)" class="status-pulse" />
    <circle cx="126" cy="410" r="3.6" fill="#5EDA96" class="status-pulse" />
    <text x="142" y="414" class="mono" font-size="11.8" letter-spacing="0.8" fill="#E6E0D0" opacity="0.82">Em foco · <tspan fill="#EDD493" font-weight="600">{focus_label}</tspan></text>
  </g>

  <rect x="590" y="136" width="1.2" height="308" fill="url(#vRuleGrad)" />

  <g>
    <text x="622" y="156" class="mono" font-size="10.2" letter-spacing="3.0" fill="#DAB868" opacity="0.78">ÍNDICE</text>

    <line x1="622" y1="176" x2="874" y2="176" stroke="#D6B362" stroke-width="0.9" opacity="0.26" />
    <text x="622" y="211" class="serif" font-size="19" font-style="italic" font-weight="700" fill="#DFC072">I.</text>
    <text x="666" y="211" class="serif" font-size="21" fill="#F2ECE0">Telemetria</text>
    <text x="874" y="209" text-anchor="end" class="mono" font-size="10" letter-spacing="1.4" fill="#DAB868" opacity="0.68">IA · TOKENS</text>

    <line x1="622" y1="230" x2="874" y2="230" stroke="#D6B362" stroke-width="0.9" opacity="0.26" />
    <text x="622" y="265" class="serif" font-size="19" font-style="italic" font-weight="700" fill="#DFC072">II.</text>
    <text x="666" y="265" class="serif" font-size="21" fill="#F2ECE0">Projetos</text>
    <text x="874" y="263" text-anchor="end" class="mono" font-size="10" letter-spacing="1.4" fill="#DAB868" opacity="0.68">UFPI · WEB</text>

    <line x1="622" y1="284" x2="874" y2="284" stroke="#D6B362" stroke-width="0.9" opacity="0.26" />
    <text x="622" y="319" class="serif" font-size="19" font-style="italic" font-weight="700" fill="#DFC072">III.</text>
    <text x="666" y="319" class="serif" font-size="21" fill="#F2ECE0">Ficha Técnica</text>
    <text x="874" y="317" text-anchor="end" class="mono" font-size="10" letter-spacing="1.4" fill="#DAB868" opacity="0.68">STACK</text>
    <line x1="622" y1="338" x2="874" y2="338" stroke="#D6B362" stroke-width="0.9" opacity="0.26" />

    <text x="622" y="394" class="serif" font-size="19" font-weight="700" letter-spacing="1.6" fill="#EBD293">{city} · {year}</text>
    <text x="622" y="416" class="mono" font-size="10.2" letter-spacing="1.8" fill="#DAB868" opacity="0.68">{coords}</text>
  </g>

  <rect x="902" y="136" width="1.2" height="308" fill="url(#vRuleGrad)" />

  <g class="crest-breath" filter="url(#softShadow)">
    <image href="data:image/png;base64,{crest_b64}" x="916" y="128" width="303" height="324" />
  </g>
  <g class="glint-a" transform="translate(1008, 152)">
    <path d="M0,-5 L1.2,-1.2 L5,0 L1.2,1.2 L0,5 L-1.2,1.2 L-5,0 L-1.2,-1.2 Z" fill="#F8E49C" />
  </g>
  <g class="glint-b" transform="translate(1128, 152)">
    <path d="M0,-4.5 L1.1,-1.1 L4.5,0 L1.1,1.1 L0,4.5 L-1.1,1.1 L-4.5,0 L-1.1,-1.1 Z" fill="#F8E49C" />
  </g>

  <!-- RODAPÉ: FAIXA ESCURA EMOLDURADA EM DOURADO COM TICKER ANIMADO DA STACK -->
  <g>
    <rect x="208" y="476" width="928" height="44" rx="2" fill="#030F0B" fill-opacity="0.92" stroke="#D8B664" stroke-width="1.2" />
    <rect x="212" y="480" width="920" height="36" rx="1" fill="none" stroke="#D8B664" stroke-width="0.65" stroke-opacity="0.32" />

    <g clip-path="url(#tickerClip)">
      <g class="ticker-track">
        <text x="224" y="502" textLength="{block_w}" lengthAdjust="spacing" class="mono" font-size="12" font-weight="600" fill="#EBD293" letter-spacing="2.2">{ticker_block}</text>
        <text x="{224 + block_w}" y="502" textLength="{block_w}" lengthAdjust="spacing" class="mono" font-size="12" font-weight="600" fill="#EBD293" letter-spacing="2.2">{ticker_block}</text>
        <text x="{224 + block_w * 2}" y="502" textLength="{block_w}" lengthAdjust="spacing" class="mono" font-size="12" font-weight="600" fill="#EBD293" letter-spacing="2.2">{ticker_block}</text>
      </g>
      <rect x="218" y="481" width="44" height="34" fill="url(#tickerFadeL)" />
      <rect x="1082" y="481" width="44" height="34" fill="url(#tickerFadeR)" />
    </g>
  </g>
</svg>
'''


LANG_COLORS = {
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "Python": "#3572A5",
    "CSS": "#663399",
    "HTML": "#e34c26",
    "Shell": "#89e051",
    "PowerShell": "#012456",
    "Rust": "#dea584",
    "Go": "#00ADD8",
    "C": "#555555",
    "C++": "#f34b7d",
    "C#": "#178600",
    "Java": "#b07219",
    "SQL": "#e38c00",
    "Vue": "#41b883",
    "Svelte": "#ff3e00",
    "PHP": "#4F5D95",
    "Ruby": "#701516",
    "Kotlin": "#A97BFF",
    "Swift": "#F05138",
    "Dart": "#00B4AB",
    "Jupyter Notebook": "#DA5B0B",
    "Batchfile": "#C1F12E",
}

ASSETS_DIR = ROOT / "assets"


def format_pct_ptbr(pct: float) -> str:
    return f"{pct:.1f}".replace(".", ",") + " %"


def build_langs_bar_svg(lang_entries: list[tuple[str, int]], theme: str = "dark") -> str:
    """Gera barra segmentada de linguagens no estilo nativo do GitHub (dark ou light)."""
    is_dark = theme == "dark"
    fg_main = "#e6edf3" if is_dark else "#1f2328"
    fg_muted = "#848d97" if is_dark else "#656d76"
    track_bg = "#21262d" if is_dark else "#eaeef2"

    total = sum(b for _, b in lang_entries) or 1
    # Mostra no maximo 6 linguagens principais, agrupando o resto em "Outras" se passar
    items = list(lang_entries[:6])
    if len(lang_entries) > 6:
        rest = sum(b for _, b in lang_entries[6:])
        if rest > 0:
            items.append(("Outras", rest))

    width = 310
    bar_y = 2
    bar_h = 8
    gap = 2.0
    n = len(items)

    # Calcula larguras proporcionais garantindo visibilidade minima para fatias muito pequenas
    raw_widths = [(b / total) * width for _, b in items]
    min_w = 5.0
    adj_widths = [max(min_w, w) for w in raw_widths]
    scale = width / sum(adj_widths)
    widths = [w * scale for w in adj_widths]

    rects = []
    cur_x = 0.0
    for idx, ((lang, _), seg_w) in enumerate(zip(items, widths)):
        color = LANG_COLORS.get(lang, "#8b949e")
        draw_w = seg_w - (gap if idx < n - 1 else 0.0)
        if draw_w < 1.0:
            draw_w = 1.0
        rects.append(f'    <rect x="{cur_x:.2f}" y="{bar_y}" width="{draw_w:.2f}" height="{bar_h}" fill="{color}" />')
        cur_x += seg_w

    # Legenda em 2 colunas estilo GitHub nativo
    legend_start_y = 27
    row_h = 20
    col_x = [0, 158]
    legend_parts = []
    for idx, (lang, nbytes) in enumerate(items):
        col = idx % 2
        row = idx // 2
        lx = col_x[col]
        ly = legend_start_y + row * row_h
        color = LANG_COLORS.get(lang, "#8b949e")
        pct_str = format_pct_ptbr((nbytes / total) * 100.0)
        safe_lang = html.escape(lang)
        legend_parts.append(
            f'  <circle cx="{lx + 4}" cy="{ly - 4}" r="4" fill="{color}" />\n'
            f'  <text x="{lx + 14}" y="{ly}" font-family="-apple-system, BlinkMacSystemFont, \'Segoe UI\', \'Noto Sans\', Helvetica, Arial, sans-serif" font-size="11.5">'
            f'<tspan font-weight="600" fill="{fg_main}">{safe_lang}</tspan>'
            f'<tspan fill="{fg_muted}" dx="5">{pct_str}</tspan>'
            f'</text>'
        )

    rows = (len(items) + 1) // 2
    height = legend_start_y + (rows - 1) * row_h + 7

    rects_svg = "\n".join(rects)
    legend_svg = "\n".join(legend_parts)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="Distribuição de linguagens">
  <defs>
    <clipPath id="barClip">
      <rect x="0" y="{bar_y}" width="{width}" height="{bar_h}" rx="4" ry="4" />
    </clipPath>
  </defs>
  <rect x="0" y="{bar_y}" width="{width}" height="{bar_h}" rx="4" ry="4" fill="{track_bg}" />
  <g clip-path="url(#barClip)">
{rects_svg}
  </g>
{legend_svg}
</svg>
'''


def format_two_lines(items: list[str], split_at: int = 2) -> str:
    if len(items) <= split_at:
        return " · ".join(html.escape(x) for x in items)
    line1 = " · ".join(html.escape(x) for x in items[:split_at])
    line2 = " · ".join(html.escape(x) for x in items[split_at:])
    return f"{line1}<br/>{line2}"


def build_readme(
    cfg: dict,
    selected_repos: list[dict],
    eco_tools: list[str],
    year: int,
    has_ai_telemetry: bool = False,
) -> str:
    custom_map = cfg.get("custom_repos", {})
    project_blocks = []

    for idx, repo in enumerate(selected_repos, start=1):
        num = f"{idx:02d}"
        name = repo["name"]
        custom = custom_map.get(name, {})

        title = html.escape(custom.get("display_title", name))
        primary_url = custom.get("primary_url") or repo.get("homepage") or repo["html_url"]
        if primary_url and not primary_url.startswith(("http://", "https://")):
            primary_url = "https://" + primary_url
        primary_url = html.escape(primary_url)
        repo_url = html.escape(repo["html_url"])

        # Monta metadados sutis (link de repositorio opcional + linguagem + extras)
        meta_parts = []
        if custom.get("show_repo_link") or (primary_url != repo_url and primary_url):
            meta_parts.append(f'<a href="{repo_url}">repositório</a>')

        if custom.get("meta_override"):
            meta_parts.append(html.escape(custom["meta_override"]))
        else:
            seen_meta = set()
            if repo.get("language"):
                meta_parts.append(html.escape(repo["language"]))
                seen_meta.add(repo["language"].lower())
            for extra in custom.get("meta_extra", []):
                if extra.lower() not in seen_meta:
                    meta_parts.append(html.escape(extra))
                    seen_meta.add(extra.lower())
            # Para repos novos sem entrada customizada, adiciona ate 2 topics relevantes
            if not custom:
                for t in repo.get("topics", [])[:2]:
                    nice = TOPIC_TOOL_MAP.get(t.lower(), t)
                    if nice.lower() not in seen_meta:
                        meta_parts.append(html.escape(nice))
                        seen_meta.add(nice.lower())

        meta_html = f' · <sub>{" · ".join(meta_parts)}</sub>' if meta_parts else ""
        desc = html.escape(custom.get("description") or repo.get("description") or "Projeto em desenvolvimento.")

        project_blocks.append(
            f'''      <p>
        <img src="./assets/num-{num}.svg" height="15" alt="{num}" /> <a href="{primary_url}"><b>{title}</b></a>{meta_html}<br/>
        {desc}
      </p>'''
        )

    # Item 04: projetos academicos privados da UFPI
    priv = cfg.get("private_academic_item", {})
    if priv.get("enabled"):
        num = f"{len(project_blocks) + 1:02d}"
        # Garante que o SVG do numero exista (temos num-01..num-04 em assets/)
        num_svg = f"./assets/num-{min(len(project_blocks) + 1, 4):02d}.svg"
        project_blocks.append(
            f'''      <p>
        <img src="{num_svg}" height="15" alt="{num}" /> <b>{html.escape(priv["title"])}</b> · <sub>{html.escape(priv["meta"])}</sub><br/>
        {html.escape(priv["description"])}
      </p>'''
        )

    projects_html = "\n".join(project_blocks)
    eco_html = format_two_lines(eco_tools[:6], split_at=3)
    contacts_html = " · ".join(
        f'<a href="{html.escape(c["url"])}">{html.escape(c["label"])}</a>'
        for c in cfg.get("contact_links", [])
    )

    telemetry_block = ""
    if has_ai_telemetry:
        live_base = str(cfg.get("ai_telemetry", {}).get("live_base_url") or "").strip().rstrip("/")
        if live_base:
            light_src = html.escape(f"{live_base}/svg/ai-telemetry-light.svg")
            dark_src = html.escape(f"{live_base}/svg/ai-telemetry-dark.svg")
            telemetry_block = f'''<img src="./assets/kicker-telemetria.svg" height="16" alt="I · TELEMETRIA DE IA" />
<br/><br/>
<a href="{html.escape(live_base)}">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="{light_src}" />
    <img src="{dark_src}" width="100%" alt="Telemetria de IA — Tokens, Voronoi por modelo e atividade de 7 dias" />
  </picture>
</a>

<br/>

'''
        else:
            telemetry_block = '''<img src="./assets/kicker-telemetria.svg" height="16" alt="I · TELEMETRIA DE IA" />
<br/><br/>
<picture>
  <source media="(prefers-color-scheme: light)" srcset="./assets/ai-telemetry-light.svg" />
  <img src="./assets/ai-telemetry-dark.svg" width="100%" alt="Telemetria de IA — Tokens, Voronoi por modelo e atividade de 7 dias" />
</picture>

<br/>

'''

    return f'''<p align="center">
  <a href="{html.escape(cfg["focus_url"])}">
    <img src="./hero.svg" width="100%" alt="{html.escape(cfg["display_name"])} — {html.escape(cfg["masthead_right"])}" />
  </a>
</p>

<br/>

{telemetry_block}<table>
  <tr>
    <td width="58%" valign="top">
      <img src="./assets/kicker-projetos.svg" height="16" alt="II · ENGENHARIA & PROJETOS" />
      <h3>{html.escape(cfg["headline"])}</h3>
      <p>
        {cfg["readme_intro"]}
      </p>
{projects_html}
    </td>
    <td width="42%" valign="top">
      <img src="./assets/kicker-ficha.svg" height="16" alt="III · FICHA TÉCNICA" />
      <br/><br/>
      <table>
        <tr>
          <td align="left"><img src="./assets/key-base.svg" height="14" alt="BASE" /></td>
          <td align="right">{cfg["base_label"]}</td>
        </tr>
        <tr>
          <td align="left"><img src="./assets/key-formacao.svg" height="14" alt="FORMAÇÃO" /></td>
          <td align="right">{cfg["education_label"]}</td>
        </tr>
        <tr>
          <td colspan="2" align="left">
            <img src="./assets/key-linguagens.svg" height="14" alt="LINGUAGENS" /><br/><br/>
            <picture>
              <source media="(prefers-color-scheme: light)" srcset="./assets/langs-bar-light.svg" />
              <img src="./assets/langs-bar-dark.svg" width="100%" alt="Linguagens" />
            </picture>
          </td>
        </tr>
        <tr>
          <td align="left"><img src="./assets/key-web.svg" height="14" alt="WEB & DADOS" /></td>
          <td align="right">{eco_html}</td>
        </tr>
        <tr>
          <td align="left"><img src="./assets/key-foco.svg" height="14" alt="EM FOCO" /></td>
          <td align="right"><a href="{html.escape(cfg["focus_url"])}"><b>{html.escape(cfg["focus_label"])}</b></a></td>
        </tr>
        <tr>
          <td align="left"><img src="./assets/key-status.svg" height="14" alt="STATUS" /></td>
          <td align="right">{cfg["status_label"]}</td>
        </tr>
        <tr>
          <td align="left"><img src="./assets/key-contato.svg" height="14" alt="CONTATO" /></td>
          <td align="right">{contacts_html}</td>
        </tr>
      </table>
    </td>
  </tr>
</table>

<p align="right">
  <sub>❖ DEV · <b>@{html.escape(cfg["username"])}</b> · {html.escape(cfg["city"])} · {year} · Telemetria inspirada em <a href="https://github.com/LYJW131/lyjwpage">@LYJW131</a> ❖</sub>
</p>
'''


def main() -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    username = cfg["username"]
    year = datetime.datetime.now(datetime.timezone.utc).year

    print(f"[1/5] Consultando perfil e repositorios de @{username}...")
    user = gh_request(f"https://api.github.com/users/{username}")
    repos = gh_request(f"https://api.github.com/users/{username}/repos?per_page=100&sort=pushed")

    ignore_repos = {r.lower() for r in cfg.get("ignore_repos", [])}
    include_forks = bool(cfg.get("include_forks", False))

    eligible = [
        r for r in repos
        if not r.get("archived")
        and not r.get("disabled")
        and r["name"].lower() not in ignore_repos
        and (include_forks or not r.get("fork"))
    ]

    # Ordena: repos fixados primeiro (na ordem do config), depois os mais recentemente atualizados
    pinned_order = {name.lower(): idx for idx, name in enumerate(cfg.get("pinned_repos", []))}
    eligible.sort(
        key=lambda r: (
            0 if r["name"].lower() in pinned_order else 1,
            pinned_order.get(r["name"].lower(), 999),
            -(int(datetime.datetime.fromisoformat(r["pushed_at"].replace("Z", "+00:00")).timestamp())),
        )
    )
    selected_repos = eligible[: int(cfg.get("max_public_projects", 3))]
    print("      Selecionados:", [r["name"] for r in selected_repos])

    print("[2/5] Agregando linguagens e ecossistema reais dos repositorios...")
    ignore_langs = {l.lower() for l in cfg.get("ignore_languages", [])}
    lang_totals: dict[str, int] = {}
    detected_tools: list[str] = []

    for r in eligible:
        # Linguagens reais via API
        try:
            langs = gh_request(r["languages_url"])
        except Exception as exc:
            print(f"      Aviso ao ler languages de {r['name']}: {exc}")
            langs = {r["language"]: 1} if r.get("language") else {}

        for lang, nbytes in langs.items():
            if lang.lower() in ignore_langs:
                continue
            # Agrupa PowerShell/Shell em "Shell" para manter a ficha limpa
            norm = "Shell" if lang in ("PowerShell", "Shell") else lang
            lang_totals[norm] = lang_totals.get(norm, 0) + int(nbytes)

        for topic in r.get("topics", []):
            mapped = TOPIC_TOOL_MAP.get(topic.lower())
            if mapped and mapped not in detected_tools:
                detected_tools.append(mapped)

    lang_entries = sorted(lang_totals.items(), key=lambda kv: kv[1], reverse=True)
    if not lang_entries:
        lang_entries = [("TypeScript", 45), ("JavaScript", 33), ("Python", 10), ("CSS", 9), ("Shell", 3)]
    top_langs = [k for k, _ in lang_entries]

    # Gera SVGs da barra de linguagens (dark e light) estilo nativo do GitHub
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    (ASSETS_DIR / "langs-bar-dark.svg").write_text(build_langs_bar_svg(lang_entries, "dark"), encoding="utf-8")
    (ASSETS_DIR / "langs-bar-light.svg").write_text(build_langs_bar_svg(lang_entries, "light"), encoding="utf-8")

    # Ecossistema: combina defaults do config + novos frameworks detectados em topics
    eco_tools = list(cfg.get("ecosystem_defaults", []))
    for tool in detected_tools:
        if tool not in eco_tools:
            eco_tools.append(tool)

    # Ticker do banner: top linguagens (ate 4, sem Shell se houver outras) + ferramentas principais
    ticker_items: list[str] = []
    for lang in top_langs:
        if lang == "Shell" and len(top_langs) >= 4:
            continue
        if lang not in ticker_items:
            ticker_items.append(lang)
        if len(ticker_items) >= 4:
            break
    for tool in list(cfg.get("ticker_extra_tools", [])) + detected_tools:
        if tool not in ticker_items and tool not in ("IBGE", "Landsat 9"):
            ticker_items.append(tool)
        if len(ticker_items) >= 7:
            break

    print("      Linguagens:", top_langs)
    print("      Ticker:", ticker_items)

    print("[3/5] Baixando avatar atual e compondo hero.svg...")
    avatar_url = user.get("avatar_url") or f"https://github.com/{username}.png?size=600"
    if "avatars.githubusercontent.com" in avatar_url and "s=" not in avatar_url:
        avatar_url += "&s=600" if "?" in avatar_url else "?s=600"
    avatar_bytes = gh_request(avatar_url, accept_json=False)
    crest_b64 = compose_crest_with_avatar(avatar_bytes)

    hero_svg = build_hero_svg(cfg, crest_b64, ticker_items, year)
    HERO_SVG_PATH.write_text(hero_svg, encoding="utf-8")

    print("[4/5] Gerando telemetria de IA (Voronoi + 7 dias dark/light)...")
    tel_cfg = cfg.get("ai_telemetry", {})
    has_ai_telemetry = False
    if tel_cfg.get("enabled", True) and AI_USAGE_PATH.is_file():
        usage_data = json.loads(AI_USAGE_PATH.read_text(encoding="utf-8"))
        tz_offset = int(tel_cfg.get("timezone_offset_hours", usage_data.get("timezone_offset_hours", -3)))
        commits_daily = fetch_commit_activity(username, tz_offset_hours=tz_offset)
        max_vor = int(tel_cfg.get("max_voronoi_models", 7))
        currency = str(tel_cfg.get("currency_symbol", "$"))

        dark_svg, diag_d = build_ai_telemetry_svg(
            usage_data,
            commits_daily,
            theme="dark",
            max_voronoi_models=max_vor,
            currency_symbol=currency,
        )
        light_svg, _ = build_ai_telemetry_svg(
            usage_data,
            commits_daily,
            theme="light",
            max_voronoi_models=max_vor,
            currency_symbol=currency,
        )
        (ASSETS_DIR / "ai-telemetry-dark.svg").write_text(dark_svg, encoding="utf-8")
        (ASSETS_DIR / "ai-telemetry-light.svg").write_text(light_svg, encoding="utf-8")
        has_ai_telemetry = True
        print(
            f"      Voronoi: {diag_d['voronoi_cells']} celulas | erro max area={diag_d['voronoi_max_area_error']:.4%} | "
            f"7D commits={diag_d['commits_7d']} (hoje={diag_d['commits_today']})"
        )
    else:
        print("      data/ai-usage.json ausente ou desativado; pulando secao III.")

    print("[5/5] Gerando README.md...")
    readme_md = build_readme(cfg, selected_repos, eco_tools, year, has_ai_telemetry=has_ai_telemetry)
    README_PATH.write_text(readme_md, encoding="utf-8")

    print(f"Concluido! hero.svg ({HERO_SVG_PATH.stat().st_size:,} bytes) e README.md ({README_PATH.stat().st_size:,} bytes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
