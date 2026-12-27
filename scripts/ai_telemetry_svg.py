#!/usr/bin/env python3
"""
Gerador de card SVG editorial (dark e light) para a seção III · TELEMETRIA DE IA.
Inclui solver exato de Power Diagram (Laguerre-Voronoi) em Python + NumPy puro
com clipping de polígonos via Sutherland-Hodgman (erro de área < 1%) e gráfico
combinado dos últimos 7 dias (barras de commits + curva suave de tokens).
"""

from __future__ import annotations

import datetime
import html
import math
from typing import Any

import numpy as np


# Paleta joia-editorial harmonizada com verde-esmeralda & folha de ouro
# (fill_dark, text_dark, fill_light, text_light)
VORONOI_PALETTE: list[tuple[str, str, str, str]] = [
    ("#2E6CA4", "#F7F4EC", "#2E6CA4", "#FFFFFF"),  # Safira imperial
    ("#C99E3F", "#07140F", "#C89B38", "#101E17"),  # Ouro folha
    ("#298F69", "#F7F4EC", "#258561", "#FFFFFF"),  # Esmeralda veludo
    ("#B85070", "#F7F4EC", "#B44B6B", "#FFFFFF"),  # Granada suave
    ("#C4663E", "#F7F4EC", "#BE6038", "#FFFFFF"),  # Cobre terracota
    ("#2E8D9B", "#F7F4EC", "#28818E", "#FFFFFF"),  # Jade petróleo
    ("#8F7350", "#F7F4EC", "#886D4A", "#FFFFFF"),  # Bronze antigo
]
OTHER_PALETTE = ("#596662", "#F2EFE6", "#74817D", "#FFFFFF")


# ---------------------------------------------------------------------------
# Formatação de números e variações
# ---------------------------------------------------------------------------

def format_tokens(n: float) -> str:
    n = max(0.0, float(n))
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e6:
        val = n / 1e6
        return f"{val:.1f}M" if val >= 10 else f"{val:.2f}M"
    if n >= 1e3:
        val = n / 1e3
        return f"{val:.1f}K" if val >= 10 else f"{val:.2f}K"
    return f"{int(round(n))}"


def format_usd(amount: float, symbol: str = "$") -> str:
    amount = max(0.0, float(amount))
    if amount >= 1000:
        return f"{symbol}{amount:,.0f}"
    if amount >= 10:
        return f"{symbol}{amount:,.0f}"
    if amount == 0:
        return f"{symbol}0"
    return f"{symbol}{amount:.2f}"


def format_trend(current: float, baseline: float, suffix: str) -> tuple[str, str]:
    """Retorna (texto_badge, direção: 'up' | 'down' | 'flat')."""
    if baseline <= 0:
        if current > 0:
            return (f"▲ ativo {suffix}", "up")
        return ("— estável", "flat")
    ratio = current / baseline
    if abs(ratio - 1.0) < 0.03:
        return (f"● na média {suffix}", "flat")
    if ratio >= 1.85:
        return (f"▲ {ratio:.1f}× {suffix}", "up")
    pct = (ratio - 1.0) * 100.0
    if pct > 0:
        return (f"▲ {pct:.0f}% {suffix}", "up")
    return (f"▼ {abs(pct):.0f}% {suffix}", "down")


# ---------------------------------------------------------------------------
# Geometria 2D: Clipping Sutherland-Hodgman + Área/Centróide + Corda Horizontal
# ---------------------------------------------------------------------------

def clip_polygon_halfplane(
    poly: list[tuple[float, float]], a: float, b: float, c: float
) -> list[tuple[float, float]]:
    """Recorta polígono convexo pelo semiplano a*x + b*y <= c."""
    if not poly:
        return []
    out: list[tuple[float, float]] = []
    n = len(poly)
    eps = 1e-12
    for i in range(n):
        p1 = poly[i]
        p2 = poly[(i + 1) % n]
        d1 = a * p1[0] + b * p1[1] - c
        d2 = a * p2[0] + b * p2[1] - c
        in1 = d1 <= eps
        in2 = d2 <= eps
        if in1 and in2:
            out.append(p2)
        elif in1 and not in2:
            denom = d1 - d2
            if abs(denom) > eps:
                t = d1 / denom
                out.append((p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1])))
        elif not in1 and in2:
            denom = d1 - d2
            if abs(denom) > eps:
                t = d1 / denom
                out.append((p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1])))
            out.append(p2)
    return out


