# Sidecars V1 — Phase 0 Census Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the shared sidecar contract module and run the complete Phase 0 census (OSM snapshot set, S2 availability prediction, direct-IPv6 soak, storage preflight) producing a go/no-go `PHASE0_REPORT.json` that gates the Phase 1/2 bulk builds.

**Architecture:** A small `data/sidecars/` package holds pure, testable logic (crop contract, quota preflight, region assignment, census statistics); thin `scripts/sidecar_*.py` CLIs do the network I/O. All artifacts land under `~/corpus/sidecars_v1/`. Nothing touches the HR export.

**Tech Stack:** Python (venv `satellite_upscaling`: pandas, pyarrow, shapely, pyproj, pystac_client, requests), pytest 9. STAC searches go through the IJS proxy (env vars already set); S3 COG reads go direct IPv6 to the dualstack endpoint with proxies disabled.

**Spec:** `docs/SIDECARS_V1_SPEC.md` (frozen, commit b0137f0) + `docs/SIDECARS_V1_AGENT_GOAL.md` (Phase 0 definition).

## Global Constraints

- Export is READ-ONLY: `/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1` — never write/rename there.
- All sidecar outputs under `/ceph/grid/home/jd3099/corpus/sidecars_v1/`.
- Quota preflight before bulk work: free = `ceph.quota.max_bytes − ceph.dir.rbytes` on `/ceph/grid/home/jd3099` (NEVER `df`); Phase 0 gate ≥ 250 GB, hard abort < 100 GB.
- COG data plane host: `sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com`, proxies explicitly disabled per request. STAC (`earth-search.aws.element84.com/v1`) uses the proxy from env.
- Every network call has an explicit timeout. No unbounded hangs.
- OSM: Geofabrik only, dated snapshot set, sha256 recorded. Overpass prohibited.
- Run everything with `source scripts/_env.sh` first. Tests: `python -m pytest tests/sidecars -v`.
- `metadata.parquet` facts (verified 2026-08-17): `bbox_*` are native-CRS metres (1024 m extent); `lon`/`lat` are WGS84 centres; `acquired_start/end` are ISO `YYYY-MM-DD` strings; `cover_proportions` is a JSON string whose built-up key is `built_up` (absent ⇒ 0.0); 64,626 rows.

---

### Task 1: Crop contract module

**Files:**
- Create: `data/sidecars/__init__.py` (empty)
- Create: `data/sidecars/contract.py`
- Create: `tests/sidecars/__init__.py` (empty)
- Test: `tests/sidecars/test_contract.py`

**Interfaces:**
- Produces: `EXPORT_ROOT: Path`, `SIDECAR_ROOT: Path`,
  `load_crops(parquet_path: Path | None = None) -> pd.DataFrame` (all metadata columns plus `ref_date: datetime.date`, `hemisphere: str 'N'|'S'`, `builtup_frac: float`),
  `wgs84_bbox(row) -> tuple[float, float, float, float]` (lon/lat WSEN),
  `to_dualstack(href: str) -> str`.

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_contract.py
import datetime
import pandas as pd
import pytest

from data.sidecars import contract


@pytest.fixture()
def crops_parquet(tmp_path):
    df = pd.DataFrame({
        "crop_id": ["a", "b", "c"],
        "source_id": ["si_dof", "nz_linz", "us_naip"],
        "split": ["train", "train", "val"],
        "crs": ["EPSG:3794", "EPSG:2193", "EPSG:26910"],
        "bbox_west": [380928.0, 1749000.0, 500000.0],
        "bbox_south": [121856.0, 5426000.0, 4649776.0],
        "bbox_east": [381952.0, 1750024.0, 501024.0],
        "bbox_north": [122880.0, 5427024.0, 4650800.0],
        "lon": [13.46, 172.63, -123.0],
        "lat": [46.23, -43.53, 42.0],
        "acquired_start": ["2023-01-01", "2022-03-10", "2023-06-01"],
        "acquired_end": ["2023-12-31", "2022-03-10", "2023-06-30"],
        "acquired_precision": ["year", "day", "range"],
        "cover_proportions": ['{"built_up": 0.4, "tree_cover": 0.6}', "{}",
                              '{"tree_cover": 1.0}'],
    })
    p = tmp_path / "metadata.parquet"
    df.to_parquet(p)
    return p


def test_load_crops_derived_columns(crops_parquet):
    df = contract.load_crops(crops_parquet)
    assert len(df) == 3
    # year precision -> midpoint of Jan 1..Dec 31 = Jul 2
    assert df.loc[df.crop_id == "a", "ref_date"].iloc[0] == datetime.date(2023, 7, 2)
    # day precision -> the day itself
    assert df.loc[df.crop_id == "b", "ref_date"].iloc[0] == datetime.date(2022, 3, 10)
    assert df.loc[df.crop_id == "b", "hemisphere"].iloc[0] == "S"
    assert df.loc[df.crop_id == "a", "hemisphere"].iloc[0] == "N"
    assert df.loc[df.crop_id == "a", "builtup_frac"].iloc[0] == pytest.approx(0.4)
    assert df.loc[df.crop_id == "b", "builtup_frac"].iloc[0] == 0.0


