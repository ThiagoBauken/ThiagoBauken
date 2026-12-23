#!/usr/bin/env python3
"""
Dynamic GitHub Profile SVG Generator — ThiagoBauken ("Estação de Campo")

Fetches live telemetry with zero external rendering dependencies:
  1. Open-Meteo ECMWF/GFS vertical pressure profile for Morro da Igreja (Urubici, SC)
     running the exact Sea-of-Clouds (SoC) algorithm from ThiagoBauken/mardenuvens.
  2. Live GitHub REST API open-source PR ledger for asternic/wuzapi & public repo stats.

Generates theme-adaptive (Dark & Light) animated SVGs into the output directory:
  - hero-dark.svg / hero-light.svg
  - card-wuzapi-dark.svg / card-wuzapi-light.svg
  - card-mardenuvens-dark.svg / card-mardenuvens-light.svg
  - card-petfeeder-dark.svg / card-petfeeder-light.svg
  - card-flipper-dark.svg / card-flipper-light.svg
  - telemetry-dark.svg / telemetry-light.svg
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo

    BRT = ZoneInfo("America/Sao_Paulo")
except Exception:
    BRT = timezone(timedelta(hours=-3))

USERNAME = "ThiagoBauken"
UPSTREAM_REPO = "asternic/wuzapi"

# Exact Morro da Igreja entry from ThiagoBauken/mardenuvens (backend/src/data/mountains.ts)
MOUNTAIN = {
    "id": "morro-da-igreja",
    "name": "Morro da Igreja",
    "city": "Urubici",
    "state": "SC",
    "lat": -28.1167,
    "lon": -49.5000,
    "elevation_m": 1822,
    "coords_label": "28°07'S 49°30'W · 1822m",
}

# Exact 'subtropical-umido' weights from ThiagoBauken/mardenuvens (backend/src/analysis/profiles.ts)
SOC_WEIGHTS = {
    "inversion": 0.25,
    "humidity_below": 0.20,
    "dry_above": 0.15,
    "low_cover": 0.15,
    "sky_clear_aloft": 0.10,
    "wind": 0.10,
    "base_below": 0.05,
}

PRESSURE_LEVELS = (1000, 925, 850, 700, 500)
STD_LAPSE_C_PER_KM = 6.5

FONT_SANS = "'Segoe UI', -apple-system, BlinkMacSystemFont, 'Helvetica Neue', Arial, sans-serif"
FONT_MONO = "'JetBrains Mono', 'Cascadia Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def truncate(text: str, max_len: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip(" ,.:;-") + "…"


def http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 18) -> Any:
    req_headers = {"User-Agent": "ThiagoBauken-Profile-Generator/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_github_token() -> str | None:
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    try:
        out = subprocess.check_output(["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL, timeout=5).strip()
        if out:
            return out
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Sea-of-Clouds Engine (ported from ThiagoBauken/mardenuvens)
# ---------------------------------------------------------------------------


def pressure_to_alt_m(hpa: float) -> float:
    return 44330.0 * (1.0 - math.pow(hpa / 1013.25, 1.0 / 5.255))


def expected_temp_at_alt(t_below: float, alt_below: float, alt_above: float) -> float:
    return t_below - STD_LAPSE_C_PER_KM * ((alt_above - alt_below) / 1000.0)


def estimate_cloud_base_m(temp_c: float, dew_point_c: float) -> float:
    return max(0.0, 125.0 * (temp_c - dew_point_c))


def score_soc_hour(hour: dict[str, Any], elevation_m: float) -> dict[str, Any]:
    levels = hour.get("levels", [])
    levels_sorted = sorted(levels, key=lambda l: l["alt"])

    below = None
    above = None
    nearest = None
    nearest_dist = float("inf")
    for lvl in levels_sorted:
        alt = lvl["alt"]
        if alt < elevation_m:
            below = lvl
        if alt > elevation_m and above is None:
            above = lvl
        dist = abs(alt - elevation_m)
        if dist < nearest_dist:
            nearest_dist = dist
            nearest = lvl

    # Inversion score
    inv_delta = 0.0
    inv_score = 0.0
    if below and above and above["alt"] > below["alt"]:
        exp_t = expected_temp_at_alt(below["temp"], below["alt"], above["alt"])
        inv_delta = above["temp"] - exp_t
        inv_score = clamp((inv_delta + 1.0) / 4.0, 0.0, 1.0)

    # Humidity below summit
    rh_samples = [v for v in (below["rh"] if below else None, nearest["rh"] if nearest else None, hour["rh"]) if v is not None]
    mean_rh = sum(rh_samples) / len(rh_samples) if rh_samples else hour["rh"]
    humidity_below = clamp((mean_rh - 55.0) / 25.0, 0.0, 1.0)

    # Dry air above summit
    rh_above = above["rh"] if above and above["rh"] is not None else 100.0
    dry_above = clamp(1.0 - rh_above / 75.0, 0.0, 1.0)

    # Wind at summit
    wind_summit = nearest["wind"] if nearest and nearest["wind"] is not None else hour["wind"]
    wind_score = clamp(1.0 - wind_summit / 7.0, 0.0, 1.0)

    # Cloud layers
    cloud_base_m = estimate_cloud_base_m(hour["temp"], hour["dew"])
    low_cover = clamp(hour["cloud_low"] / 60.0, 0.0, 1.0)
    aloft_max = max(hour["cloud_mid"], hour["cloud_high"])
    sky_clear_aloft = clamp(1.0 - aloft_max / 60.0, 0.0, 1.0)
    if cloud_base_m <= elevation_m:
        base_below = 1.0
    else:
        base_below = clamp(1.0 - (cloud_base_m - elevation_m) / 500.0, 0.0, 1.0)

    score = clamp(
        SOC_WEIGHTS["inversion"] * inv_score
        + SOC_WEIGHTS["humidity_below"] * humidity_below
        + SOC_WEIGHTS["dry_above"] * dry_above
        + SOC_WEIGHTS["low_cover"] * low_cover
        + SOC_WEIGHTS["sky_clear_aloft"] * sky_clear_aloft
        + SOC_WEIGHTS["wind"] * wind_score
        + SOC_WEIGHTS["base_below"] * base_below,
        0.0,
        1.0,
    )

    return {
        "time": hour["time"],
        "score": score,
        "temp": hour["temp"],
        "rh": hour["rh"],
        "wind": hour["wind"],
        "cloud_low": hour["cloud_low"],
        "cloud_base_m": cloud_base_m,
        "inv_delta": inv_delta,
    }


def classify_verdict(score: float) -> str:
    if score >= 0.70:
        return "SIM"
    if score >= 0.55:
        return "PROVÁVEL"
    if score >= 0.40:
        return "TALVEZ"
    return "NÃO"


# Iconic Brazilian peaks sampled in a single Open-Meteo batch for the mardenuvens card
BR_HIGHLIGHT_PEAKS = (
    {"name": "Morro da Igreja", "state": "SC", "lat": -28.1167, "lon": -49.5000, "elevation_m": 1822},
    {"name": "Cambirela", "state": "SC", "lat": -27.6900, "lon": -48.6400, "elevation_m": 880},
    {"name": "Itaimbezinho", "state": "RS", "lat": -29.1700, "lon": -50.0800, "elevation_m": 1000},
    {"name": "Pedra do Baú", "state": "SP", "lat": -22.6889, "lon": -45.6589, "elevation_m": 1950},
    {"name": "Pico da Bandeira", "state": "MG", "lat": -20.4356, "lon": -41.7964, "elevation_m": 2892},
    {"name": "Pai Inácio", "state": "BA", "lat": -12.4572, "lon": -41.4733, "elevation_m": 1120},
)


@dataclass
class TopPeakTelemetry:
    name: str
    state: str
    peak_score: float
    verdict: str
    peak_hour: str = ""


@dataclass
class WeatherTelemetry:
    ok: bool
    model: str
    temp_c: float
    rh_pct: int
    low_cloud_pct: int
    wind_ms: float
    cloud_base_m: int
    sunrise_brt: str
    current_score: float
    peak_score: float
    verdict: str
    window_label: str
    sparkline_scores: list[float]


def fetch_morro_da_igreja_weather(now_brt: datetime) -> WeatherTelemetry:
    hourly_vars = [
        "temperature_2m",
        "dew_point_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "cloud_cover_low",
        "cloud_cover_mid",
        "cloud_cover_high",
    ]
    for hpa in PRESSURE_LEVELS:
        for base in ("temperature", "relative_humidity", "wind_speed", "geopotential_height"):
            hourly_vars.append(f"{base}_{hpa}hPa")

    raw = None
    used_model = "ecmwf_ifs025"
    for model in ("ecmwf_ifs025", "best_match"):
        params = urllib.parse.urlencode(
            {
                "latitude": MOUNTAIN["lat"],
                "longitude": MOUNTAIN["lon"],
                "hourly": ",".join(hourly_vars),
                "daily": "sunrise",
                "timezone": "America/Sao_Paulo",
                "forecast_days": 2,
                "wind_speed_unit": "ms",
                "models": model,
            }
        )
        url = f"https://api.open-meteo.com/v1/forecast?{params}"
        try:
            raw = http_get_json(url, timeout=18)
            used_model = model
            break
        except Exception as exc:
            print(f"[warn] Open-Meteo ({model}) failed: {exc}", file=sys.stderr)

    if not raw or "hourly" not in raw:
        return WeatherTelemetry(
            ok=False,
            model="offline",
            temp_c=12.0,
            rh_pct=82,
            low_cloud_pct=65,
            wind_ms=3.1,
            cloud_base_m=1150,
            sunrise_brt="06:00",
            current_score=0.52,
            peak_score=0.52,
            verdict="SYNC",
            window_label="RECONNECTING OPEN-METEO",
            sparkline_scores=[0.35, 0.42, 0.55, 0.62, 0.50, 0.44, 0.38, 0.32],
        )

    h = raw["hourly"]
    times: list[str] = h.get("time", [])

    def val(key: str, idx: int, default: float = 0.0) -> float:
        arr = h.get(key)
        if not arr or idx >= len(arr) or arr[idx] is None:
            return default
        return float(arr[idx])

    scored_hours: list[dict[str, Any]] = []
    for i, ts in enumerate(times):
        levels = []
        for hpa in PRESSURE_LEVELS:
            t_v = h.get(f"temperature_{hpa}hPa", [None] * len(times))[i]
            rh_v = h.get(f"relative_humidity_{hpa}hPa", [None] * len(times))[i]
            w_v = h.get(f"wind_speed_{hpa}hPa", [None] * len(times))[i]
            g_v = h.get(f"geopotential_height_{hpa}hPa", [None] * len(times))[i]
            if t_v is not None:
                levels.append(
                    {
                        "hpa": hpa,
                        "alt": float(g_v) if g_v is not None else pressure_to_alt_m(hpa),
                        "temp": float(t_v),
                        "rh": float(rh_v) if rh_v is not None else None,
                        "wind": float(w_v) if w_v is not None else None,
                    }
                )
        hour_obj = {
            "time": ts,
            "temp": val("temperature_2m", i, 12.0),
            "dew": val("dew_point_2m", i, 10.0),
            "rh": val("relative_humidity_2m", i, 80.0),
            "wind": val("wind_speed_10m", i, 3.0),
            "cloud_low": val("cloud_cover_low", i, 0.0),
            "cloud_mid": val("cloud_cover_mid", i, 0.0),
            "cloud_high": val("cloud_cover_high", i, 0.0),
            "levels": levels,
        }
        scored_hours.append(score_soc_hour(hour_obj, MOUNTAIN["elevation_m"]))

    # Find current hour index
    now_key = now_brt.strftime("%Y-%m-%dT%H:00")
    cur_idx = 0
    for i, item in enumerate(scored_hours):
        if item["time"] >= now_key:
            cur_idx = i
            break

    cur = scored_hours[cur_idx]
    next_24 = scored_hours[cur_idx : cur_idx + 24] or [cur]
    peak_24 = max(next_24, key=lambda x: x["score"])

    # Build contiguous window >= 0.50 in next 24h, otherwise show peak time
    best_run: tuple[int, int, float] | None = None
    run_start = -1
    run_peak = 0.0
    for idx, item in enumerate(next_24):
        if item["score"] >= 0.50:
            if run_start == -1:
                run_start = idx
                run_peak = item["score"]
            else:
                run_peak = max(run_peak, item["score"])
        elif run_start != -1:
            if best_run is None or run_peak > best_run[2]:
                best_run = (run_start, idx - 1, run_peak)
            run_start = -1
            run_peak = 0.0
    if run_start != -1 and (best_run is None or run_peak > best_run[2]):
        best_run = (run_start, len(next_24) - 1, run_peak)

    if best_run is not None:
        s_hr = next_24[best_run[0]]["time"][11:16]
        e_h = (int(next_24[best_run[1]]["time"][11:13]) + 1) % 24
        window_label = f"WINDOW {s_hr}–{e_h:02d}:00 BRT"
    else:
        p_hr = peak_24["time"][11:16]
        window_label = f"NEXT 24H PEAK {p_hr} BRT"

    sunrise_brt = ""
    daily_sr = (raw.get("daily") or {}).get("sunrise") or []
    if daily_sr and isinstance(daily_sr[0], str) and "T" in daily_sr[0]:
        sunrise_brt = daily_sr[0].split("T", 1)[1][:5]

    spark = [item["score"] for item in next_24[:24]]
    return WeatherTelemetry(
        ok=True,
        model="ECMWF" if "ecmwf" in used_model else "OPEN-METEO",
        temp_c=round(cur["temp"], 1),
        rh_pct=int(round(cur["rh"])),
        low_cloud_pct=int(round(cur["cloud_low"])),
        wind_ms=round(cur["wind"], 1),
        cloud_base_m=int(round(cur["cloud_base_m"])),
        sunrise_brt=sunrise_brt,
        current_score=cur["score"],
        peak_score=peak_24["score"],
        verdict=classify_verdict(peak_24["score"]),
        window_label=window_label,
        sparkline_scores=spark,
    )


def fetch_brazil_top_peak(now_brt: datetime, fallback: WeatherTelemetry) -> TopPeakTelemetry:
    """Single batched Open-Meteo call across 6 iconic Brazilian peaks for live card badge."""
    hourly_vars = [
        "temperature_2m",
        "dew_point_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "cloud_cover_low",
        "cloud_cover_mid",
        "cloud_cover_high",
    ]
    for hpa in PRESSURE_LEVELS:
        for base in ("temperature", "relative_humidity", "wind_speed", "geopotential_height"):
            hourly_vars.append(f"{base}_{hpa}hPa")

    raw_items = None
    for model in ("ecmwf_ifs025", "best_match"):
        params = urllib.parse.urlencode(
            {
                "latitude": ",".join(str(p["lat"]) for p in BR_HIGHLIGHT_PEAKS),
                "longitude": ",".join(str(p["lon"]) for p in BR_HIGHLIGHT_PEAKS),
                "hourly": ",".join(hourly_vars),
                "timezone": "America/Sao_Paulo",
                "forecast_days": 2,
                "wind_speed_unit": "ms",
                "models": model,
            }
        )
        try:
            data = http_get_json(f"https://api.open-meteo.com/v1/forecast?{params}", timeout=18)
            raw_items = data if isinstance(data, list) else [data]
            break
        except Exception as exc:
            print(f"[warn] Open-Meteo batch ({model}) failed: {exc}", file=sys.stderr)

    if not raw_items:
        return TopPeakTelemetry(
            name=MOUNTAIN["name"],
            state=MOUNTAIN["state"],
            peak_score=fallback.peak_score,
            verdict=fallback.verdict,
        )

    now_key = now_brt.strftime("%Y-%m-%dT%H:00")
    best: TopPeakTelemetry | None = None

    for peak, raw in zip(BR_HIGHLIGHT_PEAKS, raw_items):
        h = raw.get("hourly") if isinstance(raw, dict) else None
        if not h:
            continue
        times = h.get("time", [])

        def val(key: str, idx: int, default: float = 0.0) -> float:
            arr = h.get(key)
            if not arr or idx >= len(arr) or arr[idx] is None:
                return default
            return float(arr[idx])

        scored = []
        for i, ts in enumerate(times):
            levels = []
            for hpa in PRESSURE_LEVELS:
                t_v = h.get(f"temperature_{hpa}hPa", [None] * len(times))[i]
                rh_v = h.get(f"relative_humidity_{hpa}hPa", [None] * len(times))[i]
                w_v = h.get(f"wind_speed_{hpa}hPa", [None] * len(times))[i]
                g_v = h.get(f"geopotential_height_{hpa}hPa", [None] * len(times))[i]
                if t_v is not None:
                    levels.append(
                        {
                            "hpa": hpa,
                            "alt": float(g_v) if g_v is not None else pressure_to_alt_m(hpa),
                            "temp": float(t_v),
                            "rh": float(rh_v) if rh_v is not None else None,
                            "wind": float(w_v) if w_v is not None else None,
                        }
                    )
            scored.append(
                score_soc_hour(
                    {
                        "time": ts,
                        "temp": val("temperature_2m", i, 12.0),
                        "dew": val("dew_point_2m", i, 10.0),
                        "rh": val("relative_humidity_2m", i, 80.0),
                        "wind": val("wind_speed_10m", i, 3.0),
                        "cloud_low": val("cloud_cover_low", i, 0.0),
                        "cloud_mid": val("cloud_cover_mid", i, 0.0),
                        "cloud_high": val("cloud_cover_high", i, 0.0),
                        "levels": levels,
                    },
                    float(peak["elevation_m"]),
                )
            )
        if not scored:
            continue
        cur_idx = 0
        for i, item in enumerate(scored):
            if item["time"] >= now_key:
                cur_idx = i
                break
        next_24 = scored[cur_idx : cur_idx + 24] or [scored[cur_idx]]
        best_item = max(next_24, key=lambda item: item["score"])
        peak_score = best_item["score"]
        peak_hour = best_item["time"][11:16] if len(best_item["time"]) >= 16 else ""
        cand = TopPeakTelemetry(
            name=str(peak["name"]),
            state=str(peak["state"]),
            peak_score=peak_score,
            verdict=classify_verdict(peak_score),
            peak_hour=peak_hour,
        )
        if best is None or cand.peak_score > best.peak_score:
            best = cand

    return best or TopPeakTelemetry(
        name=MOUNTAIN["name"],
        state=MOUNTAIN["state"],
        peak_score=fallback.peak_score,
        verdict=fallback.verdict,
    )


# ---------------------------------------------------------------------------
# GitHub API Telemetry (wuzapi PRs + public repos — never mentions whatsmeow)
# ---------------------------------------------------------------------------


@dataclass
class GitHubTelemetry:
    wuzapi_merged_count: int
    wuzapi_open_count: int
    recent_merged_prs: list[dict[str, str]]
    repo_stars: dict[str, int]


def fetch_github_telemetry(token: str | None) -> GitHubTelemetry:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    merged_count = 31
    open_count = 0
    recent_prs: list[dict[str, str]] = []
    repo_stars: dict[str, int] = {
        "FlipperZero-AIO-3in1-V1.4-Updated": 1,
        "mardenuvens": 0,
        "petfeeder": 0,
    }

    try:
        q_merged = urllib.parse.quote(f"repo:{UPSTREAM_REPO} type:pr author:{USERNAME} is:merged")
        data = http_get_json(
            f"https://api.github.com/search/issues?q={q_merged}&sort=updated&order=desc&per_page=8",
            headers=headers,
        )
        merged_count = int(data.get("total_count", merged_count))
        for item in data.get("items", [])[:5]:
            closed = item.get("closed_at") or item.get("updated_at") or ""
            date_lbl = ""
            if len(closed) >= 10:
                try:
                    dt = datetime.fromisoformat(closed.replace("Z", "+00:00"))
                    date_lbl = dt.strftime("%b %d")
                except Exception:
                    date_lbl = closed[:10]
            raw_title = str(item.get("title", "")).strip()
            # Clean redundant prefixes slightly only if very long, keep authentic PR title
            recent_prs.append(
                {
                    "number": f"#{item['number']}",
                    "title": truncate(raw_title, 54),
                    "date": date_lbl,
                }
            )
    except Exception as exc:
        print(f"[warn] GitHub merged PR query failed: {exc}", file=sys.stderr)

    try:
        q_open = urllib.parse.quote(f"repo:{UPSTREAM_REPO} type:pr author:{USERNAME} is:open")
        data = http_get_json(f"https://api.github.com/search/issues?q={q_open}&per_page=1", headers=headers)
        open_count = int(data.get("total_count", 0))
    except Exception as exc:
        print(f"[warn] GitHub open PR query failed: {exc}", file=sys.stderr)

    try:
        repos = http_get_json(f"https://api.github.com/users/{USERNAME}/repos?per_page=30&type=owner", headers=headers)
        for r in repos:
            if not r.get("private"):
                repo_stars[r["name"]] = int(r.get("stargazers_count", 0))
    except Exception as exc:
        print(f"[warn] GitHub repos query failed: {exc}", file=sys.stderr)

    if not recent_prs:
        recent_prs = [
            {"number": "#465", "title": "fix: format legacy SQLite users.db read-only URI", "date": "Recent"},
            {"number": "#475", "title": "fix: enable SQLite _txlock=immediate & graceful shutdown", "date": "Recent"},
            {"number": "#474", "title": "fix: monitor RabbitMQ channel NotifyClose & backoff", "date": "Recent"},
            {"number": "#473", "title": "fix: avoid GetHistory cache eviction & sync token", "date": "Recent"},
            {"number": "#471", "title": "fix: eliminate handler client TOCTOU & store races", "date": "Recent"},
        ]

    return GitHubTelemetry(
        wuzapi_merged_count=merged_count,
        wuzapi_open_count=open_count,
        recent_merged_prs=recent_prs,
        repo_stars=repo_stars,
    )


# ---------------------------------------------------------------------------
# Color Palettes (Dark & Light + Time-of-Day Mountain Sky)
# ---------------------------------------------------------------------------


def sky_palette(hour_brt: int, mode: str) -> dict[str, Any]:
    """Returns mountain sky palette tuned to the real BRT hour and Dark/Light theme."""
    if 5 <= hour_brt < 8:
        phase = "DAWN"
        return {
            "phase": phase,
            "sky_top": "#16213e" if mode == "dark" else "#2a3b64",
            "sky_mid": "#5c3c6b" if mode == "dark" else "#8f5f88",
            "sky_bot": "#e08b67" if mode == "dark" else "#f2a778",
            "celestial": "sun_low",
            "sun_color": "#ffd28a",
            "ridge_far": "#2b2a47" if mode == "dark" else "#48496e",
            "ridge_mid": "#1b2438" if mode == "dark" else "#2c3a54",
            "ridge_near": "#0e1522" if mode == "dark" else "#192438",
            "cloud_back": "#ffdfd0",
            "cloud_front": "#fff1e6",
            "stars": True,
            "star_opacity": 0.35,
        }
    if 8 <= hour_brt < 17:
        phase = "DAY"
        return {
            "phase": phase,
            "sky_top": "#0f2d4a" if mode == "dark" else "#2b6ca3",
            "sky_mid": "#1d5278" if mode == "dark" else "#5ba0cf",
            "sky_bot": "#5ea6c8" if mode == "dark" else "#b8dff0",
            "celestial": "sun_high",
            "sun_color": "#fff4cc",
            "ridge_far": "#1f425c" if mode == "dark" else "#4d7491",
            "ridge_mid": "#132c40" if mode == "dark" else "#2e4f68",
            "ridge_near": "#0b1824" if mode == "dark" else "#182c3d",
            "cloud_back": "#d9f0ff",
            "cloud_front": "#f2faff",
            "stars": False,
            "star_opacity": 0.0,
        }
    if 17 <= hour_brt < 20:
        phase = "DUSK"
        return {
            "phase": phase,
            "sky_top": "#141833" if mode == "dark" else "#262d59",
            "sky_mid": "#512c59" if mode == "dark" else "#7d4473",
            "sky_bot": "#d96f4e" if mode == "dark" else "#ee9066",
            "celestial": "sun_low",
            "sun_color": "#ffb973",
            "ridge_far": "#2a2240" if mode == "dark" else "#453a5e",
            "ridge_mid": "#181a30" if mode == "dark" else "#292c47",
            "ridge_near": "#0c101d" if mode == "dark" else "#161c2e",
            "cloud_back": "#f7ccb8",
            "cloud_front": "#ffe5d6",
            "stars": True,
            "star_opacity": 0.45,
        }
    phase = "NIGHT"
    return {
        "phase": phase,
        "sky_top": "#060b16",
        "sky_mid": "#0d1b30",
        "sky_bot": "#18334f",
        "celestial": "moon",
        "sun_color": "#dcecff",
        "ridge_far": "#14263b",
        "ridge_mid": "#0d1a2a",
        "ridge_near": "#070e18",
        "cloud_back": "#8fb7d9",
        "cloud_front": "#bdd9f0",
        "stars": True,
        "star_opacity": 0.85,
    }


THEMES = {
    "dark": {
        "bg": "#0d1117",
        "panel": "#111722",
        "panel_alt": "#151d2b",
        "border": "#263244",
        "border_soft": "#1d2736",
        "text": "#e6edf3",
        "text_sub": "#9fb1c6",
        "text_muted": "#6e8299",
        "accent_cyan": "#38bdf8",
        "accent_emerald": "#34d399",
        "accent_amber": "#fbbf24",
        "accent_purple": "#a78bfa",
        "accent_rose": "#fb7185",
        "chip_bg": "#182232",
        "chip_border": "#28374d",
        "grid_line": "#1c2838",
        "bar_track": "#1b2535",
    },
    "light": {
        "bg": "#ffffff",
        "panel": "#f6f8fa",
        "panel_alt": "#eef3f8",
        "border": "#d0d7de",
        "border_soft": "#dfe5ec",
        "text": "#1f2328",
        "text_sub": "#4c5968",
        "text_muted": "#657485",
        "accent_cyan": "#0284c7",
        "accent_emerald": "#059669",
        "accent_amber": "#d97706",
        "accent_purple": "#7c3aed",
        "accent_rose": "#e11d48",
        "chip_bg": "#eaf1f8",
        "chip_border": "#ccd8e4",
        "grid_line": "#dce5ef",
        "bar_track": "#dfe7f0",
    },
}


def verdict_colors(verdict: str, mode: str) -> tuple[str, str]:
    """Returns (bg_hex, fg_hex) for SoC verdict pill."""
    if verdict == "SIM":
        return ("#064e3b", "#34d399") if mode == "dark" else ("#d1fae5", "#047857")
    if verdict == "PROVÁVEL":
        return ("#0c4a6e", "#38bdf8") if mode == "dark" else ("#e0f2fe", "#0369a1")
    if verdict == "TALVEZ":
        return ("#451a03", "#fbbf24") if mode == "dark" else ("#fef3c7", "#b45309")
    return ("#1f2937", "#9ca3af") if mode == "dark" else ("#e5e7eb", "#4b5563")


# ---------------------------------------------------------------------------
# 1. Hero SVG: "Estação de Campo — Serra Catarinense & RF HUD" (880 x 284)
# ---------------------------------------------------------------------------


def render_hero_svg(
    mode: str,
    now_brt: datetime,
    weather: WeatherTelemetry,
    gh: GitHubTelemetry,
) -> str:
    t = THEMES[mode]
    sky = sky_palette(now_brt.hour, mode)
    v_bg, v_fg = verdict_colors(weather.verdict, mode)

    # Cloud opacity reacts subtly to real low-cloud / SoC conditions (still looks gorgeous even on clear days)
    cloud_back_op = round(0.28 + 0.34 * clamp(weather.low_cloud_pct / 100.0, 0.15, 1.0), 2)
    cloud_front_op = round(0.36 + 0.40 * clamp(max(weather.low_cloud_pct / 100.0, weather.peak_score), 0.20, 1.0), 2)

    # Stars (only visible at night/dawn/dusk — kept clear of top-left coordinates pill)
    stars_svg = ""
    if sky["stars"]:
        star_coords = [
            (268, 22, 1.4, 0.0), (312, 20, 1.6, 1.1), (362, 42, 1.1, 2.2), (402, 24, 1.3, 0.6),
            (456, 36, 1.2, 1.8), (470, 64, 1.0, 2.7), (52, 62, 1.1, 0.9), (112, 56, 1.3, 1.5),
            (168, 68, 1.0, 2.4), (225, 58, 1.2, 1.9), (336, 66, 1.0, 0.3), (284, 52, 0.9, 1.3),
        ]
        parts = []
        for x, y, r, delay in star_coords:
            parts.append(
                f'<circle cx="{x}" cy="{y}" r="{r}" fill="#ffffff" opacity="{sky["star_opacity"]}" '
                f'class="twinkle" style="animation-delay:{delay}s"/>'
            )
        stars_svg = "\n      ".join(parts)

    # Celestial disc (sun or crescent moon)
    if sky["celestial"] == "moon":
        celestial_svg = f"""
      <circle cx="426" cy="54" r="14" fill="{sky['sun_color']}" opacity="0.14"/>
      <path d="M431 44 A11 11 0 1 0 436 62 A8.5 8.5 0 1 1 431 44 Z" fill="{sky['sun_color']}" opacity="0.92"/>"""
    elif sky["celestial"] == "sun_high":
        celestial_svg = f"""
      <circle cx="422" cy="56" r="28" fill="{sky['sun_color']}" opacity="0.16"/>
      <circle cx="422" cy="56" r="15" fill="{sky['sun_color']}" opacity="0.34"/>
      <circle cx="422" cy="56" r="8" fill="{sky['sun_color']}" opacity="0.92"/>"""
    else:
        celestial_svg = f"""
      <circle cx="385" cy="136" r="56" fill="{sky['sun_color']}" opacity="0.18"/>
      <circle cx="385" cy="136" r="28" fill="{sky['sun_color']}" opacity="0.30"/>
      <circle cx="385" cy="136" r="13" fill="{sky['sun_color']}" opacity="0.88"/>"""

    # Build 24h SoC mini-sparkline path inside the weather module (x: 526..850, y: 109..129)
    spark = weather.sparkline_scores or [0.4, 0.5, 0.45, 0.4]
    sx0, sw, sy_base, sh = 526.0, 324.0, 129.0, 20.0
    pts = []
    n_pts = max(len(spark) - 1, 1)
    peak_idx = max(range(len(spark)), key=lambda i: spark[i])
    peak_px, peak_py = sx0, sy_base
    for i, sc in enumerate(spark):
        px = sx0 + (sw * i / n_pts)
        py = sy_base - clamp(sc, 0.0, 1.0) * sh
        pts.append(f"{px:.1f},{py:.1f}")
        if i == peak_idx:
            peak_px, peak_py = px, py
    spark_polyline = " ".join(pts)
    spark_area = f"{sx0:.1f},{sy_base:.1f} {spark_polyline} {sx0 + sw:.1f},{sy_base:.1f}"
    coords_pill_text = f"{MOUNTAIN['coords_label']} · {sky['phase']}"
    coords_pill_w = max(214, int(round(len(coords_pill_text) * 6.55 + 34)))

    open_suffix = f" · {gh.wuzapi_open_count} OPEN" if gh.wuzapi_open_count > 0 else " · ACTIVE"
    sync_ts = now_brt.strftime("%d %b · %H:%M BRT").upper()
    soc_pct = int(round(weather.peak_score * 100))

    # Araucaria (Pinheiro-do-Paraná) vector silhouettes on the left slope
    araucarias_svg = f"""
      <g fill="{sky['ridge_near']}" opacity="0.96">
        <!-- Araucaria 1 -->
        <rect x="44" y="180" width="2.4" height="36"/>
        <path d="M31 182 Q45 174 59 182 Q45 186 31 182 Z"/>
        <path d="M35 190 Q45 185 55 190 Q45 193 35 190 Z"/>
        <!-- Araucaria 2 -->
        <rect x="68" y="191" width="2" height="28"/>
        <path d="M58 193 Q69 187 80 193 Q69 196 58 193 Z"/>
        <!-- Araucaria 3 -->
        <rect x="104" y="198" width="1.8" height="24"/>
        <path d="M96 200 Q105 195 114 200 Q105 202 96 200 Z"/>
      </g>"""

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="880" height="284" viewBox="0 0 880 284" role="img" aria-label="Thiago Bauken — Field Station Serra &amp; RF HUD">
  <defs>
    <clipPath id="cardClip">
      <rect x="1" y="1" width="878" height="282" rx="15"/>
    </clipPath>
    <clipPath id="sceneClip">
      <rect x="1" y="1" width="496" height="282"/>
    </clipPath>
    <linearGradient id="skyGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{sky['sky_top']}"/>
      <stop offset="56%" stop-color="{sky['sky_mid']}"/>
      <stop offset="100%" stop-color="{sky['sky_bot']}"/>
    </linearGradient>
    <linearGradient id="scrimGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#070d16" stop-opacity="0"/>
      <stop offset="48%" stop-color="#070d16" stop-opacity="0.58"/>
      <stop offset="100%" stop-color="#070d16" stop-opacity="0.90"/>
    </linearGradient>
    <linearGradient id="sparkGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{t['accent_cyan']}" stop-opacity="0.30"/>
      <stop offset="100%" stop-color="{t['accent_cyan']}" stop-opacity="0.0"/>
    </linearGradient>
    <linearGradient id="rfGrad" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{t['accent_cyan']}" stop-opacity="0.15"/>
      <stop offset="35%" stop-color="{t['accent_emerald']}" stop-opacity="0.95"/>
      <stop offset="70%" stop-color="{t['accent_cyan']}" stop-opacity="0.95"/>
      <stop offset="100%" stop-color="{t['accent_cyan']}" stop-opacity="0.15"/>
    </linearGradient>
  </defs>

  <style><![CDATA[
    .sans {{ font-family: {FONT_SANS}; }}
    .mono {{ font-family: {FONT_MONO}; }}
    .drift-back {{ animation: driftBack 42s linear infinite; }}
    .drift-front {{ animation: driftFront 26s linear infinite; }}
    .rf-pulse {{ transform-box: fill-box; transform-origin: center; animation: rfPulse 3.2s ease-out infinite; }}
    .rf-pulse-2 {{ transform-box: fill-box; transform-origin: center; animation: rfPulse 3.2s ease-out 1.6s infinite; }}
    .beacon {{ animation: beaconBlink 2.2s ease-in-out infinite; }}
    .twinkle {{ animation: twinkleAnim 4.5s ease-in-out infinite; }}
    .rf-wave {{ stroke-dasharray: 22 10 8 10; animation: waveShift 3.6s linear infinite; }}
    @keyframes driftBack {{
      from {{ transform: translateX(0px); }}
      to {{ transform: translateX(-500px); }}
    }}
    @keyframes driftFront {{
      from {{ transform: translateX(-500px); }}
      to {{ transform: translateX(0px); }}
    }}
    @keyframes rfPulse {{
      0% {{ transform: scale(0.35); opacity: 0.9; }}
      100% {{ transform: scale(2.8); opacity: 0; }}
    }}
    @keyframes beaconBlink {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}
    @keyframes twinkleAnim {{
      0%, 100% {{ opacity: 0.85; }}
      50% {{ opacity: 0.25; }}
    }}
    @keyframes waveShift {{
      from {{ stroke-dashoffset: 0; }}
      to {{ stroke-dashoffset: -100; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      .drift-back, .drift-front, .rf-pulse, .rf-pulse-2, .beacon, .twinkle, .rf-wave {{ animation: none; }}
    }}
  ]]></style>

  <!-- Outer Card Frame -->
  <rect x="0.5" y="0.5" width="879" height="283" rx="16" fill="{t['panel']}" stroke="{t['border']}"/>

  <g clip-path="url(#cardClip)">
    <!-- LEFT CANVAS: LIVE SERRA CATARINENSE / MORRO DA IGREJA -->
    <g clip-path="url(#sceneClip)">
      <rect x="0" y="0" width="497" height="284" fill="url(#skyGrad)"/>

      <!-- Subtle celestial elements -->
      {stars_svg}
      {celestial_svg}

      <!-- Far Serra Geral ridgeline -->
      <path d="M0 164 L54 146 L118 154 L182 132 L252 142 L318 118 L392 130 L452 114 L498 124 L498 284 L0 284 Z"
            fill="{sky['ridge_far']}" opacity="0.88"/>

      <!-- Animated Sea of Clouds (Back Layer, seamless 500px loop) -->
      <g class="drift-back" opacity="{cloud_back_op}">
        <path d="M0 176 Q42 158 88 168 Q138 150 194 166 Q248 152 308 168 Q364 152 424 166 Q468 156 500 176
                 Q542 158 588 168 Q638 150 694 166 Q748 152 808 168 Q864 152 924 166 Q968 156 1000 176
                 L1000 245 L0 245 Z"
              fill="{sky['cloud_back']}"/>
      </g>

      <!-- Mid Peak: Morro da Igreja Plateau + Pedra Furada Silhouette -->
      <path fill-rule="evenodd"
            d="M0 202 L68 176 L146 184 L218 140 L272 126 L326 123 L354 132 L386 118 L434 128 L466 154 L498 160 L498 284 L0 284 Z
               M384 156 C384 140 409 140 409 156 C409 164 402 167 396 167 C390 167 384 164 384 156 Z"
            fill="{sky['ridge_mid']}"/>

      <!-- RF Repeater Mast on Morro da Igreja Summit + Pulsing Radio Wave -->
      <g>
        <line x1="296" y1="125" x2="296" y2="105" stroke="#93c5fd" stroke-width="1.4" opacity="0.85"/>
        <line x1="292" y1="112" x2="300" y2="112" stroke="#93c5fd" stroke-width="1.1" opacity="0.7"/>
        <circle cx="296" cy="104" r="2.2" fill="#38bdf8" class="beacon"/>
        <circle cx="296" cy="104" r="6" fill="none" stroke="#38bdf8" stroke-width="1.2" class="rf-pulse"/>
        <circle cx="296" cy="104" r="6" fill="none" stroke="#34d399" stroke-width="1.0" class="rf-pulse-2"/>
      </g>

      <!-- Animated Sea of Clouds (Front Layer, seamless 500px loop) -->
      <g class="drift-front" opacity="{cloud_front_op}">
        <path d="M0 202 Q36 184 78 194 Q124 176 178 192 Q232 178 286 194 Q344 178 402 194 Q454 182 500 202
                 Q536 184 578 194 Q624 176 678 192 Q732 178 786 194 Q844 178 902 194 Q954 182 1000 202
                 L1000 264 L0 264 Z"
              fill="{sky['cloud_front']}"/>
      </g>

      <!-- Foreground Basalt Slope + Araucaria Pines -->
      <path d="M0 210 L82 204 L162 222 L248 232 L352 226 L498 242 L498 284 L0 284 Z"
            fill="{sky['ridge_near']}"/>
      {araucarias_svg}

      <!-- Bottom readability scrim for crisp name/subtitle across Dawn/Day/Dusk/Night -->
      <rect x="0" y="176" width="497" height="108" fill="url(#scrimGrad)"/>

      <!-- Top-Left Field Station Coordinates Pill -->
      <rect x="16" y="15" width="{coords_pill_w}" height="24" rx="12" fill="#070d16" fill-opacity="0.58" stroke="#ffffff" stroke-opacity="0.16"/>
      <circle cx="30" cy="27" r="3.6" fill="#34d399" class="beacon"/>
      <text x="41" y="30.8" class="mono" font-size="10.2" font-weight="600" fill="#e6edf3" letter-spacing="0.4">{esc(coords_pill_text)}</text>

      <!-- Bottom-Left Name & Role -->
      <text x="20" y="241" class="sans" font-size="29" font-weight="800" fill="#ffffff" letter-spacing="-0.4">Thiago Bauken</text>
      <text x="21" y="263" class="mono" font-size="11.2" fill="#cbd5e1" letter-spacing="0.2">Systems · Multi-tenant SaaS · Go · TypeScript · Embedded RF</text>
    </g>

    <!-- Vertical Divider between Mountain Scene and Telemetry HUD -->
    <line x1="497" y1="0" x2="497" y2="284" stroke="{t['border']}" stroke-width="1"/>

    <!-- RIGHT PANEL: LIVE TELEMETRY HUD (x: 498..880) -->
    <rect x="498" y="0" width="382" height="284" fill="{t['panel']}"/>

    <!-- Subtle HUD Header Bar -->
    <text x="516" y="26" class="mono" font-size="10" font-weight="700" fill="{t['accent_cyan']}" letter-spacing="1.1">FIELD STATION // TELEMETRY</text>
    <text x="862" y="26" class="mono" font-size="9.5" fill="{t['text_muted']}" text-anchor="end">{esc(sync_ts)}</text>
    <line x1="516" y1="35" x2="862" y2="35" stroke="{t['border_soft']}" stroke-width="1"/>

    <!-- MODULE 1: MORRO DA IGREJA SEA OF CLOUDS (LIVE OPEN-METEO) -->
    <rect x="514" y="45" width="350" height="104" rx="10" fill="{t['panel_alt']}" stroke="{t['border_soft']}"/>
    <text x="526" y="64" class="mono" font-size="9.8" font-weight="700" fill="{t['text']}" letter-spacing="0.4">MORRO DA IGREJA · MAR DE NUVENS</text>
    <!-- Verdict Badge -->
    <rect x="758" y="51" width="96" height="19" rx="9.5" fill="{v_bg}"/>
    <text x="806" y="64" class="mono" font-size="9.5" font-weight="700" fill="{v_fg}" text-anchor="middle">{esc(weather.verdict)} {soc_pct}%</text>

    <!-- 4 Live Telemetry Readouts -->
    <text x="526" y="83" class="mono" font-size="8.6" fill="{t['text_muted']}">TEMP</text>
    <text x="526" y="99" class="mono" font-size="13.5" font-weight="700" fill="{t['text']}">{weather.temp_c:.1f}°C</text>

    <text x="612" y="83" class="mono" font-size="8.6" fill="{t['text_muted']}">HUMIDITY</text>
    <text x="612" y="99" class="mono" font-size="13.5" font-weight="700" fill="{t['text']}">{weather.rh_pct}%</text>

    <text x="698" y="83" class="mono" font-size="8.6" fill="{t['text_muted']}">LOW CLOUD</text>
    <text x="698" y="99" class="mono" font-size="13.5" font-weight="700" fill="{t['text']}">{weather.low_cloud_pct}%</text>

    <text x="786" y="83" class="mono" font-size="8.6" fill="{t['text_muted']}">WIND</text>
    <text x="786" y="99" class="mono" font-size="13.5" font-weight="700" fill="{t['text']}">{weather.wind_ms:.1f}m/s</text>

    <!-- 24h SoC Score Sparkline + Peak Marker -->
    <polygon points="{spark_area}" fill="url(#sparkGrad)"/>
    <polyline points="{spark_polyline}" fill="none" stroke="{t['accent_cyan']}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="{peak_px:.1f}" cy="{peak_py:.1f}" r="2.6" fill="{v_fg}"/>
    <text x="526" y="142" class="mono" font-size="8.5" fill="{t['text_muted']}">{esc(weather.window_label)}</text>
    <text x="852" y="142" class="mono" font-size="8.5" fill="{t['text_muted']}" text-anchor="end">{esc(f"SUN {weather.sunrise_brt} · " if weather.sunrise_brt else "")}{esc(weather.model)} · BASE ~{weather.cloud_base_m}m</text>

    <!-- MODULE 2: OPEN-SOURCE CONTRIBUTION COUNTER (asternic/wuzapi) -->
    <rect x="514" y="159" width="350" height="64" rx="10" fill="{t['panel_alt']}" stroke="{t['border_soft']}"/>
    <text x="526" y="177" class="mono" font-size="9.5" font-weight="700" fill="{t['text_muted']}" letter-spacing="0.5">OPEN SOURCE // asternic/wuzapi</text>
    <text x="852" y="177" class="mono" font-size="9.2" font-weight="600" fill="{t['accent_emerald']}" text-anchor="end">LIVE API{esc(open_suffix)}</text>

    <text x="526" y="209" class="sans" font-size="25" font-weight="800" fill="{t['accent_purple']}">{gh.wuzapi_merged_count}</text>
    <text x="564" y="201" class="sans" font-size="12" font-weight="700" fill="{t['text']}">Merged Pull Requests</text>
    <text x="564" y="215" class="mono" font-size="9.3" fill="{t['text_sub']}">Go · Security · Races · Postgres · Media</text>

    <!-- FOOTER: LIVE RF OSCILLOSCOPE TRACE -->
    <rect x="514" y="233" width="350" height="36" rx="8" fill="{t['panel_alt']}" stroke="{t['border_soft']}"/>
    <!-- Subtle oscilloscope graticule -->
    <line x1="522" y1="251" x2="736" y2="251" stroke="{t['grid_line']}" stroke-width="1"/>
    <line x1="575" y1="238" x2="575" y2="264" stroke="{t['grid_line']}" stroke-width="1"/>
    <line x1="629" y1="238" x2="629" y2="264" stroke="{t['grid_line']}" stroke-width="1"/>
    <line x1="683" y1="238" x2="683" y2="264" stroke="{t['grid_line']}" stroke-width="1"/>
    <!-- Animated RF Carrier Trace -->
    <path d="M522 251 L544 251 L550 245 L556 257 L562 241 L568 261 L574 251 L596 251 L602 246 L608 256 L614 239 L620 263 L626 244 L632 258 L638 251 L664 251 L670 245 L676 257 L682 242 L688 260 L694 251 L736 251"
          fill="none" stroke="{t['accent_cyan']}" stroke-width="1.2" opacity="0.28"/>
    <path d="M522 251 L544 251 L550 245 L556 257 L562 241 L568 261 L574 251 L596 251 L602 246 L608 256 L614 239 L620 263 L626 244 L632 258 L638 251 L664 251 L670 245 L676 257 L682 242 L688 260 L694 251 L736 251"
          fill="none" stroke="url(#rfGrad)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="rf-wave"/>
    <circle cx="752" cy="251" r="3" fill="{t['accent_emerald']}" class="beacon"/>
    <text x="761" y="254.5" class="mono" font-size="9.4" font-weight="600" fill="{t['text_sub']}">433.92 MHz · OK</text>
  </g>
</svg>
"""