def polygon_area_and_centroid(poly: list[tuple[float, float]]) -> tuple[float, float, float]:
    n = len(poly)
    if n < 3:
        return 0.0, 0.0, 0.0
    twice_area = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        twice_area += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    area = 0.5 * twice_area
    if abs(area) < 1e-9:
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        return 0.0, sum(xs) / n, sum(ys) / n
    cx /= 6.0 * area
    cy /= 6.0 * area
    return abs(area), cx, cy


def horizontal_span_at_y(poly: list[tuple[float, float]], y: float) -> tuple[float, float]:
    """Retorna (x_min, x_max) da interseção do polígono convexo com a reta horizontal y."""
    xs: list[float] = []
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 <= y <= y2) or (y2 <= y <= y1):
            if abs(y2 - y1) < 1e-9:
                xs.append(x1)
                xs.append(x2)
            else:
                t = (y - y1) / (y2 - y1)
                xs.append(x1 + t * (x2 - x1))
    if len(xs) < 2:
        return 0.0, 0.0
    return min(xs), max(xs)


def vertical_span_at_x(poly: list[tuple[float, float]], x: float) -> tuple[float, float]:
    ys: list[float] = []
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (x1 <= x <= x2) or (x2 <= x <= x1):
            if abs(x2 - x1) < 1e-9:
                ys.append(y1)
                ys.append(y2)
            else:
                t = (x - x1) / (x2 - x1)
                ys.append(y1 + t * (y2 - y1))
    if len(ys) < 2:
        return 0.0, 0.0
    return min(ys), max(ys)


def compute_power_cells(
    sites: np.ndarray, weights: np.ndarray, width: float, height: float
) -> list[list[tuple[float, float]]]:
    k = len(sites)
    base_rect = [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]
    cells: list[list[tuple[float, float]]] = []
    sq_norms = sites[:, 0] ** 2 + sites[:, 1] ** 2

    for i in range(k):
        poly = list(base_rect)
        xi, yi = float(sites[i, 0]), float(sites[i, 1])
        wi = float(weights[i])
        ni = float(sq_norms[i])
        for j in range(k):
            if i == j:
                continue
            xj, yj = float(sites[j, 0]), float(sites[j, 1])
            a = 2.0 * (xj - xi)
            b = 2.0 * (yj - yi)
            c = float(sq_norms[j]) - ni + wi - float(weights[j])
            poly = clip_polygon_halfplane(poly, a, b, c)
            if len(poly) < 3:
                poly = []
                break
        cells.append(poly)
    return cells