def test_wgs84_bbox_contains_centre(crops_parquet):
    df = contract.load_crops(crops_parquet)
    row = df[df.crop_id == "a"].iloc[0]
    w, s, e, n = contract.wgs84_bbox(row)
    assert w < row.lon < e and s < row.lat < n
    assert (e - w) < 0.05 and (n - s) < 0.05  # ~1 km, not degrees-sized


def test_to_dualstack():
    href = ("https://sentinel-cogs.s3.us-west-2.amazonaws.com/"
            "sentinel-s2-l2a-cogs/33/T/VL/x/B04.tif")
    out = contract.to_dualstack(href)
    assert "sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com" in out
    assert contract.to_dualstack(out) == out  # idempotent
```

- [ ] **Step 2: Run test to verify it fails**

Run: `source scripts/_env.sh && python -m pytest tests/sidecars/test_contract.py -v`
Expected: FAIL / collection error — `data.sidecars.contract` does not exist.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/contract.py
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

EXPORT_ROOT = Path("/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1")
SIDECAR_ROOT = Path("/ceph/grid/home/jd3099/corpus/sidecars_v1")

_S3_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"
_S3_DUALSTACK = "sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com"


def _midpoint(start: str, end: str) -> datetime.date:
    a = datetime.date.fromisoformat(start)
    b = datetime.date.fromisoformat(end)
    return a + (b - a) / 2


def load_crops(parquet_path: Path | None = None) -> pd.DataFrame:
    df = pd.read_parquet(parquet_path or EXPORT_ROOT / "metadata.parquet")
    df["ref_date"] = [_midpoint(s, e) for s, e in
                      zip(df.acquired_start, df.acquired_end)]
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_contract.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add data/sidecars/__init__.py data/sidecars/contract.py tests/sidecars/
git commit -m "sidecars: shared crop contract (ref_date, hemisphere, built_up, wgs84 bbox, dualstack)"
```

---

### Task 2: Quota preflight

**Files:**
- Create: `data/sidecars/preflight.py`
- Test: `tests/sidecars/test_preflight.py`

**Interfaces:**
- Produces: `quota_free_bytes(path: Path = HOME) -> int`,
  `require_headroom(min_bytes: int, path: Path = HOME) -> int` (returns free bytes or raises `SystemExit`). `HOME = Path("/ceph/grid/home/jd3099")`.
- Consumed by Task 6 and by every later bulk stage.

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_preflight.py
import pytest

from data.sidecars import preflight


def _fake_getxattr(values):
    def fake(path, name):
        return str(values[name]).encode()
    return fake


def test_quota_free_bytes(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_500_000_000_000}))
    assert preflight.quota_free_bytes() == 500_000_000_000


def test_require_headroom_aborts(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_950_000_000_000}))
    with pytest.raises(SystemExit):
        preflight.require_headroom(100 * 2**30)


def test_require_headroom_passes(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_000_000_000_000}))
    assert preflight.require_headroom(100 * 2**30) == 1_000_000_000_000
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/sidecars/test_preflight.py -v`
Expected: FAIL — module missing.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/preflight.py
"""Home-quota headroom gate. The ceiling is the quota xattr, never df."""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path("/ceph/grid/home/jd3099")


def quota_free_bytes(path: Path = HOME) -> int:
    quota = int(os.getxattr(path, "ceph.quota.max_bytes"))
    used = int(os.getxattr(path, "ceph.dir.rbytes"))
    return quota - used


def require_headroom(min_bytes: int, path: Path = HOME) -> int:
    free = quota_free_bytes(path)
    if free < min_bytes:
        raise SystemExit(
            f"quota preflight FAILED: {free / 2**30:.1f} GiB free on {path}, "
            f"need {min_bytes / 2**30:.1f} GiB")
    return free
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_preflight.py -v`
Expected: 3 passed.

- [ ] **Step 5: Sanity-run against the real quota**

Run: `python -c "from data.sidecars.preflight import quota_free_bytes; print(round(quota_free_bytes()/2**30), 'GiB free')"`
Expected: ≈ 370–410 GiB (matches the 2026-08-17 measurement).

- [ ] **Step 6: Commit**

```bash
git add data/sidecars/preflight.py tests/sidecars/test_preflight.py
git commit -m "sidecars: quota preflight reads the xattr ceiling, not df"
```

---

### Task 3: OSM region assignment + snapshot fetch

**Files:**
- Create: `data/sidecars/osm_regions.py`
- Create: `scripts/sidecar_osm_census.py`
- Test: `tests/sidecars/test_osm_regions.py`

