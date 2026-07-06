"""
data/slovenia/s2_temporal.py
============================
Configurable selection + multi-band read for the v4 temporal Sentinel-2 stack (deterministic).
Reads bands as raw uint16 DN (reflectance = DN / REFLECTANCE_SCALE) + SCL; resamples 20 m assets to
the same 10 m grid (bilinear for reflectance, NEAREST for SCL). Used by enrich_temporal.py.

Selection (all within the cell's CAS cycle YEAR, restricted to the cell's MGRS granule — seam-safe):
  • burst    — frames nearest the reference date (change #7 ranking: min-valid filter → |days| → clarity)
  • seasonal — one real MEDOID per season (change #8: real obs, reduced normalised feature set)

NO pixel averaging is ever done (medoid is a real observation). Selection is reproducible: identical
inputs → identical scene ids/dates (deterministic tie-breaks, no randomness).
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

# GDAL /vsicurl tuning — reads go through a high-latency proxy; without these each COG open does extra
# directory/sidecar probes. Set before rasterio touches any dataset. (~40% faster open + fewer requests.)
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
os.environ.setdefault("GDAL_HTTP_MULTIPLEX", "YES")
os.environ.setdefault("GDAL_HTTP_VERSION", "2")
os.environ.setdefault("VSI_CACHE", "TRUE")
# CRITICAL: fail-fast on proxy drops. Without a request timeout a stalled /vsicurl read waits FOREVER
# (a proxy outage once hung the full-scale run for hours). Bounded timeout + retries → a dropped read
# raises (frame dropped / cell retried on the next resumable run) instead of hanging.
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "30")          # whole-request timeout (s)
os.environ.setdefault("GDAL_HTTP_CONNECTTIMEOUT", "15")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "4")
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")

import numpy as np
import rasterio
from rasterio.windows import from_bounds

from data.slovenia.build_pair import STAC, _reproject_bbox
from data.slovenia.temporal_config import (TemporalConfig, S2_ASSET_KEY, classify_scl)

log = logging.getLogger("s2_temporal")
_ASSET_WORKERS = 5          # concurrent per-asset reads within one frame (nested under frame pool)


# ── STAC search (metadata) ───────────────────────────────────────────────────
def _search(bbox_read, tile, win, cloud_lt, max_items=120):
    from pystac_client import Client
    b4326 = _reproject_bbox(bbox_read, "EPSG:4326")
    items = list(Client.open(STAC).search(
        collections=["sentinel-2-l2a"], bbox=list(b4326), datetime=win,
        query={"eo:cloud_cover": {"lt": cloud_lt}}, max_items=max_items).items())
    return [it for it in items if tile and f"_{tile}_" in it.id]


def _dt(it):
    s = it.properties["datetime"]
    return date.fromisoformat(s[:10])


# ── band read (raw uint16 DN + SCL on the shared 10 m read grid) ─────────────
def _read_asset(href, bbox_read, s2_px, nearest=False):
    rs = rasterio.enums.Resampling.nearest if nearest else rasterio.enums.Resampling.bilinear
    with rasterio.open(href) as ds:
        w = from_bounds(*_reproject_bbox(bbox_read, ds.crs), ds.transform)
        return ds.read(1, window=w, out_shape=(s2_px, s2_px), resampling=rs).astype(np.float32)


def read_s2_frame(item, bbox_read, s2_px, cfg: TemporalConfig):
    """Read active bands (uint16 DN) + SCL (uint8) over bbox_read → dict (assets read CONCURRENTLY).
    Returns {bands: {B: [s2,s2] uint16}, scl: [s2,s2] uint8, scene_id, datetime(date), cloud_pct}."""
    jobs = []  # (name, href, nearest)
    for b in cfg.bands:
        key = S2_ASSET_KEY[b]
        if key not in item.assets:
            raise KeyError(f"{item.id} missing asset {key} for band {b}")
        jobs.append((b, item.assets[key].href, False))
    jobs.append(("SCL", item.assets[S2_ASSET_KEY["SCL"]].href, True))
    with ThreadPoolExecutor(max_workers=_ASSET_WORKERS) as ex:
        arrs = list(ex.map(lambda j: _read_asset(j[1], bbox_read, s2_px, j[2]), jobs))
    out_bands, scl = {}, None
    for (name, _h, _n), arr in zip(jobs, arrs):
        if name == "SCL":
            scl = np.clip(arr, 0, 255).astype(np.uint8)
        else:
            out_bands[name] = np.clip(arr, 0, 65535).astype(np.uint16)
    return {"bands": out_bands, "scl": scl, "scene_id": item.id,
            "datetime": _dt(item), "cloud_pct": float(item.properties.get("eo:cloud_cover", 99.0))}


def _refl(frame, b, cfg):
    return frame["bands"][b].astype(np.float32) / cfg.reflectance_scale


def medoid_features(frame, cfg):
    """Reduced normalised feature stack for medoid distance (change #8): B04,B08,NDVI,NDWI."""
    feats = []
    eps = 1e-6
    for f in cfg.medoid_features:
        if f == "NDVI":
            r, n = _refl(frame, "B04", cfg), _refl(frame, "B08", cfg)
            feats.append((n - r) / (n + r + eps))
        elif f == "NDWI":
            g, n = _refl(frame, "B03", cfg), _refl(frame, "B08", cfg)
            feats.append((g - n) / (g + n + eps))
        else:
            feats.append(_refl(frame, f, cfg))
    return np.stack(feats)        # [F,s2,s2], roughly normalised to ~[-1,1]/[0,1]


# ── selection ────────────────────────────────────────────────────────────────
def _read_and_score(items, bbox_read, s2_px, cfg, min_valid):
    """Read frames (concurrently — latency-bound COG reads), attach SCL stats, drop below min clear
    fraction. Returns list of (frame, stats)."""
    from concurrent.futures import ThreadPoolExecutor

    def _one(it):
        try:
            fr = read_s2_frame(it, bbox_read, s2_px, cfg)
        except Exception as e:
            log.warning("    read failed %s: %s", it.id, repr(e)[:120]); return None
        return fr, classify_scl(fr["scl"], cfg)

    kept = []
    with ThreadPoolExecutor(max_workers=cfg.read_workers) as ex:
        for res in ex.map(_one, items):
            if res and res[1]["clear_frac"] >= min_valid:
                kept.append(res)
    return kept


def select_burst(bbox_read, s2_px, tile, ref_date: date, cfg: TemporalConfig, exclude_dates=None):
    """Frames nearest ref_date in the same granule. Window ±burst_window_days → expand to ±expand if
    fewer than burst_n clear candidates. Ranking (change #7): min-valid filter, then |days_from_ref|,
    then clear_frac desc, then cloud asc, then scene_id."""
    exclude_dates = set(exclude_dates or [])
    for half in (cfg.burst_window_days, cfg.burst_expand_days):
        win = f"{(ref_date - timedelta(days=half)).isoformat()}/{(ref_date + timedelta(days=half)).isoformat()}"
        items = _search(bbox_read, tile, win, cfg.repick_cloud_lt)
        items = [it for it in items if _dt(it) not in exclude_dates]
        # cap reads to the nearest-by-date candidates
        items = sorted(items, key=lambda it: (abs((_dt(it) - ref_date).days), it.properties.get("eo:cloud_cover", 99), it.id))
        items = items[:cfg.burst_max_candidates]
        scored = _read_and_score(items, bbox_read, s2_px, cfg, cfg.burst_min_valid_frac)
        if len(scored) >= cfg.burst_n:
            break
    scored.sort(key=lambda fs: (abs((fs[0]["datetime"] - ref_date).days), -fs[1]["clear_frac"],
                                fs[0]["cloud_pct"], fs[0]["scene_id"]))
    out = []
    for fr, st in scored[:cfg.burst_n]:
        days = (fr["datetime"] - ref_date).days
        out.append({**fr, "stats": st, "selection_score": (1.0 / (1.0 + abs(days))) * st["clear_frac"]})
    return out


def select_seasonal_medoids(bbox_read, s2_px, tile, cas_year: int, cfg: TemporalConfig, seasons):
    """One real medoid per season within cas_year. Medoid = real frame minimising mean L1 distance to
    the per-pixel median of the season's clear stack over valid pixels (deterministic tie-break)."""
    picks = {}
    for role, sname, (m0, m1) in seasons:
        last_day = 30 if m1 in (4, 6, 9, 11) else (28 if m1 == 2 else 31)
        win = f"{cas_year:04d}-{m0:02d}-01/{cas_year:04d}-{m1:02d}-{last_day:02d}"
        items = _search(bbox_read, tile, win, cfg.repick_cloud_lt)
        items = sorted(items, key=lambda it: (it.properties.get("eo:cloud_cover", 99), it.id))[:cfg.seasonal_max_candidates]
        scored = _read_and_score(items, bbox_read, s2_px, cfg, cfg.seasonal_min_valid_frac)
        if not scored:
            picks[role] = None
            continue
        feats = [medoid_features(fr, cfg) for fr, _ in scored]
        valids = [st["valid"] for _, st in scored]
        common = np.logical_and.reduce(valids) if len(valids) > 1 else valids[0]
        if common.sum() < 0.1 * common.size:        # too little overlap → use per-frame valid
            common = None
        med = np.median(np.stack(feats), axis=0)     # per-pixel median feature (for distance only)
        best_i, best_d = 0, np.inf
        for i, (fr, st) in enumerate(scored):
            mask = (common if common is not None else st["valid"])
            d = float(np.abs(feats[i] - med)[:, mask].mean()) if mask.any() else np.inf
            # deterministic tie-break: distance, then date, then scene_id
            key = (round(d, 6), fr["datetime"].toordinal(), fr["scene_id"])
            if key < (round(best_d, 6), scored[best_i][0]["datetime"].toordinal(), scored[best_i][0]["scene_id"]):
                best_i, best_d = i, d
        fr, st = scored[best_i]
        picks[role] = {**fr, "stats": st, "selection_score": -float(best_d)}
    return picks
