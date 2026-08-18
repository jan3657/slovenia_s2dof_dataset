"""Shared contract for sidecar builds over the sd35_v1 export.

The export is read-only ground truth; this module only derives per-crop
facts the sidecar stages share (reference date, hemisphere, built-up
fraction, WGS84 footprint, dualstack COG host).
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pandas as pd
from pyproj import Transformer

EXPORT_ROOT = Path("/ceph/hpc/data/s26t09-02-users/exports/sd35_v1")
SIDECAR_ROOT = Path("/ceph/hpc/data/s26t09-02-users/corpus/sidecars_v1")

_S3_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"
_S3_DUALSTACK = "sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com"

# Undated crops (acquired_start/acquired_end missing — a valid, documented
# state, not a data error) anchor on a recent, dense-S2 mid-2023 reference
# instead of being dropped. ref_date_is_fallback flags rows that used this.
_FALLBACK_REF_DATE = datetime.date(2023, 7, 2)


def _midpoint(start: str, end: str) -> datetime.date:
    a = datetime.date.fromisoformat(start)
    b = datetime.date.fromisoformat(end)
    return a + (b - a) / 2


def load_crops(parquet_path: Path | None = None) -> pd.DataFrame:
    df = pd.read_parquet(parquet_path or EXPORT_ROOT / "metadata.parquet")
    ref_dates = []
    is_fallback = []
    for s, e in zip(df.acquired_start, df.acquired_end):
        if pd.isna(s) or pd.isna(e):
            ref_dates.append(_FALLBACK_REF_DATE)
            is_fallback.append(True)
        else:
            ref_dates.append(_midpoint(s, e))
            is_fallback.append(False)
    df["ref_date"] = ref_dates
    df["ref_date_is_fallback"] = is_fallback
    df["hemisphere"] = ["S" if lat < 0 else "N" for lat in df.lat]
    df["builtup_frac"] = [json.loads(c).get("built_up", 0.0)
                          for c in df.cover_proportions]
    return df


def wgs84_bbox(row) -> tuple[float, float, float, float]:
    tr = Transformer.from_crs(row.crs, "EPSG:4326", always_xy=True)
    xs = [row.bbox_west, row.bbox_east, row.bbox_west, row.bbox_east]
    ys = [row.bbox_south, row.bbox_south, row.bbox_north, row.bbox_north]
    lons, lats = tr.transform(xs, ys)
    return min(lons), min(lats), max(lons), max(lats)


def to_dualstack(href: str) -> str:
    return href.replace(_S3_HOST, _S3_DUALSTACK)