**Interfaces:**
- Consumes: `contract.load_crops`.
- Produces: `osm_regions.assign_regions(crops: pd.DataFrame, index_geojson: dict) -> pd.DataFrame` (columns `crop_id`, `region_id`, `pbf_url`; every crop assigned or `region_id == ""`).
- Artifacts: `~/corpus/sidecars_v1/osm/osm_census.json` (region list, crop counts, unassigned list) and `~/corpus/sidecars_v1/osm/osm_snapshot.json` (per region: url, sha256, bytes, last_modified, download UTC timestamp; plus `snapshot_date`).

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_osm_regions.py
import pandas as pd

from data.sidecars.osm_regions import assign_regions


def _index():
    # europe covers lon 0..30, lat 40..60; slovenia (child) covers 13..17/45..47
    def poly(w, s, e, n):
        return {"type": "MultiPolygon",
                "coordinates": [[[[w, s], [e, s], [e, n], [w, n], [w, s]]]]}
    return {"features": [
        {"properties": {"id": "europe",
                        "urls": {"pbf": "https://x/europe.pbf"}},
         "geometry": poly(0, 40, 30, 60)},
        {"properties": {"id": "slovenia", "parent": "europe",
                        "urls": {"pbf": "https://x/slovenia.pbf"}},
         "geometry": poly(13, 45, 17, 47)},
    ]}


def _crops():
    return pd.DataFrame({
        "crop_id": ["in_child", "in_parent_only", "nowhere"],
        "lon": [14.5, 5.0, -100.0],
        "lat": [46.0, 50.0, 40.0],
    })


def test_deepest_region_wins():
    out = assign_regions(_crops(), _index())
    got = dict(zip(out.crop_id, out.region_id))
    assert got["in_child"] == "slovenia"
    assert got["in_parent_only"] == "europe"
    assert got["nowhere"] == ""


def test_pbf_url_carried():
    out = assign_regions(_crops(), _index())
    row = out[out.crop_id == "in_child"].iloc[0]
    assert row.pbf_url == "https://x/slovenia.pbf"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/sidecars/test_osm_regions.py -v`
Expected: FAIL — module missing.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/osm_regions.py
"""Assign each crop to the deepest Geofabrik region containing its centre."""
from __future__ import annotations

import pandas as pd
from shapely.geometry import Point, shape
from shapely.prepared import prep


def _depth(props: dict, by_id: dict) -> int:
    d, cur = 0, props
    while cur.get("parent") in by_id:
        d, cur = d + 1, by_id[cur["parent"]]
    return d


def assign_regions(crops: pd.DataFrame, index_geojson: dict) -> pd.DataFrame:
    feats = [f for f in index_geojson["features"]
             if f["properties"].get("urls", {}).get("pbf")]
    by_id = {f["properties"]["id"]: f["properties"] for f in feats}
    regions = sorted(
        ((f["properties"], prep(shape(f["geometry"])),
          _depth(f["properties"], by_id)) for f in feats),
        key=lambda t: -t[2])          # deepest first -> first hit wins
    rows = []
    for c in crops.itertuples():
        pt = Point(c.lon, c.lat)
        hit = next((p for p, geom, _ in regions if geom.contains(pt)), None)
        rows.append({"crop_id": c.crop_id,
                     "region_id": hit["id"] if hit else "",
                     "pbf_url": hit["urls"]["pbf"] if hit else ""})
    return pd.DataFrame(rows)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_osm_regions.py -v`
Expected: 2 passed.

- [ ] **Step 5: Write the CLI**

