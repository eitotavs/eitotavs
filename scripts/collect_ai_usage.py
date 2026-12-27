#!/usr/bin/env python3
"""
Coletor local multi-IA para telemetria de tokens do perfil GitHub (@eitotavs).
Lê apenas logs locais de uso de IAs no PC, agrega SOMENTE números (tokens,
custo equivalente estimado, modelos e dias ativos — zero prompts, títulos ou
código privado) e grava em data/ai-usage.json.

Fontes suportadas automaticamente:
  - Antigravity (~/.gemini/antigravity/brain/*/.system_generated/logs/transcript*.jsonl)
  - Codex (~/.codex/sessions/**/*.jsonl e *.jsonl.zst)
  - Copilot CLI (~/.copilot/session-state/*/events.jsonl)
  - Claude Code (~/.claude/projects/**/*.jsonl)
  - Gemini CLI (~/.gemini/tmp/**/session-*.json)
  - Cursor (%APPDATA%/Cursor/User/globalStorage/state.vscdb)
"""

from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except ImportError:
    _stdlib_zstd = None

try:
    import zstandard as _thirdparty_zstd  # type: ignore
except ImportError:
    _thirdparty_zstd = None


ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "profile.config.json"
OUT_PATH = ROOT / "data" / "ai-usage.json"

# Tabela oficial de referência USD por 1M tokens (2026 — input / cache read / output)
PRICING_RULES: list[tuple[re.Pattern[str], dict[str, float]]] = [
    # OpenAI GPT-6 / Codex (95% desconto em cache read nos modelos 6.x)
    (re.compile(r"\bluna\b", re.I), {"input": 0.10, "cache": 0.01, "output": 0.50}),
    (re.compile(r"\bterra\b", re.I), {"input": 1.00, "cache": 0.05, "output": 5.00}),
    (re.compile(r"\b(sol|codex-auto-review)\b", re.I), {"input": 2.00, "cache": 0.10, "output": 10.0}),
    (re.compile(r"\bastra\b", re.I), {"input": 8.00, "cache": 0.40, "output": 40.0}),
    # Google Gemini 4 (95% desconto em implicit cache read)
    (re.compile(r"\b(hydrogen|helium)\b", re.I), {"input": 1.50, "cache": 0.075, "output": 7.50}),
    (re.compile(r"\bneon\b", re.I), {"input": 3.00, "cache": 0.15, "output": 15.0}),
    (re.compile(r"\bcarbon\b", re.I), {"input": 4.00, "cache": 0.20, "output": 20.0}),
    # Anthropic Claude 5.5 (95% desconto em cache read)
    (re.compile(r"\bopus\b", re.I), {"input": 4.00, "cache": 0.20, "output": 20.0}),
    (re.compile(r"\bsonnet\b", re.I), {"input": 2.00, "cache": 0.10, "output": 10.0}),
    # Fallbacks genéricos (modelos leves, Flash, Pro/Ultra, GPT/o-series legados)
    (re.compile(r"\b(flash-lite|lite|mini|haiku|nano)\b", re.I), {"input": 0.30, "cache": 0.03, "output": 1.20}),
    (re.compile(r"\bflash\b", re.I), {"input": 0.75, "cache": 0.075, "output": 3.75}),
    (re.compile(r"gemini.*(pro|ultra)", re.I), {"input": 2.00, "cache": 0.20, "output": 10.0}),
    (re.compile(r"\b(gpt|o1|o3|o4|codex)\b|gpt-", re.I), {"input": 2.00, "cache": 0.10, "output": 10.0}),
]
DEFAULT_RATE = {"input": 1.50, "cache": 0.075, "output": 7.50}

EFFORT_SUFFIX_RE = re.compile(r"-(?:tiered-)?(?:xhigh|high|medium|low)$", re.I)


