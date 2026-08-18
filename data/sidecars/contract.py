"""Shared contract for sidecar builds over the frozen sd35_v1 export.

Two halves:

1. Crop derivation helpers (``load_crops``, ``wgs84_bbox``, ``to_dualstack``)
   — per-crop facts every sidecar stage shares.

2. The sidecar ``index.parquet`` contract (spec v4 §1/§13/§15): every sidecar
   publishes ``<SIDECAR_ROOT>/<name>/index.parquet`` whose first six columns
   are ``INDEX_REQUIRED_COLUMNS``, with ``status`` drawn from ``STATUSES``,
   a ``reason`` for every terminal rejected/missing row, a payload
   ``checksum`` for every usable row, and one ``build_config_hash`` per
   build. ``census`` proves every HR crop_id has an explicit status in every
   index. Extra payload columns after the required six are allowed.

The export is read-only ground truth; nothing here mutates it.

Census CLI (run on the login node):

    python -m data.sidecars.contract dem_v1/index.parquet screen_v1/index.parquet
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path

import pandas as pd
from pyproj import Transformer

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
EXPORT_ROOT = VEGA_DATA / "sd35_v1"
SIDECAR_ROOT = VEGA_DATA / "sidecars"

_S3_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"
_S3_DUALSTACK = "sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com"

# ---------------------------------------------------------------------------
# index.parquet contract

STATUSES = ("usable", "rejected", "missing", "joined")
#: rejected/missing are terminal states and must carry a reason code.
REASON_REQUIRED = frozenset({"rejected", "missing"})
INDEX_REQUIRED_COLUMNS = ["crop_id", "status", "reason", "version",
                          "checksum", "build_config_hash"]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj) -> str:
    """Key-sorted, compact JSON — the hashable form of a build config."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def build_config_hash(config: dict) -> str:
    return sha256_bytes(canonical_json(config).encode())


def validate_index(df: pd.DataFrame) -> pd.DataFrame:
    """Validate an index frame against the contract; return it unchanged."""
    missing_cols = [c for c in INDEX_REQUIRED_COLUMNS if c not in df.columns]
    if missing_cols:
        raise ValueError(f"index missing required columns: {missing_cols}")
    bad_status = sorted(set(df.status) - set(STATUSES))
    if bad_status:
        raise ValueError(f"invalid status values: {bad_status}")
    dupes = df.crop_id[df.crop_id.duplicated()]
    if len(dupes):
        raise ValueError(f"duplicate crop_ids: {sorted(set(dupes))[:5]}")
    terminal = df[df.status.isin(REASON_REQUIRED)]
    if (terminal.reason.fillna("") == "").any():
        n = int((terminal.reason.fillna("") == "").sum())
        raise ValueError(f"{n} rejected/missing rows lack a reason code")
    usable = df[df.status == "usable"]
    if (usable.checksum.fillna("") == "").any():
        n = int((usable.checksum.fillna("") == "").sum())
        raise ValueError(f"{n} usable rows lack a payload checksum")
    return df


def write_index(df: pd.DataFrame, path: Path) -> Path:
    """Validate and write an index, required columns first."""
    validate_index(df)
    extras = [c for c in df.columns if c not in INDEX_REQUIRED_COLUMNS]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df[INDEX_REQUIRED_COLUMNS + extras].to_parquet(path, index=False)
    return path


def read_index(path: Path) -> pd.DataFrame:
    return validate_index(pd.read_parquet(path))


def census(crop_ids, indexes: dict[str, pd.DataFrame],
           sample_size: int = 10) -> dict:
    """Account for every HR crop_id in every sidecar index (spec §15).

    Returns per-sidecar status counts plus the crops an index fails to
    account for (unaccounted) and rows for crops outside the HR corpus
    (extraneous). ``all_accounted`` is the census gate.
    """
    corpus = set(crop_ids)
    report: dict = {"n_crops": len(corpus), "sidecars": {}}
    ok = True
    for name, df in indexes.items():
        ids = set(df.crop_id)
        unaccounted = sorted(corpus - ids)
        extraneous = sorted(ids - corpus)
        entry = {
            "n_rows": int(len(df)),
            "status_counts": df.status.value_counts().to_dict(),
            "n_unaccounted": len(unaccounted),
            "unaccounted_sample": unaccounted[:sample_size],
            "n_extraneous": len(extraneous),
            "extraneous_sample": extraneous[:sample_size],
            "all_accounted": not unaccounted and not extraneous,
        }
        ok = ok and entry["all_accounted"]
        report["sidecars"][name] = entry
    report["all_accounted"] = ok
    return report


# ---------------------------------------------------------------------------
# crop derivation helpers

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


# ---------------------------------------------------------------------------
# census CLI

def _main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Census: explicit status for every crop in every index.")
    ap.add_argument("indexes", nargs="+",
                    help="index.parquet paths (or paths relative to "
                         f"{SIDECAR_ROOT})")
    ap.add_argument("--metadata", type=Path,
                    default=EXPORT_ROOT / "metadata.parquet")
    ap.add_argument("--out", type=Path, default=None,
                    help="also write the JSON report here")
    args = ap.parse_args(argv)

    crop_ids = pd.read_parquet(args.metadata, columns=["crop_id"]).crop_id
    indexes = {}
    for spec in args.indexes:
        p = Path(spec)
        if not p.exists():
            p = SIDECAR_ROOT / spec
        name = p.parent.name if p.name == "index.parquet" else p.stem
        indexes[name] = read_index(p)
    report = census(crop_ids, indexes)
    report["metadata"] = str(args.metadata)
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    return 0 if report["all_accounted"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