# ---------------------------------------------------------------------------
# 2. Clickable Project Cards (432 x 146 each, Dark & Light)
# ---------------------------------------------------------------------------


def render_project_card_svg(
    mode: str,
    accent: str,
    badge: str,
    title: str,
    line1: str,
    line2: str,
    chips: list[str],
    icon_svg: str,
    right_metric: str = "",
) -> str:
    t = THEMES[mode]
    accent_color = t[accent]

    # Render bottom chips with clean computed widths
    chip_svgs = []
    cx = 18
    for chip in chips:
        cw = max(44, len(chip) * 6.8 + 16)
        chip_svgs.append(
            f'<rect x="{cx:.0f}" y="110" width="{cw:.0f}" height="20" rx="6" fill="{t["chip_bg"]}" stroke="{t["chip_border"]}"/>'
            f'<text x="{cx + cw / 2:.1f}" y="123.5" class="mono" font-size="9.5" font-weight="600" fill="{t["text_sub"]}" text-anchor="middle">{esc(chip)}</text>'
        )
        cx += cw + 7

    metric_svg = ""
    if right_metric:
        metric_svg = f'<text x="414" y="123.5" class="mono" font-size="9.5" font-weight="700" fill="{accent_color}" text-anchor="end">{esc(right_metric)}</text>'

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="432" height="146" viewBox="0 0 432 146" role="img" aria-label="{esc(title)}">
  <style><![CDATA[
    .sans {{ font-family: {FONT_SANS}; }}
    .mono {{ font-family: {FONT_MONO}; }}
  ]]></style>

  <!-- Card Shell -->
  <rect x="0.5" y="0.5" width="431" height="145" rx="13" fill="{t['panel']}" stroke="{t['border']}"/>
  <!-- Top Accent Hairline -->
  <rect x="18" y="1" width="76" height="2.6" rx="1.3" fill="{accent_color}"/>

  <!-- Category Badge -->
  <text x="18" y="25" class="mono" font-size="9.2" font-weight="700" fill="{accent_color}" letter-spacing="0.8">{esc(badge)}</text>

  <!-- Top-Right Vector Micro-Icon -->
  <g transform="translate(384, 14)" stroke="{accent_color}" fill="none" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" opacity="0.9">
    {icon_svg}
  </g>

  <!-- Project Title -->
  <text x="18" y="51" class="sans" font-size="16.5" font-weight="800" fill="{t['text']}" letter-spacing="-0.2">{esc(title)}</text>

  <!-- 2-Line Description -->
  <text x="18" y="74" class="sans" font-size="11.8" fill="{t['text_sub']}">{esc(line1)}</text>
  <text x="18" y="92" class="sans" font-size="11.8" fill="{t['text_sub']}">{esc(line2)}</text>

  <!-- Tech Chips & Right Metric -->
  {"".join(chip_svgs)}
  {metric_svg}