```python
# scripts/sidecar_osm_census.py
"""Phase 0 OSM census: `plan` assigns Geofabrik regions, `fetch` downloads
the dated snapshot set and records sha256 provenance. Spec §1 (S_core_v3.0).

    python scripts/sidecar_osm_census.py plan
    python scripts/sidecar_osm_census.py fetch
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT, load_crops
from data.sidecars.osm_regions import assign_regions

INDEX_URL = "https://download.geofabrik.de/index-v1.json"
OSM_DIR = SIDECAR_ROOT / "osm"


def cmd_plan() -> None:
    crops = load_crops()
    index = requests.get(INDEX_URL, timeout=120).json()
    assigned = assign_regions(crops, index)
    merged = assigned.merge(crops[["crop_id", "source_id"]], on="crop_id")
    unassigned = merged[merged.region_id == ""]
    regions = (merged[merged.region_id != ""]
               .groupby(["region_id", "pbf_url"])
               .agg(n_crops=("crop_id", "size"),
                    sources=("source_id", lambda s: sorted(set(s))))
               .reset_index())
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    out = {"generated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "index_url": INDEX_URL,
           "n_crops": int(len(crops)),
           "n_unassigned": int(len(unassigned)),
           "unassigned_crop_ids": unassigned.crop_id.tolist(),
           "regions": regions.to_dict("records")}
    (OSM_DIR / "osm_census.json").write_text(json.dumps(out, indent=2))
    print(f"{len(regions)} regions, {len(unassigned)} unassigned "
          f"-> {OSM_DIR / 'osm_census.json'}")


def cmd_fetch() -> None:
    census = json.loads((OSM_DIR / "osm_census.json").read_text())
    pbf_dir = OSM_DIR / "pbf"
    pbf_dir.mkdir(exist_ok=True)
    records = []
    for reg in census["regions"]:
        dest = pbf_dir / (reg["region_id"].replace("/", "_") + ".osm.pbf")
        h = hashlib.sha256()
        with requests.get(reg["pbf_url"], stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
            last_mod = r.headers.get("Last-Modified", "")
        records.append({"region_id": reg["region_id"], "url": reg["pbf_url"],
                        "path": str(dest), "sha256": h.hexdigest(),
                        "bytes": dest.stat().st_size, "last_modified": last_mod,
                        "downloaded_utc": datetime.datetime.now(
                            datetime.timezone.utc).isoformat()})
        print(f"fetched {reg['region_id']}: {dest.stat().st_size / 2**20:.0f} MiB")
    dates = {r["downloaded_utc"][:10] for r in records}
    out = {"snapshot_date": max(dates), "same_date": len(dates) == 1,
           "extracts": records}
    (OSM_DIR / "osm_snapshot.json").write_text(json.dumps(out, indent=2))
    if len(dates) != 1:
        print(f"WARNING: downloads span {sorted(dates)} — re-fetch stragglers "
              "so the snapshot set is same-date", file=sys.stderr)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "fetch"])
    args = ap.parse_args()
    {"plan": cmd_plan, "fetch": cmd_fetch}[args.cmd]()
```

- [ ] **Step 6: Run `plan` for real**

Run: `python scripts/sidecar_osm_census.py plan && python -c "import json; d=json.load(open('/ceph/grid/home/jd3099/corpus/sidecars_v1/osm/osm_census.json')); print(d['n_unassigned'], [(r['region_id'], r['n_crops']) for r in d['regions']][:40])"`
Expected: `n_unassigned == 0`; regions are country/US-state leaves (e.g. `us/california`, `europe/slovenia`), plausibly 30–60 regions. If any crop is unassigned, STOP and investigate before fetching.

- [ ] **Step 7: Run `fetch` for real (downloads, ~10–25 GiB total)**

Run: `python scripts/sidecar_osm_census.py fetch`
Expected: every region downloads; `osm_snapshot.json` written with `"same_date": true`. Spot-check one sha256 against a re-download of the smallest region if paranoid.

- [ ] **Step 8: Commit (code only — artifacts stay out of git)**

```bash
git add data/sidecars/osm_regions.py scripts/sidecar_osm_census.py tests/sidecars/test_osm_regions.py
git commit -m "sidecars: OSM census — deepest-region assignment + dated snapshot fetch"
```

---

### Task 4: S2 availability census (stratified 500 crops)

**Files:**
- Create: `data/sidecars/s2_census_core.py`
- Create: `scripts/sidecar_s2_census.py`
- Test: `tests/sidecars/test_s2_census_core.py`

**Interfaces:**
- Consumes: `contract.load_crops`, `contract.wgs84_bbox`, `contract.to_dualstack`.
- Produces: `stratified_sample(crops, n=500, seed=0) -> pd.DataFrame`;
  `season_windows(ref_date: date, hemisphere: str) -> dict[str, tuple[date, date]]` (4 meteorological seasons covering the reference year, hemisphere-aware);
  `predict_status(items: list[dict], ref_date, hemisphere, cloud_max: float) -> dict` with keys `n_burst`, `n_seasonal_ok` (seasons with ≥1 candidate), `n_valid` (min(6, n_burst) + n_seasonal_ok), `status` (`ok`/`degraded`/`rejected` per spec §2 thresholds). Items are dicts `{"datetime": iso str, "cloud": float}`.
- Artifacts: `~/corpus/sidecars_v1/s2_census/s2_census.parquet`, `s2_census_summary.json`, `soak_urls.json` (real dualstack asset hrefs for Task 5).

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_s2_census_core.py
import datetime

import pandas as pd

from data.sidecars.s2_census_core import (predict_status, season_windows,
                                          stratified_sample)


def test_stratified_sample_covers_strata_and_size():
    crops = pd.DataFrame({
        "crop_id": [f"c{i}" for i in range(1000)],
        "source_id": ["us_naip"] * 800 + ["nz_linz"] * 100 + ["si_dof"] * 100,
        "acquired_precision": ["range"] * 800 + ["day"] * 100 + ["year"] * 100,
    })
    s = stratified_sample(crops, n=100, seed=0)
    assert len(s) == 100
    assert set(s.source_id) == {"us_naip", "nz_linz", "si_dof"}
    # deterministic
    s2 = stratified_sample(crops, n=100, seed=0)
    assert list(s.crop_id) == list(s2.crop_id)