def normalize_model(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return "unknown"
    name = raw.strip()
    if not name or name.lower() in ("unknown", "none", "null"):
        return "unknown"
    # Remove prefixo de provider se houver (ex.: "models/gemini-4-neon" -> "gemini-4-neon")
    if "/" in name:
        name = name.rsplit("/", 1)[-1].strip()
    name = EFFORT_SUFFIX_RE.sub("", name)
    return name or "unknown"


def estimate_cost_usd(model_name: str, fresh_in: int, output: int, cache: int) -> float:
    rate = DEFAULT_RATE
    for pat, r in PRICING_RULES:
        if pat.search(model_name):
            rate = r
            break
    return (
        max(0, fresh_in) * rate["input"]
        + max(0, output) * rate["output"]
        + max(0, cache) * rate["cache"]
    ) / 1_000_000.0


def parse_date_key(ts_val: Any, tz: datetime.timezone) -> str | None:
    if ts_val is None:
        return None
    try:
        if isinstance(ts_val, (int, float)):
            sec = ts_val / 1000.0 if ts_val > 1e11 else float(ts_val)
            return datetime.datetime.fromtimestamp(sec, tz=tz).strftime("%Y-%m-%d")
        if isinstance(ts_val, str):
            s = ts_val.strip()
            if not s:
                return None
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            return dt.astimezone(tz).strftime("%Y-%m-%d")
    except Exception:
        if isinstance(ts_val, str) and len(ts_val) >= 10 and ts_val[4] == "-" and ts_val[7] == "-":
            return ts_val[:10]
    return None


def decompress_zst_lines(path: str) -> list[str]:
    raw_bytes = Path(path).read_bytes()
    if _stdlib_zstd is not None:
        data = _stdlib_zstd.decompress(raw_bytes)
    elif _thirdparty_zstd is not None:
        dctx = _thirdparty_zstd.ZstdDecompressor()
        data = dctx.decompress(raw_bytes)
    else:
        return []
    return data.decode("utf-8", errors="ignore").splitlines()


class TelemetryAggregator:
    def __init__(self, tz: datetime.timezone) -> None:
        self.tz = tz
        self.models: dict[str, dict[str, Any]] = {}
        self.daily: dict[str, dict[str, Any]] = {}
        self.raw_models: set[str] = set()
        self.sources: dict[str, dict[str, int]] = {}

    def record_source_files(self, source: str, sessions: int, total_files: int) -> None:
        if sessions > 0:
            self.sources[source] = {"sessions": sessions, "files_scanned": total_files}

    def add(
        self,
        *,
        source: str,
        raw_model: str | None,
        date_key: str | None,
        fresh_in: int,
        output: int,
        cache: int,
    ) -> None:
        fresh_in = max(0, int(fresh_in))
        output = max(0, int(output))
        cache = max(0, int(cache))
        total = fresh_in + output + cache
        if total <= 0:
            return

        if raw_model and isinstance(raw_model, str) and raw_model.strip().lower() != "unknown":
            self.raw_models.add(raw_model.strip())

        model = normalize_model(raw_model)
        cost = estimate_cost_usd(model, fresh_in, output, cache)

        m_rec = self.models.setdefault(
            model,
            {"tokens": 0, "input": 0, "output": 0, "cache": 0, "cost_usd": 0.0, "sources": set()},
        )
        m_rec["tokens"] += total
        m_rec["input"] += fresh_in
        m_rec["output"] += output
        m_rec["cache"] += cache
        m_rec["cost_usd"] += cost
        m_rec["sources"].add(source)

        if date_key:
            d_rec = self.daily.setdefault(
                date_key,
                {"tokens": 0, "input": 0, "output": 0, "cache": 0, "cost_usd": 0.0},
            )
            d_rec["tokens"] += total
            d_rec["input"] += fresh_in
            d_rec["output"] += output
            d_rec["cache"] += cache
            d_rec["cost_usd"] += cost

    def to_dict(self, tz_name: str, tz_offset_hours: int) -> dict[str, Any]:
        sorted_models = sorted(
            self.models.items(),
            key=lambda kv: kv[1]["tokens"],
            reverse=True,
        )
        models_out = []
        total_tokens = 0
        total_cost = 0.0
        for name, st in sorted_models:
            total_tokens += st["tokens"]
            total_cost += st["cost_usd"]
            models_out.append(
                {
                    "name": name,
                    "tokens": st["tokens"],
                    "input": st["input"],
                    "output": st["output"],
                    "cache": st["cache"],
                    "cost_usd": round(st["cost_usd"], 4),
                    "sources": sorted(st["sources"]),
                }
            )

        known_models = [m for m in models_out if m["name"] != "unknown"]
        daily_out = {
            dk: {
                "tokens": v["tokens"],
                "cost_usd": round(v["cost_usd"], 4),
            }
            for dk, v in sorted(self.daily.items())
        }

        now = datetime.datetime.now(self.tz)
        return {
            "schema_version": 1,
            "generated_at": now.isoformat(timespec="seconds"),
            "timezone": tz_name,
            "timezone_offset_hours": tz_offset_hours,
            "sources": self.sources,
            "summary": {
                "total_tokens": total_tokens,
                "estimated_cost_usd": round(total_cost, 2),
                "models_count": len(known_models),
                "raw_models_count": len(self.raw_models),
                "active_days": len(daily_out),
            },
            "models": models_out,
            "daily": daily_out,
        }


def collect_antigravity(agg: TelemetryAggregator, home: Path) -> None:
    brain_dir = Path(os.environ.get("ANTIGRAVITY_BRAIN_DIR") or (home / ".gemini" / "antigravity" / "brain"))
    if not brain_dir.is_dir():
        return
    scanned = 0
    sessions = 0
    for entry in brain_dir.iterdir():
        if not entry.is_dir():
            continue
        logs_dir = entry / ".system_generated" / "logs"
        p = logs_dir / "transcript.jsonl"
        if not p.is_file():
            p = logs_dir / "transcript_full.jsonl"
        if not p.is_file():
            continue
        scanned += 1
        had_tokens = False
        fallback_dk = datetime.datetime.fromtimestamp(p.stat().st_mtime, tz=agg.tz).strftime("%Y-%m-%d")
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line or line[0] != "{":
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    in_tok = max(0, int(obj.get("input_tokens") or 0))
                    out_tok = max(0, int(obj.get("output_tokens") or 0))
                    cache_tok = max(0, int(obj.get("cache_read_tokens") or 0))
                    if in_tok == 0 and out_tok == 0 and cache_tok == 0:
                        continue
                    dk = parse_date_key(obj.get("created_at") or obj.get("timestamp"), agg.tz) or fallback_dk
                    agg.add(
                        source="Antigravity",
                        raw_model=obj.get("model"),
                        date_key=dk,
                        fresh_in=in_tok,
                        output=out_tok,
                        cache=cache_tok,
                    )
                    had_tokens = True
        except Exception:
            continue
        if had_tokens:
            sessions += 1
    agg.record_source_files("Antigravity", sessions, scanned)


def collect_codex(agg: TelemetryAggregator, home: Path) -> None:
    sessions_dir = home / ".codex" / "sessions"
    if not sessions_dir.is_dir():
        return
    files = sorted(glob.glob(str(sessions_dir / "**" / "*.jsonl*"), recursive=True))
    files = [f for f in files if f.endswith(".jsonl") or f.endswith(".jsonl.zst")]
    sessions = 0
    for path_str in files:
        try:
            if path_str.endswith(".zst"):
                lines = decompress_zst_lines(path_str)
            else:
                lines = Path(path_str).read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue

        cur_model = "codex"
        prev_total_in = 0
        prev_total_cache = 0
        prev_total_out = 0
        prev_total_all: int | None = None
        had_tokens = False
        fallback_dk = datetime.datetime.fromtimestamp(Path(path_str).stat().st_mtime, tz=agg.tz).strftime("%Y-%m-%d")

        for line in lines:
            if not line or line[0] != "{":
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            ev_type = obj.get("type")
            pl = obj.get("payload")
            if not isinstance(pl, dict):
                continue

            if ev_type in ("turn_context", "session_meta") and pl.get("model"):
                cur_model = str(pl["model"])
                continue

            if pl.get("type") != "token_count":
                continue
            info = pl.get("info")
            if not isinstance(info, dict):
                continue

            tot = info.get("total_token_usage")
            last = info.get("last_token_usage")

            if isinstance(tot, dict):
                tt = int(tot.get("total_tokens") or 0)
                if prev_total_all is not None and tt == prev_total_all:
                    continue
                t_in = int(tot.get("input_tokens") or 0)
                t_cache = int(tot.get("cached_input_tokens") or 0)
                t_out = int(tot.get("output_tokens") or 0)

                if prev_total_all is not None and tt > prev_total_all:
                    d_in_all = max(0, t_in - prev_total_in)
                    d_cache = max(0, t_cache - prev_total_cache)
                    d_out = max(0, t_out - prev_total_out)
                elif isinstance(last, dict):
                    d_in_all = int(last.get("input_tokens") or 0)
                    d_cache = int(last.get("cached_input_tokens") or 0)
                    d_out = int(last.get("output_tokens") or 0)
                else:
                    d_in_all = t_in
                    d_cache = t_cache
                    d_out = t_out

                prev_total_all = tt
                prev_total_in = t_in
                prev_total_cache = t_cache
                prev_total_out = t_out
            elif isinstance(last, dict):
                d_in_all = int(last.get("input_tokens") or 0)
                d_cache = int(last.get("cached_input_tokens") or 0)
                d_out = int(last.get("output_tokens") or 0)
            else:
                continue

            # No Codex, input_tokens ja inclui cached_input_tokens
            d_cache = min(d_in_all, max(0, d_cache))
            d_fresh_in = max(0, d_in_all - d_cache)
            if d_fresh_in + d_cache + d_out <= 0:
                continue

            dk = parse_date_key(obj.get("timestamp"), agg.tz) or fallback_dk
            agg.add(
                source="Codex",
                raw_model=cur_model,
                date_key=dk,
                fresh_in=d_fresh_in,
                output=d_out,
                cache=d_cache,
            )
            had_tokens = True

        if had_tokens:
            sessions += 1
    agg.record_source_files("Codex", sessions, len(files))


def collect_copilot(agg: TelemetryAggregator, home: Path) -> None:
    cop_dir = home / ".copilot" / "session-state"
    if not cop_dir.is_dir():
        return
    files = sorted(glob.glob(str(cop_dir / "**" / "events.jsonl"), recursive=True))
    sessions = 0
    for path_str in files:
        had_tokens = False
        fallback_dk = datetime.datetime.fromtimestamp(Path(path_str).stat().st_mtime, tz=agg.tz).strftime("%Y-%m-%d")
        try:
            with open(path_str, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line or line[0] != "{":
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if obj.get("type") != "session.usage_checkpoint":
                        continue
                    data = obj.get("data")
                    if not isinstance(data, dict):
                        continue
                    dk = parse_date_key(obj.get("timestamp"), agg.tz) or fallback_dk
                    for state in data.get("promptCacheBreakState") or []:
                        if not isinstance(state, dict):
                            continue
                        models_map = state.get("models")
                        if not isinstance(models_map, dict):
                            continue
                        for model_key, m_info in models_map.items():
                            if not isinstance(m_info, dict):
                                continue
                            prompt_tok = int(m_info.get("prompt_tokens") or 0)
                            cache_read = int(m_info.get("cache_read") or 0)
                            cache_tok = min(prompt_tok, max(0, cache_read))
                            fresh_in = max(0, prompt_tok - cache_tok)
                            out_tok = int(m_info.get("completion_tokens") or m_info.get("output_tokens") or 0)
                            if fresh_in + cache_tok + out_tok <= 0:
                                continue
                            agg.add(
                                source="Copilot",
                                raw_model=str(m_info.get("model") or model_key),
                                date_key=parse_date_key(m_info.get("completed_at"), agg.tz) or dk,
                                fresh_in=fresh_in,
                                output=out_tok,
                                cache=cache_tok,
                            )
                            had_tokens = True
        except Exception:
            continue
        if had_tokens:
            sessions += 1
    agg.record_source_files("Copilot", sessions, len(files))


def collect_claude_code(agg: TelemetryAggregator, home: Path) -> None:
    proj_dir = home / ".claude" / "projects"
    if not proj_dir.is_dir():
        return
    files = sorted(glob.glob(str(proj_dir / "**" / "*.jsonl"), recursive=True))
    sessions = 0
    seen_req_ids: set[str] = set()
    for path_str in files:
        had_tokens = False
        fallback_dk = datetime.datetime.fromtimestamp(Path(path_str).stat().st_mtime, tz=agg.tz).strftime("%Y-%m-%d")
        try:
            with open(path_str, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line or line[0] != "{":
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    req_id = obj.get("requestId") or msg.get("id")
                    if req_id:
                        if req_id in seen_req_ids:
                            continue
                        seen_req_ids.add(str(req_id))
                    in_tok = int(usage.get("input_tokens") or 0)
                    out_tok = int(usage.get("output_tokens") or 0)
                    cache_tok = int(usage.get("cache_read_input_tokens") or 0) + int(
                        usage.get("cache_creation_input_tokens") or 0
                    )
                    if in_tok + out_tok + cache_tok <= 0:
                        continue
                    dk = parse_date_key(obj.get("timestamp"), agg.tz) or fallback_dk
                    agg.add(
                        source="Claude Code",
                        raw_model=msg.get("model"),
                        date_key=dk,
                        fresh_in=in_tok,
                        output=out_tok,
                        cache=cache_tok,
                    )
                    had_tokens = True
        except Exception:
            continue
        if had_tokens:
            sessions += 1
    agg.record_source_files("Claude Code", sessions, len(files))


def collect_gemini_cli(agg: TelemetryAggregator, home: Path) -> None:
    tmp_dir = home / ".gemini" / "tmp"
    if not tmp_dir.is_dir():
        return
    files = sorted(glob.glob(str(tmp_dir / "**" / "session-*.json"), recursive=True))
    sessions = 0
    for path_str in files:
        had_tokens = False
        fallback_dk = datetime.datetime.fromtimestamp(Path(path_str).stat().st_mtime, tz=agg.tz).strftime("%Y-%m-%d")
        try:
            data = json.loads(Path(path_str).read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        for msg in data.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            toks = msg.get("tokens")
            if not isinstance(toks, dict):
                continue
            in_tok = int(toks.get("input") or 0)
            out_tok = int(toks.get("output") or 0) + int(toks.get("thoughts") or 0)
            cache_tok = int(toks.get("cached") or 0)
            if in_tok + out_tok + cache_tok <= 0:
                continue
            dk = parse_date_key(msg.get("timestamp"), agg.tz) or fallback_dk
            agg.add(
                source="Gemini CLI",
                raw_model=msg.get("model"),
                date_key=dk,
                fresh_in=max(0, in_tok - cache_tok),
                output=out_tok,
                cache=cache_tok,
            )
            had_tokens = True
        if had_tokens:
            sessions += 1
    agg.record_source_files("Gemini CLI", sessions, len(files))


def collect_cursor(agg: TelemetryAggregator) -> None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return
    db_path = Path(appdata) / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    if not db_path.is_file():
        return
    sessions = 0
    scanned = 0
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "cursorDiskKV" in tables:
            rows = con.execute("SELECT value FROM cursorDiskKV WHERE key LIKE 'bubbleId:%'").fetchall()
            scanned = len(rows)
            for (val,) in rows:
                if not val:
                    continue
                s = val.decode("utf-8", "ignore") if isinstance(val, bytes) else str(val)
                try:
                    d = json.loads(s)
                except Exception:
                    continue
                tc = d.get("tokenCount")
                if not isinstance(tc, dict):
                    continue
                in_tok = int(tc.get("inputTokens") or 0)
                out_tok = int(tc.get("outputTokens") or 0)
                if in_tok + out_tok <= 0:
                    continue
                mi = d.get("modelInfo") if isinstance(d.get("modelInfo"), dict) else {}
                model = mi.get("modelName") or d.get("model") or "cursor"
                dk = parse_date_key(d.get("createdAt"), agg.tz)
                agg.add(
                    source="Cursor",
                    raw_model=str(model),
                    date_key=dk,
                    fresh_in=in_tok,
                    output=out_tok,
                    cache=0,
                )
                sessions += 1
        con.close()
    except Exception:
        return
    agg.record_source_files("Cursor", sessions, scanned)


def _run_quiet(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(cmd, **kwargs)


def resolve_gh_token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    try:
        res = _run_quiet(["gh", "auth", "token"], timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return None


def load_cloudflare_env() -> dict[str, str]:
    env_map: dict[str, str] = {}
    env_file = ROOT / "scripts" / ".cloudflare.env"
    if env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_map[k.strip()] = v.strip().strip('"').strip("'")
    for key in ("CLOUDFLARE_WORKER_URL", "CLOUDFLARE_INGEST_TOKEN"):
        if os.environ.get(key):
            env_map[key] = os.environ[key].strip()
    return env_map


def get_cached_commits(username: str, tz_offset: int, max_age_sec: int = 600) -> dict[str, int]:
    cache_path = ROOT / "scripts" / ".gh_commits_cache.json"
    now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if now_ts - float(cached.get("fetched_at", 0)) < max_age_sec and isinstance(cached.get("daily"), dict):
                return {str(k): int(v) for k, v in cached["daily"].items()}
        except Exception:
            pass

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import update_profile  # type: ignore

    tok = resolve_gh_token()
    if tok and not os.environ.get("GITHUB_TOKEN"):
        os.environ["GITHUB_TOKEN"] = tok
    daily = update_profile.fetch_commit_activity(username, tz_offset_hours=tz_offset)
    try:
        cache_path.write_text(
            json.dumps({"fetched_at": now_ts, "daily": daily}, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        pass
    return daily


def push_to_cloudflare(
    payload: dict[str, Any],
    cfg: dict[str, Any],
    tz: datetime.timezone,
    *,
    force: bool = False,
) -> tuple[bool, str]:
    cf_env = load_cloudflare_env()
    worker_url = (
        cf_env.get("CLOUDFLARE_WORKER_URL")
        or str(cfg.get("ai_telemetry", {}).get("live_base_url") or "")
    ).strip().rstrip("/")
    token = cf_env.get("CLOUDFLARE_INGEST_TOKEN", "").strip()
    if not worker_url or not token:
        return False, "CLOUDFLARE_WORKER_URL ou CLOUDFLARE_INGEST_TOKEN não configurados em scripts/.cloudflare.env"

    username = str(cfg.get("username", "eitotavs"))
    tel_cfg = cfg.get("ai_telemetry", {})
    tz_offset = int(tel_cfg.get("timezone_offset_hours", payload.get("timezone_offset_hours", -3)))
    commits_daily = get_cached_commits(username, tz_offset)

    # Fingerprint determinístico (ignora generated_at para evitar escritas desnecessárias no KV)
    today_key = datetime.datetime.now(tz).strftime("%Y-%m-%d")
    fp_obj = {
        "summary": payload.get("summary"),
        "models": [(m["name"], m["tokens"], m["cost_usd"]) for m in payload.get("models", [])],
        "today_tokens": payload.get("daily", {}).get(today_key, {}).get("tokens", 0),
        "commits_7d": sorted(commits_daily.items())[-14:],
    }
    fp_hash = hashlib.sha256(json.dumps(fp_obj, sort_keys=True).encode("utf-8")).hexdigest()
    hash_path = ROOT / "scripts" / ".last_cf_hash"
    if not force and hash_path.is_file() and hash_path.read_text(encoding="utf-8").strip() == fp_hash:
        return True, "sem mudanças (KV poupado)"

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from ai_telemetry_svg import build_ai_telemetry_svg  # type: ignore

    max_vor = int(tel_cfg.get("max_voronoi_models", 7))
    currency = str(tel_cfg.get("currency_symbol", "$"))
    dark_svg, _ = build_ai_telemetry_svg(
        payload, commits_daily, theme="dark", max_voronoi_models=max_vor, currency_symbol=currency
    )
    light_svg, _ = build_ai_telemetry_svg(
        payload, commits_daily, theme="light", max_voronoi_models=max_vor, currency_symbol=currency
    )

    assets_dir = ROOT / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / "ai-telemetry-dark.svg").write_text(dark_svg, encoding="utf-8")
    (assets_dir / "ai-telemetry-light.svg").write_text(light_svg, encoding="utf-8")

    body = json.dumps(
        {
            "telemetry": payload,
            "svg_dark": dark_svg,
            "svg_light": light_svg,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{worker_url}/api/ingest",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
            "User-Agent": "eitotavs-telemetry-collector/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            resp_data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            if resp.status == 200 and resp_data.get("ok"):
                hash_path.write_text(fp_hash + "\n", encoding="utf-8")
                return True, f"publicado na Cloudflare (etag={resp_data.get('etag')})"
            return False, f"resposta inesperada ({resp.status}): {resp_data}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")[:300]
        return False, f"HTTP {exc.code}: {err_body}"
    except Exception as exc:
        return False, f"falha de rede: {exc}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Coleta telemetria local de tokens de IA para data/ai-usage.json")
    parser.add_argument("--sync", action="store_true", help="Também executa scripts/update_profile.py após coletar")
    parser.add_argument("--push", action="store_true", help="Coleta, atualiza perfil, faz commit e push para origin/main")
    parser.add_argument("--cloudflare", action="store_true", help="Envia JSON + SVGs em tempo real para o Cloudflare Worker")
    parser.add_argument("--force", action="store_true", help="Força envio mesmo sem alteração no hash local")
    args = parser.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.is_file() else {}
    tel_cfg = cfg.get("ai_telemetry", {})
    tz_offset = int(tel_cfg.get("timezone_offset_hours", -3))
    tz_name = str(tel_cfg.get("timezone", "America/Fortaleza"))
    tz = datetime.timezone(datetime.timedelta(hours=tz_offset))

    home = Path.home()
    agg = TelemetryAggregator(tz)

    collect_antigravity(agg, home)
    collect_codex(agg, home)
    collect_copilot(agg, home)
    collect_claude_code(agg, home)
    collect_gemini_cli(agg, home)
    collect_cursor(agg)

    payload = agg.to_dict(tz_name=tz_name, tz_offset_hours=tz_offset)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    log_path = ROOT / "scripts" / (".live.log" if args.cloudflare and not args.push else ".sync.log")

    def log(msg: str) -> None:
        print(msg)
        if args.push or args.cloudflare:
            try:
                ts = datetime.datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
                lines = []
                if log_path.is_file():
                    lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-199:]
                lines.append(f"[{ts}] {msg}")
                log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except Exception:
                pass

    s = payload["summary"]
    if args.cloudflare and not args.sync and not args.push:
        ok, detail = push_to_cloudflare(payload, cfg, tz, force=args.force)
        status_tag = "OK" if ok else "ERRO"
        if not ok or "poupado" not in detail:
            log(f"[cloudflare:{status_tag}] {s['total_tokens']:,} tok | ${s['estimated_cost_usd']:,.2f} -> {detail}")
        else:
            print(f"[cloudflare:OK] {detail}")
        return 0 if ok else 1

    log(f"[collect_ai_usage] Gravado: {OUT_PATH}")
    log(
        f"  Total: {s['total_tokens']:,} tokens | Custo est.: ${s['estimated_cost_usd']:,.2f} | "
        f"Modelos: {s['models_count']} ({s['raw_models_count']} brutos) | Dias ativos: {s['active_days']}"
    )
    log(f"  Fontes ativas: {payload['sources']}")

    if args.cloudflare:
        ok, detail = push_to_cloudflare(payload, cfg, tz, force=args.force)
        log(f"[cloudflare:{'OK' if ok else 'ERRO'}] {detail}")

    if args.push:
        # Mantem a branch sincronizada com commits do GitHub Actions antes de gerar/commitar
        _run_quiet(["git", "fetch", "origin", "main"], cwd=ROOT, timeout=60)
        _run_quiet(["git", "pull", "--rebase", "--autostash", "-X", "theirs", "origin", "main"], cwd=ROOT, timeout=60)

    if args.sync or args.push:
        env = os.environ.copy()
        tok = resolve_gh_token()
        if tok:
            env["GITHUB_TOKEN"] = tok
        upd = _run_quiet([sys.executable, str(ROOT / "scripts" / "update_profile.py")], cwd=ROOT, env=env, timeout=120)
        if upd.stdout:
            for line in upd.stdout.strip().splitlines():
                log(line)
        if upd.returncode != 0:
            log(f"[ERRO] update_profile.py falhou ({upd.returncode}): {upd.stderr.strip()}")
            return upd.returncode

    if args.push:
        tracked = [
            "data/ai-usage.json",
            "hero.svg",
            "README.md",
            "assets/langs-bar-dark.svg",
            "assets/langs-bar-light.svg",
            "assets/ai-telemetry-dark.svg",
            "assets/ai-telemetry-light.svg",
        ]
        existing = [f for f in tracked if (ROOT / f).is_file()]
        _run_quiet(["git", "add", *existing], cwd=ROOT)
        diff = _run_quiet(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
        if diff.returncode == 0:
            log("[collect_ai_usage] Sem mudanças para commitar.")
            return 0
        c = _run_quiet(["git", "commit", "-m", "chore: atualizar telemetria de IA"], cwd=ROOT)
        if c.returncode != 0:
            log(f"[ERRO] git commit falhou: {c.stderr.strip()}")
            return c.returncode
        p = _run_quiet(["git", "push", "origin", "main"], cwd=ROOT, timeout=60)
        if p.returncode != 0:
            # Retry unico caso o Action tenha feito push exatamente durante a execucao
            _run_quiet(["git", "pull", "--rebase", "-X", "theirs", "origin", "main"], cwd=ROOT, timeout=60)
            p = _run_quiet(["git", "push", "origin", "main"], cwd=ROOT, timeout=60)
            if p.returncode != 0:
                log(f"[ERRO] git push falhou: {p.stderr.strip()}")
                return p.returncode
        log("[collect_ai_usage] Push concluído em origin/main.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