</svg>
"""


def render_all_project_cards(
    mode: str,
    weather: WeatherTelemetry,
    top_peak: TopPeakTelemetry,
    gh: GitHubTelemetry,
) -> dict[str, str]:
    icon_protocol = """
      <circle cx="8" cy="14" r="3"/>
      <circle cx="22" cy="7" r="3"/>
      <circle cx="22" cy="21" r="3"/>
      <line x1="10.8" y1="12.6" x2="19.2" y2="8.4"/>
      <line x1="10.8" y1="15.4" x2="19.2" y2="19.6"/>"""

    icon_mountain = """
      <path d="M2 22 L11 8 L17 16 L21 11 L28 22 Z"/>
      <path d="M4 25 Q10 22 15 24 Q21 21 27 25"/>"""

    icon_esp32 = """
      <rect x="8" y="8" width="14" height="14" rx="2"/>
      <line x1="12" y1="4" x2="12" y2="8"/><line x1="18" y1="4" x2="18" y2="8"/>
      <line x1="12" y1="22" x2="12" y2="26"/><line x1="18" y1="22" x2="18" y2="26"/>
      <line x1="4" y1="12" x2="8" y2="12"/><line x1="4" y1="18" x2="8" y2="18"/>
      <line x1="22" y1="12" x2="26" y2="12"/><line x1="22" y1="18" x2="26" y2="18"/>"""

    icon_rf = f"""
      <circle cx="15" cy="16" r="2.2" fill="{THEMES[mode]['accent_amber']}" stroke="none"/>
      <path d="M10.5 20.5 A6.5 6.5 0 0 1 10.5 11.5"/>
      <path d="M19.5 11.5 A6.5 6.5 0 0 1 19.5 20.5"/>
      <path d="M6.8 24 A11.5 11.5 0 0 1 6.8 8"/>
      <path d="M23.2 8 A11.5 11.5 0 0 1 23.2 24"/>"""

    flipper_stars = gh.repo_stars.get("FlipperZero-AIO-3in1-V1.4-Updated", 1)
    star_label = f"★ {flipper_stars}" if flipper_stars > 0 else "RF BUNDLE"

    return {
        f"card-wuzapi-{mode}.svg": render_project_card_svg(
            mode=mode,
            accent="accent_purple",
            badge=f"OPEN SOURCE · {gh.wuzapi_merged_count} MERGED PRs",
            title="asternic/wuzapi",
            line1="Multi-device WhatsApp REST & JSON-RPC API in Go.",
            line2="Hardening Postgres, FFmpeg, races, privacy & multi-tenant safety.",
            chips=["Go", "PostgreSQL", "Security", "Concurrency"],
            icon_svg=icon_protocol,
            right_metric="VIEW PRs →",
        ),
        f"card-mardenuvens-{mode}.svg": render_project_card_svg(
            mode=mode,
            accent="accent_cyan",
            badge=truncate(
                f"LIVE · {top_peak.name.upper()} ({top_peak.state}) {int(round(top_peak.peak_score * 100))}%"
                + (f" · {top_peak.peak_hour} BRT" if top_peak.peak_hour else ""),
                44,
            ),
            title="mardenuvens (Céu de Nuvens)",
            line1="Live sea-of-clouds engine across 154+ Brazilian peaks + open",
            line2="city search via Open-Meteo ECMWF vertical profile & inversion.",
            chips=["TypeScript", "React", "Open-Meteo", "Pages"],
            icon_svg=icon_mountain,
            right_metric="LIVE APP →",
        ),
        f"card-petfeeder-{mode}.svg": render_project_card_svg(
            mode=mode,
            accent="accent_emerald",
            badge="EMBEDDED IOT · ESP32 + MULTI-TENANT SAAS",
            title="petfeeder",
            line1="Automatic IoT pet feeder — ESP32 C++ motor turn calibration,",
            line2="anti-jam reverse, HC-SR04 tank telemetry & SaaS dashboard.",
            chips=["C++", "ESP32", "IoT", "Full-Stack"],
            icon_svg=icon_esp32,
            right_metric="OPEN REPO →",
        ),
        f"card-flipper-{mode}.svg": render_project_card_svg(
            mode=mode,
            accent="accent_amber",
            badge="HARDWARE · SUB-GHZ & 2.4GHZ RF",
            title="FlipperZero-AIO-3in1-V1.4",
            line1="ESP32-S2 Marauder + CC1101 + NRF24 firmware bundle,",
            line2="1-click Python flasher, SD sync scripts & hardware fix guide.",
            chips=["Python", "ESP32-S2", "CC1101", "NRF24"],
            icon_svg=icon_rf,
            right_metric=star_label,
        ),
    }


# ---------------------------------------------------------------------------
# 3. Live Open-Source PR Ledger + Engineering Stack HUD (880 x 212)
# ---------------------------------------------------------------------------


def render_telemetry_svg(mode: str, gh: GitHubTelemetry) -> str:
    t = THEMES[mode]

    # Left column: Recent Merged PRs in asternic/wuzapi
    pr_rows = []
    y0 = 66
    for idx, pr in enumerate(gh.recent_merged_prs[:5]):
        ry = y0 + idx * 30
        row_bg = f'<rect x="16" y="{ry - 16}" width="510" height="25" rx="6" fill="{t["panel_alt"]}"/>' if idx % 2 == 0 else ""
        pr_rows.append(
            f"""{row_bg}
    <circle cx="28" cy="{ry - 3.5}" r="3.4" fill="{t['accent_purple']}"/>
    <text x="39" y="{ry}" class="mono" font-size="10.2" font-weight="700" fill="{t['accent_purple']}">{esc(pr['number'])}</text>
    <text x="80" y="{ry}" class="mono" font-size="10.2" fill="{t['text']}">{esc(truncate(pr['title'], 53))}</text>
    <text x="518" y="{ry}" class="mono" font-size="9.5" fill="{t['text_muted']}" text-anchor="end">{esc(pr['date'])}</text>"""
        )

    # Right column: Core Engineering Domains Matrix
    domains = [
        ("SYSTEMS", "Go · Concurrency · REST / JSON-RPC", t["accent_cyan"], 0.94),
        ("WEB / SAAS", "TypeScript · React · Node · Fastify", t["accent_emerald"], 0.96),
        ("DATA", "PostgreSQL · SQLite · Drizzle · Redis", t["accent_purple"], 0.90),
        ("EMBEDDED", "ESP32 (C++) · Sub-GHz · NRF24 · IoT", t["accent_amber"], 0.86),
        ("AUTOMATION", "Python · Docker · Linux · CI / Actions", t["accent_rose"], 0.92),
    ]
    domain_svgs = []
    dy0 = 58
    for idx, (label, detail, color, pct) in enumerate(domains):
        dy = dy0 + idx * 30
        bar_w = 90
        fill_w = round(bar_w * pct, 1)
        domain_svgs.append(
            f"""<text x="556" y="{dy}" class="mono" font-size="9.2" font-weight="700" fill="{color}" letter-spacing="0.5">{label}</text>
    <rect x="772" y="{dy - 2}" width="{bar_w}" height="5" rx="2.5" fill="{t['bar_track']}"/>
    <rect x="772" y="{dy - 2}" width="{fill_w}" height="5" rx="2.5" fill="{color}"/>
    <text x="556" y="{dy + 13}" class="sans" font-size="10.8" fill="{t['text_sub']}">{esc(detail)}</text>"""
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="880" height="218" viewBox="0 0 880 218" role="img" aria-label="Open Source PR Ledger &amp; Engineering Stack">
  <style><![CDATA[
    .sans {{ font-family: {FONT_SANS}; }}
    .mono {{ font-family: {FONT_MONO}; }}
  ]]></style>

  <!-- Outer Shell -->
  <rect x="0.5" y="0.5" width="879" height="217" rx="14" fill="{t['panel']}" stroke="{t['border']}"/>

  <!-- Left Header: Live Merged PR Ledger -->
  <text x="18" y="27" class="mono" font-size="10" font-weight="700" fill="{t['accent_purple']}" letter-spacing="0.9">OPEN-SOURCE DISPATCH // asternic/wuzapi</text>
  <text x="524" y="27" class="mono" font-size="9.8" font-weight="700" fill="{t['accent_emerald']}" text-anchor="end">{gh.wuzapi_merged_count} MERGED</text>
  <line x1="18" y1="37" x2="526" y2="37" stroke="{t['border_soft']}" stroke-width="1"/>

  {"".join(pr_rows)}

  <!-- Center Divider -->
  <line x1="540" y1="16" x2="540" y2="202" stroke="{t['border']}" stroke-width="1"/>

  <!-- Right Header: Engineering Stack -->
  <text x="556" y="27" class="mono" font-size="10" font-weight="700" fill="{t['accent_cyan']}" letter-spacing="0.9">STACK // PRODUCTION &amp; HARDWARE</text>
  <line x1="556" y1="37" x2="862" y2="37" stroke="{t['border_soft']}" stroke-width="1"/>

  {"".join(domain_svgs)}
</svg>
"""