def test_season_windows_hemisphere_aware():
    ref = datetime.date(2023, 7, 2)
    north = season_windows(ref, "N")
    south = season_windows(ref, "S")
    assert north["summer"][0].month == 6      # JJA
    assert south["summer"][0].month == 12     # DJF
    assert set(north) == {"winter", "spring", "summer", "autumn"}


def test_predict_status_thresholds():
    ref = datetime.date(2023, 7, 2)
    items = [{"datetime": f"2023-{m:02d}-15T10:00:00Z", "cloud": 2.0}
             for m in range(1, 13)]
    out = predict_status(items, ref, "N", cloud_max=20.0)
    assert out["status"] == "ok" and out["n_valid"] >= 6
    cloudy = [{**i, "cloud": 90.0} for i in items]
    assert predict_status(cloudy, ref, "N", cloud_max=20.0)["status"] == "rejected"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/sidecars/test_s2_census_core.py -v`
Expected: FAIL — module missing.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/s2_census_core.py
"""Pure logic for the Phase 0 S2 availability census (spec §2 selection,
approximated at scene level: eo:cloud_cover stands in for footprint
cloud/shadow, so census numbers are predictions, not build results)."""
from __future__ import annotations

import datetime

import pandas as pd

_SEASONS_N = {"winter": 12, "spring": 3, "summer": 6, "autumn": 9}


def stratified_sample(crops: pd.DataFrame, n: int = 500,
                      seed: int = 0) -> pd.DataFrame:
    strata = crops.groupby(["source_id", "acquired_precision"], sort=True)
    take = []
    for _, grp in strata:
        k = max(5, round(n * len(grp) / len(crops)))
        take.append(grp.sample(min(k, len(grp)), random_state=seed))
    out = pd.concat(take)
    if len(out) > n:                      # trim deterministically
        out = out.sample(n, random_state=seed)
    return out.sort_values("crop_id").reset_index(drop=True)


def season_windows(ref_date: datetime.date, hemisphere: str
                   ) -> dict[str, tuple[datetime.date, datetime.date]]:
    shift = 6 if hemisphere == "S" else 0
    out = {}
    for name, start_month in _SEASONS_N.items():
        m = (start_month - 1 + shift) % 12 + 1
        start = datetime.date(ref_date.year - (1 if m == 12 else 0), m, 1)
        end_m = (m - 1 + 3) % 12 + 1
        end_y = start.year + (1 if end_m <= m else 0)
        end = datetime.date(end_y, end_m, 1) - datetime.timedelta(days=1)
        out[name] = (start, end)
    return out


def predict_status(items: list[dict], ref_date: datetime.date,
                   hemisphere: str, cloud_max: float) -> dict:
    clear = [i for i in items if i["cloud"] <= cloud_max]
    dates = [datetime.date.fromisoformat(i["datetime"][:10]) for i in clear]
    n_burst = min(6, len(dates))
    seasons = season_windows(ref_date, hemisphere)
    n_seasonal_ok = sum(1 for (a, b) in seasons.values()
                        if any(a <= d <= b for d in dates))
    n_valid = min(10, n_burst + n_seasonal_ok)
    status = ("ok" if n_valid >= 6 else
              "degraded" if n_valid >= 4 else "rejected")
    return {"n_candidates": len(items), "n_clear": len(clear),
            "n_burst": n_burst, "n_seasonal_ok": n_seasonal_ok,
            "n_valid": n_valid, "status": status}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_s2_census_core.py -v`
Expected: 3 passed.

- [ ] **Step 5: Write the CLI**