def solve_weighted_voronoi(
    shares: list[float], width: float, height: float
) -> tuple[list[list[tuple[float, float]]], float]:
    """
    Resolve um Power Diagram (Laguerre-Voronoi) cuja área de cada célula converge
    para a fração exata `shares[i]`. Retorna (lista_de_poligonos, erro_maximo_absoluto).
    """
    k = len(shares)
    if k == 0:
        return [], 0.0
    if k == 1:
        return [[(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]], 0.0

    total_s = sum(shares) or 1.0
    targets = np.array([max(1e-4, s / total_s) for s in shares], dtype=np.float64)
    targets /= targets.sum()
    total_area = width * height
    target_areas = targets * total_area

    # Posições iniciais esteticamente balanceadas (determinísticas)
    # Maior célula no centro-inferior, 2ª no topo-esquerdo, 3ª na direita, demais nas bordas
    anchor_fracs = [
        (0.42, 0.62),  # #1 dominante
        (0.24, 0.24),  # #2 topo-esquerdo
        (0.74, 0.34),  # #3 direita-centro
        (0.84, 0.80),  # #4 canto inferior direito
        (0.57, 0.16),  # #5 topo-centro
        (0.08, 0.56),  # #6 esquerda-meio
        (0.09, 0.86),  # #7 canto inferior esquerdo
        (0.93, 0.22),  # #8 canto superior direito
        (0.32, 0.90),  # #9 extra
        (0.68, 0.88),  # #10 extra
    ]
    sites = np.zeros((k, 2), dtype=np.float64)
    for i in range(k):
        if i < len(anchor_fracs):
            fx, fy = anchor_fracs[i]
        else:
            ang = i * 2.39996323
            fx = 0.5 + 0.36 * math.cos(ang)
            fy = 0.5 + 0.36 * math.sin(ang)
        sites[i, 0] = fx * width
        sites[i, 1] = fy * height

    weights = np.zeros(k, dtype=np.float64)
    m_v = np.zeros(k, dtype=np.float64)
    v_v = np.zeros(k, dtype=np.float64)
    scale_w = width * height

    best_cells: list[list[tuple[float, float]]] = []
    best_err = 1e9

    # Fase 1: Relaxamento Lloyd + ajuste de pesos (organiza polígonos limpos e compactos)
    # Fase 2: Sítios congelados + otimização convexa Adam nos pesos até área exata
    total_iters = 260
    freeze_iter = 100

    for it in range(1, total_iters + 1):
        cells = compute_power_cells(sites, weights, width, height)
        areas = np.zeros(k, dtype=np.float64)
        centroids = sites.copy()
        for i, poly in enumerate(cells):
            a, cx, cy = polygon_area_and_centroid(poly)
            areas[i] = a
            if a > 1e-6:
                centroids[i, 0] = cx
                centroids[i, 1] = cy

        err_vec = (target_areas - areas) / total_area
        max_err = float(np.max(np.abs(err_vec)))
        if max_err < best_err and all(a > 1.0 for a in areas):
            best_err = max_err
            best_cells = cells
            if it > freeze_iter and best_err < 0.0012:
                break

        # Atualiza posições apenas na fase 1
        if it <= freeze_iter:
            alpha_pos = 0.30 * (1.0 - it / (freeze_iter + 10.0))
            for i in range(k):
                if areas[i] > 1e-3:
                    sites[i] = (1.0 - alpha_pos) * sites[i] + alpha_pos * centroids[i]
                    sites[i, 0] = np.clip(sites[i, 0], width * 0.04, width * 0.96)
                    sites[i, 1] = np.clip(sites[i, 1], height * 0.06, height * 0.94)

        # Se alguma célula desapareceu, reanima elevando o peso moderadamente
        for i in range(k):
            if areas[i] < 1e-6:
                weights[i] += 0.06 * scale_w

        # Passo Adam no dual côncavo (gradiente exato = target_areas - areas)
        grad = err_vec
        b1, b2 = 0.78, 0.94
        m_v = b1 * m_v + (1.0 - b1) * grad
        v_v = b2 * v_v + (1.0 - b2) * (grad * grad)
        m_hat = m_v / (1.0 - b1 ** it)
        v_hat = v_v / (1.0 - b2 ** it)
        lr = 0.045 * scale_w if it <= freeze_iter else 0.032 * scale_w * (0.985 ** (it - freeze_iter))
        step = lr * m_hat / (np.sqrt(v_hat) + 1e-5)
        step = np.clip(step, -0.08 * scale_w, 0.08 * scale_w)
        weights += step
        weights -= float(np.mean(weights))

    if not best_cells:
        best_cells = compute_power_cells(sites, weights, width, height)
    return best_cells, best_err


# ---------------------------------------------------------------------------
# Curva suave SVG (Catmull-Rom -> Cubic Bézier)
# ---------------------------------------------------------------------------

def smooth_curve_path(pts: list[tuple[float, float]], y_min: float, y_max: float) -> str:
    if not pts:
        return ""
    if len(pts) == 1:
        return f"M {pts[0][0]:.1f},{pts[0][1]:.1f}"
    cmds = [f"M {pts[0][0]:.1f},{pts[0][1]:.1f}"]
    n = len(pts)
    for i in range(n - 1):
        p0 = pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[min(n - 1, i + 2)]
        c1x = p1[0] + (p2[0] - p0[0]) / 6.0
        c1y = max(y_min, min(y_max, p1[1] + (p2[1] - p0[1]) / 6.0))
        c2x = p2[0] - (p3[0] - p1[0]) / 6.0
        c2y = max(y_min, min(y_max, p2[1] - (p3[1] - p1[1]) / 6.0))
        cmds.append(f"C {c1x:.1f},{c1y:.1f} {c2x:.1f},{c2y:.1f} {p2[0]:.1f},{p2[1]:.1f}")
    return " ".join(cmds)


# ---------------------------------------------------------------------------
# Renderização principal do SVG (Dark & Light)
# ---------------------------------------------------------------------------

def prepare_voronoi_models(models: list[dict[str, Any]], max_named: int = 7) -> list[dict[str, Any]]:
    """Separa top `max_named` modelos conhecidos e agrupa o restante + unknown em `outros`."""
    named: list[dict[str, Any]] = []
    other_tokens = 0
    for m in models:
        tok = int(m.get("tokens") or 0)
        if tok <= 0:
            continue
        name = str(m.get("name") or "unknown")
        if name == "unknown":
            other_tokens += tok
        else:
            named.append({"name": name, "tokens": tok, "is_other": False})

    named.sort(key=lambda x: x["tokens"], reverse=True)
    top = named[:max_named]
    for extra in named[max_named:]:
        other_tokens += extra["tokens"]

    if other_tokens > 0:
        top.append({"name": "outros", "tokens": other_tokens, "is_other": True})

    total = sum(x["tokens"] for x in top) or 1
    for item in top:
        item["share"] = item["tokens"] / total
    return top


def build_ai_telemetry_svg(
    usage: dict[str, Any],
    commits_daily: dict[str, int],
    *,
    theme: str = "dark",
    max_voronoi_models: int = 7,
    currency_symbol: str = "$",
    today_override: datetime.date | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Constrói o card SVG de Telemetria de IA no tema 'dark' ou 'light'.
    Retorna (svg_string, diagnostics_dict).
    """
    is_dark = theme == "dark"

    # Paleta do tema (alinhada ao hero.svg verde-esmeralda + folha de ouro)
    if is_dark:
        bg_top = "#0B1B15"
        bg_bot = "#06110D"
        border_outer = "#D6B362"
        border_outer_op = "0.34"
        border_inner = "#D6B362"
        border_inner_op = "0.12"
        tick_color = "#E5C165"
        fg_primary = "#F4EFE2"
        fg_accent = "#EBD293"
        fg_label = "#C9B071"
        fg_muted = "#8CA398"
        fg_legend_name = "#DCE5E0"
        divider_color = "#D6B362"
        divider_op = "0.22"
        cell_stroke = "#06110D"
        voronoi_frame = "#D6B362"
        bar_fill = "#1B3429"
        bar_stroke = "#2F5C49"
        bar_text = "#9FC2B2"
        line_stroke = "#EBD293"
        dot_fill = "#F7F3E7"
        dot_stroke = "#07130E"
        area_top = "#EBD293"
        area_op = "0.18"
        trend_up = "#56D38C"
        trend_down = "#E57878"
        trend_flat = "#8CA398"
        peak_pill_bg = "#132920"
        peak_pill_stroke = "#D6B362"
    else:
        bg_top = "#FCFBF7"
        bg_bot = "#F5F1E6"
        border_outer = "#B8933B"
        border_outer_op = "0.48"
        border_inner = "#B8933B"
        border_inner_op = "0.18"
        tick_color = "#A98229"
        fg_primary = "#13241C"
        fg_accent = "#8B691B"
        fg_label = "#7D6225"
        fg_muted = "#576B62"
        fg_legend_name = "#1B2E25"
        divider_color = "#B8933B"
        divider_op = "0.28"
        cell_stroke = "#FAF8F2"
        voronoi_frame = "#B8933B"
        bar_fill = "#D6E5DD"
        bar_stroke = "#9BC0AE"
        bar_text = "#3C5E4E"
        line_stroke = "#9B731B"
        dot_fill = "#FCFBF7"
        dot_stroke = "#8B691B"
        area_top = "#C49B3E"
        area_op = "0.20"
        trend_up = "#177E48"
        trend_down = "#C23B3B"
        trend_flat = "#576B62"
        peak_pill_bg = "#EFE8D4"
        peak_pill_stroke = "#B8933B"

    summary = usage.get("summary", {})
    total_tokens = int(summary.get("total_tokens") or 0)
    est_cost = float(summary.get("estimated_cost_usd") or 0.0)
    models_count = int(summary.get("models_count") or 0)
    active_days = int(summary.get("active_days") or 0)

    tz_offset = int(usage.get("timezone_offset_hours", -3))
    tz = datetime.timezone(datetime.timedelta(hours=tz_offset))
    today = today_override or datetime.datetime.now(tz).date()

    # Séries diárias (últimos 7 dias + baseline de 28 dias anteriores)
    daily_tokens_map: dict[str, int] = {
        k: int(v.get("tokens") or 0) if isinstance(v, dict) else int(v or 0)
        for k, v in (usage.get("daily") or {}).items()
    }

    last7_dates = [today - datetime.timedelta(days=6 - i) for i in range(7)]
    last7_keys = [d.isoformat() for d in last7_dates]
    last7_tokens = [daily_tokens_map.get(k, 0) for k in last7_keys]
    last7_commits = [int(commits_daily.get(k, 0)) for k in last7_keys]

    tokens_7d = sum(last7_tokens)
    tokens_today = last7_tokens[-1]
    commits_7d = sum(last7_commits)
    commits_today = last7_commits[-1]

    # Baselines históricos reais
    # Média semanal de tokens considerando dias ativos anteriores (ou 28d)
    prev21_token_keys = [(today - datetime.timedelta(days=7 + i)).isoformat() for i in range(21)]
    prev21_tokens = [daily_tokens_map.get(k, 0) for k in prev21_token_keys]
    prev_weekly_tokens_avg = sum(prev21_tokens) / 3.0 if sum(prev21_tokens) > 0 else (
        (total_tokens / max(1.0, active_days / 7.0)) if total_tokens > 0 else 0.0
    )
    daily_7d_tokens_avg = tokens_7d / 7.0

    prev21_commit_keys = [(today - datetime.timedelta(days=7 + i)).isoformat() for i in range(21)]
    prev21_commits = [int(commits_daily.get(k, 0)) for k in prev21_commit_keys]
    prev_weekly_commits_avg = sum(prev21_commits) / 3.0
    daily_7d_commits_avg = commits_7d / 7.0

    tr_7d_tok, dir_7d_tok = format_trend(tokens_7d, prev_weekly_tokens_avg, "méd.")
    tr_today_tok, dir_today_tok = format_trend(tokens_today, daily_7d_tokens_avg, "vs 7d")
    tr_7d_com, dir_7d_com = format_trend(commits_7d, prev_weekly_commits_avg, "méd.")
    tr_today_com, dir_today_com = format_trend(commits_today, daily_7d_commits_avg, "vs 7d")

    dir_color = {"up": trend_up, "down": trend_down, "flat": trend_flat}

    # --- Voronoi ---
    W, H = 860, 496
    vx, vy, vw, vh = 28.0, 108.0, 540.0, 170.0
    v_models = prepare_voronoi_models(usage.get("models") or [], max_named=max_voronoi_models)
    shares = [m["share"] for m in v_models]
    polys, max_area_err = solve_weighted_voronoi(shares, vw, vh)

    voronoi_polys_svg: list[str] = []
    voronoi_labels_svg: list[str] = []
    legend_svg: list[str] = []

    color_idx = 0
    for idx, (item, poly) in enumerate(zip(v_models, polys)):
        if item["is_other"]:
            fill_d, txt_d, fill_l, txt_l = OTHER_PALETTE
        else:
            fill_d, txt_d, fill_l, txt_l = VORONOI_PALETTE[color_idx % len(VORONOI_PALETTE)]
            color_idx += 1
        fill = fill_d if is_dark else fill_l
        txt_col = txt_d if is_dark else txt_l

        if len(poly) >= 3:
            pts_str = " ".join(f"{vx + px:.1f},{vy + py:.1f}" for px, py in poly)
            voronoi_polys_svg.append(
                f'      <polygon points="{pts_str}" fill="{fill}" stroke="{cell_stroke}" stroke-width="1.8" stroke-linejoin="round" />'
            )

            # Posicionamento inteligente do rótulo usando o centroide + checagem de corda horizontal/vertical
            area, cx, cy = polygon_area_and_centroid(poly)
            # Refina o centro horizontal no y do centroide para centralizar visualmente na faixa real
            x_lo, x_hi = horizontal_span_at_y(poly, cy)
            y_lo, y_hi = vertical_span_at_x(poly, cx)
            usable_w = max(0.0, x_hi - x_lo)
            usable_h = max(0.0, y_hi - y_lo)
            # Também checa largura 9px acima/abaixo para garantir que 2 linhas não encostem na borda
            x_lo_up, x_hi_up = horizontal_span_at_y(poly, cy - 9.0)
            x_lo_dn, x_hi_dn = horizontal_span_at_y(poly, cy + 9.0)
            safe_2line_w = min(usable_w, max(0.0, x_hi_up - x_lo_up), max(0.0, x_hi_dn - x_lo_dn))

            label_x = vx + 0.5 * (x_lo + x_hi) if usable_w > 1 else vx + cx
            label_y = vy + cy

            name_str = item["name"]
            pct_str = f"{item['share'] * 100:.1f}%"
            est_name_w = len(name_str) * 6.9 + 14.0
            est_pct_w = len(pct_str) * 6.5 + 10.0

            if safe_2line_w >= est_name_w and usable_h >= 34.0:
                voronoi_labels_svg.append(
                    f'      <text x="{label_x:.1f}" y="{label_y - 3.5:.1f}" text-anchor="middle" class="mono" font-size="10.8" font-weight="700" fill="{txt_col}">{html.escape(name_str)}</text>\n'
                    f'      <text x="{label_x:.1f}" y="{label_y + 11.5:.1f}" text-anchor="middle" class="mono" font-size="10.2" font-weight="600" fill="{txt_col}" opacity="0.88">{pct_str}</text>'
                )
            elif usable_w >= est_pct_w and usable_h >= 20.0 and item["share"] >= 0.035:
                voronoi_labels_svg.append(
                    f'      <text x="{label_x:.1f}" y="{label_y + 3.8:.1f}" text-anchor="middle" class="mono" font-size="10.2" font-weight="700" fill="{txt_col}">{pct_str}</text>'
                )

        # Legenda à direita (até 8 linhas limpas)
        ly = vy + 12.0 + idx * 21.0
        disp_name = item["name"] if len(item["name"]) <= 19 else item["name"][:18] + "…"
        tok_str = format_tokens(item["tokens"])
        legend_svg.append(
            f'    <rect x="590" y="{ly - 8.8:.1f}" width="10" height="10" rx="2.5" fill="{fill}" />\n'
            f'    <text x="607" y="{ly:.1f}" class="mono" font-size="11.2" font-weight="600" fill="{fg_legend_name}">{html.escape(disp_name)}</text>\n'
            f'    <text x="832" y="{ly:.1f}" text-anchor="end" class="mono" font-size="11.2" fill="{fg_muted}">{tok_str}</text>'
        )

    # --- Gráfico combinado 7 dias (barras de commits + curva suave de tokens) ---
    cx0, cx1 = 28.0, 832.0
    cy_top, cy_bot = 400.0, 452.0
    chart_h = cy_bot - cy_top
    col_w = (cx1 - cx0) / 7.0
    bar_w = min(66.0, col_w * 0.56)

    max_com = max(last7_commits) if any(last7_commits) else 1
    max_tok = max(last7_tokens) if any(last7_tokens) else 1
    peak_tok_idx = int(np.argmax(last7_tokens)) if any(last7_tokens) else -1

    bars_svg: list[str] = []
    xlabels_svg: list[str] = []
    curve_pts: list[tuple[float, float]] = []

    for i in range(7):
        center_x = cx0 + (i + 0.5) * col_w
        c_val = last7_commits[i]
        t_val = last7_tokens[i]

        # Ponto da curva de tokens
        ty = cy_bot - 5.0 - (t_val / max_tok) * (chart_h - 12.0) if max_tok > 0 else cy_bot - 5.0
        curve_pts.append((center_x, ty))

        # Barra de commits (altura mínima visível 8px se > 0, ou base 3px sutil se 0)
        bh = (c_val / max_com) * (chart_h * 0.86) if c_val > 0 else 3.0
        bh = max(bh, 8.0) if c_val > 0 else 3.0
        by = cy_bot - bh
        bx = center_x - bar_w / 2.0
        bars_svg.append(
            f'    <rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="3" fill="{bar_fill}" stroke="{bar_stroke}" stroke-width="0.7" opacity="{0.95 if c_val > 0 else 0.45}" />'
        )
        if c_val > 0 and bh >= 18.0:
            lbl_y = by + 13.0
            if abs(lbl_y - ty) < 12.0 and (cy_bot - 6.0) >= (ty + 14.0):
                lbl_y = min(cy_bot - 6.0, ty + 16.5)
            bars_svg.append(
                f'    <text x="{center_x:.1f}" y="{lbl_y:.1f}" text-anchor="middle" class="mono" font-size="9.2" font-weight="600" fill="{bar_text}" opacity="0.92">{c_val}</text>'
            )

        # Rótulo do eixo X
        lbl = "HOJE" if i == 6 else f"{last7_dates[i].day:02d}"
        lbl_fill = fg_accent if i == 6 else fg_muted
        lbl_weight = "700" if i == 6 else "500"
        xlabels_svg.append(
            f'    <text x="{center_x:.1f}" y="{cy_bot + 16:.1f}" text-anchor="middle" class="mono" font-size="9.6" font-weight="{lbl_weight}" fill="{lbl_fill}">{lbl}</text>'
        )

    line_d = smooth_curve_path(curve_pts, cy_top - 4.0, cy_bot - 2.0)
    area_d = (
        f"{line_d} L {curve_pts[-1][0]:.1f},{cy_bot:.1f} L {curve_pts[0][0]:.1f},{cy_bot:.1f} Z"
        if curve_pts
        else ""
    )

    dots_svg = "\n".join(
        f'    <circle cx="{px:.1f}" cy="{py:.1f}" r="{3.8 if idx == peak_tok_idx else 3.0}" fill="{dot_fill}" stroke="{dot_stroke}" stroke-width="1.5" />'
        for idx, (px, py) in enumerate(curve_pts)
    )

    peak_label_svg = ""
    if peak_tok_idx >= 0 and last7_tokens[peak_tok_idx] > 0:
        px, py = curve_pts[peak_tok_idx]
        pk_txt = format_tokens(last7_tokens[peak_tok_idx])
        pill_w = len(pk_txt) * 6.4 + 14.0
        pill_x = max(cx0 + 2.0, min(cx1 - pill_w - 2.0, px - pill_w / 2.0))
        pill_y = max(cy_top - 20.0, py - 22.0)
        peak_label_svg = (
            f'    <rect x="{pill_x:.1f}" y="{pill_y:.1f}" width="{pill_w:.1f}" height="15.5" rx="3.5" fill="{peak_pill_bg}" stroke="{peak_pill_stroke}" stroke-width="0.7" opacity="0.95" />\n'
            f'    <text x="{pill_x + pill_w / 2.0:.1f}" y="{pill_y + 11.2:.1f}" text-anchor="middle" class="mono" font-size="9.5" font-weight="700" fill="{fg_accent}">{pk_txt}</text>'
        )

    # Rodapé de metadados discretos
    active_sources = list((usage.get("sources") or {}).keys())
    sources_str = " · ".join(active_sources) if active_sources else "Local"
    gen_raw = str(usage.get("generated_at") or "")
    sync_date = today.strftime("%d/%m/%Y")
    if len(gen_raw) >= 10 and gen_raw[4] == "-":
        try:
            sync_date = datetime.date.fromisoformat(gen_raw[:10]).strftime("%d/%m/%Y")
        except Exception:
            pass

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="Telemetria de IA — {format_tokens(total_tokens)} tokens, Voronoi por modelo e atividade de 7 dias">
  <defs>
    <linearGradient id="cardBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{bg_top}" />
      <stop offset="100%" stop-color="{bg_bot}" />
    </linearGradient>
    <linearGradient id="areaGrad" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="{area_top}" stop-opacity="{area_op}" />
      <stop offset="100%" stop-color="{area_top}" stop-opacity="0" />
    </linearGradient>
    <clipPath id="voronoiClip">
      <rect x="{vx:.0f}" y="{vy:.0f}" width="{vw:.0f}" height="{vh:.0f}" rx="5" ry="5" />
    </clipPath>
  </defs>

  <style>
    .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace; }}
  </style>

  <!-- Placa Editorial Verde-Esmeralda / Pergaminho + Moldura Dupla Sutil em Ouro -->
  <rect x="0.75" y="0.75" width="{W - 1.5}" height="{H - 1.5}" rx="10" fill="url(#cardBg)" stroke="{border_outer}" stroke-width="1.15" stroke-opacity="{border_outer_op}" />
  <rect x="5" y="5" width="{W - 10}" height="{H - 10}" rx="7" fill="none" stroke="{border_inner}" stroke-width="0.65" stroke-opacity="{border_inner_op}" />

  <!-- Pequenos cantos editoriais dourados -->
  <path d="M12,22 L12,12 L22,12 M{W - 22},12 L{W - 12},12 L{W - 12},22 M12,{H - 22} L12,{H - 12} L22,{H - 12} M{W - 22},{H - 12} L{W - 12},{H - 12} L{W - 12},{H - 22}" fill="none" stroke="{tick_color}" stroke-width="1.1" stroke-opacity="0.45" />

  <!-- LINHA 1 DE KPIs -->
  <g>
    <text x="28"  y="33" class="mono" font-size="10.2" font-weight="600" letter-spacing="1.8" fill="{fg_label}">TOKENS</text>
    <text x="28"  y="68" class="sans" font-size="31" font-weight="700" letter-spacing="-0.5" fill="{fg_primary}">{format_tokens(total_tokens)}</text>

    <text x="236" y="33" class="mono" font-size="10.2" font-weight="600" letter-spacing="1.8" fill="{fg_label}">CUSTO EST.</text>
    <text x="236" y="68" class="sans" font-size="31" font-weight="700" letter-spacing="-0.5" fill="{fg_accent}">{html.escape(format_usd(est_cost, currency_symbol))}</text>

    <text x="444" y="33" class="mono" font-size="10.2" font-weight="600" letter-spacing="1.8" fill="{fg_label}">MODELOS</text>
    <text x="444" y="68" class="sans" font-size="31" font-weight="700" letter-spacing="-0.5" fill="{fg_primary}">{models_count}</text>

    <text x="652" y="33" class="mono" font-size="10.2" font-weight="600" letter-spacing="1.8" fill="{fg_label}">DIAS ATIVOS</text>
    <text x="652" y="68" class="sans" font-size="31" font-weight="700" letter-spacing="-0.5" fill="{fg_primary}">{active_days}</text>
  </g>

  <!-- Subtítulo do Voronoi -->
  <text x="28" y="96" class="mono" font-size="9.5" letter-spacing="2.0" fill="{fg_muted}">ÁREA = PROPORÇÃO DE TOKENS</text>

  <!-- DIAGRAMA DE VORONOI PONDERADO -->
  <g clip-path="url(#voronoiClip)">
{chr(10).join(voronoi_polys_svg)}
{chr(10).join(voronoi_labels_svg)}
  </g>
  <rect x="{vx:.0f}" y="{vy:.0f}" width="{vw:.0f}" height="{vh:.0f}" rx="5" ry="5" fill="none" stroke="{voronoi_frame}" stroke-width="0.9" stroke-opacity="0.34" />

  <!-- LEGENDA À DIREITA -->
  <g>
{chr(10).join(legend_svg)}
  </g>

  <!-- Divisória Editorial Fina -->
  <line x1="28" y1="296" x2="832" y2="296" stroke="{divider_color}" stroke-width="0.85" stroke-opacity="{divider_op}" />

  <!-- LINHA 2 DE KPIs (7D & HOJE) -->
  <g>
    <text x="28"  y="320" class="mono" font-size="10" font-weight="600" letter-spacing="1.8" fill="{fg_label}">7D TOKENS</text>
    <text x="28"  y="351" class="sans" font-size="26" font-weight="700" letter-spacing="-0.4" fill="{fg_primary}">{format_tokens(tokens_7d)}</text>
    <text x="28"  y="368" class="mono" font-size="10.2" font-weight="600" fill="{dir_color[dir_7d_tok]}">{html.escape(tr_7d_tok)}</text>

    <text x="236" y="320" class="mono" font-size="10" font-weight="600" letter-spacing="1.8" fill="{fg_label}">HOJE</text>
    <text x="236" y="351" class="sans" font-size="26" font-weight="700" letter-spacing="-0.4" fill="{fg_primary}">{format_tokens(tokens_today)}</text>
    <text x="236" y="368" class="mono" font-size="10.2" font-weight="600" fill="{dir_color[dir_today_tok]}">{html.escape(tr_today_tok)}</text>

    <text x="444" y="320" class="mono" font-size="10" font-weight="600" letter-spacing="1.8" fill="{fg_label}">7D COMMITS</text>
    <text x="444" y="351" class="sans" font-size="26" font-weight="700" letter-spacing="-0.4" fill="{fg_primary}">{commits_7d}</text>
    <text x="444" y="368" class="mono" font-size="10.2" font-weight="600" fill="{dir_color[dir_7d_com]}">{html.escape(tr_7d_com)}</text>

    <text x="652" y="320" class="mono" font-size="10" font-weight="600" letter-spacing="1.8" fill="{fg_label}">HOJE</text>
    <text x="652" y="351" class="sans" font-size="26" font-weight="700" letter-spacing="-0.4" fill="{fg_primary}">{commits_today}</text>
    <text x="652" y="368" class="mono" font-size="10.2" font-weight="600" fill="{dir_color[dir_today_com]}">{html.escape(tr_today_com)}</text>
  </g>

  <!-- GRÁFICO COMBINADO DOS ÚLTIMOS 7 DIAS (BARRAS DE COMMITS + CURVA DE TOKENS) -->
  <g>
    <line x1="{cx0:.0f}" y1="{cy_bot:.0f}" x2="{cx1:.0f}" y2="{cy_bot:.0f}" stroke="{divider_color}" stroke-width="0.7" stroke-opacity="0.24" />
{chr(10).join(bars_svg)}
    <path d="{area_d}" fill="url(#areaGrad)" />
    <path d="{line_d}" fill="none" stroke="{line_stroke}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" />
{dots_svg}
{peak_label_svg}
{chr(10).join(xlabels_svg)}
  </g>

  <!-- Rodapé Discreto: Chave Visual + Fontes & Última Sincronização -->
  <g>
    <rect x="28" y="478.5" width="7" height="7" rx="1.5" fill="{bar_fill}" stroke="{bar_stroke}" stroke-width="0.8" />
    <text x="39" y="485" class="mono" font-size="8.8" fill="{fg_muted}">COMMITS</text>
    <circle cx="96" cy="482" r="2.8" fill="{dot_fill}" stroke="{line_stroke}" stroke-width="1.3" />
    <text x="104" y="485" class="mono" font-size="8.8" fill="{fg_muted}">TOKENS</text>
    <text x="832" y="485" text-anchor="end" class="mono" font-size="8.8" letter-spacing="0.6" fill="{fg_muted}" opacity="0.86">{html.escape(sources_str.upper())} · {sync_date}</text>
  </g>
</svg>
'''

    diag = {
        "voronoi_cells": len(v_models),
        "voronoi_max_area_error": round(max_area_err, 5),
        "tokens_7d": tokens_7d,
        "tokens_today": tokens_today,
        "commits_7d": commits_7d,
        "commits_today": commits_today,
    }
    return svg, diag