# ---------------------------------------------------------------------------
# Main CLI
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate ThiagoBauken dynamic GitHub profile SVGs.")
    parser.add_argument("--out", default="dist", help="Output directory for generated SVGs (default: dist)")
    parser.add_argument("--hour-override", type=int, default=None, help="Optional BRT hour (0-23) to preview a sky phase")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    now_brt = datetime.now(BRT)
    if args.hour_override is not None:
        now_brt = now_brt.replace(hour=args.hour_override % 24)

    token = resolve_github_token()
    weather = fetch_morro_da_igreja_weather(now_brt)
    top_peak = fetch_brazil_top_peak(now_brt, weather)
    gh = fetch_github_telemetry(token)

    print(
        f"[info] Morro da Igreja ({weather.model}): {weather.temp_c}°C, RH {weather.rh_pct}%, "
        f"LowCloud {weather.low_cloud_pct}%, Wind {weather.wind_ms}m/s -> {weather.verdict} ({int(weather.peak_score*100)}%)"
    )
    print(
        f"[info] Top BR peak (next 24h): {top_peak.name} ({top_peak.state}) -> {top_peak.verdict} ({int(round(top_peak.peak_score*100))}%)"
    )
    print(f"[info] GitHub ({UPSTREAM_REPO}): {gh.wuzapi_merged_count} merged PRs, {gh.wuzapi_open_count} open")

    written: list[Path] = []
    for mode in ("dark", "light"):
        files: dict[str, str] = {
            f"hero-{mode}.svg": render_hero_svg(mode, now_brt, weather, gh),
            f"telemetry-{mode}.svg": render_telemetry_svg(mode, gh),
        }
        files.update(render_all_project_cards(mode, weather, top_peak, gh))

        for name, content in files.items():
            path = out_dir / name
            path.write_text(content, encoding="utf-8")
            written.append(path)

    # Validate every SVG is strictly well-formed XML
    import xml.etree.ElementTree as ET

    for path in written:
        ET.parse(path)

    print(f"[ok] Generated and validated {len(written)} SVGs in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