```python
# scripts/sidecar_s2_census.py
"""Phase 0 S2 census: STAC-search a stratified 500-crop sample and predict
ok/degraded/rejected rates per source at two cloud thresholds (optimistic
20%, conservative 5%). Also harvests real asset hrefs for the soak test.

    python scripts/sidecar_s2_census.py --n 500
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import (SIDECAR_ROOT, load_crops, to_dualstack,
                                    wgs84_bbox)
from data.sidecars.s2_census_core import predict_status, stratified_sample

STAC = "https://earth-search.aws.element84.com/v1"
OUT = SIDECAR_ROOT / "s2_census"


def census_one(row) -> dict:
    from pystac_client import Client
    ref: datetime.date = row.ref_date
    start = ref - datetime.timedelta(days=270)
    end = min(ref + datetime.timedelta(days=270),
              datetime.date.today() - datetime.timedelta(days=7))
    items = list(Client.open(STAC).search(
        collections=["sentinel-2-l2a"], bbox=wgs84_bbox(row),
        datetime=f"{start}/{end}", max_items=400).items())
    recs = [{"datetime": i.properties["datetime"],
             "cloud": float(i.properties.get("eo:cloud_cover", 100.0))}
            for i in items]
    hrefs = [to_dualstack(i.assets["red"].href) for i in items[:3]]
    out = {"crop_id": row.crop_id, "source_id": row.source_id,
           "precision": row.acquired_precision, "hrefs": hrefs}
    for tag, thr in (("opt", 20.0), ("cons", 5.0)):
        p = predict_status(recs, ref, row.hemisphere, cloud_max=thr)
        out.update({f"{k}_{tag}": v for k, v in p.items()})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    sample = stratified_sample(load_crops(), n=args.n)
    rows, errors = [], []
    with ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(census_one, r): r.crop_id
                for r in sample.itertuples()}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                rows.append(f.result())
            except Exception as e:            # record, never wedge the census
                errors.append({"crop_id": futs[f], "error": repr(e)})
            if i % 50 == 0:
                print(f"{i}/{len(sample)} done, {len(errors)} errors")
    df = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    df.drop(columns=["hrefs"]).to_parquet(OUT / "s2_census.parquet")
    urls = sorted({h for hs in df.hrefs for h in hs})
    (OUT / "soak_urls.json").write_text(json.dumps(urls, indent=2))
    summary = {
        "n_sampled": len(sample), "n_ok_queries": len(rows),
        "n_errors": len(errors), "errors": errors[:20],
        "by_source_opt": df.groupby("source_id").status_opt
                           .value_counts(normalize=True).unstack()
                           .fillna(0).round(3).to_dict(),
        "by_source_cons": df.groupby("source_id").status_cons
                            .value_counts(normalize=True).unstack()
                            .fillna(0).round(3).to_dict(),
        "overall_ok_opt": float((df.status_opt == "ok").mean()),
        "overall_ok_cons": float((df.status_cons == "ok").mean()),
    }
    (OUT / "s2_census_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: summary[k] for k in
                      ("overall_ok_opt", "overall_ok_cons", "n_errors")}))


if __name__ == "__main__":
    main()
```

- [ ] **Step 6: Smoke-run with n=25, then full n=500**

Run: `python scripts/sidecar_s2_census.py --n 25` then, if error-free, `python scripts/sidecar_s2_census.py --n 500`
Expected: completes in minutes (STAC via proxy, ~1–3 s/search amortised over 8 workers); `overall_ok_opt ≥ 0.90` is the go signal; `soak_urls.json` has hundreds of dualstack hrefs. NZ crops must appear in the per-source table (southern-season code path exercised).

- [ ] **Step 7: Commit**

```bash
git add data/sidecars/s2_census_core.py scripts/sidecar_s2_census.py tests/sidecars/test_s2_census_core.py
git commit -m "sidecars: S2 availability census — stratified sample, hemisphere-aware seasons"
```

---

### Task 5: Direct-IPv6 soak test

**Files:**
- Create: `data/sidecars/soak_core.py`
- Create: `scripts/sidecar_s2_soak.py`
- Test: `tests/sidecars/test_soak_core.py`

**Interfaces:**
- Consumes: `s2_census/soak_urls.json` from Task 4.
- Produces: `soak_core.pick_range(rng: random.Random, lo=32_768, hi=4_194_304) -> tuple[int, int]`;
  `soak_core.summarize(samples: list[dict]) -> dict` (samples are `{"bytes": int, "secs": float, "ok": bool}`; summary has `n`, `error_rate`, `p50_secs`, `p95_secs`, `agg_mb_s`, `wall_secs`).
- Artifact: `~/corpus/sidecars_v1/s2_census/soak_report.json`.

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_soak_core.py
import random

from data.sidecars.soak_core import pick_range, summarize


def test_pick_range_bounds():
    rng = random.Random(0)
    for _ in range(200):
        a, b = pick_range(rng)
        assert 0 <= a < b
        assert 32_768 <= (b - a + 1) <= 4_194_304


def test_summarize():
    samples = ([{"bytes": 1_000_000, "secs": 1.0, "ok": True}] * 99
               + [{"bytes": 0, "secs": 60.0, "ok": False}])
    s = summarize(samples, wall_secs=50.0)
    assert s["n"] == 100
    assert s["error_rate"] == 0.01
    assert s["p50_secs"] == 1.0
    assert round(s["agg_mb_s"], 2) == round(99.0 / 50.0, 2)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/sidecars/test_soak_core.py -v`
Expected: FAIL — module missing.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/soak_core.py
"""Pure helpers for the direct-IPv6 soak (spec §2 transport)."""
from __future__ import annotations

import random
import statistics

MIN_RANGE = 32_768
MAX_RANGE = 4_194_304


def pick_range(rng: random.Random, lo: int = MIN_RANGE,
               hi: int = MAX_RANGE) -> tuple[int, int]:
    size = rng.randint(lo, hi)
    start = rng.randint(0, 8_000_000)
    return start, start + size - 1


def summarize(samples: list[dict], wall_secs: float) -> dict:
    ok = [s for s in samples if s["ok"]]
    lat = sorted(s["secs"] for s in ok) or [0.0]
    return {"n": len(samples),
            "error_rate": 1.0 - len(ok) / max(1, len(samples)),
            "p50_secs": statistics.median(lat),
            "p95_secs": lat[min(len(lat) - 1, int(0.95 * len(lat)))],
            "agg_mb_s": sum(s["bytes"] for s in ok) / 1e6 / max(wall_secs, 1e-9),
            "wall_secs": wall_secs}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_soak_core.py -v`
Expected: 2 passed.

- [ ] **Step 5: Write the CLI**

```python
# scripts/sidecar_s2_soak.py
"""Sustained direct-IPv6 soak against the dualstack COG endpoint — proxies
explicitly disabled. Confirms the 2026-08-17 single-stream measurements hold
at fleet concurrency before Phase 2 commits to this data plane.

    python scripts/sidecar_s2_soak.py --minutes 60 --streams 16
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT
from data.sidecars.soak_core import pick_range, summarize

OUT = SIDECAR_ROOT / "s2_census"
NO_PROXY = {"http": None, "https": None}


def worker(urls: list[str], deadline: float, seed: int,
           samples: list, lock: threading.Lock) -> None:
    rng = random.Random(seed)
    sess = requests.Session()
    sess.trust_env = False                    # ignore proxy env entirely
    while time.monotonic() < deadline:
        url = rng.choice(urls)
        a, b = pick_range(rng)
        t0 = time.monotonic()
        try:
            r = sess.get(url, headers={"Range": f"bytes={a}-{b}"},
                         proxies=NO_PROXY, timeout=60)
            ok = r.status_code in (200, 206)
            nbytes = len(r.content) if ok else 0
        except Exception:
            ok, nbytes = False, 0
        rec = {"bytes": nbytes, "secs": time.monotonic() - t0, "ok": ok}
        with lock:
            samples.append(rec)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--streams", type=int, default=16)
    args = ap.parse_args()
    urls = json.loads((OUT / "soak_urls.json").read_text())
    if not urls:
        raise SystemExit("no soak urls — run sidecar_s2_census.py first")
    samples: list = []
    lock = threading.Lock()
    t0 = time.monotonic()
    deadline = t0 + args.minutes * 60
    threads = [threading.Thread(target=worker,
                                args=(urls, deadline, i, samples, lock))
               for i in range(args.streams)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    report = summarize(samples, wall_secs=time.monotonic() - t0)
    report.update({"streams": args.streams, "minutes": args.minutes,
                   "n_urls": len(urls)})
    (OUT / "soak_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
```

- [ ] **Step 6: Smoke-run 2 minutes, then the full hour**

Run: `python scripts/sidecar_s2_soak.py --minutes 2 --streams 8` then `python scripts/sidecar_s2_soak.py --minutes 60 --streams 16`
Expected: smoke error_rate 0, p50 ≈ 1–2 s. Full run gates: `error_rate < 0.01`, `agg_mb_s ≥ 20`. Run the full hour inside the existing allocation (`setsid nohup ... &`) so it survives the session.

- [ ] **Step 7: Commit**

```bash
git add data/sidecars/soak_core.py scripts/sidecar_s2_soak.py tests/sidecars/test_soak_core.py
git commit -m "sidecars: direct-IPv6 soak test for the dualstack data plane"
```

---

### Task 6: Phase 0 report and go/no-go gates

**Files:**
- Create: `data/sidecars/phase0_gates.py`
- Create: `scripts/sidecar_phase0_report.py`
- Test: `tests/sidecars/test_phase0_gates.py`

**Interfaces:**
- Consumes: the four artifacts from Tasks 3–5 plus `preflight.quota_free_bytes`.
- Produces: `evaluate_gates(osm_census, snapshot, s2_summary, soak, free_bytes) -> dict` — per-gate `{"pass": bool, "detail": str}` plus `"go": bool` (all pass).
- Artifact: `~/corpus/sidecars_v1/PHASE0_REPORT.json`.

- [ ] **Step 1: Write the failing test**

```python
# tests/sidecars/test_phase0_gates.py
from data.sidecars.phase0_gates import evaluate_gates

GOOD = dict(
    osm_census={"n_unassigned": 0, "n_crops": 64626,
                "regions": [{"region_id": "europe/slovenia"}]},
    snapshot={"same_date": True, "snapshot_date": "2026-08-17",
              "extracts": [{"sha256": "ab" * 32}]},
    s2_summary={"overall_ok_opt": 0.95, "n_errors": 2,
                "by_source_opt": {"ok": {"us_naip": 0.96, "nz_linz": 0.85}}},
    soak={"error_rate": 0.002, "agg_mb_s": 55.0},
    free_bytes=400 * 2**30,
)


def test_all_pass():
    out = evaluate_gates(**GOOD)
    assert out["go"] is True
    assert all(g["pass"] for k, g in out.items() if k != "go")


def test_source_below_floor_fails():
    bad = dict(GOOD, s2_summary={**GOOD["s2_summary"],
               "by_source_opt": {"ok": {"us_naip": 0.96, "nz_linz": 0.70}}})
    out = evaluate_gates(**bad)
    assert out["go"] is False and out["s2_ok_rate"]["pass"] is False


def test_storage_gate():
    out = evaluate_gates(**dict(GOOD, free_bytes=200 * 2**30))
    assert out["storage"]["pass"] is False and out["go"] is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/sidecars/test_phase0_gates.py -v`
Expected: FAIL — module missing.

- [ ] **Step 3: Write the implementation**

```python
# data/sidecars/phase0_gates.py
"""Phase 0 go/no-go gates (goal doc Phase 0; spec §3 census gate)."""
from __future__ import annotations

MIN_FREE_BYTES = 250 * 2**30
MIN_OK_OVERALL = 0.90
MIN_OK_PER_SOURCE = 0.80
MAX_SOAK_ERR = 0.01
MIN_SOAK_MB_S = 20.0


def _gate(ok: bool, detail: str) -> dict:
    return {"pass": bool(ok), "detail": detail}


def evaluate_gates(osm_census: dict, snapshot: dict, s2_summary: dict,
                   soak: dict, free_bytes: int) -> dict:
    per_source = s2_summary.get("by_source_opt", {}).get("ok", {})
    worst = min(per_source.values()) if per_source else 0.0
    gates = {
        "osm_coverage": _gate(osm_census["n_unassigned"] == 0,
                              f"{osm_census['n_unassigned']} unassigned"),
        "osm_snapshot": _gate(snapshot["same_date"]
                              and all(e["sha256"] for e in snapshot["extracts"]),
                              f"date={snapshot['snapshot_date']}"),
        "s2_ok_rate": _gate(s2_summary["overall_ok_opt"] >= MIN_OK_OVERALL
                            and worst >= MIN_OK_PER_SOURCE,
                            f"overall={s2_summary['overall_ok_opt']:.3f}, "
                            f"worst_source={worst:.3f}"),
        "soak": _gate(soak["error_rate"] < MAX_SOAK_ERR
                      and soak["agg_mb_s"] >= MIN_SOAK_MB_S,
                      f"err={soak['error_rate']:.4f}, "
                      f"{soak['agg_mb_s']:.1f} MB/s"),
        "storage": _gate(free_bytes >= MIN_FREE_BYTES,
                         f"{free_bytes / 2**30:.0f} GiB free"),
    }
    gates["go"] = all(g["pass"] for g in gates.values())
    return gates
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/sidecars/test_phase0_gates.py -v`
Expected: 3 passed.

- [ ] **Step 5: Write the CLI**

```python
# scripts/sidecar_phase0_report.py
"""Assemble PHASE0_REPORT.json from the census artifacts. A failed gate is
a finding to report, not a constant to edit (goal doc)."""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT
from data.sidecars.phase0_gates import evaluate_gates
from data.sidecars.preflight import quota_free_bytes


def main() -> None:
    load = lambda p: json.loads((SIDECAR_ROOT / p).read_text())
    gates = evaluate_gates(
        osm_census=load("osm/osm_census.json"),
        snapshot=load("osm/osm_snapshot.json"),
        s2_summary=load("s2_census/s2_census_summary.json"),
        soak=load("s2_census/soak_report.json"),
        free_bytes=quota_free_bytes(),
    )
    report = {"generated_utc":
              datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "spec": "docs/SIDECARS_V1_SPEC.md", "gates": gates}
    (SIDECAR_ROOT / "PHASE0_REPORT.json").write_text(
        json.dumps(report, indent=2))
    print(json.dumps(gates, indent=2))
    sys.exit(0 if gates["go"] else 1)


if __name__ == "__main__":
    main()
```

- [ ] **Step 6: Run for real**

Run: `python scripts/sidecar_phase0_report.py`
Expected: all five gates printed; exit 0 with `"go": true` if Phase 0 is clean. If any gate fails, report the finding — do not adjust thresholds.

- [ ] **Step 7: Commit**

```bash
git add data/sidecars/phase0_gates.py scripts/sidecar_phase0_report.py tests/sidecars/test_phase0_gates.py
git commit -m "sidecars: Phase 0 gates and report — go/no-go for the bulk builds"
```

---

## After this plan

Phase 1 (S_core_v3.0 build) and Phase 2 (s2stack_v1.0 fetch) get their own plans, written from this census's measured outputs (region list and PBF sizes; predicted ok-rates; soak throughput). Do not start them from assumptions this census was built to replace.
