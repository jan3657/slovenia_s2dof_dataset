# Aerial Source Registry (Phase 0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a machine-validated registry of aerial imagery sources, with a probe harness that proves — on real pixels — which access routes are usable, so no imagery is fetched in bulk against an unverified assumption.

**Architecture:** A hand-authored `registry.yaml` describes sources → products → access routes. Three independent driver axes (discovery / transport / raster) are composed per route. A probe harness writes evidence records to a separate tree; a release gate joins registry and probes to decide what may be drawn from. Phase 0 ships no image crops.

**Tech Stack:** Python 3.11, pydantic 2.13, rasterio 1.4, numpy 2.3, boto3 1.42, PyYAML 6.0, requests 2.33, certifi, pytest 9.1.

## Authorities

- `Sd35l_aerial_dataset_v1.3.md` — the frozen dataset spec (parent)
- `docs/superpowers/specs/2026-07-29-aerial-source-registry-design.md` — the Phase 0 design

Where this plan says "design §N" it means the second document; "parent §N" means the first.

## Global Constraints

- **Package root is `data/aerial/`**, following the existing `data/<project>/` convention. Tests live at `data/aerial/tests/test_*.py`, matching `data/slovenia/tests/`.
- **Phase 0 ships no image crops.** No bulk fetching. Probes fetch single windows only.
- **Admission binds on `native_gsd_m` ∈ [0.25, 1.0]** (parent §4). `delivered_gsd_m` is recorded per route and never used for admission.
- **Never upsample into the corpus.** A route may deliver an oversampled intermediate only when `native_gsd_m` is still finer than 1.0 m.
- **Rights default to `unknown`.** Only explicit `allow`, or `conditional` with `condition_satisfied: true`, passes the legal gate. `deny` and `unknown` both block.
- **`redistribute_weights` and `redistribute_model_outputs` are never inferred.** Any decision other than `unknown` requires `derivation: reviewed_conclusion`, a non-empty `reviewed_by`, and ≥1 evidence ref.
- **Licence instruments are recorded verbatim.** NAIP is `"US Public Domain with Attribution"` with `spdx: null` — not CC0. PNOA is `"Orden FOM/2807/2015"` — not literally CC-BY-4.0.
- **A route with `verification: pending` can never reach `route_probed`**, regardless of any probe record on disk.
- **The registry is never machine-written.** Probe output lives only under `sources/probes/`.
- **Licence refs are `<licence_id>@<snapshot_date>`** and must resolve to an archived text file whose sha256 matches.
- **HTTPS must use an explicit CA bundle** (`certifi.where()`). This environment's Python default trust store fails where curl succeeds (design §5.8).
- **Routes advertising multiple backend hosts must pin one.** `maps2.wien.gv.at` returns 503 from this proxy while `maps.wien.gv.at` succeeds (design §5.8).
- **No fidelity claim without measurement.** The Austria z19 route is a *candidate*; its `route_quality` stays unset until Task 16 measures it.
- Verified first source set: **NAIP**, **SI DOF (WMS route only)**, **ESA WorldCover**. Austria is an approved *probe target*, not an ingestion source.

### Ambiguity resolutions (made autonomously per instruction)

1. **Design §11 lists `ogc_wmts_caps` and `wmts_tile` as declared-only, but Austria z19 must be measured.** Resolved: both drivers are implemented in Phase 0, justified solely by Austria being an approved probe target. Austria remains excluded from ingestion until Task 16 produces measurements. No other declared-only driver is implemented.
2. **Design §5.2 lists `tile_index`, `static_manifest`, `http_catalogue`, `geotiff`, `mrf`, `jpeg2000`, `ecw` as valid enum values with no Phase 0 implementation.** Resolved: they are valid schema enum values; the driver registry maps them to a `NotImplementedDriver` that raises on use. `schema_valid` permits declaring them; the release gate refuses any product whose only routes use them.
3. **Parent §4 admits 0.25–1.0 m but SI `DOF050` is exactly 0.5 m and NAIP is 0.6 m.** Both inside the band; no conflict. Bounds are inclusive.

---

## File Structure

| Path | Responsibility |
|---|---|
| `data/aerial/__init__.py` | package marker |
| `data/aerial/types.py` | core frozen dataclasses: `GridSpec`, `SourceTile`, `Radiometry`, `Provenance`, `NativeRequest`, `NativeRead`, `TargetRead` |
| `data/aerial/identity.py` | the four content identifiers |
| `data/aerial/grid/resample.py` | the only reprojection/resampling code |
| `data/aerial/drivers/base.py` | `DiscoveryDriver`, `TransportDriver`, `RasterDriver` protocols; `NotImplementedDriver` |
| `data/aerial/drivers/registry.py` | name → driver instance lookup for all three axes |
| `data/aerial/drivers/transport/https.py` | HTTPS transport with certifi CA bundle, byte-range support |
| `data/aerial/drivers/transport/s3.py` | S3 transport, `none` and `requester_pays` auth |
| `data/aerial/drivers/raster/cog.py` | windowed COG reads incl. overview level selection |
| `data/aerial/drivers/raster/wms_getmap.py` | WMS GetMap → `NativeRead` |
| `data/aerial/drivers/raster/wmts_tile.py` | WMTS tile mosaic → `NativeRead` |
| `data/aerial/drivers/discovery/stac.py` | STAC item search → `SourceTile` |
| `data/aerial/drivers/discovery/s3_prefix.py` | S3 prefix listing → `SourceTile` |
| `data/aerial/drivers/discovery/ogc_caps.py` | WMS + WMTS GetCapabilities parsing |
| `data/aerial/sources/schema.py` | pydantic models + cross-field validators |
| `data/aerial/sources/stores.py` | licence and evidence snapshot stores |
| `data/aerial/sources/loader.py` | load registry, resolve refs, compute `schema_valid` |
| `data/aerial/sources/registry.yaml` | the hand-authored registry (data, not code) |
| `data/aerial/probe/checks.py` | individual probe checks, each pure over fetched inputs |
| `data/aerial/probe/watermark.py` | `watermark_by_level` detection |
| `data/aerial/probe/runner.py` | orchestrates checks, writes probe records |
| `data/aerial/probe/range_spike.py` | Task 1 proxy/COG range-read diagnostic |
| `data/aerial/gate.py` | `route_probed`, `legal_gate`, `release_ready`, reachable-km² |
| `data/aerial/plan.py` | quota + feasibility report |

## Task Dependency Graph

```
T1 (range spike) ──> T2 (types) ──> T3 (identity)
                            │           │
                            ├──> T4 (schema) ──> T5 (stores) ──> T6 (loader) ──> T7 (registry.yaml)
                            │                                                          │
                            ├──> T8 (resample) ─────────────────────────────┐          │
                            │                                              │          │
                            ├──> T9 (transport) ──> T10 (raster: cog+wms) ──┤          │
                            │                  └──> T11 (discovery) ────────┤          │
                            │                  └──> T12 (wmts drivers) ─────┤          │
                            │                                              ▼          ▼
                            └────────────────────────────> T13 (probe checks) ──> T14 (watermark)
                                                                     │
                                                                     ▼
                                                             T15 (probe runner)
                                                                     │
                                            ┌────────────────────────┼───────────────┐
                                            ▼                        ▼               ▼
                                     T16 (Austria measure)     T17 (gate)      T18 (planner)
```

T1 is first because a failure there changes which transports the later tasks must support.

---

### Task 1: Proxy / COG range-read spike

**Why first:** design §13 question 6. NAIP, PNOA, LINZ and swisstopo all deliver by HTTP range reads against COGs. Memory `s2-proxy-cog-blocker` records this environment's proxy failing multi-MB ranges. If ranges fail, every later transport decision changes. Nothing else should be built until this is answered with data.

**Files:**
- Create: `data/aerial/__init__.py`
- Create: `data/aerial/probe/__init__.py`
- Create: `data/aerial/probe/range_spike.py`
- Create: `data/aerial/tests/__init__.py`
- Create: `data/aerial/tests/test_range_spike.py`
- Create (output, committed): `data/aerial/sources/probes/_spikes/range_read_<UTC-date>.json`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `classify_range_result(status: int | None, requested: int, received: int, error: str | None) -> str` returning one of `"ok"`, `"truncated"`, `"proxy_error"`, `"range_ignored"`, `"network_error"`.
  - `RangeTrial` frozen dataclass with fields `label: str`, `url: str`, `size_bytes: int`, `status: int | None`, `received: int`, `elapsed_s: float`, `verdict: str`, `error: str | None`.
  - `run_spike(trials: Sequence[tuple[str, str, int]]) -> list[RangeTrial]` where each tuple is `(label, url, size_bytes)`.
  - `summarise(trials: Sequence[RangeTrial]) -> dict` with keys `max_ok_bytes: int`, `first_failure_bytes: int | None`, `verdicts: dict[str, int]`, `ranges_supported: bool`.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_range_spike.py`:

```python
"""Offline tests for the range-read spike's classification logic.

The spike itself touches the network; only its pure logic is unit-tested.
    python -m pytest data/aerial/tests/test_range_spike.py -v
"""
from __future__ import annotations

from data.aerial.probe.range_spike import RangeTrial, classify_range_result, summarise


def test_full_partial_content_is_ok():
    assert classify_range_result(206, 1_048_576, 1_048_576, None) == "ok"


def test_short_read_is_truncated():
    assert classify_range_result(206, 8_388_608, 4_096, None) == "truncated"


def test_proxy_5xx_is_proxy_error():
    assert classify_range_result(503, 1_048_576, 0, "503 from proxy") == "proxy_error"


def test_200_with_whole_object_means_range_ignored():
    # Server answered 200 and sent more than asked: it ignored the Range header.
    assert classify_range_result(200, 65_536, 5_000_000, None) == "range_ignored"


def test_no_status_is_network_error():
    assert classify_range_result(None, 65_536, 0, "connection reset") == "network_error"


def _trial(label, size, verdict):
    return RangeTrial(label=label, url="https://x/y.tif", size_bytes=size,
                      status=206, received=size, elapsed_s=0.1, verdict=verdict, error=None)


def test_summarise_reports_largest_success_and_first_failure():
    trials = [
        _trial("64K", 65_536, "ok"),
        _trial("1M", 1_048_576, "ok"),
        _trial("8M", 8_388_608, "truncated"),
        _trial("32M", 33_554_432, "proxy_error"),
    ]
    s = summarise(trials)
    assert s["max_ok_bytes"] == 1_048_576
    assert s["first_failure_bytes"] == 8_388_608
    assert s["ranges_supported"] is True
    assert s["verdicts"]["ok"] == 2


def test_summarise_when_nothing_succeeds():
    trials = [_trial("64K", 65_536, "proxy_error")]
    s = summarise(trials)
    assert s["max_ok_bytes"] == 0
    assert s["first_failure_bytes"] == 65_536
    assert s["ranges_supported"] is False
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_range_spike.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/__init__.py`, `data/aerial/probe/__init__.py`, `data/aerial/tests/__init__.py`.

`data/aerial/probe/range_spike.py`:

```python
"""Proxy / COG range-read diagnostic (design §13 question 6).

Answers whether this environment's proxy passes multi-MB HTTP range requests,
which is how NAIP, PNOA, LINZ and swisstopo all deliver. Run:

    python -m data.aerial.probe.range_spike
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence

import certifi
import requests

# Public NAIP COG on AWS open data. Requester-pays applies to the bucket API,
# but the HTTPS object endpoint is used here purely to exercise Range handling.
DEFAULT_URL = (
    "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/"
    "33/T/UM/2023/6/S2B_33TUM_20230612_0_L2A/B04.tif"
)

SIZES = [
    ("64K", 65_536),
    ("256K", 262_144),
    ("1M", 1_048_576),
    ("4M", 4_194_304),
    ("8M", 8_388_608),
    ("16M", 16_777_216),
    ("32M", 33_554_432),
]


@dataclass(frozen=True)
class RangeTrial:
    label: str
    url: str
    size_bytes: int
    status: int | None
    received: int
    elapsed_s: float
    verdict: str
    error: str | None


def classify_range_result(
    status: int | None, requested: int, received: int, error: str | None
) -> str:
    """Classify one range request. Pure — no I/O."""
    if status is None:
        return "network_error"
    if status >= 500:
        return "proxy_error"
    if status == 200 and received > requested:
        return "range_ignored"
    if status in (200, 206) and received < requested:
        return "truncated"
    if status in (200, 206):
        return "ok"
    return "proxy_error"


def _one(label: str, url: str, size: int, timeout: float = 60.0) -> RangeTrial:
    headers = {"Range": f"bytes=0-{size - 1}"}
    t0 = time.monotonic()
    try:
        r = requests.get(url, headers=headers, timeout=timeout,
                         verify=certifi.where(), stream=True)
        body = r.content
        elapsed = time.monotonic() - t0
        verdict = classify_range_result(r.status_code, size, len(body), None)
        return RangeTrial(label, url, size, r.status_code, len(body), elapsed, verdict, None)
    except Exception as exc:  # noqa: BLE001 - the spike must record every failure mode
        return RangeTrial(label, url, size, None, 0, time.monotonic() - t0,
                          classify_range_result(None, size, 0, str(exc)), str(exc))


def run_spike(trials: Sequence[tuple[str, str, int]]) -> list[RangeTrial]:
    return [_one(label, url, size) for label, url, size in trials]


def summarise(trials: Sequence[RangeTrial]) -> dict:
    ok = [t.size_bytes for t in trials if t.verdict == "ok"]
    bad = [t.size_bytes for t in trials if t.verdict != "ok"]
    verdicts: dict[str, int] = {}
    for t in trials:
        verdicts[t.verdict] = verdicts.get(t.verdict, 0) + 1
    return {
        "max_ok_bytes": max(ok) if ok else 0,
        "first_failure_bytes": min(bad) if bad else None,
        "verdicts": verdicts,
        "ranges_supported": bool(ok),
    }


def main() -> None:
    trials = run_spike([(lbl, DEFAULT_URL, n) for lbl, n in SIZES])
    out = {"url": DEFAULT_URL,
           "trials": [asdict(t) for t in trials],
           "summary": summarise(trials)}
    for t in trials:
        print(f"  {t.label:>5s} status={t.status} recv={t.received:>10d} "
              f"{t.elapsed_s:6.2f}s -> {t.verdict}")
    print(json.dumps(out["summary"], indent=2))
    dest = Path("data/aerial/sources/probes/_spikes")
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"range_read_{time.strftime('%Y-%m-%d', time.gmtime())}.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_range_spike.py -v`

Expected: PASS, 6 passed

- [ ] **Step 5: Run the spike against the network and record the result**

Run: `python -m data.aerial.probe.range_spike`

Expected: a per-size table plus a JSON summary, and a written file under `data/aerial/sources/probes/_spikes/`. This step produces **data, not a pass/fail** — record whatever happens.

- [ ] **Step 6: Read the result and record the architectural consequence**

Open the written JSON. Append a short `## Spike result` section to this plan file stating `max_ok_bytes`, `first_failure_bytes` and `ranges_supported`, then apply the matching branch:

| Outcome | Consequence for later tasks |
|---|---|
| `ranges_supported: true`, no failures | No change. Task 10's COG driver uses ranged reads as designed. |
| `ranges_supported: true`, failures above some size | Task 10 must chunk reads below `first_failure_bytes` and record the cap in the registry as a route-level `max_range_bytes`. Add that field in Task 4. |
| `ranges_supported: false` | **Stop and report.** COG-over-HTTPS is unavailable here; NAIP/PNOA/LINZ/swisstopo all need an alternate transport. This is a genuine architecture change and needs a decision before Task 2. |

- [ ] **Step 7: Commit**

```bash
git add data/aerial/__init__.py data/aerial/probe/__init__.py \
        data/aerial/probe/range_spike.py data/aerial/tests/__init__.py \
        data/aerial/tests/test_range_spike.py \
        data/aerial/sources/probes/_spikes/ \
        docs/superpowers/plans/2026-07-29-aerial-source-registry.md
git commit -m "aerial/probe: range-read spike settles proxy COG question

Design §13 question 6 is the only open question that could reshape the
plan, so it runs before any architecture is committed. Classification
logic is unit-tested offline; the network result is recorded as evidence
under sources/probes/_spikes/ and the architectural consequence is
written into the plan."
```

## Spike result

Ran 2026-07-29: `data/aerial/sources/probes/_spikes/range_read_2026-07-29.json`.

The first run of this spike used a `DEFAULT_URL` that pointed at a
Sentinel-2 scene key which no longer exists in the bucket; every trial
returned a genuine AWS S3 404 (`NoSuchKey`), which is not a measurement of
range support one way or the other. `DEFAULT_URL` was corrected (this one
deviation from the brief was controller-authorized; `SIZES`,
`classify_range_result`, `RangeTrial`, `run_spike`, `summarise`, and `main`
are unchanged) to a verified-live public COG:
`https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/33/T/UM/2023/6/S2A_33TUM_20230602_0_L2A/B02.tif`
— confirmed via HTTP HEAD before running the spike: `200`,
`Content-Length: 224010838` (≥ the largest `SIZES` entry, 32 MiB),
`Accept-Ranges: bytes`, `Server: AmazonS3`. The spike was re-run against
this corrected URL; the evidence file below is that run's unedited output.

- `max_ok_bytes`: `33554432`
- `first_failure_bytes`: `null`
- `ranges_supported`: `true`
- `verdicts`: `{"ok": 7}` — all seven sizes (64K, 256K, 1M, 4M, 8M, 16M,
  32M) returned `206 Partial Content` with the exact requested byte count,
  no truncation, no proxy error, no ignored range, up to and including the
  largest size tested (32 MiB).

Outcome-table branch selected: **first branch** — `ranges_supported: true`,
no failures. Consequence: no change. Task 10's COG driver can use ranged
reads against HTTPS COG endpoints as originally designed; no
`max_range_bytes` cap is needed and Task 4 does not need to add that field
on the strength of this evidence. This spike only exercised a single AWS
open-data bucket up to 32 MiB; it does not by itself certify every planned
COG source (NAIP, PNOA, LINZ, swisstopo) or object sizes beyond 32 MiB —
later per-source probes (Task 13 onward) still apply if any of those hosts
or larger ranges behave differently.

---

### Task 2: Core types

**Files:**
- Create: `data/aerial/types.py`
- Create: `data/aerial/tests/test_types.py`

**Interfaces:**
- Consumes: nothing.
- Produces — every later task depends on these exact names and types:
  - `GridSpec(crs: str, transform: tuple[float,...], width: int, height: int, gsd_m: float)` — `transform` is a 6-tuple in rasterio/affine order `(a, b, c, d, e, f)`.
  - `SourceTile(source_id: str, product_id: str, tile_id: str, bbox: tuple[float,float,float,float], tile_crs: str, native_gsd_m: float, acquired_start: date|None, acquired_end: date|None, acquired_precision: str, href: str)`
  - `Radiometry(dtype: str, bit_depth: int, nodata: float|None, band_order: tuple[str,...], colour_space: str, scale: tuple[float,...], offset: tuple[float,...], codec: str)`
  - `Provenance(source_id, product_id, route_id, tile_id, native_window: tuple[int,int,int,int], level: int|None, transform: tuple[float,...], crs: str, source_file_sha256: str|None, licence_ref: str, route_rendered: bool, delivered_gsd_m: float)`
  - `NativeRequest(tile: SourceTile, bbox_native: tuple[float,float,float,float], delivered_gsd_m: float, level: int|None)`
  - `NativeRead(pixels: np.ndarray, valid: np.ndarray, radiometry: Radiometry, provenance: Provenance)` — `pixels` is `(H, W, C)`, `valid` is `(H, W)` bool. Constructor validates shapes agree and band count matches `radiometry.band_order`.
  - `TargetRead(pixels: np.ndarray, valid: np.ndarray, grid: GridSpec, provenances: tuple[Provenance, ...])`
  - `ACQUISITION_PRECISIONS = ("day", "month", "season", "year", "range")`

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_types.py`:

```python
"""Shape and invariant tests for the core aerial dataclasses.

    python -m pytest data/aerial/tests/test_types.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.types import (
    ACQUISITION_PRECISIONS, GridSpec, NativeRead, NativeRequest, Provenance,
    Radiometry, SourceTile, TargetRead,
)


def _radiometry(bands=("R", "G", "B")):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=bands,
                      colour_space="sRGB", scale=(1.0,) * len(bands),
                      offset=(0.0,) * len(bands), codec="jpeg")


def _provenance():
    return Provenance(source_id="us_naip", product_id="naip_visualization",
                      route_id="s3_cog", tile_id="m_1234", native_window=(0, 0, 4, 4),
                      level=None, transform=(0.6, 0.0, 0.0, 0.0, -0.6, 0.0),
                      crs="EPSG:26914", source_file_sha256=None,
                      licence_ref="us_naip_pd_attrib@2026-07-29",
                      route_rendered=False, delivered_gsd_m=0.6)


def test_native_read_accepts_matching_shapes():
    r = NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), bool),
                   radiometry=_radiometry(), provenance=_provenance())
    assert r.pixels.shape == (4, 4, 3)


def test_native_read_rejects_valid_mask_shape_mismatch():
    with pytest.raises(ValueError, match="valid mask"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((5, 5), bool),
                   radiometry=_radiometry(), provenance=_provenance())


def test_native_read_rejects_band_count_mismatch():
    with pytest.raises(ValueError, match="band_order"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), bool),
                   radiometry=_radiometry(bands=("R", "G")), provenance=_provenance())


def test_native_read_rejects_non_bool_valid_mask():
    with pytest.raises(ValueError, match="bool"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), np.uint8),
                   radiometry=_radiometry(), provenance=_provenance())


def test_types_are_frozen():
    g = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0),
                 width=1024, height=1024, gsd_m=1.0)
    with pytest.raises(Exception):
        g.width = 2048  # type: ignore[misc]


def test_source_tile_precision_must_be_known():
    with pytest.raises(ValueError, match="acquired_precision"):
        SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                   tile_crs="EPSG:3857", native_gsd_m=0.29,
                   acquired_start=date(2024, 5, 1), acquired_end=date(2024, 5, 1),
                   acquired_precision="fortnight", href="https://x")


def test_source_tile_accepts_every_declared_precision():
    for p in ACQUISITION_PRECISIONS:
        t = SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                       tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                       acquired_end=None, acquired_precision=p, href="https://x")
        assert t.acquired_precision == p


def test_target_read_validates_shapes():
    grid = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0),
                    width=2, height=2, gsd_m=1.0)
    with pytest.raises(ValueError, match="grid"):
        TargetRead(pixels=np.zeros((3, 3, 3), np.uint8), valid=np.ones((3, 3), bool),
                   grid=grid, provenances=(_provenance(),))


def test_native_request_rejects_nonpositive_gsd():
    tile = SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href="https://x")
    with pytest.raises(ValueError, match="delivered_gsd_m"):
        NativeRequest(tile=tile, bbox_native=(0, 0, 1, 1), delivered_gsd_m=0.0, level=None)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_types.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.types'`

- [ ] **Step 3: Write the implementation**

`data/aerial/types.py`:

```python
"""Core value types for the aerial source registry.

Every driver, probe and gate speaks in these. They are frozen: a read that has
been produced is a fact, and later stages annotate rather than mutate.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np

ACQUISITION_PRECISIONS = ("day", "month", "season", "year", "range")


@dataclass(frozen=True)
class GridSpec:
    crs: str
    transform: tuple[float, float, float, float, float, float]
    width: int
    height: int
    gsd_m: float


@dataclass(frozen=True)
class SourceTile:
    source_id: str
    product_id: str
    tile_id: str
    bbox: tuple[float, float, float, float]
    tile_crs: str
    native_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    href: str

    def __post_init__(self) -> None:
        if self.acquired_precision not in ACQUISITION_PRECISIONS:
            raise ValueError(
                f"acquired_precision {self.acquired_precision!r} not in {ACQUISITION_PRECISIONS}")


@dataclass(frozen=True)
class Radiometry:
    dtype: str
    bit_depth: int
    nodata: float | None
    band_order: tuple[str, ...]
    colour_space: str
    scale: tuple[float, ...]
    offset: tuple[float, ...]
    codec: str


@dataclass(frozen=True)
class Provenance:
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    native_window: tuple[int, int, int, int]
    level: int | None
    transform: tuple[float, float, float, float, float, float]
    crs: str
    source_file_sha256: str | None
    licence_ref: str
    route_rendered: bool
    delivered_gsd_m: float


@dataclass(frozen=True)
class NativeRequest:
    tile: SourceTile
    bbox_native: tuple[float, float, float, float]
    delivered_gsd_m: float
    level: int | None = None

    def __post_init__(self) -> None:
        if self.delivered_gsd_m <= 0:
            raise ValueError("delivered_gsd_m must be positive")


@dataclass(frozen=True)
class NativeRead:
    pixels: np.ndarray
    valid: np.ndarray
    radiometry: Radiometry
    provenance: Provenance

    def __post_init__(self) -> None:
        if self.pixels.ndim != 3:
            raise ValueError(f"pixels must be (H, W, C), got {self.pixels.shape}")
        if self.valid.dtype != np.bool_:
            raise ValueError("valid mask must be bool")
        if self.valid.shape != self.pixels.shape[:2]:
            raise ValueError(
                f"valid mask {self.valid.shape} does not match pixels {self.pixels.shape[:2]}")
        if self.pixels.shape[2] != len(self.radiometry.band_order):
            raise ValueError(
                f"pixels have {self.pixels.shape[2]} bands but "
                f"band_order declares {len(self.radiometry.band_order)}")


@dataclass(frozen=True)
class TargetRead:
    pixels: np.ndarray
    valid: np.ndarray
    grid: GridSpec
    provenances: tuple[Provenance, ...]

    def __post_init__(self) -> None:
        if self.pixels.ndim != 3:
            raise ValueError(f"pixels must be (H, W, C), got {self.pixels.shape}")
        if self.valid.shape != self.pixels.shape[:2]:
            raise ValueError("valid mask does not match pixels")
        if self.pixels.shape[:2] != (self.grid.height, self.grid.width):
            raise ValueError(
                f"pixels {self.pixels.shape[:2]} do not match grid "
                f"{(self.grid.height, self.grid.width)}")
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_types.py -v`

Expected: PASS, 9 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/types.py data/aerial/tests/test_types.py
git commit -m "aerial/types: core frozen value types

GridSpec, SourceTile, Radiometry, Provenance, NativeRequest, NativeRead
and TargetRead, with constructor-time shape and enum validation so a
malformed read cannot propagate into resampling or hashing. Provenance
carries the re-fetch record fields required by parent §6."
```

---

### Task 3: Content identity — the four hashes

**Files:**
- Create: `data/aerial/identity.py`
- Create: `data/aerial/tests/test_identity.py`

**Interfaces:**
- Consumes: `data.aerial.types.NativeRead`, `TargetRead`, `Radiometry`, `Provenance`, `GridSpec` (Task 2).
- Produces:
  - `source_file_sha256(blob: bytes) -> str`
  - `canonical_native_window_hash(read: NativeRead) -> str`
  - `canonical_crop_hash(target: TargetRead) -> str`
  - `geo_identity(crs: str, bbox: tuple[float,float,float,float], acquired_start: date|None, acquired_end: date|None, *, snap_m: float = 1.0) -> str`
  - `NODATA_SENTINEL: int = 0`

Design §7.3 is authoritative on what each identifier is invariant to. `canonical_native_window_hash` deliberately **does not** survive a provider's lossy re-encode; the tests assert that, so nobody later "fixes" it into a perceptual hash.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_identity.py`:

```python
"""Tests for the four content identifiers (design §7.3).

Each identifier has a stated invariance; these tests pin both what it IS and
what it is NOT invariant to.

    python -m pytest data/aerial/tests/test_identity.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np

from data.aerial.identity import (
    canonical_crop_hash, canonical_native_window_hash, geo_identity, source_file_sha256,
)
from data.aerial.types import GridSpec, NativeRead, Provenance, Radiometry, TargetRead

RNG = np.random.default_rng(0)


def _rad(band_order=("R", "G", "B"), codec="jpeg", nodata=None):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=nodata, band_order=band_order,
                      colour_space="sRGB", scale=(1.0,) * len(band_order),
                      offset=(0.0,) * len(band_order), codec=codec)


def _prov(**kw):
    base = dict(source_id="s", product_id="p", route_id="r", tile_id="t",
                native_window=(0, 0, 8, 8), level=None,
                transform=(1.0, 0, 0, 0, -1.0, 0), crs="EPSG:3857",
                source_file_sha256=None, licence_ref="l@2026-07-29",
                route_rendered=False, delivered_gsd_m=0.2)
    base.update(kw)
    return Provenance(**base)


def _read(pixels, valid=None, rad=None, prov=None):
    valid = np.ones(pixels.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=pixels, valid=valid, radiometry=rad or _rad(),
                      provenance=prov or _prov())


def test_source_file_sha256_is_plain_content_hash():
    assert source_file_sha256(b"abc") == source_file_sha256(b"abc")
    assert source_file_sha256(b"abc") != source_file_sha256(b"abd")
    assert len(source_file_sha256(b"abc")) == 64


def test_native_hash_is_stable_across_identical_pixels():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    assert canonical_native_window_hash(_read(px)) == canonical_native_window_hash(_read(px.copy()))


def test_native_hash_ignores_provenance_metadata():
    """Container/metadata changes that leave pixels identical must not change it."""
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    a = _read(px, prov=_prov(source_file_sha256="deadbeef"))
    b = _read(px, prov=_prov(source_file_sha256="cafebabe", tile_id="other"))
    assert canonical_native_window_hash(a) == canonical_native_window_hash(b)


def test_native_hash_changes_when_pixels_change():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    px2 = px.copy()
    px2[0, 0, 0] = (int(px2[0, 0, 0]) + 1) % 256
    assert canonical_native_window_hash(_read(px)) != canonical_native_window_hash(_read(px2))


def test_native_hash_does_NOT_survive_lossy_reencode():
    """Design §7.3: this is the documented limitation, not a defect."""
    from io import BytesIO

    from PIL import Image
    px = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(px).save(buf, format="JPEG", quality=85)
    reencoded = np.asarray(Image.open(BytesIO(buf.getvalue())).convert("RGB"))
    assert canonical_native_window_hash(_read(px)) != canonical_native_window_hash(_read(reencoded))


def test_native_hash_distinguishes_band_order():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    a = _read(px, rad=_rad(band_order=("R", "G", "B")))
    b = _read(px, rad=_rad(band_order=("B", "G", "R")))
    assert canonical_native_window_hash(a) != canonical_native_window_hash(b)


def test_native_hash_normalises_nodata_to_sentinel():
    """Two reads whose only difference is the nodata fill value hash the same
    once invalid pixels are replaced by the sentinel."""
    px_a = np.full((4, 4, 3), 7, np.uint8)
    px_b = np.full((4, 4, 3), 200, np.uint8)
    valid = np.zeros((4, 4), bool)
    valid[0, 0] = True
    px_a[0, 0] = px_b[0, 0] = 42
    assert canonical_native_window_hash(_read(px_a, valid)) == \
           canonical_native_window_hash(_read(px_b, valid))


def test_crop_hash_depends_on_grid():
    px = RNG.integers(0, 255, (4, 4, 3), dtype=np.uint8)
    valid = np.ones((4, 4), bool)
    g1 = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    g2 = GridSpec(crs="EPSG:25833", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    t1 = TargetRead(pixels=px, valid=valid, grid=g1, provenances=(_prov(),))
    t2 = TargetRead(pixels=px, valid=valid, grid=g2, provenances=(_prov(),))
    assert canonical_crop_hash(t1) != canonical_crop_hash(t2)


def test_crop_hash_ignores_which_provenances_contributed():
    px = RNG.integers(0, 255, (4, 4, 3), dtype=np.uint8)
    valid = np.ones((4, 4), bool)
    g = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    a = TargetRead(pixels=px, valid=valid, grid=g, provenances=(_prov(),))
    b = TargetRead(pixels=px, valid=valid, grid=g, provenances=(_prov(tile_id="x"), _prov(tile_id="y")))
    assert canonical_crop_hash(a) == canonical_crop_hash(b)


def test_geo_identity_is_pixel_independent_and_provider_independent():
    """Same ground, same date, two providers -> one identity (design §7.3)."""
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2023, 4, 12), date(2023, 4, 12))
    b = geo_identity("EPSG:3794", (500000.4, 100000.3, 501024.2, 101024.1),
                     date(2023, 4, 12), date(2023, 4, 12))
    assert a == b


def test_geo_identity_separates_different_dates():
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2023, 4, 12), date(2023, 4, 12))
    b = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2024, 4, 12), date(2024, 4, 12))
    assert a != b


def test_geo_identity_separates_distant_footprints():
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), None, None)
    b = geo_identity("EPSG:3794", (600000.0, 100000.0, 601024.0, 101024.0), None, None)
    assert a != b


def test_geo_identity_separates_different_crs():
    box = (500000.0, 100000.0, 501024.0, 101024.0)
    assert geo_identity("EPSG:3794", box, None, None) != geo_identity("EPSG:25833", box, None, None)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_identity.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.identity'`

- [ ] **Step 3: Write the implementation**

`data/aerial/identity.py`:

```python
"""The four content identifiers (design §7.3).

Each answers a different question, and they are deliberately not
interchangeable:

  source_file_sha256          exact file identity
  canonical_native_window_hash identical decode of identical stored pixels;
                              does NOT survive a provider's lossy re-encode
  canonical_crop_hash         our own output identity / pipeline reproducibility
  geo_identity                location + time, independent of all pixels

Near-duplicate detection under re-encoding needs perceptual hashing or
embeddings and is none of these.
"""
from __future__ import annotations

import hashlib
from datetime import date

import numpy as np

from data.aerial.types import NativeRead, TargetRead

NODATA_SENTINEL = 0


def source_file_sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _canonical_pixels(pixels: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """C-contiguous, invalid pixels replaced by the sentinel."""
    out = np.ascontiguousarray(pixels).copy()
    out[~valid] = NODATA_SENTINEL
    return out


def canonical_native_window_hash(read: NativeRead) -> str:
    h = hashlib.sha256()
    r = read.radiometry
    h.update(f"{r.dtype}|{r.bit_depth}|{','.join(r.band_order)}|{r.colour_space}".encode())
    px = _canonical_pixels(read.pixels, read.valid)
    h.update(str(px.shape).encode())
    h.update(px.tobytes(order="C"))
    h.update(np.ascontiguousarray(read.valid).tobytes(order="C"))
    return h.hexdigest()


def canonical_crop_hash(target: TargetRead) -> str:
    g = target.grid
    h = hashlib.sha256()
    h.update(f"{g.crs}|{g.width}x{g.height}|{g.gsd_m:.9f}".encode())
    h.update(",".join(f"{v:.9f}" for v in g.transform).encode())
    px = _canonical_pixels(target.pixels, target.valid)
    h.update(px.tobytes(order="C"))
    h.update(np.ascontiguousarray(target.valid).tobytes(order="C"))
    return h.hexdigest()


def geo_identity(
    crs: str,
    bbox: tuple[float, float, float, float],
    acquired_start: date | None,
    acquired_end: date | None,
    *,
    snap_m: float = 1.0,
) -> str:
    """Location + time key. Independent of pixels, provider and encoding.

    This is what cross-provider dedup and split-leak prevention (parent §10)
    need: the same ground on the same date from two programmes is one identity.
    """
    snapped = tuple(int(round(v / snap_m)) for v in bbox)
    start = acquired_start.isoformat() if acquired_start else "none"
    end = acquired_end.isoformat() if acquired_end else "none"
    key = f"{crs}|{snapped}|{start}|{end}"
    return hashlib.sha256(key.encode()).hexdigest()
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_identity.py -v`

Expected: PASS, 13 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/identity.py data/aerial/tests/test_identity.py
git commit -m "aerial/identity: four content identifiers with pinned invariance

source_file_sha256, canonical_native_window_hash, canonical_crop_hash and
geo_identity per design §7.3. Tests pin what each is and is NOT invariant
to - including an explicit test that the native-window hash does not
survive lossy re-encoding, so it is not later 'fixed' into a perceptual
hash. geo_identity is the pixel-independent location+time key that
cross-provider dedup and split hygiene actually need."
```

---

### Task 4: Registry schema

**Files:**
- Create: `data/aerial/sources/__init__.py`
- Create: `data/aerial/sources/schema.py`
- Create: `data/aerial/tests/test_schema.py`

**Interfaces:**
- Consumes: nothing (pure pydantic).
- Produces:
  - Enums as module constants: `DISCOVERY_DRIVERS`, `TRANSPORT_DRIVERS`, `RASTER_DRIVERS`, `AUTH_MODES`, `IMPLEMENTED_DRIVERS`, `RIGHTS`, `DECISIONS`, `GEOMETRIES`, `SUITABILITY_RATINGS`, `VERIFICATION_STATES`
  - Models: `Evidence`, `Right`, `Attribution`, `Licence`, `GsdRange`, `Compression`, `Acquisition`, `TrainingSuitability`, `Discovery`, `Transport`, `Raster`, `AccessRoute`, `Product`, `Source`, `StratificationSource`, `Registry`
  - `RIGHTS = ("train_research", "train_commercial", "redistribute_pixels_source", "redistribute_pixels_crops", "redistribute_examples", "redistribute_model_outputs", "redistribute_weights")`
  - `NEVER_INFERRED = ("redistribute_model_outputs", "redistribute_weights")`
  - `LICENCE_REF_RE` matching `<id>@<YYYY-MM-DD>`

If Task 1 step 6 selected the middle branch, also add `max_range_bytes: int | None = None` to `AccessRoute` and a test that it round-trips.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_schema.py`:

```python
"""Schema validation tests for the source registry (design §5, §6).

    python -m pytest data/aerial/tests/test_schema.py -v
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from data.aerial.sources.schema import (
    NEVER_INFERRED, RIGHTS, AccessRoute, Licence, Product, Registry, Right, Source,
)


def _licence(**kw):
    base = dict(
        id="us_naip_pd_attrib", instrument="US Public Domain with Attribution",
        spdx=None, cc_compatible_claim=None, snapshot_id="us_naip_pd_attrib@2026-07-29",
        source_url="https://registry.opendata.aws/naip/", text_sha256="a" * 64,
        attribution={"required": True, "string": "USDA-FSA-APFO NAIP"},
        rights={r: {"decision": "allow", "evidence": ["ev_naip_pd_01"],
                    "reviewed_on": "2026-07-29"} for r in RIGHTS},
    )
    for r in NEVER_INFERRED:
        base["rights"][r] = {"decision": "unknown"}
    base.update(kw)
    return Licence(**base)


def _route(**kw):
    base = dict(id="s3_cog", rendered=False, verification="verified_2026-07-29",
                delivered_gsd_m=0.6, preference=1,
                discovery={"driver": "stac", "endpoint": "https://x/stac"},
                transport={"driver": "s3", "auth": "requester_pays"},
                raster={"driver": "cog"})
    base.update(kw)
    return AccessRoute(**base)


def _product(**kw):
    base = dict(
        id="naip_visualization", geometry="ortho",
        native_gsd_m={"min": 0.6, "max": 0.6}, bands=["R", "G", "B"], bit_depth=8,
        compression={"codec": "jpeg", "quality": 85, "lossy": True},
        licence="us_naip_pd_attrib@2026-07-29",
        acquisition={"level": "asset", "precision": "day", "provenance": "stac_datetime"},
        training_suitability={"rating": "good", "reasons": ["public domain, bulk"]},
        access_routes=[_route()],
    )
    base.update(kw)
    return Product(**base)


# ── rights ────────────────────────────────────────────────────────────────────
def test_right_defaults_to_unknown():
    assert Right().decision == "unknown"


def test_right_rejects_unknown_decision_value():
    with pytest.raises(ValidationError):
        Right(decision="probably")


def test_conditional_requires_condition_text():
    with pytest.raises(ValidationError, match="condition"):
        Right(decision="conditional", evidence=["ev_x"])


def test_conditional_with_condition_is_valid():
    r = Right(decision="conditional", condition="attribution in-product",
              evidence=["ev_x"], reviewed_on="2026-07-29")
    assert r.decision == "conditional"


def test_allow_requires_at_least_one_evidence_ref():
    with pytest.raises(ValidationError, match="evidence"):
        Right(decision="allow")


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_bare_allow(right):
    """Design §6.3: weights/outputs need a reviewed conclusion, never inference."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="reviewed_conclusion"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_require_reviewer_name(right):
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "derivation": "reviewed_conclusion",
                     "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="reviewed_by"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_accept_full_reviewed_conclusion(right):
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "derivation": "reviewed_conclusion",
                     "reviewed_by": "j.androle", "evidence": ["ev_legal_01"],
                     "reviewed_on": "2026-07-29"}
    lic = _licence(rights=rights)
    assert lic.rights[right].decision == "allow"


def test_licence_requires_every_right_to_be_present():
    partial = {r: {"decision": "unknown"} for r in RIGHTS[:3]}
    with pytest.raises(ValidationError, match="missing rights"):
        _licence(rights=partial)


# ── licence identity ──────────────────────────────────────────────────────────
def test_public_domain_must_not_be_labelled_cc0():
    """Design §6.5 / global constraint: never silently upgrade an instrument."""
    with pytest.raises(ValidationError, match="CC0"):
        _licence(instrument="US Public Domain with Attribution", spdx="CC0-1.0")


def test_licence_ref_must_carry_a_snapshot_date():
    with pytest.raises(ValidationError, match="snapshot"):
        _product(licence="us_naip_pd_attrib")


def test_licence_ref_with_snapshot_is_accepted():
    assert _product().licence == "us_naip_pd_attrib@2026-07-29"


# ── products ──────────────────────────────────────────────────────────────────
def test_native_gsd_above_one_metre_is_rejected():
    with pytest.raises(ValidationError, match="native_gsd_m"):
        _product(native_gsd_m={"min": 1.5, "max": 2.0})


def test_native_gsd_below_quarter_metre_is_rejected():
    with pytest.raises(ValidationError, match="native_gsd_m"):
        _product(native_gsd_m={"min": 0.05, "max": 0.05})


def test_native_gsd_bounds_are_inclusive():
    assert _product(native_gsd_m={"min": 0.25, "max": 1.0}).native_gsd_m.min == 0.25


def test_native_gsd_min_must_not_exceed_max():
    with pytest.raises(ValidationError, match="min"):
        _product(native_gsd_m={"min": 0.8, "max": 0.3})


def test_band_count_must_match_declared_bands():
    p = _product(bands=["R", "G", "B", "N"])
    assert len(p.bands) == 4


# ── routes ────────────────────────────────────────────────────────────────────
def test_unknown_driver_name_is_rejected():
    with pytest.raises(ValidationError):
        _route(raster={"driver": "magic"})


def test_rendered_route_is_allowed_and_flagged():
    r = _route(rendered=True, raster={"driver": "wmts_tile"},
               discovery={"driver": "ogc_wmts_caps", "endpoint": "https://x"},
               transport={"driver": "https", "auth": "none"})
    assert r.rendered is True


def test_verification_pending_is_a_valid_state():
    assert _route(verification="pending").verification == "pending"


def test_verification_must_be_pending_or_verified_dated():
    with pytest.raises(ValidationError, match="verification"):
        _route(verification="probably fine")


def test_route_quality_defaults_to_none_until_measured():
    """Global constraint: no fidelity claim without measurement."""
    assert _route().route_quality is None


def test_s3_requester_pays_is_a_valid_auth_mode():
    assert _route().transport.auth == "requester_pays"


def test_product_requires_at_least_one_route():
    with pytest.raises(ValidationError):
        _product(access_routes=[])


# ── registry ──────────────────────────────────────────────────────────────────
def test_registry_rejects_duplicate_source_ids():
    src = Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
                 products=[_product()])
    with pytest.raises(ValidationError, match="duplicate"):
        Registry(licences={"us_naip_pd_attrib": _licence()}, sources=[src, src],
                 stratification_sources=[])


def test_registry_rejects_duplicate_product_ids_within_a_source():
    with pytest.raises(ValidationError, match="duplicate"):
        Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
               products=[_product(), _product()])


def test_registry_rejects_duplicate_route_ids_within_a_product():
    with pytest.raises(ValidationError, match="duplicate"):
        _product(access_routes=[_route(), _route()])
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_schema.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.sources.schema'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/sources/__init__.py`.

`data/aerial/sources/schema.py`:

```python
"""Pydantic models for registry.yaml (design §5, §6).

The registry is hand-authored; this module is the machine half of that
contract. It is deliberately strict: it is cheaper to fail validation than to
discover at release time that a licence was assumed.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DISCOVERY_DRIVERS = ("stac", "tile_index", "s3_prefix_listing", "static_manifest",
                     "http_catalogue", "ogc_wms_caps", "ogc_wmts_caps")
TRANSPORT_DRIVERS = ("https", "s3")
RASTER_DRIVERS = ("cog", "geotiff", "mrf", "jpeg2000", "ecw", "wms_getmap", "wmts_tile")
AUTH_MODES = ("none", "requester_pays", "sigv4", "token")

# Phase 0 scope (design §11 + plan ambiguity resolution 1).
IMPLEMENTED_DRIVERS = {
    "discovery": {"stac", "s3_prefix_listing", "ogc_wms_caps", "ogc_wmts_caps"},
    "transport": {"https", "s3"},
    "raster": {"cog", "wms_getmap", "wmts_tile"},
}

RIGHTS = ("train_research", "train_commercial", "redistribute_pixels_source",
          "redistribute_pixels_crops", "redistribute_examples",
          "redistribute_model_outputs", "redistribute_weights")
NEVER_INFERRED = ("redistribute_model_outputs", "redistribute_weights")

DECISIONS = ("allow", "conditional", "deny", "unknown")
GEOMETRIES = ("ortho", "true_ortho", "rendered_mosaic", "frame")
SUITABILITY_RATINGS = ("preferred", "good", "fallback", "unsuitable")
ACQ_LEVELS = ("asset", "tile", "product")
ACQ_PRECISIONS = ("day", "month", "season", "year", "range")

LICENCE_REF_RE = re.compile(r"^[a-z0-9_]+@\d{4}-\d{2}-\d{2}$")
VERIFICATION_RE = re.compile(r"^(pending|verified_\d{4}-\d{2}-\d{2})$")

_MIN_GSD, _MAX_GSD = 0.25, 1.0


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Right(_Strict):
    decision: Literal["allow", "conditional", "deny", "unknown"] = "unknown"
    condition: str | None = None
    condition_satisfied: bool | None = None
    derivation: Literal["reviewed_conclusion"] | None = None
    reviewed_by: str | None = None
    reviewed_on: str | None = None
    evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "Right":
        if self.decision == "conditional" and not self.condition:
            raise ValueError("conditional decision requires a condition string")
        if self.decision in ("allow", "conditional") and not self.evidence:
            raise ValueError(f"{self.decision} decision requires >=1 evidence ref")
        return self


class Attribution(_Strict):
    required: bool
    string: str | None = None


class Licence(_Strict):
    id: str
    instrument: str
    spdx: str | None = None
    cc_compatible_claim: str | None = None
    snapshot_id: str
    source_url: str
    text_sha256: str
    attribution: Attribution
    rights: dict[str, Right]

    @model_validator(mode="after")
    def _check(self) -> "Licence":
        missing = set(RIGHTS) - set(self.rights)
        if missing:
            raise ValueError(f"missing rights: {sorted(missing)}")
        unknown = set(self.rights) - set(RIGHTS)
        if unknown:
            raise ValueError(f"unknown rights: {sorted(unknown)}")
        if "public domain" in self.instrument.lower() and (self.spdx or "").startswith("CC0"):
            raise ValueError(
                "a public-domain instrument must not be labelled CC0 unless the "
                "provider itself uses CC0 (design §6.5)")
        for name in NEVER_INFERRED:
            r = self.rights[name]
            if r.decision == "unknown":
                continue
            if r.derivation != "reviewed_conclusion":
                raise ValueError(
                    f"{name}: any decision other than 'unknown' requires "
                    f"derivation: reviewed_conclusion (design §6.3)")
            if not r.reviewed_by:
                raise ValueError(f"{name}: reviewed_conclusion requires reviewed_by")
            if not r.evidence:
                raise ValueError(f"{name}: reviewed_conclusion requires >=1 evidence ref")
        return self


class GsdRange(_Strict):
    min: float
    max: float

    @model_validator(mode="after")
    def _check(self) -> "GsdRange":
        if self.min > self.max:
            raise ValueError("native_gsd_m.min must not exceed max")
        if self.min < _MIN_GSD or self.max > _MAX_GSD:
            raise ValueError(
                f"native_gsd_m must lie within [{_MIN_GSD}, {_MAX_GSD}] (parent §4); "
                f"got [{self.min}, {self.max}]")
        return self


class Compression(_Strict):
    codec: str
    quality: int | None = None
    lossy: bool


class Acquisition(_Strict):
    level: Literal["asset", "tile", "product"]
    precision: Literal["day", "month", "season", "year", "range"]
    provenance: str
    seam_source: str | None = None


class TrainingSuitability(_Strict):
    rating: Literal["preferred", "good", "fallback", "unsuitable"]
    reasons: list[str] = Field(default_factory=list)


class Discovery(_Strict):
    driver: Literal[DISCOVERY_DRIVERS]  # type: ignore[valid-type]
    endpoint: str


class Transport(_Strict):
    driver: Literal[TRANSPORT_DRIVERS]  # type: ignore[valid-type]
    auth: Literal[AUTH_MODES] = "none"  # type: ignore[valid-type]
    host_pin: str | None = None


class Raster(_Strict):
    driver: Literal[RASTER_DRIVERS]  # type: ignore[valid-type]
    level: int | None = None
    overview_fidelity: Literal["safe", "lossy", "unusable", "unknown"] = "unknown"


class AccessRoute(_Strict):
    id: str
    rendered: bool
    verification: str
    delivered_gsd_m: float
    preference: int = 1
    discovery: Discovery
    transport: Transport
    raster: Raster
    route_quality: float | None = None
    max_range_bytes: int | None = None

    @field_validator("verification")
    @classmethod
    def _verification(cls, v: str) -> str:
        if not VERIFICATION_RE.match(v):
            raise ValueError("verification must be 'pending' or 'verified_YYYY-MM-DD'")
        return v


class Product(_Strict):
    id: str
    geometry: Literal[GEOMETRIES]  # type: ignore[valid-type]
    native_gsd_m: GsdRange
    bands: list[str]
    bit_depth: int
    compression: Compression
    licence: str
    acquisition: Acquisition
    training_suitability: TrainingSuitability
    access_routes: list[AccessRoute] = Field(min_length=1)
    notes: str | None = None

    @field_validator("licence")
    @classmethod
    def _licence_ref(cls, v: str) -> str:
        if not LICENCE_REF_RE.match(v):
            raise ValueError(
                "licence must be '<licence_id>@<snapshot YYYY-MM-DD>' (design §6.5)")
        return v

    @model_validator(mode="after")
    def _unique_routes(self) -> "Product":
        ids = [r.id for r in self.access_routes]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate route ids in product {self.id}")
        return self


class Source(_Strict):
    id: str
    name: str
    block: str
    countries: list[str]
    products: list[Product] = Field(min_length=1)
    notes: str | None = None

    @model_validator(mode="after")
    def _unique_products(self) -> "Source":
        ids = [p.id for p in self.products]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate product ids in source {self.id}")
        return self


class StratificationSource(_Strict):
    id: str
    name: str
    gsd_m: float
    licence: str
    endpoint: str
    versions: list[str]
    attribution_string: str


class Registry(_Strict):
    licences: dict[str, Licence]
    sources: list[Source]
    stratification_sources: list[StratificationSource] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_sources(self) -> "Registry":
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate source ids in registry")
        return self
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_schema.py -v`

Expected: PASS, 28 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/sources/__init__.py data/aerial/sources/schema.py \
        data/aerial/tests/test_schema.py
git commit -m "aerial/sources: strict registry schema with rights matrix

Seven per-use rights defaulting to unknown; allow/conditional require
evidence; weights and model-output rights reject any non-unknown decision
without derivation: reviewed_conclusion, a reviewer and evidence (design
§6.3). Licence instruments cannot be silently upgraded - a public-domain
instrument labelled CC0 fails validation. native_gsd_m is bounded to
[0.25, 1.0] inclusive per parent §4; route_quality defaults to None so no
route carries an unmeasured fidelity claim."
```

---

### Task 5: Licence and evidence stores

**Files:**
- Create: `data/aerial/sources/stores.py`
- Create: `data/aerial/tests/test_stores.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `LicenceStore(root: Path)` with `.load(snapshot_id: str) -> LicenceSnapshot` and `.verify(snapshot_id: str) -> bool`
  - `EvidenceStore(root: Path)` with `.load(evidence_id: str) -> EvidenceRecord` and `.exists(evidence_id: str) -> bool`
  - `LicenceSnapshot(snapshot_id: str, text: str, source_url: str, retrieved_on: str, sha256: str)`
  - `EvidenceRecord(evidence_id: str, url: str, quote: str, retrieved_on: str, sha256: str, archived_path: str | None)`
  - `MissingSnapshotError`, `ChecksumMismatchError`

On-disk layout: `sources/licences/<snapshot_id>.txt` + `.json`; `sources/evidence/<evidence_id>.json` (+ optional `.html`).

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_stores.py`:

```python
"""Licence and evidence snapshot store tests (design §6.5, §10).

    python -m pytest data/aerial/tests/test_stores.py -v
"""
from __future__ import annotations

import hashlib
import json

import pytest

from data.aerial.sources.stores import (
    ChecksumMismatchError, EvidenceStore, LicenceStore, MissingSnapshotError,
)

SNAP = "us_naip_pd_attrib@2026-07-29"
TEXT = "Public Domain with Attribution.\n"


@pytest.fixture()
def licence_root(tmp_path):
    root = tmp_path / "licences"
    root.mkdir()
    (root / f"{SNAP}.txt").write_text(TEXT)
    (root / f"{SNAP}.json").write_text(json.dumps({
        "snapshot_id": SNAP,
        "source_url": "https://registry.opendata.aws/naip/",
        "retrieved_on": "2026-07-29",
        "sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
    }))
    return root


@pytest.fixture()
def evidence_root(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "ev_naip_pd_01.json").write_text(json.dumps({
        "evidence_id": "ev_naip_pd_01",
        "url": "https://registry.opendata.aws/naip/",
        "quote": "Public Domain with Attribution",
        "retrieved_on": "2026-07-29",
        "sha256": "b" * 64,
        "archived_path": "ev_naip_pd_01.html",
    }))
    return root


def test_licence_loads_text_and_metadata(licence_root):
    snap = LicenceStore(licence_root).load(SNAP)
    assert snap.text == TEXT
    assert snap.retrieved_on == "2026-07-29"


def test_licence_verify_passes_when_checksum_matches(licence_root):
    assert LicenceStore(licence_root).verify(SNAP) is True


def test_licence_verify_raises_on_checksum_mismatch(licence_root):
    (licence_root / f"{SNAP}.txt").write_text("tampered\n")
    with pytest.raises(ChecksumMismatchError, match=SNAP):
        LicenceStore(licence_root).verify(SNAP)


def test_missing_licence_snapshot_raises(licence_root):
    with pytest.raises(MissingSnapshotError, match="nope@2026-01-01"):
        LicenceStore(licence_root).load("nope@2026-01-01")


def test_evidence_loads(evidence_root):
    rec = EvidenceStore(evidence_root).load("ev_naip_pd_01")
    assert rec.quote == "Public Domain with Attribution"
    assert rec.url.startswith("https://")


def test_evidence_exists_is_false_for_unknown_id(evidence_root):
    assert EvidenceStore(evidence_root).exists("ev_nope") is False


def test_missing_evidence_raises(evidence_root):
    with pytest.raises(MissingSnapshotError, match="ev_nope"):
        EvidenceStore(evidence_root).load("ev_nope")


def test_evidence_requires_a_verbatim_quote(evidence_root):
    (evidence_root / "ev_bad.json").write_text(json.dumps({
        "evidence_id": "ev_bad", "url": "https://x", "quote": "",
        "retrieved_on": "2026-07-29", "sha256": "c" * 64, "archived_path": None,
    }))
    with pytest.raises(ValueError, match="quote"):
        EvidenceStore(evidence_root).load("ev_bad")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_stores.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.sources.stores'`

- [ ] **Step 3: Write the implementation**

`data/aerial/sources/stores.py`:

```python
"""Archived licence and evidence snapshots (design §6.5, §10).

Every licence ref and every non-obvious technical claim resolves to a file on
disk with a checksum. When a provider changes terms, validation surfaces a
diff instead of a surprise.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


class MissingSnapshotError(FileNotFoundError):
    pass


class ChecksumMismatchError(ValueError):
    pass


@dataclass(frozen=True)
class LicenceSnapshot:
    snapshot_id: str
    text: str
    source_url: str
    retrieved_on: str
    sha256: str


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    url: str
    quote: str
    retrieved_on: str
    sha256: str
    archived_path: str | None


class LicenceStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _paths(self, snapshot_id: str) -> tuple[Path, Path]:
        return self.root / f"{snapshot_id}.txt", self.root / f"{snapshot_id}.json"

    def load(self, snapshot_id: str) -> LicenceSnapshot:
        txt, meta = self._paths(snapshot_id)
        if not txt.exists() or not meta.exists():
            raise MissingSnapshotError(f"no archived licence snapshot for {snapshot_id}")
        m = json.loads(meta.read_text())
        return LicenceSnapshot(snapshot_id=snapshot_id, text=txt.read_text(),
                               source_url=m["source_url"], retrieved_on=m["retrieved_on"],
                               sha256=m["sha256"])

    def verify(self, snapshot_id: str) -> bool:
        snap = self.load(snapshot_id)
        actual = hashlib.sha256(snap.text.encode()).hexdigest()
        if actual != snap.sha256:
            raise ChecksumMismatchError(
                f"{snapshot_id}: archived text sha256 {actual} != recorded {snap.sha256}")
        return True


class EvidenceStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, evidence_id: str) -> Path:
        return self.root / f"{evidence_id}.json"

    def exists(self, evidence_id: str) -> bool:
        return self._path(evidence_id).exists()

    def load(self, evidence_id: str) -> EvidenceRecord:
        p = self._path(evidence_id)
        if not p.exists():
            raise MissingSnapshotError(f"no evidence record {evidence_id}")
        d = json.loads(p.read_text())
        if not d.get("quote"):
            raise ValueError(f"{evidence_id}: evidence requires a verbatim quote")
        return EvidenceRecord(evidence_id=d["evidence_id"], url=d["url"], quote=d["quote"],
                              retrieved_on=d["retrieved_on"], sha256=d["sha256"],
                              archived_path=d.get("archived_path"))
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_stores.py -v`

Expected: PASS, 8 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/sources/stores.py data/aerial/tests/test_stores.py
git commit -m "aerial/sources: licence and evidence snapshot stores

Licence refs resolve to archived text plus a checksum, so a provider
changing terms produces a diff rather than a surprise. Evidence records
require a verbatim quote - a URL alone is not evidence."
```

---

### Task 6: Registry loader and `schema_valid`

**Files:**
- Create: `data/aerial/sources/loader.py`
- Create: `data/aerial/tests/test_loader.py`

**Interfaces:**
- Consumes: `data.aerial.sources.schema.Registry` (T4); `LicenceStore`, `EvidenceStore`, `ChecksumMismatchError`, `MissingSnapshotError` (T5).
- Produces:
  - `load_registry(path: Path) -> Registry`
  - `ValidationIssue(level: str, where: str, message: str)` — `level` is `"error"` or `"warning"`
  - `schema_valid(registry: Registry, *, licence_store: LicenceStore, evidence_store: EvidenceStore) -> list[ValidationIssue]` — empty list means valid
  - `DEFAULT_REGISTRY_PATH: Path` = `data/aerial/sources/registry.yaml`
  - `iter_routes(registry) -> Iterator[tuple[Source, Product, AccessRoute]]`

`schema_valid` checks, per design §4: every licence ref resolves and its checksum verifies; every evidence ref in every right exists; every declared driver name is a known enum value; a route whose drivers are not all in `IMPLEMENTED_DRIVERS` is a **warning**, not an error (declaring is allowed — using is gated later).

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_loader.py`:

```python
"""Registry loading and schema_valid tests (design §4).

    python -m pytest data/aerial/tests/test_loader.py -v
"""
from __future__ import annotations

import hashlib
import json

import pytest
import yaml

from data.aerial.sources.loader import iter_routes, load_registry, schema_valid
from data.aerial.sources.schema import RIGHTS
from data.aerial.sources.stores import EvidenceStore, LicenceStore

SNAP = "test_lic@2026-07-29"
TEXT = "Test licence.\n"


def _registry_dict(**overrides):
    rights = {r: {"decision": "allow", "evidence": ["ev_ok"], "reviewed_on": "2026-07-29"}
              for r in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    d = {
        "licences": {"test_lic": {
            "id": "test_lic", "instrument": "Test Open Licence", "spdx": "CC-BY-4.0",
            "snapshot_id": SNAP, "source_url": "https://example.org/licence",
            "text_sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
            "attribution": {"required": True, "string": "© Test"},
            "rights": rights,
        }},
        "sources": [{
            "id": "test_src", "name": "Test Source", "block": "eu_rest",
            "countries": ["SI"],
            "products": [{
                "id": "test_prod", "geometry": "ortho",
                "native_gsd_m": {"min": 0.5, "max": 0.5}, "bands": ["R", "G", "B"],
                "bit_depth": 8, "compression": {"codec": "jpeg", "quality": 90, "lossy": True},
                "licence": SNAP,
                "acquisition": {"level": "tile", "precision": "day",
                                "provenance": "external_table"},
                "training_suitability": {"rating": "preferred", "reasons": ["anchor"]},
                "access_routes": [{
                    "id": "wms", "rendered": True, "verification": "verified_2026-07-29",
                    "delivered_gsd_m": 0.5,
                    "discovery": {"driver": "ogc_wms_caps", "endpoint": "https://x/ows"},
                    "transport": {"driver": "https", "auth": "none"},
                    "raster": {"driver": "wms_getmap"},
                }],
            }],
        }],
        "stratification_sources": [],
    }
    d.update(overrides)
    return d


@pytest.fixture()
def env(tmp_path):
    lic = tmp_path / "licences"; lic.mkdir()
    (lic / f"{SNAP}.txt").write_text(TEXT)
    (lic / f"{SNAP}.json").write_text(json.dumps({
        "snapshot_id": SNAP, "source_url": "https://example.org/licence",
        "retrieved_on": "2026-07-29", "sha256": hashlib.sha256(TEXT.encode()).hexdigest()}))
    ev = tmp_path / "evidence"; ev.mkdir()
    (ev / "ev_ok.json").write_text(json.dumps({
        "evidence_id": "ev_ok", "url": "https://example.org", "quote": "permits reuse",
        "retrieved_on": "2026-07-29", "sha256": "d" * 64, "archived_path": None}))
    return tmp_path, LicenceStore(lic), EvidenceStore(ev)


def _write(tmp_path, d):
    p = tmp_path / "registry.yaml"
    p.write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))
    return p


def test_clean_registry_has_no_issues(env):
    tmp_path, lic, ev = env
    reg = load_registry(_write(tmp_path, _registry_dict()))
    assert schema_valid(reg, licence_store=lic, evidence_store=ev) == []


def test_unresolvable_licence_ref_is_an_error(env):
    tmp_path, lic, ev = env
    d = _registry_dict()
    d["sources"][0]["products"][0]["licence"] = "ghost_lic@2026-07-29"
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "ghost_lic" in i.message for i in issues)


def test_licence_checksum_mismatch_is_an_error(env):
    tmp_path, lic, ev = env
    (lic.root / f"{SNAP}.txt").write_text("tampered\n")
    reg = load_registry(_write(tmp_path, _registry_dict()))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "sha256" in i.message for i in issues)


def test_missing_evidence_ref_is_an_error(env):
    tmp_path, lic, ev = env
    d = _registry_dict()
    d["licences"]["test_lic"]["rights"]["train_research"]["evidence"] = ["ev_missing"]
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "ev_missing" in i.message for i in issues)


def test_declared_but_unimplemented_driver_is_a_warning_not_an_error(env):
    """Design §4: declaring a pending route must stay schema_valid."""
    tmp_path, lic, ev = env
    d = _registry_dict()
    d["sources"][0]["products"][0]["access_routes"].append({
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "static_manifest", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "geotiff"},
    })
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert [i for i in issues if i.level == "warning"]
    assert [i for i in issues if i.level == "error"] == []


def test_iter_routes_yields_every_route_with_its_parents(env):
    tmp_path, _, _ = env
    d = _registry_dict()
    d["sources"][0]["products"][0]["access_routes"].append({
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "static_manifest", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "geotiff"},
    })
    reg = load_registry(_write(tmp_path, d))
    got = [(s.id, p.id, r.id) for s, p, r in iter_routes(reg)]
    assert got == [("test_src", "test_prod", "wms"), ("test_src", "test_prod", "bulk")]


def test_malformed_yaml_raises_on_load(tmp_path):
    p = tmp_path / "registry.yaml"
    p.write_text("licences: {}\nsources: not-a-list\n")
    with pytest.raises(Exception):
        load_registry(p)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_loader.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.sources.loader'`

- [ ] **Step 3: Write the implementation**

`data/aerial/sources/loader.py`:

```python
"""Load registry.yaml and compute schema_valid (design §4).

schema_valid is the per-commit gate. It tolerates routes marked
verification: pending - recording an unverified route is legal, selecting it
is not (that is the release gate's job).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import yaml

from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, AccessRoute, Product, Registry, Source,
)
from data.aerial.sources.stores import (
    ChecksumMismatchError, EvidenceStore, LicenceStore, MissingSnapshotError,
)

DEFAULT_REGISTRY_PATH = Path("data/aerial/sources/registry.yaml")


@dataclass(frozen=True)
class ValidationIssue:
    level: str  # "error" | "warning"
    where: str
    message: str


def load_registry(path: Path) -> Registry:
    return Registry.model_validate(yaml.safe_load(Path(path).read_text()))


def iter_routes(registry: Registry) -> Iterator[tuple[Source, Product, AccessRoute]]:
    for src in registry.sources:
        for prod in src.products:
            for route in prod.access_routes:
                yield src, prod, route


def schema_valid(
    registry: Registry, *, licence_store: LicenceStore, evidence_store: EvidenceStore
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    for lic_id, lic in registry.licences.items():
        try:
            licence_store.verify(lic.snapshot_id)
        except ChecksumMismatchError as exc:
            issues.append(ValidationIssue("error", f"licence:{lic_id}", str(exc)))
        except MissingSnapshotError as exc:
            issues.append(ValidationIssue("error", f"licence:{lic_id}", str(exc)))
        for right_name, right in lic.rights.items():
            for ev_id in right.evidence:
                if not evidence_store.exists(ev_id):
                    issues.append(ValidationIssue(
                        "error", f"licence:{lic_id}.{right_name}",
                        f"evidence ref {ev_id} does not resolve"))

    known_snapshots = {lic.snapshot_id for lic in registry.licences.values()}
    for src, prod, route in iter_routes(registry):
        where = f"{src.id}/{prod.id}/{route.id}"
        if prod.licence not in known_snapshots:
            issues.append(ValidationIssue(
                "error", where, f"licence ref {prod.licence} does not resolve to a licence"))
        for axis, name in (("discovery", route.discovery.driver),
                           ("transport", route.transport.driver),
                           ("raster", route.raster.driver)):
            if name not in IMPLEMENTED_DRIVERS[axis]:
                issues.append(ValidationIssue(
                    "warning", where,
                    f"{axis} driver {name!r} is declared but not implemented in Phase 0"))
    return issues
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_loader.py -v`

Expected: PASS, 7 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/sources/loader.py data/aerial/tests/test_loader.py
git commit -m "aerial/sources: registry loader and schema_valid gate

schema_valid resolves every licence and evidence ref and verifies archived
checksums. Declaring a route on an unimplemented driver is a warning, not
an error - design §4 requires pending routes to be recordable without
being selectable, and that separation lives in the release gate."
```

---

### Task 7: The registry data

**Files:**
- Create: `data/aerial/sources/registry.yaml`
- Create: `data/aerial/sources/licences/*.txt` + `*.json` (5 snapshots)
- Create: `data/aerial/sources/evidence/*.json` (9 records)
- Create: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `load_registry`, `schema_valid`, `iter_routes` (T6); stores (T5).
- Produces: `data/aerial/sources/registry.yaml` at `DEFAULT_REGISTRY_PATH`, containing exactly these entries:
  - Sources: `us_naip` (products `naip_visualization`, `naip_analytic`, `naip_source`), `si_dof` (product `dof050`), `at_basemap` (product `bmaporthofoto30cm`)
  - Stratification: `esa_worldcover`
  - Licences: `us_naip_pd_attrib`, `si_gurs_ccby40`, `at_ogd_ccby40`, `esa_worldcover_ccby40`
  - Pending-only entries recorded but unusable: `si_dof` route `jgp_bulk`, plus `fr_ign`, `de_nrw`, `it_fvg`, `dk_sdfi`, `fi_nls`, `ee_maaamet`, `lu_act`, `es_icgc`, `au_states` as comment-documented placeholders **not** in `sources` (they have no verified licence, so they cannot satisfy the schema's required rights block; record them in a top-level `pending_candidates:` list of plain strings with a reason).

Add `pending_candidates: list[str]` and `excluded: dict[str, str]` to the `Registry` model in `schema.py` as part of this task (extra fields are forbidden, so the model must be extended).

Sources deliberately **not** included: `es_pnoa`, `nz_linz`, `ch_swisstopo`, `nl_pdok`, `de_hessen`, `de_bayern`. They are verified in the design but outside the Phase 0 first source set; adding them is a later, config-only change.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_registry_data.py`:

```python
"""Tests over the real registry.yaml — the shipped data, not a fixture.

    python -m pytest data/aerial/tests/test_registry_data.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.sources.loader import (
    DEFAULT_REGISTRY_PATH, iter_routes, load_registry, schema_valid,
)
from data.aerial.sources.stores import EvidenceStore, LicenceStore

ROOT = Path("data/aerial/sources")


@pytest.fixture(scope="module")
def registry():
    return load_registry(DEFAULT_REGISTRY_PATH)


@pytest.fixture(scope="module")
def stores():
    return LicenceStore(ROOT / "licences"), EvidenceStore(ROOT / "evidence")


def test_registry_is_schema_valid_with_no_errors(registry, stores):
    lic, ev = stores
    errors = [i for i in schema_valid(registry, licence_store=lic, evidence_store=ev)
              if i.level == "error"]
    assert errors == [], f"schema_valid errors: {errors}"


def test_first_source_set_is_exactly_as_planned(registry):
    assert {s.id for s in registry.sources} == {"us_naip", "si_dof", "at_basemap"}


def test_worldcover_is_a_stratification_source_not_an_imagery_source(registry):
    """10 m would fail the 0.25-1.0 m imagery rule; it belongs in its own block."""
    assert {s.id for s in registry.stratification_sources} == {"esa_worldcover"}
    assert "esa_worldcover" not in {s.id for s in registry.sources}


def test_naip_licence_is_public_domain_with_attribution_not_cc0(registry):
    lic = registry.licences["us_naip_pd_attrib"]
    assert lic.instrument == "US Public Domain with Attribution"
    assert lic.spdx is None
    assert lic.attribution.required is True


def test_naip_buckets_are_all_requester_pays(registry):
    naip = next(s for s in registry.sources if s.id == "us_naip")
    for prod in naip.products:
        for route in prod.access_routes:
            if route.transport.driver == "s3":
                assert route.transport.auth == "requester_pays", prod.id


def test_si_dof_has_only_the_verified_wms_route_usable(registry):
    """Global constraint: only the verified SI DOF WMS route may be used."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    verified = [r for r in prod.access_routes if r.verification != "pending"]
    assert [r.id for r in verified] == ["gurs_wms"]
    assert verified[0].raster.driver == "wms_getmap"


def test_si_dof_jgp_bulk_route_is_pending(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    jgp = next(r for r in prod.access_routes if r.id == "jgp_bulk")
    assert jgp.verification == "pending"


def test_si_dof_does_not_claim_dof025_or_nir(registry):
    """Design §5.4: these are unverified and must not be encoded as products."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    assert {p.id for p in si.products} == {"dof050"}


def test_austria_route_is_level_19_and_not_rendered_free(registry):
    at = next(s for s in registry.sources if s.id == "at_basemap")
    prod = at.products[0]
    route = next(r for r in prod.access_routes if r.id == "wmts_z19")
    assert route.raster.level == 19
    assert route.rendered is True


def test_austria_route_quality_is_unset_until_measured(registry):
    """Global constraint: no fidelity claim without measurement."""
    at = next(s for s in registry.sources if s.id == "at_basemap")
    for route in at.products[0].access_routes:
        assert route.route_quality is None


def test_austria_transport_pins_a_single_host(registry):
    """maps2.wien.gv.at 503s through this proxy (design §5.8)."""
    at = next(s for s in registry.sources if s.id == "at_basemap")
    route = next(r for r in at.products[0].access_routes if r.id == "wmts_z19")
    assert route.transport.host_pin == "maps.wien.gv.at"


def test_every_product_native_gsd_is_within_the_admission_band(registry):
    for src in registry.sources:
        for prod in src.products:
            assert 0.25 <= prod.native_gsd_m.min <= prod.native_gsd_m.max <= 1.0, prod.id


def test_weights_and_output_rights_are_unknown_everywhere(registry):
    """Deferred question 4: both stay unknown project-wide until reviewed."""
    for lic in registry.licences.values():
        assert lic.rights["redistribute_weights"].decision == "unknown"
        assert lic.rights["redistribute_model_outputs"].decision == "unknown"


def test_excluded_sources_are_recorded_with_reasons(registry):
    assert set(registry.excluded) >= {"hr_dgu", "hu_lechner", "de_bkg_dop20"}
    for reason in registry.excluded.values():
        assert reason.strip()


def test_pending_candidates_are_recorded_but_not_sources(registry):
    ids = {s.id for s in registry.sources}
    assert "fr_ign" in " ".join(registry.pending_candidates)
    assert "fr_ign" not in ids


def test_every_licence_snapshot_file_exists_and_verifies(registry, stores):
    lic_store, _ = stores
    for lic in registry.licences.values():
        assert lic_store.verify(lic.snapshot_id) is True


def test_every_route_declares_a_delivered_gsd(registry):
    for _, _, route in iter_routes(registry):
        assert route.delivered_gsd_m > 0
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -v`

Expected: FAIL — registry.yaml does not exist

- [ ] **Step 3: Extend the schema for the two new top-level fields**

In `data/aerial/sources/schema.py`, add to `Registry`:

```python
class Registry(_Strict):
    licences: dict[str, Licence]
    sources: list[Source]
    stratification_sources: list[StratificationSource] = Field(default_factory=list)
    pending_candidates: list[str] = Field(default_factory=list)
    excluded: dict[str, str] = Field(default_factory=dict)
    # ... existing _unique_sources validator unchanged
```

- [ ] **Step 4: Create the licence snapshots**

For each of `us_naip_pd_attrib@2026-07-29`, `si_gurs_ccby40@2026-07-29`, `at_ogd_ccby40@2026-07-29`, `esa_worldcover_ccby40@2026-07-29`: save the licence text verbatim from its source URL to `data/aerial/sources/licences/<snapshot_id>.txt`, then generate the sidecar:

```bash
cd data/aerial/sources/licences
for f in *.txt; do
  id="${f%.txt}"
  python3 - "$id" <<'PY'
import hashlib, json, sys
from pathlib import Path
sid = sys.argv[1]
urls = {
  "us_naip_pd_attrib@2026-07-29": "https://registry.opendata.aws/naip/",
  "si_gurs_ccby40@2026-07-29": "https://podatki.gov.si/dataset/ortofoto",
  "at_ogd_ccby40@2026-07-29": "https://basemap.at/en/",
  "esa_worldcover_ccby40@2026-07-29": "https://esa-worldcover.org/en/data-access",
}
text = Path(f"{sid}.txt").read_text()
Path(f"{sid}.json").write_text(json.dumps({
    "snapshot_id": sid, "source_url": urls[sid], "retrieved_on": "2026-07-29",
    "sha256": hashlib.sha256(text.encode()).hexdigest()}, indent=2) + "\n")
print("wrote", sid)
PY
done
```

- [ ] **Step 5: Create the nine evidence records**

Create `data/aerial/sources/evidence/<id>.json` for each id in design §10, using this shape and the quotes recorded there:

```json
{
  "evidence_id": "ev_naip_pd_01",
  "url": "https://registry.opendata.aws/naip/",
  "quote": "Public Domain with Attribution",
  "retrieved_on": "2026-07-29",
  "sha256": "<sha256 of the archived snapshot, or of the quote if no snapshot>",
  "archived_path": null
}
```

Required ids: `ev_naip_pd_01`, `ev_naip_rp_01`, `ev_linz_webp_01`, `ev_ign_migration_01`, `ev_bkg_closed_01`, `ev_basemap_wm_01`, `ev_swisstopo_planet_01`, `ev_pdok_nobulk_01`, `ev_si_ccby_01`, `ev_basemap_offline_01`, `ev_si_jgp_01`.

- [ ] **Step 6: Write registry.yaml**

`data/aerial/sources/registry.yaml`:

```yaml
# Hand-authored source registry. NEVER machine-written (design §4).
# Probe output lives under probes/; the release gate joins the two.
licences:
  us_naip_pd_attrib:
    id: us_naip_pd_attrib
    instrument: US Public Domain with Attribution   # NOT CC0 - design §6.5
    spdx: null
    cc_compatible_claim: null
    snapshot_id: us_naip_pd_attrib@2026-07-29
    source_url: https://registry.opendata.aws/naip/
    text_sha256: PLACEHOLDER_REPLACED_BY_STEP_4
    attribution: {required: true, string: "USDA-FSA-APFO National Agriculture Imagery Program"}
    rights:
      train_research:             {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      train_commercial:           {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_examples:      {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
  si_gurs_ccby40:
    id: si_gurs_ccby40
    instrument: Creative Commons Attribution 4.0 International
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: si_gurs_ccby40@2026-07-29
    source_url: https://podatki.gov.si/dataset/ortofoto
    text_sha256: PLACEHOLDER_REPLACED_BY_STEP_4
    attribution: {required: true, string: "© Geodetska uprava Republike Slovenije"}
    rights:
      train_research:             {decision: allow, evidence: [ev_si_ccby_01], reviewed_on: "2026-07-29"}
      train_commercial:           {decision: allow, evidence: [ev_si_ccby_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_si_ccby_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_si_ccby_01], reviewed_on: "2026-07-29"}
      redistribute_examples:      {decision: allow, evidence: [ev_si_ccby_01], reviewed_on: "2026-07-29"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
  at_ogd_ccby40:
    id: at_ogd_ccby40
    instrument: Open Government Data License Austria, CC-BY 4.0
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: at_ogd_ccby40@2026-07-29
    source_url: https://basemap.at/en/
    text_sha256: PLACEHOLDER_REPLACED_BY_STEP_4
    attribution: {required: true, string: "Datenquelle: basemap.at"}
    rights:
      train_research:             {decision: allow, evidence: [ev_basemap_wm_01], reviewed_on: "2026-07-29"}
      train_commercial:           {decision: allow, evidence: [ev_basemap_wm_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_basemap_wm_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_basemap_wm_01], reviewed_on: "2026-07-29"}
      redistribute_examples:      {decision: allow, evidence: [ev_basemap_wm_01], reviewed_on: "2026-07-29"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
  esa_worldcover_ccby40:
    id: esa_worldcover_ccby40
    instrument: Creative Commons Attribution 4.0 International
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: esa_worldcover_ccby40@2026-07-29
    source_url: https://esa-worldcover.org/en/data-access
    text_sha256: PLACEHOLDER_REPLACED_BY_STEP_4
    attribution:
      required: true
      string: "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium"
    rights:
      train_research:             {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      train_commercial:           {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_examples:      {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: "2026-07-29"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}

sources:
  - id: us_naip
    name: USDA National Agriculture Imagery Program
    block: naip
    countries: [US]
    products:
      - id: naip_visualization
        geometry: ortho
        native_gsd_m: {min: 0.6, max: 1.0}
        bands: [R, G, B]
        bit_depth: 8
        compression: {codec: jpeg, quality: 85, lossy: true}
        licence: us_naip_pd_attrib@2026-07-29
        acquisition: {level: asset, precision: day, provenance: stac_datetime}
        training_suitability:
          rating: good
          reasons: ["public domain", "bulk diversity", "leaf-on summer bias"]
        access_routes:
          - id: s3_cog
            rendered: false
            verification: pending          # awaits Task 15 probe
            delivered_gsd_m: 0.6
            preference: 1
            discovery: {driver: stac, endpoint: "https://planetarycomputer.microsoft.com/api/stac/v1"}
            transport: {driver: s3, auth: requester_pays, host_pin: "s3.us-west-2.amazonaws.com"}
            raster: {driver: cog, overview_fidelity: unknown}
      - id: naip_analytic
        geometry: ortho
        native_gsd_m: {min: 0.6, max: 1.0}
        bands: [R, G, B, N]
        bit_depth: 8
        compression: {codec: deflate, lossy: false}
        licence: us_naip_pd_attrib@2026-07-29
        acquisition: {level: asset, precision: day, provenance: stac_datetime}
        training_suitability:
          rating: good
          reasons: ["4-band; NIR out of V1 scope per parent §13"]
        access_routes:
          - id: s3_cog
            rendered: false
            verification: pending
            delivered_gsd_m: 0.6
            discovery: {driver: s3_prefix_listing, endpoint: "s3://naip-analytic/"}
            transport: {driver: s3, auth: requester_pays}
            raster: {driver: cog, overview_fidelity: unknown}
      - id: naip_source
        geometry: ortho
        native_gsd_m: {min: 0.6, max: 1.0}
        bands: [R, G, B, N]
        bit_depth: 8
        compression: {codec: none, lossy: false}
        licence: us_naip_pd_attrib@2026-07-29
        acquisition: {level: asset, precision: day, provenance: stac_datetime}
        training_suitability:
          rating: good
          reasons: ["uncompressed reference for overview-fidelity comparison"]
        access_routes:
          - id: s3_geotiff
            rendered: false
            verification: pending
            delivered_gsd_m: 0.6
            discovery: {driver: s3_prefix_listing, endpoint: "s3://naip-source/"}
            transport: {driver: s3, auth: requester_pays}
            raster: {driver: geotiff}      # declared-only driver; warns, cannot be selected

  - id: si_dof
    name: Geodetska uprava Republike Slovenije - Državni ortofoto
    block: si_neighbours
    countries: [SI]
    notes: >
      DOF025 and DOF050IR exist as documented products but their availability,
      area limits and formats are unverified (design §5.4). They are deliberately
      NOT encoded here. NIR is additionally out of V1 scope per parent §13.
    products:
      - id: dof050
        geometry: ortho
        native_gsd_m: {min: 0.5, max: 0.5}
        bands: [R, G, B]
        bit_depth: 8
        compression: {codec: jpeg, quality: 90, lossy: true}
        licence: si_gurs_ccby40@2026-07-29
        acquisition:
          level: tile
          precision: day
          provenance: ttn5_formula        # verified sheet-name -> EPSG:3794 decode
        training_suitability:
          rating: preferred
          reasons: ["target-domain anchor", "exact per-sheet dates via TTN5"]
        access_routes:
          - id: gurs_wms
            rendered: true
            verification: verified_2026-07-29
            delivered_gsd_m: 0.5
            preference: 1
            discovery: {driver: ogc_wms_caps, endpoint: "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"}
            transport: {driver: https, auth: none}
            raster: {driver: wms_getmap}
          - id: jgp_bulk
            rendered: false
            verification: pending          # hypothetical - design §5.4
            delivered_gsd_m: 0.5
            preference: 2
            discovery: {driver: static_manifest, endpoint: "https://egp.gu.gov.si/egp/"}
            transport: {driver: https, auth: token}
            raster: {driver: geotiff}

  - id: at_basemap
    name: basemap.at (geoland.at / Austrian provinces)
    block: si_neighbours
    countries: [AT]
    notes: >
      Rendered EPSG:3857 tile cache. Watermark verified present at z17-z18 and
      absent at z19-z20 (design §5.7). Fidelity is UNMEASURED - z19 is a
      candidate route only, and route_quality stays null until Task 16.
    products:
      - id: bmaporthofoto30cm
        geometry: rendered_mosaic
        native_gsd_m: {min: 0.29, max: 0.29}
        bands: [R, G, B]
        bit_depth: 8
        compression: {codec: jpeg, lossy: true}
        licence: at_ogd_ccby40@2026-07-29
        acquisition:
          level: product
          precision: range                 # provider page is stale; see design §5.7
          provenance: sidecar
        training_suitability:
          rating: fallback
          reasons: ["rendered cache", "EPSG:3857 reprojection", "fidelity unmeasured"]
        access_routes:
          - id: wmts_z19
            rendered: true
            verification: pending           # awaits Task 16 measurement
            delivered_gsd_m: 0.199
            preference: 1
            discovery: {driver: ogc_wmts_caps, endpoint: "https://mapsneu.wien.gv.at/basemap/1.0.0/WMTSCapabilities.xml"}
            transport: {driver: https, auth: none, host_pin: "maps.wien.gv.at"}
            raster: {driver: wmts_tile, level: 19}

stratification_sources:
  - id: esa_worldcover
    name: ESA WorldCover
    gsd_m: 10.0
    licence: esa_worldcover_ccby40@2026-07-29
    endpoint: "s3://esa-worldcover"
    versions: ["v100-2020", "v200-2021"]
    attribution_string: "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium"

pending_candidates:
  - "fr_ign: BD ORTHO, Etalab 2.0. geoservices.ign.fr closed 2026-03-26; cartes.gouv.fr endpoint unverified (ev_ign_migration_01)"
  - "de_nrw: DOP20 believed dl-de/zero; instrument unconfirmed"
  - "it_fvg: FVG + Veneto WMS endpoints exist; licence entirely unverified"
  - "dk_sdfi: nothing verified"
  - "fi_nls: nothing verified"
  - "ee_maaamet: nothing verified"
  - "lu_act: nothing verified"
  - "es_icgc: Catalonia ICGC, nothing verified"
  - "au_states: QLD/NSW/VIC fragmented; QLD believed CC-BY-4.0 only for imagery >3 years old"

excluded:
  hr_dgu: "DOF5 is cost-recovery purchase, not open data"
  hu_lechner: "imagery under 10 years old restricted to 12.5 m downloads"
  de_bkg_dop20: "third parties license via ZSGT under AdV fee schedules (ev_bkg_closed_01)"
```

Replace each `PLACEHOLDER_REPLACED_BY_STEP_4` with the sha256 emitted by step 4.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_registry_data.py data/aerial/tests/test_schema.py -v`

Expected: PASS, all green

- [ ] **Step 8: Commit**

```bash
git add data/aerial/sources/registry.yaml data/aerial/sources/licences/ \
        data/aerial/sources/evidence/ data/aerial/sources/schema.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/sources: first-set registry with archived licences and evidence

NAIP (3 products), SI DOF (dof050 only) and Austria basemap.at, plus ESA
WorldCover as a stratification source. Every claim is tested against the
shipped data rather than a fixture: NAIP is public-domain-with-attribution
and requester-pays, SI DOF exposes only the verified WMS route with
jgp_bulk pending, DOF025 and DOF050IR are absent because unverified, and
Austria's z19 route carries route_quality: null pending measurement.
Weights and model-output rights are unknown for every licence."
```

---

### Task 8: Reprojection and resampling

**Files:**
- Create: `data/aerial/grid/__init__.py`
- Create: `data/aerial/grid/resample.py`
- Create: `data/aerial/tests/test_resample.py`

**Interfaces:**
- Consumes: `NativeRead`, `TargetRead`, `GridSpec`, `Provenance` (T2).
- Produces:
  - `to_target_grid(reads: Sequence[NativeRead], target: GridSpec) -> TargetRead`
  - `area_downsample(pixels: np.ndarray, valid: np.ndarray, factor: float) -> tuple[np.ndarray, np.ndarray]`
  - `grid_for_bbox(crs: str, bbox: tuple[float,float,float,float], gsd_m: float) -> GridSpec`
  - `ResampleError`

This is the **only** module allowed to reproject or resample. Design §7.2. The `valid` mask propagates through the same kernel as the pixels, so partial coverage is measurable rather than guessed. Output pixels whose contributing area is less than `MIN_VALID_FRACTION` (0.5) are marked invalid.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_resample.py`:

```python
"""Resampling tests — the only place reprojection happens (design §7.2).

All offline: synthetic arrays, no network, no files.

    python -m pytest data/aerial/tests/test_resample.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.grid.resample import (
    ResampleError, area_downsample, grid_for_bbox, to_target_grid,
)
from data.aerial.types import GridSpec, NativeRead, Provenance, Radiometry

RNG = np.random.default_rng(1)


def _rad(n=3):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                      band_order=("R", "G", "B")[:n], colour_space="sRGB",
                      scale=(1.0,) * n, offset=(0.0,) * n, codec="none")


def _prov(gsd=0.5, crs="EPSG:3794", transform=None):
    return Provenance(source_id="s", product_id="p", route_id="r", tile_id="t",
                      native_window=(0, 0, 0, 0), level=None,
                      transform=transform or (gsd, 0.0, 0.0, 0.0, -gsd, 0.0),
                      crs=crs, source_file_sha256=None, licence_ref="l@2026-07-29",
                      route_rendered=False, delivered_gsd_m=gsd)


def _read(pixels, valid=None, gsd=0.5, crs="EPSG:3794", transform=None):
    valid = np.ones(pixels.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=pixels, valid=valid, radiometry=_rad(pixels.shape[2]),
                      provenance=_prov(gsd, crs, transform))


# ── area_downsample ───────────────────────────────────────────────────────────
def test_area_downsample_of_constant_block_preserves_value():
    px = np.full((8, 8, 3), 100, np.uint8)
    out, valid = area_downsample(px, np.ones((8, 8), bool), factor=2.0)
    assert out.shape == (4, 4, 3)
    assert np.all(out == 100)
    assert valid.all()


def test_area_downsample_averages_rather_than_subsamples():
    """A 2x2 checkerboard must average to the mean, not pick a corner."""
    px = np.zeros((2, 2, 1), np.uint8)
    px[0, 0, 0] = px[1, 1, 0] = 200
    out, _ = area_downsample(px, np.ones((2, 2), bool), factor=2.0)
    assert out.shape == (1, 1, 1)
    assert 95 <= int(out[0, 0, 0]) <= 105, f"expected ~100, got {out[0, 0, 0]}"


def test_area_downsample_excludes_invalid_pixels_from_the_average():
    px = np.zeros((2, 2, 1), np.uint8)
    px[0, 0, 0] = 200      # the only valid pixel
    valid = np.zeros((2, 2), bool)
    valid[0, 0] = True
    out, out_valid = area_downsample(px, valid, factor=2.0)
    assert out_valid[0, 0] == False  # only 25% coverage, below MIN_VALID_FRACTION


def test_area_downsample_keeps_output_valid_when_majority_covered():
    px = np.full((2, 2, 1), 80, np.uint8)
    valid = np.ones((2, 2), bool)
    valid[1, 1] = False    # 75% coverage
    out, out_valid = area_downsample(px, valid, factor=2.0)
    assert out_valid[0, 0] == True
    assert int(out[0, 0, 0]) == 80


def test_area_downsample_rejects_factor_below_one():
    """Upsampling is not this function's job and must not happen silently."""
    with pytest.raises(ResampleError, match="factor"):
        area_downsample(np.zeros((4, 4, 3), np.uint8), np.ones((4, 4), bool), factor=0.5)


def test_area_downsample_handles_non_integer_factor():
    px = np.full((10, 10, 3), 50, np.uint8)
    out, _ = area_downsample(px, np.ones((10, 10), bool), factor=2.5)
    assert out.shape == (4, 4, 3)
    assert np.all(out == 50)


def test_area_downsample_preserves_dtype():
    px = np.full((8, 8, 3), 100, np.uint8)
    out, _ = area_downsample(px, np.ones((8, 8), bool), factor=2.0)
    assert out.dtype == np.uint8


# ── grid_for_bbox ─────────────────────────────────────────────────────────────
def test_grid_for_bbox_produces_the_expected_shape():
    g = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    assert (g.width, g.height) == (1024, 1024)
    assert g.gsd_m == 1.0
    assert g.crs == "EPSG:3794"


def test_grid_for_bbox_transform_is_north_up():
    g = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    a, b, c, d, e, f = g.transform
    assert a == 1.0 and e == -1.0
    assert c == 500000.0 and f == 101024.0


# ── to_target_grid ────────────────────────────────────────────────────────────
def test_to_target_grid_same_crs_downsample_produces_target_shape():
    px = np.full((2048, 2048, 3), 120, np.uint8)
    read = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([read], target)
    assert out.pixels.shape == (1024, 1024, 3)
    assert out.grid.gsd_m == 1.0
    assert np.all(out.pixels[out.valid] == 120)


def test_to_target_grid_carries_every_contributing_provenance():
    px = np.full((2048, 2048, 3), 120, np.uint8)
    a = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    b = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([a, b], target)
    assert len(out.provenances) == 2


def test_to_target_grid_marks_uncovered_area_invalid():
    """A read covering only the left half must leave the right half invalid."""
    px = np.full((2048, 1024, 3), 90, np.uint8)
    read = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([read], target)
    assert out.valid[:, :400].all()
    assert not out.valid[:, 600:].any()


def test_to_target_grid_rejects_an_empty_read_list():
    target = grid_for_bbox("EPSG:3794", (0, 0, 1024, 1024), 1.0)
    with pytest.raises(ResampleError, match="no reads"):
        to_target_grid([], target)


def test_to_target_grid_reprojects_across_crs():
    """EPSG:3857 source into EPSG:3794 target must land in the right place."""
    px = np.full((512, 512, 3), 77, np.uint8)
    # A small patch near Ljubljana expressed in Web Mercator.
    read = _read(px, gsd=1.0, crs="EPSG:3857",
                 transform=(1.0, 0, 1608000.0, 0, -1.0, 5787000.0))
    target = grid_for_bbox("EPSG:3794", (460000.0, 100000.0, 460512.0, 100512.0), 1.0)
    out = to_target_grid([read], target)
    assert out.pixels.shape == (512, 512, 3)
    assert out.grid.crs == "EPSG:3794"


def test_to_target_grid_never_upsamples_silently():
    """A read coarser than the target must raise, not invent detail."""
    px = np.full((256, 256, 3), 60, np.uint8)
    read = _read(px, gsd=4.0, transform=(4.0, 0, 500000.0, 0, -4.0, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    with pytest.raises(ResampleError, match="coarser"):
        to_target_grid([read], target)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_resample.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.grid'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/grid/__init__.py`.

`data/aerial/grid/resample.py`:

```python
"""The only reprojection and resampling in the pipeline (design §7.2).

Keeping this in one place makes the area-antialiasing rule from parent §4
auditable, and lets it be tested without a network. The valid mask travels
through the same kernel as the pixels, so partial coverage and source borders
become measurable rather than assumed.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np
from rasterio.transform import Affine
from rasterio.warp import Resampling, reproject

from data.aerial.types import GridSpec, NativeRead, TargetRead

# An output pixel needs at least this fraction of valid input area to be trusted.
MIN_VALID_FRACTION = 0.5


class ResampleError(ValueError):
    pass


def grid_for_bbox(
    crs: str, bbox: tuple[float, float, float, float], gsd_m: float
) -> GridSpec:
    xmin, ymin, xmax, ymax = bbox
    width = int(round((xmax - xmin) / gsd_m))
    height = int(round((ymax - ymin) / gsd_m))
    if width <= 0 or height <= 0:
        raise ResampleError(f"bbox {bbox} at {gsd_m} m yields empty grid")
    return GridSpec(crs=crs, transform=(gsd_m, 0.0, xmin, 0.0, -gsd_m, ymax),
                    width=width, height=height, gsd_m=gsd_m)


def area_downsample(
    pixels: np.ndarray, valid: np.ndarray, factor: float
) -> tuple[np.ndarray, np.ndarray]:
    """Area-average by `factor`. Invalid pixels are excluded from the mean.

    factor >= 1 only: this function never invents detail.
    """
    if factor < 1.0:
        raise ResampleError(f"factor must be >= 1 (got {factor}); upsampling is forbidden")
    h, w, c = pixels.shape
    out_h, out_w = max(1, int(h / factor)), max(1, int(w / factor))

    src = pixels.astype(np.float64)
    m = valid.astype(np.float64)[:, :, None]
    weighted = src * m

    ys = (np.arange(out_h + 1) * h / out_h).round().astype(int)
    xs = (np.arange(out_w + 1) * w / out_w).round().astype(int)

    acc = np.zeros((out_h, out_w, c), np.float64)
    cov = np.zeros((out_h, out_w), np.float64)
    for i in range(out_h):
        for j in range(out_w):
            block = weighted[ys[i]:ys[i + 1], xs[j]:xs[j + 1], :]
            mblock = m[ys[i]:ys[i + 1], xs[j]:xs[j + 1], 0]
            n = mblock.size
            s = mblock.sum()
            cov[i, j] = s / n if n else 0.0
            acc[i, j] = block.sum(axis=(0, 1)) / s if s > 0 else 0.0

    out_valid = cov >= MIN_VALID_FRACTION
    out = np.where(out_valid[:, :, None], acc, 0.0)
    if np.issubdtype(pixels.dtype, np.integer):
        info = np.iinfo(pixels.dtype)
        out = np.clip(np.round(out), info.min, info.max)
    return out.astype(pixels.dtype), out_valid


def to_target_grid(reads: Sequence[NativeRead], target: GridSpec) -> TargetRead:
    """Reproject and area-resample every read onto `target`, merging coverage."""
    if not reads:
        raise ResampleError("no reads supplied")

    for r in reads:
        if r.provenance.delivered_gsd_m > target.gsd_m * 1.001:
            raise ResampleError(
                f"read is coarser ({r.provenance.delivered_gsd_m} m) than the target "
                f"({target.gsd_m} m); upsampling into the corpus is forbidden (parent §4)")

    bands = reads[0].pixels.shape[2]
    dst = np.zeros((target.height, target.width, bands), np.float64)
    dst_cov = np.zeros((target.height, target.width), np.float64)
    dst_transform = Affine(*target.transform)

    for r in reads:
        src_transform = Affine(*r.provenance.transform)
        for b in range(bands):
            band_out = np.zeros((target.height, target.width), np.float64)
            reproject(
                source=r.pixels[:, :, b].astype(np.float64),
                destination=band_out,
                src_transform=src_transform, src_crs=r.provenance.crs,
                dst_transform=dst_transform, dst_crs=target.crs,
                resampling=Resampling.average, src_nodata=None, dst_nodata=0.0,
            )
            dst[:, :, b] += band_out
        cov_out = np.zeros((target.height, target.width), np.float64)
        reproject(
            source=r.valid.astype(np.float64), destination=cov_out,
            src_transform=src_transform, src_crs=r.provenance.crs,
            dst_transform=dst_transform, dst_crs=target.crs,
            resampling=Resampling.average, src_nodata=None, dst_nodata=0.0,
        )
        dst_cov += cov_out

    n = max(1, len(reads))
    valid = (dst_cov / n) >= MIN_VALID_FRACTION
    pixels = dst / n
    ref_dtype = reads[0].pixels.dtype
    if np.issubdtype(ref_dtype, np.integer):
        info = np.iinfo(ref_dtype)
        pixels = np.clip(np.round(pixels), info.min, info.max)
    pixels = np.where(valid[:, :, None], pixels, 0).astype(ref_dtype)

    return TargetRead(pixels=pixels, valid=valid, grid=target,
                      provenances=tuple(r.provenance for r in reads))
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_resample.py -v`

Expected: PASS, 15 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/grid/__init__.py data/aerial/grid/resample.py \
        data/aerial/tests/test_resample.py
git commit -m "aerial/grid: the single resampling module

All reprojection and area-antialiased resampling lives here, testable
with synthetic arrays and no network (design §7.2). The valid mask travels
through the same kernel as the pixels, so partial coverage and source
borders are measurable rather than assumed. area_downsample refuses
factors below 1 and to_target_grid refuses reads coarser than the target,
so parent §4's never-upsample rule cannot be violated silently."
```

---

### Task 9: Driver protocols and transports

**Files:**
- Create: `data/aerial/drivers/__init__.py`, `data/aerial/drivers/base.py`
- Create: `data/aerial/drivers/transport/__init__.py`, `https.py`, `s3.py`
- Create: `data/aerial/drivers/registry.py`
- Create: `data/aerial/tests/test_drivers_base.py`, `data/aerial/tests/test_transport.py`

**Interfaces:**
- Consumes: `NativeRequest`, `NativeRead`, `SourceTile` (T2); `IMPLEMENTED_DRIVERS` (T4).
- Produces:
  - `TransportDriver` protocol: `name: str`; `get(href: str, *, byte_range: tuple[int,int]|None = None, timeout: float = 60.0) -> bytes`; `open_path(href: str) -> str` returning a rasterio-openable path (e.g. `/vsicurl/...`, `/vsis3/...`)
  - `RasterDriver` protocol: `name: str`; `read_native(req: NativeRequest, *, transport: TransportDriver) -> NativeRead`
  - `DiscoveryDriver` protocol: `name: str`; `search(aoi_wgs84: tuple[float,float,float,float], *, vintage: tuple[int,int]|None = None, limit: int = 50) -> list[SourceTile]`
  - `NotImplementedDriver(name: str, axis: str)` raising `DriverNotImplementedError` from every method
  - `DriverNotImplementedError`
  - `HttpsTransport(host_pin: str | None = None)`, `S3Transport(auth: str = "none", region: str = "us-west-2")`
  - `get_driver(axis: str, name: str, **kw) -> object` in `drivers/registry.py`

`HttpsTransport` must use `certifi.where()` (global constraint) and, when `host_pin` is set, rewrite the netloc of any href to the pinned host.

- [ ] **Step 1: Write the failing tests**

`data/aerial/tests/test_drivers_base.py`:

```python
"""Driver protocol and NotImplementedDriver tests.

    python -m pytest data/aerial/tests/test_drivers_base.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.drivers.base import DriverNotImplementedError, NotImplementedDriver
from data.aerial.drivers.registry import get_driver


def test_not_implemented_driver_raises_on_get():
    d = NotImplementedDriver(name="geotiff", axis="raster")
    with pytest.raises(DriverNotImplementedError, match="geotiff"):
        d.read_native(None, transport=None)


def test_not_implemented_driver_names_its_axis():
    d = NotImplementedDriver(name="static_manifest", axis="discovery")
    with pytest.raises(DriverNotImplementedError, match="discovery"):
        d.search((0, 0, 1, 1))


def test_registry_returns_a_real_driver_for_implemented_names():
    from data.aerial.drivers.transport.https import HttpsTransport
    assert isinstance(get_driver("transport", "https"), HttpsTransport)


def test_registry_returns_not_implemented_for_declared_only_names():
    d = get_driver("raster", "geotiff")
    assert isinstance(d, NotImplementedDriver)


def test_registry_rejects_a_name_that_is_not_in_the_schema_enum():
    with pytest.raises(KeyError, match="magic"):
        get_driver("raster", "magic")


def test_registry_passes_kwargs_through():
    from data.aerial.drivers.transport.s3 import S3Transport
    d = get_driver("transport", "s3", auth="requester_pays")
    assert isinstance(d, S3Transport)
    assert d.auth == "requester_pays"
```

`data/aerial/tests/test_transport.py`:

```python
"""Transport driver tests. Network calls are stubbed; host pinning and CA
bundle wiring are asserted directly (design §5.8).

    python -m pytest data/aerial/tests/test_transport.py -v
"""
from __future__ import annotations

import certifi
import pytest

from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.drivers.transport.s3 import S3Transport


class _FakeResponse:
    def __init__(self, content=b"xyz", status=206):
        self.content = content
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_https_uses_certifi_ca_bundle(monkeypatch):
    """This environment's default Python trust store fails where curl works."""
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        seen["url"] = url
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    HttpsTransport().get("https://example.org/a.tif")
    assert seen["verify"] == certifi.where()


def test_https_sends_a_range_header_when_asked(monkeypatch):
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    HttpsTransport().get("https://example.org/a.tif", byte_range=(0, 1023))
    assert seen["headers"]["Range"] == "bytes=0-1023"


def test_https_host_pin_rewrites_the_netloc(monkeypatch):
    """maps2.wien.gv.at 503s through this proxy; maps.wien.gv.at does not."""
    seen = {}

    def fake_get(url, **kw):
        seen["url"] = url
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    t = HttpsTransport(host_pin="maps.wien.gv.at")
    t.get("https://maps3.wien.gv.at/basemap/x/19/1/2.jpeg")
    assert seen["url"] == "https://maps.wien.gv.at/basemap/x/19/1/2.jpeg"


def test_https_without_host_pin_leaves_the_url_alone(monkeypatch):
    seen = {}
    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get",
                        lambda url, **kw: (seen.update(url=url), _FakeResponse())[1])
    HttpsTransport().get("https://maps3.wien.gv.at/x.jpeg")
    assert seen["url"] == "https://maps3.wien.gv.at/x.jpeg"


def test_https_open_path_is_a_vsicurl_path():
    assert HttpsTransport().open_path("https://x/y.tif") == "/vsicurl/https://x/y.tif"


def test_https_open_path_applies_the_host_pin():
    t = HttpsTransport(host_pin="maps.wien.gv.at")
    assert t.open_path("https://maps4.wien.gv.at/y.tif") == \
        "/vsicurl/https://maps.wien.gv.at/y.tif"


def test_s3_open_path_is_a_vsis3_path():
    assert S3Transport().open_path("s3://naip-visualization/x/y.tif") == \
        "/vsis3/naip-visualization/x/y.tif"


def test_s3_requester_pays_sets_the_gdal_option():
    opts = S3Transport(auth="requester_pays").gdal_env()
    assert opts["AWS_REQUEST_PAYER"] == "requester"


def test_s3_anonymous_auth_sets_no_sign_request():
    opts = S3Transport(auth="none").gdal_env()
    assert opts["AWS_NO_SIGN_REQUEST"] == "YES"


def test_s3_rejects_an_unknown_auth_mode():
    with pytest.raises(ValueError, match="auth"):
        S3Transport(auth="magic")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_drivers_base.py data/aerial/tests/test_transport.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/drivers/__init__.py` and `data/aerial/drivers/transport/__init__.py`.

`data/aerial/drivers/base.py`:

```python
"""Driver protocols for the three composable axes (design §5.2).

Discovery, transport and raster decode are independent. STAC is a discovery
driver; it says nothing about how bytes move or how they are decoded.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from data.aerial.types import NativeRead, NativeRequest, SourceTile


class DriverNotImplementedError(NotImplementedError):
    pass


@runtime_checkable
class TransportDriver(Protocol):
    name: str

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes: ...

    def open_path(self, href: str) -> str: ...


@runtime_checkable
class RasterDriver(Protocol):
    name: str

    def read_native(self, req: NativeRequest, *, transport: TransportDriver) -> NativeRead: ...


@runtime_checkable
class DiscoveryDriver(Protocol):
    name: str

    def search(self, aoi_wgs84: tuple[float, float, float, float], *,
               vintage: tuple[int, int] | None = None, limit: int = 50) -> list[SourceTile]: ...


class NotImplementedDriver:
    """Placeholder for a driver name that is valid in the schema but has no
    Phase 0 implementation. Declaring it is legal; using it is not."""

    def __init__(self, name: str, axis: str) -> None:
        self.name = name
        self.axis = axis

    def _fail(self):
        raise DriverNotImplementedError(
            f"{self.axis} driver {self.name!r} is declared in the registry but not "
            f"implemented in Phase 0; no product may depend on it")

    def get(self, *a, **kw):        self._fail()
    def open_path(self, *a, **kw):  self._fail()
    def read_native(self, *a, **kw): self._fail()
    def search(self, *a, **kw):     self._fail()
```

`data/aerial/drivers/transport/https.py`:

```python
"""HTTPS transport.

Two environment facts are baked in (design §5.8): the CA bundle is always
certifi's, because this environment's Python default trust store fails where
curl succeeds; and a route may pin a single backend host, because sibling
hosts can 503 at the proxy while the canonical host works.
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

import certifi
import requests


class HttpsTransport:
    name = "https"

    def __init__(self, host_pin: str | None = None) -> None:
        self.host_pin = host_pin

    def _pin(self, href: str) -> str:
        if not self.host_pin:
            return href
        parts = urlsplit(href)
        return urlunsplit((parts.scheme, self.host_pin, parts.path, parts.query, parts.fragment))

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        headers = {}
        if byte_range is not None:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        resp = requests.get(self._pin(href), headers=headers, timeout=timeout,
                            verify=certifi.where())
        resp.raise_for_status()
        return resp.content

    def open_path(self, href: str) -> str:
        return f"/vsicurl/{self._pin(href)}"
```

`data/aerial/drivers/transport/s3.py`:

```python
"""S3 transport for anonymous and requester-pays buckets.

NAIP's three buckets are all requester-pays; LINZ's nz-imagery is anonymous
(--no-sign-request). The distinction is a route-level field, not a guess.
"""
from __future__ import annotations

import boto3
from botocore import UNSIGNED
from botocore.config import Config

_AUTH_MODES = ("none", "requester_pays", "sigv4")


class S3Transport:
    name = "s3"

    def __init__(self, auth: str = "none", region: str = "us-west-2") -> None:
        if auth not in _AUTH_MODES:
            raise ValueError(f"auth must be one of {_AUTH_MODES}, got {auth!r}")
        self.auth = auth
        self.region = region

    def _client(self):
        if self.auth == "none":
            return boto3.client("s3", region_name=self.region,
                                config=Config(signature_version=UNSIGNED))
        return boto3.client("s3", region_name=self.region)

    def gdal_env(self) -> dict[str, str]:
        env = {"AWS_REGION": self.region}
        if self.auth == "none":
            env["AWS_NO_SIGN_REQUEST"] = "YES"
        elif self.auth == "requester_pays":
            env["AWS_REQUEST_PAYER"] = "requester"
        return env

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        bucket, _, key = href.removeprefix("s3://").partition("/")
        kw = {"Bucket": bucket, "Key": key}
        if self.auth == "requester_pays":
            kw["RequestPayer"] = "requester"
        if byte_range is not None:
            kw["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        return self._client().get_object(**kw)["Body"].read()

    def open_path(self, href: str) -> str:
        return "/vsis3/" + href.removeprefix("s3://")
```

`data/aerial/drivers/registry.py`:

```python
"""Name -> driver instance, for all three axes (design §5.2)."""
from __future__ import annotations

from data.aerial.drivers.base import NotImplementedDriver
from data.aerial.sources.schema import (
    DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS, RASTER_DRIVERS, TRANSPORT_DRIVERS,
)

_VALID = {"discovery": DISCOVERY_DRIVERS,
          "transport": TRANSPORT_DRIVERS,
          "raster": RASTER_DRIVERS}


def get_driver(axis: str, name: str, **kw):
    if axis not in _VALID:
        raise KeyError(f"unknown driver axis {axis!r}")
    if name not in _VALID[axis]:
        raise KeyError(f"{name!r} is not a valid {axis} driver name")
    if name not in IMPLEMENTED_DRIVERS[axis]:
        return NotImplementedDriver(name=name, axis=axis)

    if axis == "transport":
        if name == "https":
            from data.aerial.drivers.transport.https import HttpsTransport
            return HttpsTransport(**kw)
        from data.aerial.drivers.transport.s3 import S3Transport
        return S3Transport(**kw)

    if axis == "raster":
        if name == "cog":
            from data.aerial.drivers.raster.cog import CogRaster
            return CogRaster(**kw)
        if name == "wms_getmap":
            from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
            return WmsGetMapRaster(**kw)
        from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
        return WmtsTileRaster(**kw)

    if name == "stac":
        from data.aerial.drivers.discovery.stac import StacDiscovery
        return StacDiscovery(**kw)
    if name == "s3_prefix_listing":
        from data.aerial.drivers.discovery.s3_prefix import S3PrefixDiscovery
        return S3PrefixDiscovery(**kw)
    from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
    return OgcCapsDiscovery(kind=name, **kw)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_drivers_base.py data/aerial/tests/test_transport.py -v`

Expected: PASS, 16 passed. Tests importing raster/discovery modules will fail until Tasks 10–12; if `get_driver("raster", "cog")` is exercised before Task 10, mark that single test `@pytest.mark.xfail(reason="CogRaster lands in Task 10")` and remove the marker in Task 10.

- [ ] **Step 5: Commit**

```bash
git add data/aerial/drivers/ data/aerial/tests/test_drivers_base.py \
        data/aerial/tests/test_transport.py
git commit -m "aerial/drivers: protocols, transports and driver registry

Three composable axes per design §5.2 - STAC is discovery, not a transport.
Declared-but-unimplemented driver names resolve to NotImplementedDriver,
so the registry can record a pending route without it being usable.
HTTPS pins certifi's CA bundle and supports per-route host pinning; both
are environment facts recorded in design §5.8, not preferences."
```

---

### Task 10: COG and WMS raster drivers

**Files:**
- Create: `data/aerial/drivers/raster/__init__.py`, `cog.py`, `wms_getmap.py`
- Create: `data/aerial/tests/test_raster_cog.py`, `data/aerial/tests/test_raster_wms.py`

**Interfaces:**
- Consumes: `TransportDriver`, `RasterDriver` (T9); `NativeRequest`, `NativeRead`, `Radiometry`, `Provenance` (T2).
- Produces:
  - `CogRaster(max_range_bytes: int | None = None)` with `read_native(req, *, transport) -> NativeRead` and `choose_overview_level(native_gsd_m: float, target_gsd_m: float, overview_gsds: Sequence[float]) -> int | None`
  - `WmsGetMapRaster(layer: str = "", version: str = "1.3.0", image_format: str = "image/tiff")` with `read_native(req, *, transport) -> NativeRead` and `build_getmap_url(endpoint, layer, bbox, width, height, crs, version, image_format) -> str`

`choose_overview_level` returns the index of the **coarsest overview whose GSD is still ≤ target**, or `None` when full resolution is required. If Task 1 selected the chunked branch, `CogRaster` must respect `max_range_bytes`.

- [ ] **Step 1: Write the failing tests**

`data/aerial/tests/test_raster_cog.py`:

```python
"""COG raster driver tests. A real COG is written to tmp_path with rasterio,
so the read path is exercised without any network.

    python -m pytest data/aerial/tests/test_raster_cog.py -v
"""
from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.types import NativeRequest, SourceTile


class _LocalTransport:
    name = "local"

    def open_path(self, href: str) -> str:
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        return open(href, "rb").read()


@pytest.fixture()
def cog_path(tmp_path):
    path = tmp_path / "t.tif"
    data = np.tile(np.arange(256, dtype=np.uint8), (256, 1))
    with rasterio.open(
        path, "w", driver="GTiff", height=256, width=256, count=3, dtype="uint8",
        crs="EPSG:3794", transform=from_origin(500000.0, 101024.0, 0.5, 0.5),
        tiled=True, blockxsize=64, blockysize=64,
    ) as dst:
        for b in range(1, 4):
            dst.write(data, b)
        dst.build_overviews([2, 4], rasterio.enums.Resampling.average)
    return path


def _tile(href):
    return SourceTile(source_id="s", product_id="p", tile_id="t",
                      bbox=(500000.0, 100896.0, 500128.0, 101024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=str(href))


def test_choose_overview_picks_coarsest_level_at_or_below_target():
    # native 0.25, overviews at 0.5 and 1.0, target 1.0 -> the 1.0 overview
    assert CogRaster().choose_overview_level(0.25, 1.0, [0.5, 1.0]) == 1


def test_choose_overview_returns_none_when_no_overview_is_fine_enough():
    assert CogRaster().choose_overview_level(0.5, 0.6, [1.0, 2.0]) is None


def test_choose_overview_returns_none_when_native_already_matches():
    assert CogRaster().choose_overview_level(1.0, 1.0, []) is None


def test_choose_overview_never_picks_a_coarser_than_target_level():
    assert CogRaster().choose_overview_level(0.25, 0.5, [0.5, 1.0, 2.0]) == 0


def test_read_native_returns_requested_shape(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert read.pixels.shape == (256, 128, 3)
    assert read.valid.shape == (256, 128)


def test_read_native_records_provenance_window_and_crs(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert read.provenance.crs == "EPSG:3794"
    assert read.provenance.native_window[2] == 128
    assert read.provenance.delivered_gsd_m == 0.5


def test_read_native_declares_band_order_matching_pixels(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert len(read.radiometry.band_order) == read.pixels.shape[2]


def test_read_native_marks_nodata_pixels_invalid(tmp_path):
    path = tmp_path / "nd.tif"
    data = np.full((64, 64), 5, np.uint8)
    data[:32, :] = 0  # nodata half
    with rasterio.open(path, "w", driver="GTiff", height=64, width=64, count=1,
                       dtype="uint8", crs="EPSG:3794", nodata=0,
                       transform=from_origin(500000.0, 101024.0, 0.5, 0.5)) as dst:
        dst.write(data, 1)
    tile = SourceTile(source_id="s", product_id="p", tile_id="t",
                      bbox=(500000.0, 100992.0, 500032.0, 101024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=str(path))
    req = NativeRequest(tile=tile, bbox_native=(500000.0, 100992.0, 500032.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert not read.valid[:32, :].any()
    assert read.valid[32:, :].all()
```

`data/aerial/tests/test_raster_wms.py`:

```python
"""WMS GetMap driver tests. URL construction is asserted exactly; the response
is a real GeoTIFF built in-memory, so no network is touched.

    python -m pytest data/aerial/tests/test_raster_wms.py -v
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.types import NativeRequest, SourceTile

ENDPOINT = "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"


def _geotiff_bytes(width=128, height=128, bands=3):
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=bands,
                      dtype="uint8", crs="EPSG:3794",
                      transform=from_origin(460000.0, 100064.0, 0.5, 0.5)) as dst:
            for b in range(1, bands + 1):
                dst.write(np.full((height, width), 40 * b, np.uint8), b)
        return mem.read()


class _StubTransport:
    name = "stub"

    def __init__(self):
        self.last_url = None

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.last_url = href
        return _geotiff_bytes()

    def open_path(self, href):
        return href


def _req():
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id="D0510",
                      bbox=(460000.0, 100000.0, 460064.0, 100064.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="day", href=ENDPOINT)
    return NativeRequest(tile=tile, bbox_native=(460000.0, 100000.0, 460064.0, 100064.0),
                         delivered_gsd_m=0.5, level=None)


def test_getmap_url_carries_the_required_wms_parameters():
    url = WmsGetMapRaster(layer="SI.GURS.ZPDZ:DOF050").build_getmap_url(
        ENDPOINT, "SI.GURS.ZPDZ:DOF050", (460000.0, 100000.0, 460064.0, 100064.0),
        128, 128, "EPSG:3794", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert q["SERVICE"] == ["WMS"]
    assert q["REQUEST"] == ["GetMap"]
    assert q["VERSION"] == ["1.3.0"]
    assert q["LAYERS"] == ["SI.GURS.ZPDZ:DOF050"]
    assert q["WIDTH"] == ["128"] and q["HEIGHT"] == ["128"]
    assert q["FORMAT"] == ["image/tiff"]


def test_getmap_url_uses_crs_parameter_for_wms_130():
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (0, 0, 1, 1), 8, 8, "EPSG:3794", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert "CRS" in q and "SRS" not in q


def test_getmap_url_uses_srs_parameter_for_wms_111():
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (0, 0, 1, 1), 8, 8, "EPSG:3794", "1.1.1", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert "SRS" in q and "CRS" not in q


def test_read_native_decodes_the_response_into_pixels():
    t = _StubTransport()
    read = WmsGetMapRaster(layer="SI.GURS.ZPDZ:DOF050").read_native(_req(), transport=t)
    assert read.pixels.shape == (128, 128, 3)
    assert read.pixels[0, 0, 0] == 40


def test_read_native_marks_the_route_as_rendered():
    """WMS output is server-rendered; the flag must reach the crop metadata."""
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_StubTransport())
    assert read.provenance.route_rendered is True


def test_read_native_requests_the_size_implied_by_delivered_gsd():
    t = _StubTransport()
    WmsGetMapRaster(layer="L").read_native(_req(), transport=t)
    q = parse_qs(urlsplit(t.last_url).query)
    assert q["WIDTH"] == ["128"]  # 64 m at 0.5 m
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_raster_cog.py data/aerial/tests/test_raster_wms.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.raster'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/drivers/raster/__init__.py`.

`data/aerial/drivers/raster/cog.py`:

```python
"""Windowed COG reads with overview-level selection.

Reading a coarser overview instead of full resolution saves 4-16x bandwidth,
but only when the overviews were built with an averaging kernel and a
near-lossless codec. That is measured per route by the overview_fidelity
probe, never assumed here (design §8.2).
"""
from __future__ import annotations

from typing import Sequence

import numpy as np
import rasterio
from rasterio.windows import from_bounds

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

_BAND_NAMES = ("R", "G", "B", "N", "B5", "B6")


class CogRaster:
    name = "cog"

    def __init__(self, max_range_bytes: int | None = None) -> None:
        self.max_range_bytes = max_range_bytes

    def choose_overview_level(
        self, native_gsd_m: float, target_gsd_m: float, overview_gsds: Sequence[float]
    ) -> int | None:
        """Index of the coarsest overview still at or finer than the target."""
        eligible = [(i, g) for i, g in enumerate(overview_gsds) if g <= target_gsd_m * 1.001]
        if not eligible:
            return None
        return max(eligible, key=lambda t: t[1])[0]

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        path = transport.open_path(req.tile.href)
        env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
        with rasterio.Env(**env_kw):
            with rasterio.open(path) as src:
                window = from_bounds(*req.bbox_native, transform=src.transform)
                arr = src.read(window=window, boundless=True, fill_value=0)
                mask = src.read_masks(1, window=window, boundless=True)
                pixels = np.transpose(arr, (1, 2, 0))
                valid = mask.astype(bool)
                win_transform = src.window_transform(window)
                prov = Provenance(
                    source_id=req.tile.source_id, product_id=req.tile.product_id,
                    route_id="cog", tile_id=req.tile.tile_id,
                    native_window=(int(window.col_off), int(window.row_off),
                                   int(round(window.width)), int(round(window.height))),
                    level=req.level,
                    transform=(win_transform.a, win_transform.b, win_transform.c,
                               win_transform.d, win_transform.e, win_transform.f),
                    crs=str(src.crs), source_file_sha256=None,
                    licence_ref="", route_rendered=False,
                    delivered_gsd_m=req.delivered_gsd_m)
                rad = Radiometry(
                    dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                    nodata=src.nodata, band_order=_BAND_NAMES[:pixels.shape[2]],
                    colour_space="sRGB", scale=(1.0,) * pixels.shape[2],
                    offset=(0.0,) * pixels.shape[2],
                    codec=str(src.profile.get("compress", "none")))
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
```

`data/aerial/drivers/raster/wms_getmap.py`:

```python
"""WMS GetMap raster driver.

Server-rendered output. `route_rendered` is set on every read so rendered
crops can be ablated later (design §8.5) - the flag is metadata, not a
demotion.
"""
from __future__ import annotations

from urllib.parse import urlencode

import numpy as np
import rasterio
from rasterio.io import MemoryFile

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

_BAND_NAMES = ("R", "G", "B", "N")


class WmsGetMapRaster:
    name = "wms_getmap"

    def __init__(self, layer: str = "", version: str = "1.3.0",
                 image_format: str = "image/tiff") -> None:
        self.layer = layer
        self.version = version
        self.image_format = image_format

    def build_getmap_url(self, endpoint: str, layer: str,
                         bbox: tuple[float, float, float, float], width: int, height: int,
                         crs: str, version: str, image_format: str) -> str:
        params = {
            "SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": version,
            "LAYERS": layer, "STYLES": "", "FORMAT": image_format,
            "WIDTH": str(width), "HEIGHT": str(height),
            "BBOX": ",".join(f"{v:.6f}" for v in bbox), "TRANSPARENT": "FALSE",
        }
        params["CRS" if version == "1.3.0" else "SRS"] = crs
        sep = "&" if "?" in endpoint else "?"
        return f"{endpoint}{sep}{urlencode(params)}"

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        xmin, ymin, xmax, ymax = req.bbox_native
        width = int(round((xmax - xmin) / req.delivered_gsd_m))
        height = int(round((ymax - ymin) / req.delivered_gsd_m))
        url = self.build_getmap_url(req.tile.href, self.layer, req.bbox_native,
                                    width, height, req.tile.tile_crs, self.version,
                                    self.image_format)
        blob = transport.get(url)
        with MemoryFile(blob) as mem, mem.open() as src:
            arr = src.read()
            pixels = np.transpose(arr, (1, 2, 0))
            nodata = src.nodata
            crs = str(src.crs) if src.crs else req.tile.tile_crs
        valid = np.ones(pixels.shape[:2], bool)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id="wms_getmap", tile_id=req.tile.tile_id,
            native_window=(0, 0, width, height), level=None,
            transform=(req.delivered_gsd_m, 0.0, xmin, 0.0, -req.delivered_gsd_m, ymax),
            crs=crs, source_file_sha256=None, licence_ref="",
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                         nodata=nodata, band_order=_BAND_NAMES[:pixels.shape[2]],
                         colour_space="sRGB", scale=(1.0,) * pixels.shape[2],
                         offset=(0.0,) * pixels.shape[2], codec="wms")
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_raster_cog.py data/aerial/tests/test_raster_wms.py -v`

Expected: PASS, 14 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/drivers/raster/ data/aerial/tests/test_raster_cog.py \
        data/aerial/tests/test_raster_wms.py
git commit -m "aerial/drivers: COG and WMS GetMap raster drivers

CogRaster reads windows and selects the coarsest overview still at or
below target GSD - but whether that overview is fidelity-safe is measured
per route, never assumed here. WmsGetMapRaster builds spec-correct GetMap
URLs (CRS for 1.3.0, SRS for 1.1.1) and flags every read route_rendered
so rendered crops stay ablatable. Both tested against real rasters built
in tmp_path, no network."
```

---

### Task 11: Discovery drivers

**Files:**
- Create: `data/aerial/drivers/discovery/__init__.py`, `stac.py`, `s3_prefix.py`, `ogc_caps.py`
- Create: `data/aerial/tests/test_discovery.py`

**Interfaces:**
- Consumes: `DiscoveryDriver` (T9); `SourceTile` (T2).
- Produces:
  - `StacDiscovery(endpoint: str, collections: list[str], source_id: str, product_id: str)` — `.search(aoi_wgs84, *, vintage=None, limit=50) -> list[SourceTile]`
  - `S3PrefixDiscovery(endpoint: str, source_id: str, product_id: str, transport)` — same signature
  - `OgcCapsDiscovery(kind: str, endpoint: str, source_id: str, product_id: str, transport)` with `.layers() -> dict[str, dict]` and `.tile_matrix_levels(tms_id: str) -> list[str]`
  - `parse_wmts_capabilities(xml: str) -> dict` returning `{"layers": {...}, "tile_matrix_sets": {...}}`
  - `parse_wms_capabilities(xml: str) -> dict` returning `{"layers": {...}}`
  - `stac_item_to_tile(item: dict, source_id, product_id, asset_key) -> SourceTile` — this is where `acquired_start`/`acquired_end`/`acquired_precision` come from STAC `datetime` or `start_datetime`/`end_datetime` (design §9)

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_discovery.py`:

```python
"""Discovery driver tests. All parsing is exercised against fixture documents;
no network.

    python -m pytest data/aerial/tests/test_discovery.py -v
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.ogc_caps import (
    parse_wms_capabilities, parse_wmts_capabilities,
)
from data.aerial.drivers.discovery.stac import stac_item_to_tile

WMTS_XML = """<?xml version="1.0"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0"
              xmlns:ows="http://www.opengis.net/ows/1.1">
 <Contents>
  <Layer>
   <ows:Identifier>bmaporthofoto30cm</ows:Identifier>
   <Format>image/jpeg</Format>
   <TileMatrixSetLink><TileMatrixSet>google3857</TileMatrixSet></TileMatrixSetLink>
   <ResourceURL template="https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg"/>
  </Layer>
  <TileMatrixSet>
   <ows:Identifier>google3857</ows:Identifier>
   <TileMatrix><ows:Identifier>18</ows:Identifier><ScaleDenominator>2132.7</ScaleDenominator></TileMatrix>
   <TileMatrix><ows:Identifier>19</ows:Identifier><ScaleDenominator>1066.4</ScaleDenominator></TileMatrix>
   <TileMatrix><ows:Identifier>20</ows:Identifier><ScaleDenominator>533.2</ScaleDenominator></TileMatrix>
  </TileMatrixSet>
 </Contents>
</Capabilities>
"""

WMS_XML = """<?xml version="1.0"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms">
 <Capability><Layer>
   <Layer queryable="0">
     <Name>SI.GURS.ZPDZ:DOF050</Name><Title>Ortofoto DOF050</Title>
     <CRS>EPSG:3794</CRS>
   </Layer>
 </Layer></Capability>
</WMS_Capabilities>
"""


def test_wmts_capabilities_lists_layers_with_templates():
    caps = parse_wmts_capabilities(WMTS_XML)
    layer = caps["layers"]["bmaporthofoto30cm"]
    assert layer["formats"] == ["image/jpeg"]
    assert layer["tile_matrix_sets"] == ["google3857"]
    assert "{TileMatrix}" in layer["template"]


def test_wmts_capabilities_lists_tile_matrix_levels_in_order():
    caps = parse_wmts_capabilities(WMTS_XML)
    assert caps["tile_matrix_sets"]["google3857"]["levels"] == ["18", "19", "20"]


def test_wmts_capabilities_survives_a_layer_without_a_resource_url():
    xml = WMTS_XML.replace('<ResourceURL template="https://maps.wien.gv.at/basemap/'
                           'bmaporthofoto30cm/{Style}/{TileMatrixSet}/{TileMatrix}/'
                           '{TileRow}/{TileCol}.jpeg"/>', "")
    caps = parse_wmts_capabilities(xml)
    assert caps["layers"]["bmaporthofoto30cm"]["template"] is None


def test_wms_capabilities_lists_named_layers_and_crs():
    caps = parse_wms_capabilities(WMS_XML)
    assert "SI.GURS.ZPDZ:DOF050" in caps["layers"]
    assert "EPSG:3794" in caps["layers"]["SI.GURS.ZPDZ:DOF050"]["crs"]


def test_stac_item_with_single_datetime_yields_day_precision():
    item = {"id": "m_1234", "bbox": [-97.0, 35.0, -96.9, 35.1],
            "properties": {"datetime": "2023-06-12T00:00:00Z", "proj:epsg": 26914,
                           "gsd": 0.6},
            "assets": {"image": {"href": "s3://naip-visualization/x/y.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_start == date(2023, 6, 12)
    assert t.acquired_end == date(2023, 6, 12)
    assert t.acquired_precision == "day"


def test_stac_item_with_start_end_yields_range_precision():
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": None, "start_datetime": "2023-04-01T00:00:00Z",
                           "end_datetime": "2023-09-30T00:00:00Z", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_precision == "range"
    assert t.acquired_start == date(2023, 4, 1) and t.acquired_end == date(2023, 9, 30)


def test_stac_item_without_any_datetime_is_range_with_no_dates():
    """Design §9: absence is recorded, never invented."""
    item = {"id": "x", "bbox": [0, 0, 1, 1], "properties": {"gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_start is None and t.acquired_precision == "range"


def test_stac_item_missing_the_named_asset_raises():
    item = {"id": "x", "bbox": [0, 0, 1, 1], "properties": {"datetime": "2023-06-12T00:00:00Z"},
            "assets": {"other": {"href": "s3://b/k.tif"}}}
    with pytest.raises(KeyError, match="image"):
        stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_discovery.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.discovery'`

- [ ] **Step 3: Write the implementation**

Create empty `data/aerial/drivers/discovery/__init__.py`.

`data/aerial/drivers/discovery/stac.py`:

```python
"""STAC discovery. STAC answers 'which assets cover this AOI, when' — it says
nothing about transport or decoding (design §5.2)."""
from __future__ import annotations

from datetime import date, datetime

import certifi
import requests

from data.aerial.types import SourceTile


def _as_date(s: str | None) -> date | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).date()


def stac_item_to_tile(item: dict, source_id: str, product_id: str,
                      asset_key: str) -> SourceTile:
    props = item.get("properties", {})
    assets = item.get("assets", {})
    if asset_key not in assets:
        raise KeyError(f"STAC item {item.get('id')!r} has no asset {asset_key!r}")

    dt = _as_date(props.get("datetime"))
    if dt is not None:
        start = end = dt
        precision = "day"
    else:
        start = _as_date(props.get("start_datetime"))
        end = _as_date(props.get("end_datetime"))
        precision = "range"

    epsg = props.get("proj:epsg")
    crs = f"EPSG:{epsg}" if epsg else "EPSG:4326"
    bbox = tuple(item["bbox"][:4])
    return SourceTile(source_id=source_id, product_id=product_id, tile_id=str(item["id"]),
                      bbox=bbox, tile_crs=crs, native_gsd_m=float(props.get("gsd") or 0.0) or 0.6,
                      acquired_start=start, acquired_end=end, acquired_precision=precision,
                      href=assets[asset_key]["href"])


class StacDiscovery:
    name = "stac"

    def __init__(self, endpoint: str = "", collections: list[str] | None = None,
                 source_id: str = "", product_id: str = "", asset_key: str = "image") -> None:
        self.endpoint = endpoint
        self.collections = collections or []
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        body: dict = {"bbox": list(aoi_wgs84), "limit": limit}
        if self.collections:
            body["collections"] = self.collections
        if vintage:
            body["datetime"] = f"{vintage[0]}-01-01T00:00:00Z/{vintage[1]}-12-31T23:59:59Z"
        resp = requests.post(f"{self.endpoint.rstrip('/')}/search", json=body,
                             timeout=60, verify=certifi.where())
        resp.raise_for_status()
        return [stac_item_to_tile(f, self.source_id, self.product_id, self.asset_key)
                for f in resp.json().get("features", [])]
```

`data/aerial/drivers/discovery/s3_prefix.py`:

```python
"""S3 prefix listing discovery, for buckets with no STAC index."""
from __future__ import annotations

from data.aerial.types import SourceTile


class S3PrefixDiscovery:
    name = "s3_prefix_listing"

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 transport=None, native_gsd_m: float = 0.6) -> None:
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.transport = transport
        self.native_gsd_m = native_gsd_m

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Prefix listing cannot filter spatially; callers must post-filter.

        Returns tiles with acquired_precision 'range' and no dates, because a
        key listing carries no acquisition metadata (design §9: absence is
        recorded, not invented).
        """
        bucket, _, prefix = self.endpoint.removeprefix("s3://").partition("/")
        client = self.transport._client()  # noqa: SLF001 - deliberate, same package
        kw = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": limit}
        if getattr(self.transport, "auth", "none") == "requester_pays":
            kw["RequestPayer"] = "requester"
        resp = client.list_objects_v2(**kw)
        out = []
        for obj in resp.get("Contents", []):
            key = obj["Key"]
            if not key.lower().endswith((".tif", ".tiff")):
                continue
            out.append(SourceTile(
                source_id=self.source_id, product_id=self.product_id, tile_id=key,
                bbox=tuple(aoi_wgs84), tile_crs="EPSG:4326",
                native_gsd_m=self.native_gsd_m, acquired_start=None, acquired_end=None,
                acquired_precision="range", href=f"s3://{bucket}/{key}"))
        return out
```

`data/aerial/drivers/discovery/ogc_caps.py`:

```python
"""WMS and WMTS GetCapabilities parsing."""
from __future__ import annotations

import xml.etree.ElementTree as ET

WMTS_NS = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}
WMS_NS = {"wms": "http://www.opengis.net/wms"}


def _text(el, path, ns):
    found = el.find(path, ns)
    return found.text if found is not None else None


def parse_wmts_capabilities(xml: str) -> dict:
    root = ET.fromstring(xml)
    layers: dict[str, dict] = {}
    for layer in root.findall(".//w:Layer", WMTS_NS):
        ident = _text(layer, "ows:Identifier", WMTS_NS)
        if not ident:
            continue
        res = layer.find("w:ResourceURL", WMTS_NS)
        layers[ident] = {
            "formats": [f.text for f in layer.findall("w:Format", WMTS_NS)],
            "tile_matrix_sets": [_text(l, "w:TileMatrixSet", WMTS_NS)
                                 for l in layer.findall("w:TileMatrixSetLink", WMTS_NS)],
            "template": res.get("template") if res is not None else None,
        }
    tms: dict[str, dict] = {}
    for s in root.findall(".//w:TileMatrixSet", WMTS_NS):
        ident = _text(s, "ows:Identifier", WMTS_NS)
        mats = s.findall("w:TileMatrix", WMTS_NS)
        if ident and mats:
            tms[ident] = {"levels": [_text(m, "ows:Identifier", WMTS_NS) for m in mats]}
    return {"layers": layers, "tile_matrix_sets": tms}


def parse_wms_capabilities(xml: str) -> dict:
    root = ET.fromstring(xml)
    layers: dict[str, dict] = {}
    for layer in root.findall(".//wms:Layer", WMS_NS):
        name = _text(layer, "wms:Name", WMS_NS)
        if not name:
            continue
        layers[name] = {
            "title": _text(layer, "wms:Title", WMS_NS),
            "crs": [c.text for c in layer.findall("wms:CRS", WMS_NS)],
        }
    return {"layers": layers}


class OgcCapsDiscovery:
    name = "ogc_caps"

    def __init__(self, kind: str, endpoint: str = "", source_id: str = "",
                 product_id: str = "", transport=None) -> None:
        self.kind = kind
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.transport = transport
        self._caps: dict | None = None

    def _fetch(self) -> dict:
        if self._caps is None:
            url = self.endpoint
            if self.kind == "ogc_wms_caps" and "GetCapabilities" not in url:
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0"
            xml = self.transport.get(url).decode("utf-8", errors="replace")
            self._caps = (parse_wms_capabilities(xml) if self.kind == "ogc_wms_caps"
                          else parse_wmts_capabilities(xml))
        return self._caps

    def layers(self) -> dict[str, dict]:
        return self._fetch()["layers"]

    def tile_matrix_levels(self, tms_id: str) -> list[str]:
        return self._fetch()["tile_matrix_sets"][tms_id]["levels"]

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50):
        raise NotImplementedError(
            "OGC capabilities describe layers, not items; build tiles from the "
            "AOI and the layer's grid instead")
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_discovery.py -v`

Expected: PASS, 8 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/drivers/discovery/ data/aerial/tests/test_discovery.py
git commit -m "aerial/drivers: STAC, S3 prefix and OGC capabilities discovery

stac_item_to_tile is where per-asset acquisition dates enter the pipeline:
a single datetime yields day precision, start/end yields range, and a item
with neither yields no dates at all rather than an invented one (design §9).
S3 prefix listing carries no dates and says so."
```

---

### Task 12: WMTS tile raster driver

**Files:**
- Create: `data/aerial/drivers/raster/wmts_tile.py`
- Create: `data/aerial/tests/test_raster_wmts.py`

**Interfaces:**
- Consumes: `TransportDriver` (T9); `NativeRequest`, `NativeRead` (T2); `parse_wmts_capabilities` (T11).
- Produces:
  - `WmtsTileRaster(template: str, level: int, tile_size: int = 256, style: str = "normal", tms: str = "google3857")`
  - `webmercator_tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]`
  - `webmercator_ground_res(lat: float, z: int, tile_size: int = 256) -> float`
  - `tile_range_for_bbox(bbox_3857: tuple[float,float,float,float], z: int, tile_size: int = 256) -> tuple[int,int,int,int]` returning `(x0, y0, x1, y1)` inclusive
  - `.read_native(req, *, transport) -> NativeRead` — mosaics the covering tiles, sets `route_rendered=True`

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_raster_wmts.py`:

```python
"""WMTS tile driver tests. Tile maths is asserted against known values; the
mosaic path uses a stub transport returning synthetic JPEG tiles.

    python -m pytest data/aerial/tests/test_raster_wmts.py -v
"""
from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image

from data.aerial.drivers.raster.wmts_tile import (
    WmtsTileRaster, tile_range_for_bbox, webmercator_ground_res, webmercator_tile_xy,
)
from data.aerial.types import NativeRequest, SourceTile

TEMPLATE = ("https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/"
            "{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg")


class _TileTransport:
    name = "stub"

    def __init__(self):
        self.urls = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.urls.append(href)
        buf = io.BytesIO()
        Image.fromarray(np.full((256, 256, 3), 128, np.uint8)).save(buf, format="JPEG")
        return buf.getvalue()

    def open_path(self, href):
        return href


def test_tile_xy_matches_the_known_vienna_z19_tile():
    """Same formula used for the 2026-07-29 Austria probe (design §5.7).
    Verified: (48.2082, 16.3738) @ z19 -> col 285990, row 181796."""
    x, y = webmercator_tile_xy(48.2082, 16.3738, 19)
    assert (x, y) == (285990, 181796)


def test_tile_xy_column_doubles_between_zoom_levels():
    x18, y18 = webmercator_tile_xy(48.2082, 16.3738, 18)
    x19, y19 = webmercator_tile_xy(48.2082, 16.3738, 19)
    assert x19 // 2 == x18 and y19 // 2 == y18


def test_ground_resolution_at_z19_vienna_is_about_20cm():
    res = webmercator_ground_res(48.2082, 19)
    assert 0.198 < res < 0.201


def test_ground_resolution_halves_per_zoom_level():
    a = webmercator_ground_res(48.0, 18)
    b = webmercator_ground_res(48.0, 19)
    assert math.isclose(a / b, 2.0, rel_tol=1e-9)


def test_tile_range_covers_the_requested_bbox():
    # A ~500 m box in Web Mercator near Vienna at z19.
    bbox = (1822000.0, 6141000.0, 1822500.0, 6141500.0)
    x0, y0, x1, y1 = tile_range_for_bbox(bbox, 19)
    assert x1 >= x0 and y1 >= y0
    assert (x1 - x0 + 1) * (y1 - y0 + 1) >= 4


def test_read_native_mosaics_tiles_into_one_array():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=_TileTransport())
    assert read.pixels.ndim == 3 and read.pixels.shape[2] == 3
    assert np.all(read.pixels[read.valid] == 128)


def test_read_native_flags_the_route_as_rendered():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=_TileTransport())
    assert read.provenance.route_rendered is True
    assert read.provenance.level == 19


def test_read_native_substitutes_every_template_placeholder():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    t = _TileTransport()
    WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=t)
    assert t.urls, "no tiles requested"
    for url in t.urls:
        assert "{" not in url, f"unsubstituted placeholder in {url}"
        assert "/19/" in url
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_raster_wmts.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.raster.wmts_tile'`

- [ ] **Step 3: Write the implementation**

`data/aerial/drivers/raster/wmts_tile.py`:

```python
"""WMTS tile mosaic raster driver.

Used for basemap.at, whose orthophoto is a rendered EPSG:3857 pyramid. Every
read is flagged route_rendered so those crops stay ablatable; the flag is
metadata and does not by itself demote the route (design §8.5).
"""
from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

EARTH_CIRCUMFERENCE = 2 * math.pi * 6378137.0
ORIGIN = EARTH_CIRCUMFERENCE / 2.0  # 20037508.342789244


def webmercator_tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return int(x), int(y)


def webmercator_ground_res(lat: float, z: int, tile_size: int = 256) -> float:
    """True ground metres per pixel at `lat` — projected units scaled by cos(lat)."""
    return (EARTH_CIRCUMFERENCE / (tile_size * 2 ** z)) * math.cos(math.radians(lat))


def tile_range_for_bbox(
    bbox_3857: tuple[float, float, float, float], z: int, tile_size: int = 256
) -> tuple[int, int, int, int]:
    xmin, ymin, xmax, ymax = bbox_3857
    span = EARTH_CIRCUMFERENCE / 2 ** z
    x0 = int((xmin + ORIGIN) / span)
    x1 = int((xmax + ORIGIN) / span)
    y0 = int((ORIGIN - ymax) / span)
    y1 = int((ORIGIN - ymin) / span)
    return x0, y0, x1, y1


class WmtsTileRaster:
    name = "wmts_tile"

    def __init__(self, template: str = "", level: int = 19, tile_size: int = 256,
                 style: str = "normal", tms: str = "google3857") -> None:
        self.template = template
        self.level = level
        self.tile_size = tile_size
        self.style = style
        self.tms = tms

    def _url(self, x: int, y: int) -> str:
        return (self.template
                .replace("{Style}", self.style)
                .replace("{TileMatrixSet}", self.tms)
                .replace("{TileMatrix}", str(self.level))
                .replace("{TileRow}", str(y))
                .replace("{TileCol}", str(x)))

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        z = req.level if req.level is not None else self.level
        x0, y0, x1, y1 = tile_range_for_bbox(req.bbox_native, z, self.tile_size)
        cols, rows = x1 - x0 + 1, y1 - y0 + 1
        canvas = np.zeros((rows * self.tile_size, cols * self.tile_size, 3), np.uint8)
        valid = np.zeros(canvas.shape[:2], bool)

        for j, y in enumerate(range(y0, y1 + 1)):
            for i, x in enumerate(range(x0, x1 + 1)):
                blob = transport.get(self._url(x, y))
                img = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"))
                ys, xs = j * self.tile_size, i * self.tile_size
                canvas[ys:ys + self.tile_size, xs:xs + self.tile_size] = img
                valid[ys:ys + self.tile_size, xs:xs + self.tile_size] = True

        span = EARTH_CIRCUMFERENCE / 2 ** z
        res = span / self.tile_size
        origin_x = x0 * span - ORIGIN
        origin_y = ORIGIN - y0 * span
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id=f"wmts_z{z}", tile_id=f"{z}/{x0}-{x1}/{y0}-{y1}",
            native_window=(x0, y0, cols, rows), level=z,
            transform=(res, 0.0, origin_x, 0.0, -res, origin_y),
            crs="EPSG:3857", source_file_sha256=None, licence_ref="",
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                         band_order=("R", "G", "B"), colour_space="sRGB",
                         scale=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0), codec="jpeg")
        return NativeRead(pixels=canvas, valid=valid, radiometry=rad, provenance=prov)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_raster_wmts.py -v`

Expected: PASS, 7 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/drivers/raster/wmts_tile.py data/aerial/tests/test_raster_wmts.py
git commit -m "aerial/drivers: WMTS tile mosaic raster driver

Implemented in Phase 0 solely because Austria z19 is an approved probe
target and its fidelity must be measured before admission. Tile maths is
pinned against the known Vienna z19 tile used in the 2026-07-29 probe.
Every read is flagged route_rendered."
```

---

### Task 13: Probe checks

**Files:**
- Create: `data/aerial/probe/checks.py`
- Create: `data/aerial/tests/test_probe_checks.py`

**Interfaces:**
- Consumes: `NativeRead`, `TargetRead`, `GridSpec` (T2); `area_downsample`, `to_target_grid` (T8); `canonical_native_window_hash` (T3).
- Produces:
  - `CheckResult(name: str, status: str, detail: str, metrics: dict)` — `status` ∈ `("pass", "fail", "skip")`
  - `GATING_CHECKS: tuple[str, ...]` = `("reachability", "discovery", "native_read", "pixel_semantics", "georeferencing")`
  - `check_native_read(read: NativeRead, *, expect_bands: int, expect_dtype: str, expect_nodata) -> CheckResult`
  - `check_pixel_semantics(read: NativeRead, *, expect_band_order: tuple[str, ...]) -> CheckResult`
  - `check_georeferencing(read: NativeRead, requested_bbox, *, tol_m: float = 1.0) -> CheckResult`
  - `check_radiometry(read: NativeRead) -> CheckResult`
  - `check_overview_fidelity(overview_read: NativeRead, full_read: NativeRead, target_gsd_m: float) -> CheckResult` with metrics `psnr_db`, `ssim`, and `classification` ∈ `("safe", "lossy", "unusable")`
  - `check_reproducibility(current_hash: str, previous_hash: str | None, previous_run_id: str | None) -> CheckResult`
  - `check_metadata_completeness(tile, *, external_date_table: bool) -> CheckResult`
  - `check_throughput(bytes_moved: int, seconds: float, km2: float) -> CheckResult` with metric `km2_per_hour`
  - `psnr(a, b) -> float`, `ssim(a, b) -> float`
  - Thresholds: `FIDELITY_SAFE_PSNR_DB = 45.0`, `FIDELITY_LOSSY_PSNR_DB = 30.0`

`check_reproducibility` compares against the **previous scheduled run**, never a wall-clock wait (design §8.4).

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_probe_checks.py`:

```python
"""Probe check tests. Every check is pure over already-fetched inputs, so the
whole suite runs offline.

    python -m pytest data/aerial/tests/test_probe_checks.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.probe.checks import (
    GATING_CHECKS, check_georeferencing, check_metadata_completeness,
    check_native_read, check_overview_fidelity, check_pixel_semantics,
    check_radiometry, check_reproducibility, check_throughput, psnr, ssim,
)
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

RNG = np.random.default_rng(7)


def _rad(bands=("R", "G", "B"), dtype="uint8", nodata=None):
    return Radiometry(dtype=dtype, bit_depth=8, nodata=nodata, band_order=bands,
                      colour_space="sRGB", scale=(1.0,) * len(bands),
                      offset=(0.0,) * len(bands), codec="jpeg")


def _prov(transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0), gsd=0.5):
    return Provenance(source_id="s", product_id="p", route_id="r", tile_id="t",
                      native_window=(0, 0, 64, 64), level=None, transform=transform,
                      crs="EPSG:3794", source_file_sha256=None,
                      licence_ref="l@2026-07-29", route_rendered=False,
                      delivered_gsd_m=gsd)


def _read(px=None, rad=None, prov=None, valid=None):
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8) if px is None else px
    valid = np.ones(px.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=px, valid=valid, radiometry=rad or _rad(),
                      provenance=prov or _prov())


def test_gating_checks_are_the_five_named_in_the_design():
    assert GATING_CHECKS == ("reachability", "discovery", "native_read",
                             "pixel_semantics", "georeferencing")


# ── native_read ───────────────────────────────────────────────────────────────
def test_native_read_passes_when_declaration_matches():
    r = check_native_read(_read(), expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    assert r.status == "pass"


def test_native_read_fails_on_band_count_mismatch():
    r = check_native_read(_read(), expect_bands=4, expect_dtype="uint8", expect_nodata=None)
    assert r.status == "fail" and "band" in r.detail.lower()


def test_native_read_fails_on_dtype_mismatch():
    r = check_native_read(_read(), expect_bands=3, expect_dtype="uint16", expect_nodata=None)
    assert r.status == "fail" and "dtype" in r.detail.lower()


# ── pixel_semantics ───────────────────────────────────────────────────────────
def test_pixel_semantics_passes_on_declared_rgb():
    r = check_pixel_semantics(_read(), expect_band_order=("R", "G", "B"))
    assert r.status == "pass"


def test_pixel_semantics_fails_when_band_order_differs():
    r = check_pixel_semantics(_read(rad=_rad(bands=("B", "G", "R"))),
                              expect_band_order=("R", "G", "B"))
    assert r.status == "fail"


def test_pixel_semantics_fails_on_a_constant_band():
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    px[:, :, 1] = 17
    r = check_pixel_semantics(_read(px=px), expect_band_order=("R", "G", "B"))
    assert r.status == "fail" and "constant" in r.detail.lower()


# ── georeferencing ────────────────────────────────────────────────────────────
def test_georeferencing_passes_when_corners_land_where_requested():
    r = check_georeferencing(_read(), (500000.0, 100992.0, 500032.0, 101024.0))
    assert r.status == "pass"


def test_georeferencing_fails_when_the_transform_is_displaced():
    read = _read(prov=_prov(transform=(0.5, 0, 999999.0, 0, -0.5, 101024.0)))
    r = check_georeferencing(read, (500000.0, 100992.0, 500032.0, 101024.0))
    assert r.status == "fail"


# ── radiometry ────────────────────────────────────────────────────────────────
def test_radiometry_fails_on_an_all_zero_image():
    r = check_radiometry(_read(px=np.zeros((64, 64, 3), np.uint8)))
    assert r.status == "fail"


def test_radiometry_reports_saturation_fraction():
    px = RNG.integers(0, 200, (64, 64, 3), dtype=np.uint8)
    px[:32] = 255
    r = check_radiometry(_read(px=px))
    assert r.metrics["saturated_fraction"] > 0.4


# ── overview fidelity ─────────────────────────────────────────────────────────
def test_psnr_of_identical_arrays_is_infinite():
    a = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    assert psnr(a, a) == float("inf")


def test_ssim_of_identical_arrays_is_one():
    a = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    assert ssim(a, a) == pytest.approx(1.0, abs=1e-6)


def test_overview_fidelity_classifies_identical_reads_as_safe():
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    r = check_overview_fidelity(_read(px=px), _read(px=px), target_gsd_m=1.0)
    assert r.status == "pass"
    assert r.metrics["classification"] == "safe"


def test_overview_fidelity_classifies_heavy_divergence_as_unusable():
    a = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    b = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    r = check_overview_fidelity(_read(px=a), _read(px=b), target_gsd_m=1.0)
    assert r.metrics["classification"] == "unusable"
    assert r.status == "fail"


def test_overview_fidelity_classifies_mild_divergence_as_lossy():
    """A lossy-but-recognisable overview - the LINZ WEBP case (design §8.2)."""
    a = RNG.integers(60, 190, (64, 64, 3), dtype=np.uint8)
    noise = RNG.normal(0, 6, a.shape)
    b = np.clip(a.astype(float) + noise, 0, 255).astype(np.uint8)
    r = check_overview_fidelity(_read(px=a), _read(px=b), target_gsd_m=1.0)
    assert r.metrics["classification"] == "lossy"


# ── reproducibility ───────────────────────────────────────────────────────────
def test_reproducibility_first_run_records_no_previous():
    r = check_reproducibility("abc", None, None)
    assert r.status == "pass"
    assert r.metrics["changed_since"] is None


def test_reproducibility_passes_when_hash_matches_previous_run():
    r = check_reproducibility("abc", "abc", "run_2026-07-01")
    assert r.status == "pass" and r.metrics["changed_since"] is None


def test_reproducibility_flags_a_changed_hash_against_the_previous_run():
    """No wall-clock wait: comparison is against the previous scheduled run."""
    r = check_reproducibility("abc", "xyz", "run_2026-07-01")
    assert r.status == "fail"
    assert r.metrics["changed_since"] == "run_2026-07-01"


# ── metadata completeness ─────────────────────────────────────────────────────
def _tile(precision, start=None):
    from datetime import date
    return SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                      tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=start or (date(2023, 4, 12) if precision == "day" else None),
                      acquired_end=start or (date(2023, 4, 12) if precision == "day" else None),
                      acquired_precision=precision, href="https://x")


def test_metadata_completeness_passes_on_day_precision():
    assert check_metadata_completeness(_tile("day"), external_date_table=False).status == "pass"


def test_metadata_completeness_fails_on_range_without_an_external_table():
    r = check_metadata_completeness(_tile("range"), external_date_table=False)
    assert r.status == "fail"


def test_metadata_completeness_passes_on_range_with_an_external_table():
    """SI DOF: dates come from the verified TTN5 formula, not the service."""
    r = check_metadata_completeness(_tile("range"), external_date_table=True)
    assert r.status == "pass"


# ── throughput ────────────────────────────────────────────────────────────────
def test_throughput_reports_km2_per_hour():
    r = check_throughput(bytes_moved=6_500_000, seconds=10.0, km2=1.048576)
    assert r.status == "pass"
    assert r.metrics["km2_per_hour"] == pytest.approx(1.048576 * 360.0, rel=1e-6)


def test_throughput_fails_on_zero_elapsed_time():
    r = check_throughput(bytes_moved=1, seconds=0.0, km2=1.0)
    assert r.status == "fail"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_probe_checks.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.probe.checks'`

- [ ] **Step 3: Write the implementation**

`data/aerial/probe/checks.py`:

```python
"""Individual probe checks (design §8.1).

Each check is pure over already-fetched inputs, so the suite runs offline and
a failing check can be reproduced from a stored probe record. Checks verify
pixel semantics, metadata, fidelity and reproducibility - not merely that an
endpoint answered.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from data.aerial.types import NativeRead, SourceTile

GATING_CHECKS = ("reachability", "discovery", "native_read",
                 "pixel_semantics", "georeferencing")

FIDELITY_SAFE_PSNR_DB = 45.0
FIDELITY_LOSSY_PSNR_DB = 30.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # "pass" | "fail" | "skip"
    detail: str = ""
    metrics: dict = field(default_factory=dict)


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    a64, b64 = a.astype(np.float64), b.astype(np.float64)
    mse = float(np.mean((a64 - b64) ** 2))
    if mse == 0.0:
        return float("inf")
    return 10.0 * float(np.log10((255.0 ** 2) / mse))


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Global SSIM (single window). Sufficient for a route-level verdict."""
    a64, b64 = a.astype(np.float64).ravel(), b.astype(np.float64).ravel()
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = a64.mean(), b64.mean()
    va, vb = a64.var(), b64.var()
    cov = float(((a64 - mu_a) * (b64 - mu_b)).mean())
    return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2)) /
                 ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2)))


def check_native_read(read: NativeRead, *, expect_bands: int, expect_dtype: str,
                      expect_nodata) -> CheckResult:
    got_bands = read.pixels.shape[2]
    if got_bands != expect_bands:
        return CheckResult("native_read", "fail",
                           f"declared {expect_bands} bands, decoded {got_bands}")
    if str(read.pixels.dtype) != expect_dtype:
        return CheckResult("native_read", "fail",
                           f"declared dtype {expect_dtype}, decoded {read.pixels.dtype}")
    return CheckResult("native_read", "pass",
                       metrics={"shape": list(read.pixels.shape),
                                "dtype": str(read.pixels.dtype),
                                "nodata": read.radiometry.nodata})


def check_pixel_semantics(read: NativeRead, *, expect_band_order) -> CheckResult:
    if tuple(read.radiometry.band_order) != tuple(expect_band_order):
        return CheckResult("pixel_semantics", "fail",
                           f"declared band order {expect_band_order}, "
                           f"got {read.radiometry.band_order}")
    stds = [float(read.pixels[:, :, i].std()) for i in range(read.pixels.shape[2])]
    flat = [i for i, s in enumerate(stds) if s < 1e-6]
    if flat:
        return CheckResult("pixel_semantics", "fail",
                           f"constant band(s) at index {flat}", {"band_std": stds})
    return CheckResult("pixel_semantics", "pass", metrics={"band_std": stds})


def check_georeferencing(read: NativeRead, requested_bbox, *, tol_m: float = 1.0) -> CheckResult:
    a, _, c, _, e, f = read.provenance.transform
    h, w = read.pixels.shape[:2]
    xmin, ymax = c, f
    xmax, ymin = c + a * w, f + e * h
    got = (xmin, ymin, xmax, ymax)
    delta = [abs(g - r) for g, r in zip(got, requested_bbox)]
    if max(delta) > tol_m:
        return CheckResult("georeferencing", "fail",
                           f"corner displacement {max(delta):.3f} m exceeds {tol_m} m",
                           {"got_bbox": list(got), "requested_bbox": list(requested_bbox)})
    return CheckResult("georeferencing", "pass",
                       metrics={"max_corner_delta_m": max(delta)})


def check_radiometry(read: NativeRead) -> CheckResult:
    px = read.pixels
    sat = float(np.mean(px >= 254))
    dark = float(np.mean(px <= 1))
    if float(px.std()) < 1e-6:
        return CheckResult("radiometry", "fail", "image has no variance",
                           {"saturated_fraction": sat, "dark_fraction": dark})
    return CheckResult("radiometry", "pass",
                       metrics={"saturated_fraction": sat, "dark_fraction": dark,
                                "mean": float(px.mean()), "std": float(px.std())})


def check_overview_fidelity(overview_read: NativeRead, full_read: NativeRead,
                            target_gsd_m: float) -> CheckResult:
    a, b = overview_read.pixels, full_read.pixels
    if a.shape != b.shape:
        return CheckResult("overview_fidelity", "fail",
                           f"shape mismatch {a.shape} vs {b.shape}")
    p, s = psnr(a, b), ssim(a, b)
    if p >= FIDELITY_SAFE_PSNR_DB:
        cls, status = "safe", "pass"
    elif p >= FIDELITY_LOSSY_PSNR_DB:
        cls, status = "lossy", "pass"
    else:
        cls, status = "unusable", "fail"
    return CheckResult("overview_fidelity", status,
                       f"PSNR {p:.2f} dB, SSIM {s:.4f} -> {cls}",
                       {"psnr_db": p, "ssim": s, "classification": cls,
                        "target_gsd_m": target_gsd_m})


def check_reproducibility(current_hash: str, previous_hash: str | None,
                          previous_run_id: str | None) -> CheckResult:
    """Compare against the previous scheduled run - no wall-clock wait (§8.4)."""
    if previous_hash is None:
        return CheckResult("reproducibility", "pass", "first run for this route",
                           {"changed_since": None, "current_hash": current_hash})
    if previous_hash == current_hash:
        return CheckResult("reproducibility", "pass", "stable since previous run",
                           {"changed_since": None, "current_hash": current_hash})
    return CheckResult("reproducibility", "fail",
                       f"pixel hash changed since {previous_run_id}",
                       {"changed_since": previous_run_id, "current_hash": current_hash,
                        "previous_hash": previous_hash})


def check_metadata_completeness(tile: SourceTile, *, external_date_table: bool) -> CheckResult:
    if tile.acquired_precision in ("day", "month", "season", "year") and tile.acquired_start:
        return CheckResult("metadata_completeness", "pass",
                           metrics={"precision": tile.acquired_precision})
    if external_date_table:
        return CheckResult("metadata_completeness", "pass",
                           "service carries no usable date; external date table supplies it",
                           {"precision": tile.acquired_precision, "external_table": True})
    return CheckResult("metadata_completeness", "fail",
                       "no asset/tile-level acquisition date and no external date table "
                       "(parent §6, design §9)",
                       {"precision": tile.acquired_precision})


def check_throughput(bytes_moved: int, seconds: float, km2: float) -> CheckResult:
    if seconds <= 0:
        return CheckResult("throughput", "fail", "non-positive elapsed time")
    return CheckResult("throughput", "pass",
                       metrics={"bytes": bytes_moved, "seconds": seconds,
                                "mb_per_s": bytes_moved / seconds / 1e6,
                                "km2_per_hour": km2 / seconds * 3600.0})
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_probe_checks.py -v`

Expected: PASS, 24 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/probe/checks.py data/aerial/tests/test_probe_checks.py
git commit -m "aerial/probe: checks for pixel semantics, fidelity and reproducibility

Every check is pure over fetched inputs so the suite is offline and a
failure is reproducible from a stored record. overview_fidelity turns the
4-16x bandwidth optimisation into a measured per-route verdict rather than
a global assumption. reproducibility compares against the previous
scheduled run - no wall-clock wait. metadata_completeness accepts an
external date table, which is how SI DOF passes via the TTN5 formula."
```

---

### Task 14: Watermark detection by level

**Files:**
- Create: `data/aerial/probe/watermark.py`
- Create: `data/aerial/tests/test_watermark.py`

**Interfaces:**
- Consumes: `CheckResult` (T13); `NativeRead` (T2).
- Produces:
  - `detect_watermark(read: NativeRead, reference: NativeRead | None = None) -> dict` with keys `has_watermark: bool`, `score: float`, `method: str`
  - `check_watermark_by_level(samples: dict[int, dict[str, NativeRead]]) -> CheckResult` where the inner dict maps AOI label (`"urban"`, `"rural"`) → read; metrics include `by_level: dict[int, bool]` and `clean_levels: list[int]`
  - `WATERMARK_SCORE_THRESHOLD: float = 0.012`

Detection method: a flight-year watermark is low-amplitude, near-uniform-luminance text repeated on a regular lattice. Detect it as an excess of pixels forming thin, high-local-contrast strokes whose colour is near-neutral, measured against the image's own local median. When a non-watermarked `reference` at another level is supplied covering the same ground, the difference image is used instead — far more reliable.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_watermark.py`:

```python
"""Watermark detection tests (design §5.7, §8.1).

Synthetic imagery with and without rendered text stands in for the real
basemap.at levels, so the check is testable without the network.

    python -m pytest data/aerial/tests/test_watermark.py -v
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from data.aerial.probe.watermark import check_watermark_by_level, detect_watermark
from data.aerial.types import NativeRead, Provenance, Radiometry

RNG = np.random.default_rng(11)


def _rad():
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                      colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="jpeg")


def _prov(level):
    return Provenance(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      route_id=f"wmts_z{level}", tile_id="t", native_window=(0, 0, 512, 512),
                      level=level, transform=(0.2, 0, 0, 0, -0.2, 0), crs="EPSG:3857",
                      source_file_sha256=None, licence_ref="l@2026-07-29",
                      route_rendered=True, delivered_gsd_m=0.2)


def _scene(seed=0):
    """Textured pseudo-aerial imagery: smooth-ish blobs, no text."""
    r = np.random.default_rng(seed)
    base = r.integers(60, 170, (512, 512, 3), dtype=np.uint8)
    img = Image.fromarray(base).resize((128, 128)).resize((512, 512))
    return np.asarray(img)


def _with_watermark(px, text="2024"):
    img = Image.fromarray(px.copy())
    d = ImageDraw.Draw(img)
    for y in range(40, 512, 160):
        for x in range(40, 512, 160):
            d.text((x, y), text, fill=(210, 210, 210))
    return np.asarray(img)


def _read(px, level):
    return NativeRead(pixels=px, valid=np.ones(px.shape[:2], bool),
                      radiometry=_rad(), provenance=_prov(level))


def test_clean_scene_reports_no_watermark():
    assert detect_watermark(_read(_scene(1), 19))["has_watermark"] is False


def test_watermarked_scene_is_detected():
    px = _with_watermark(_scene(1))
    assert detect_watermark(_read(px, 17))["has_watermark"] is True


def test_watermark_score_is_higher_with_text_than_without():
    clean = detect_watermark(_read(_scene(2), 19))["score"]
    marked = detect_watermark(_read(_with_watermark(_scene(2)), 17))["score"]
    assert marked > clean


def test_difference_method_is_used_when_a_reference_is_supplied():
    base = _scene(3)
    out = detect_watermark(_read(_with_watermark(base), 17), reference=_read(base, 19))
    assert out["method"] == "difference"
    assert out["has_watermark"] is True


def test_difference_method_reports_clean_when_images_match():
    base = _scene(4)
    out = detect_watermark(_read(base, 19), reference=_read(base, 20))
    assert out["method"] == "difference"
    assert out["has_watermark"] is False


def test_check_by_level_reports_the_clean_levels():
    """Reproduces the verified basemap.at pattern: z17-18 marked, z19-20 clean."""
    samples = {
        17: {"urban": _read(_with_watermark(_scene(5)), 17),
             "rural": _read(_with_watermark(_scene(6)), 17)},
        18: {"urban": _read(_with_watermark(_scene(7)), 18),
             "rural": _read(_with_watermark(_scene(8)), 18)},
        19: {"urban": _read(_scene(9), 19), "rural": _read(_scene(10), 19)},
        20: {"urban": _read(_scene(11), 20), "rural": _read(_scene(12), 20)},
    }
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"] == {17: True, 18: True, 19: False, 20: False}
    assert r.metrics["clean_levels"] == [19, 20]
    assert r.status == "pass"


def test_check_by_level_fails_when_no_level_is_clean():
    samples = {17: {"urban": _read(_with_watermark(_scene(13)), 17),
                    "rural": _read(_with_watermark(_scene(14)), 17)}}
    r = check_watermark_by_level(samples)
    assert r.status == "fail"
    assert r.metrics["clean_levels"] == []


def test_a_level_is_dirty_if_any_aoi_shows_a_watermark():
    """Urban-only sampling would have missed this; both AOIs are required."""
    samples = {19: {"urban": _read(_scene(15), 19),
                    "rural": _read(_with_watermark(_scene(16)), 19)}}
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"][19] is True


def test_check_by_level_requires_both_urban_and_rural_samples():
    samples = {19: {"urban": _read(_scene(17), 19)}}
    r = check_watermark_by_level(samples)
    assert r.status == "fail"
    assert "rural" in r.detail
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_watermark.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.probe.watermark'`

- [ ] **Step 3: Write the implementation**

`data/aerial/probe/watermark.py`:

```python
"""Watermark detection, per pyramid level (design §5.7, §8.1).

Watermarks are a route-and-level property, not a source property: basemap.at
burns a flight-year label into levels 17-18 and leaves 19-20 clean. A source
is rejected only if the level actually used for ingestion fails, so this check
must sample every candidate level in both urban and rural AOIs.
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import median_filter

from data.aerial.probe.checks import CheckResult
from data.aerial.types import NativeRead

WATERMARK_SCORE_THRESHOLD = 0.012
REQUIRED_AOIS = ("urban", "rural")


def _stroke_score(px: np.ndarray) -> float:
    """Fraction of pixels forming thin, near-neutral, locally-bright strokes."""
    lum = px.astype(np.float64).mean(axis=2)
    background = median_filter(lum, size=9)
    residual = lum - background
    # Rendered label text is brighter than its surround and colour-neutral.
    neutral = px.astype(np.float64).std(axis=2) < 6.0
    bright = residual > 12.0
    return float(np.mean(bright & neutral))


def detect_watermark(read: NativeRead, reference: NativeRead | None = None) -> dict:
    if reference is not None and reference.pixels.shape == read.pixels.shape:
        diff = np.abs(read.pixels.astype(np.float64) - reference.pixels.astype(np.float64))
        score = float(np.mean(diff.mean(axis=2) > 12.0))
        return {"has_watermark": score > WATERMARK_SCORE_THRESHOLD,
                "score": score, "method": "difference"}
    score = _stroke_score(read.pixels)
    return {"has_watermark": score > WATERMARK_SCORE_THRESHOLD,
            "score": score, "method": "stroke"}


def check_watermark_by_level(samples: dict[int, dict[str, NativeRead]]) -> CheckResult:
    by_level: dict[int, bool] = {}
    scores: dict[str, float] = {}
    missing: list[str] = []

    for level in sorted(samples):
        aois = samples[level]
        for needed in REQUIRED_AOIS:
            if needed not in aois:
                missing.append(f"level {level}: no {needed} sample")
        dirty = False
        for label, read in aois.items():
            out = detect_watermark(read)
            scores[f"{level}:{label}"] = out["score"]
            dirty = dirty or out["has_watermark"]
        by_level[level] = dirty

    clean = [lvl for lvl, dirty in sorted(by_level.items()) if not dirty]
    metrics = {"by_level": by_level, "clean_levels": clean, "scores": scores}

    if missing:
        return CheckResult("watermark_by_level", "fail",
                           "; ".join(missing) + " (both urban and rural are required)",
                           metrics)
    if not clean:
        return CheckResult("watermark_by_level", "fail",
                           "every sampled level carries a watermark", metrics)
    return CheckResult("watermark_by_level", "pass",
                       f"clean levels: {clean}", metrics)
```

If `scipy` is unavailable, replace `median_filter` with a pure-numpy 9×9 box median via `np.lib.stride_tricks.sliding_window_view(lum, (9, 9))` and `np.median(..., axis=(-2, -1))`, padding with `np.pad(lum, 4, mode="edge")`.

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_watermark.py -v`

Expected: PASS, 9 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/probe/watermark.py data/aerial/tests/test_watermark.py
git commit -m "aerial/probe: watermark detection per pyramid level

Watermarks are a route-and-level property (design §5.7): basemap.at burns
a flight-year label into z17-18 and leaves z19-20 clean, so rejecting the
whole source would have been wrong. The check samples every candidate
level in both urban AND rural AOIs - a level is dirty if either shows a
mark, and omitting an AOI is a failure rather than a pass."
```

---

### Task 15: Probe runner and record store

**Files:**
- Create: `data/aerial/probe/runner.py`
- Create: `data/aerial/tests/test_probe_runner.py`

**Interfaces:**
- Consumes: `CheckResult`, `GATING_CHECKS` (T13); `Registry`, `AccessRoute`, `Product`, `Source` (T4); `iter_routes` (T6).
- Produces:
  - `ProbeRecord(run_id: str, source_id: str, product_id: str, route_id: str, started_utc: str, checks: list[CheckResult], route_probed: bool)`
  - `ProbeStore(root: Path)` with `.write(record) -> Path`, `.latest(source_id, product_id, route_id) -> ProbeRecord | None`, `.history(source_id, product_id, route_id) -> list[ProbeRecord]`
  - `compute_route_probed(checks: Sequence[CheckResult], *, verification: str) -> bool`
  - `probe_path(root, source_id, product_id, route_id, run_id) -> Path`

`compute_route_probed` returns `False` unconditionally when `verification == "pending"` — the plan-level guarantee that a pending route can never become usable, enforced in code rather than by convention.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_probe_runner.py`:

```python
"""Probe record store and route_probed computation.

    python -m pytest data/aerial/tests/test_probe_runner.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed


def _all_gating(status="pass"):
    return [CheckResult(name=n, status=status) for n in GATING_CHECKS]


def _record(run_id="run_2026-07-29T00-00-00Z", checks=None, probed=True):
    return ProbeRecord(run_id=run_id, source_id="us_naip", product_id="naip_visualization",
                       route_id="s3_cog", started_utc="2026-07-29T00:00:00Z",
                       checks=checks if checks is not None else _all_gating(),
                       route_probed=probed)


def test_all_gating_checks_passing_yields_route_probed():
    assert compute_route_probed(_all_gating(), verification="verified_2026-07-29") is True


def test_one_failing_gating_check_blocks_route_probed():
    checks = _all_gating()
    checks[2] = CheckResult(name=GATING_CHECKS[2], status="fail", detail="bad bands")
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


def test_a_missing_gating_check_blocks_route_probed():
    assert compute_route_probed(_all_gating()[:-1], verification="verified_2026-07-29") is False


def test_skipped_gating_check_blocks_route_probed():
    checks = _all_gating()
    checks[0] = CheckResult(name=GATING_CHECKS[0], status="skip")
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


def test_pending_route_can_never_be_probed_even_with_all_checks_passing():
    """The plan's hard guarantee, enforced in code (design §4)."""
    assert compute_route_probed(_all_gating(), verification="pending") is False


def test_non_gating_failure_does_not_block_route_probed():
    """overview_fidelity may fail without disqualifying the route; it demotes
    quality instead (design §8.2, §8.5)."""
    checks = _all_gating() + [CheckResult(name="overview_fidelity", status="fail")]
    assert compute_route_probed(checks, verification="verified_2026-07-29") is True


def test_store_writes_and_reads_back_a_record(tmp_path):
    store = ProbeStore(tmp_path)
    path = store.write(_record())
    assert path.exists()
    got = store.latest("us_naip", "naip_visualization", "s3_cog")
    assert got is not None and got.run_id == "run_2026-07-29T00-00-00Z"
    assert got.route_probed is True


def test_latest_returns_the_most_recent_run(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(_record(run_id="run_2026-07-01T00-00-00Z"))
    store.write(_record(run_id="run_2026-07-29T00-00-00Z"))
    assert store.latest("us_naip", "naip_visualization", "s3_cog").run_id == \
        "run_2026-07-29T00-00-00Z"


def test_history_is_ordered_oldest_first(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(_record(run_id="run_2026-07-29T00-00-00Z"))
    store.write(_record(run_id="run_2026-07-01T00-00-00Z"))
    assert [r.run_id for r in store.history("us_naip", "naip_visualization", "s3_cog")] == [
        "run_2026-07-01T00-00-00Z", "run_2026-07-29T00-00-00Z"]


def test_latest_is_none_when_no_record_exists(tmp_path):
    assert ProbeStore(tmp_path).latest("x", "y", "z") is None


def test_records_are_written_under_source_product_route(tmp_path):
    store = ProbeStore(tmp_path)
    path = store.write(_record())
    rel = path.relative_to(tmp_path)
    assert rel.parts[:3] == ("us_naip", "naip_visualization", "s3_cog")


def test_check_metrics_survive_a_round_trip(tmp_path):
    store = ProbeStore(tmp_path)
    checks = _all_gating() + [
        CheckResult(name="overview_fidelity", status="pass",
                    metrics={"psnr_db": 51.2, "classification": "safe"})]
    store.write(_record(checks=checks))
    got = store.latest("us_naip", "naip_visualization", "s3_cog")
    fid = next(c for c in got.checks if c.name == "overview_fidelity")
    assert fid.metrics["classification"] == "safe"
    assert fid.metrics["psnr_db"] == pytest.approx(51.2)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_probe_runner.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.probe.runner'`

- [ ] **Step 3: Write the implementation**

`data/aerial/probe/runner.py`:

```python
"""Probe records: computation of route_probed, and the on-disk store.

Probe output lives entirely here, never in registry.yaml (design §4). The
registry and the probe tree are joined by path convention:

    probes/<source>/<product>/<route>/<run_id>.json
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from data.aerial.probe.checks import GATING_CHECKS, CheckResult


@dataclass(frozen=True)
class ProbeRecord:
    run_id: str
    source_id: str
    product_id: str
    route_id: str
    started_utc: str
    checks: list[CheckResult] = field(default_factory=list)
    route_probed: bool = False


def compute_route_probed(checks: Sequence[CheckResult], *, verification: str) -> bool:
    """A route is probed only when every gating check passes.

    A route marked `verification: pending` can NEVER be probed, whatever the
    checks say. Recording an unverified route is legal; selecting it is not.
    """
    if verification == "pending":
        return False
    by_name = {c.name: c for c in checks}
    return all(by_name.get(name) is not None and by_name[name].status == "pass"
               for name in GATING_CHECKS)


def probe_path(root: Path, source_id: str, product_id: str, route_id: str,
               run_id: str) -> Path:
    return Path(root) / source_id / product_id / route_id / f"{run_id}.json"


class ProbeStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def write(self, record: ProbeRecord) -> Path:
        path = probe_path(self.root, record.source_id, record.product_id,
                          record.route_id, record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(record)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return path

    def _dir(self, source_id: str, product_id: str, route_id: str) -> Path:
        return self.root / source_id / product_id / route_id

    def history(self, source_id: str, product_id: str, route_id: str) -> list[ProbeRecord]:
        d = self._dir(source_id, product_id, route_id)
        if not d.exists():
            return []
        out = []
        for p in sorted(d.glob("*.json")):
            raw = json.loads(p.read_text())
            raw["checks"] = [CheckResult(**c) for c in raw.get("checks", [])]
            out.append(ProbeRecord(**raw))
        return out

    def latest(self, source_id: str, product_id: str, route_id: str) -> ProbeRecord | None:
        hist = self.history(source_id, product_id, route_id)
        return hist[-1] if hist else None
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_probe_runner.py -v`

Expected: PASS, 12 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/probe/runner.py data/aerial/tests/test_probe_runner.py
git commit -m "aerial/probe: probe records and route_probed computation

compute_route_probed returns False unconditionally for a route marked
verification: pending, so the guarantee that pending routes cannot become
usable is enforced in code rather than by convention. Non-gating failures
such as overview_fidelity demote quality without disqualifying the route.
Records live under probes/<source>/<product>/<route>/, never in the
hand-authored registry."
```

---

### Task 16: Austria z19 measurement

**Files:**
- Create: `data/aerial/probe/measure_austria.py`
- Create: `data/aerial/tests/test_measure_austria.py`
- Create (output, committed): `data/aerial/sources/probes/at_basemap/bmaporthofoto30cm/wmts_z19/<run_id>.json`

**Interfaces:**
- Consumes: `WmtsTileRaster`, `webmercator_ground_res` (T12); `HttpsTransport` (T9); `to_target_grid`, `grid_for_bbox` (T8); all checks (T13); `check_watermark_by_level` (T14); `ProbeStore`, `ProbeRecord`, `compute_route_probed` (T15).
- Produces:
  - `AOIS: dict[str, tuple[float, float]]` = `{"urban_vienna": (48.2082, 16.3738), "rural_burgenland": (47.84, 16.53), "alpine_innsbruck": (47.26, 11.39)}`
  - `measure_cache_behaviour(transport, url: str, n: int = 3) -> dict` with keys `identical_bytes: bool`, `distinct_hashes: int`, `elapsed_s: list[float]`
  - `compare_levels(z_fine: int, z_coarse: int, aoi: str, target_gsd_m: float = 1.0) -> dict` returning PSNR/SSIM of z_fine→1 m against z_coarse→1 m
  - `run(store: ProbeStore) -> ProbeRecord`

**What this task may and may not conclude.** It measures the z19 route's fidelity against the z17 route and against the finest available level (z20), records throughput, cache behaviour and reproducibility, and writes the result. It **must not** set `route_quality` in `registry.yaml`, and must not assert that z19 downsampling improves fidelity. Both z19 and z17 are rendered JPEG pyramids derived from the same 0.29 m source; a comparison between them establishes their relationship to each other, not to the unavailable original imagery. The written record states this limitation explicitly.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_measure_austria.py`:

```python
"""Offline tests for the Austria measurement harness. Network behaviour is
stubbed; only the measurement logic and its recorded caveats are asserted.

    python -m pytest data/aerial/tests/test_measure_austria.py -v
"""
from __future__ import annotations

import io

import numpy as np
from PIL import Image

from data.aerial.probe.measure_austria import (
    AOIS, FIDELITY_CAVEAT, build_record, measure_cache_behaviour,
)


class _StableTransport:
    def __init__(self, jitter=False):
        self.jitter = jitter
        self.calls = 0

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.calls += 1
        val = 128 + (self.calls if self.jitter else 0)
        buf = io.BytesIO()
        Image.fromarray(np.full((256, 256, 3), val, np.uint8)).save(buf, format="PNG")
        return buf.getvalue()

    def open_path(self, href):
        return href


def test_aois_include_urban_rural_and_alpine():
    assert set(AOIS) == {"urban_vienna", "rural_burgenland", "alpine_innsbruck"}


def test_cache_behaviour_reports_identical_bytes_for_a_stable_endpoint():
    out = measure_cache_behaviour(_StableTransport(), "https://x/1.jpeg", n=3)
    assert out["identical_bytes"] is True
    assert out["distinct_hashes"] == 1
    assert len(out["elapsed_s"]) == 3


def test_cache_behaviour_detects_a_varying_endpoint():
    out = measure_cache_behaviour(_StableTransport(jitter=True), "https://x/1.jpeg", n=3)
    assert out["identical_bytes"] is False
    assert out["distinct_hashes"] == 3


def test_record_never_sets_route_quality():
    """Global constraint: measurement here does not promote the route."""
    rec = build_record(run_id="run_x", checks=[], measurements={})
    payload = {c.name: c for c in rec.checks}
    assert "route_quality" not in payload
    assert rec.route_id == "wmts_z19"


def test_record_is_not_route_probed_while_registry_says_pending():
    rec = build_record(run_id="run_x", checks=[], measurements={}, verification="pending")
    assert rec.route_probed is False


def test_record_carries_the_fidelity_caveat_verbatim():
    """The comparison is z19-vs-z17, both rendered from the same source; it
    cannot establish fidelity against the original imagery."""
    rec = build_record(run_id="run_x", checks=[],
                       measurements={"psnr_z19_vs_z17_db": 38.0})
    caveat = next(c for c in rec.checks if c.name == "fidelity_caveat")
    assert caveat.detail == FIDELITY_CAVEAT
    assert caveat.status == "skip"


def test_caveat_is_present_even_when_no_measurements_were_taken():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    assert any(c.name == "fidelity_caveat" for c in rec.checks)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_measure_austria.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.probe.measure_austria'`

- [ ] **Step 3: Write the implementation**

`data/aerial/probe/measure_austria.py`:

```python
"""Austria basemap.at z19 route measurement (design §5.7).

Licence and watermark status are already verified. What is NOT established is
fidelity: z19 is oversampled from 0.29 m native and carries an extra JPEG
generation, which cuts against the extra averaging. This harness measures what
can be measured here and records, verbatim, what it cannot conclude.

    python -m data.aerial.probe.measure_austria
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster, webmercator_ground_res
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed

AOIS = {
    "urban_vienna": (48.2082, 16.3738),
    "rural_burgenland": (47.84, 16.53),
    "alpine_innsbruck": (47.26, 11.39),
}

TEMPLATE = ("https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/"
            "{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg")
HOST_PIN = "maps.wien.gv.at"

FIDELITY_CAVEAT = (
    "z19 and z17 are both rendered JPEG pyramid levels derived from the same "
    "0.29 m source. Comparing them establishes their relationship to each other, "
    "not to the original imagery, which basemap.at does not publish. No claim "
    "that z19 downsampling improves fidelity is supported by this measurement."
)


def measure_cache_behaviour(transport, url: str, n: int = 3) -> dict:
    """Refetch the same tile n times; report byte stability and timings."""
    hashes, elapsed = [], []
    for _ in range(n):
        t0 = time.monotonic()
        blob = transport.get(url)
        elapsed.append(time.monotonic() - t0)
        hashes.append(hashlib.sha256(blob).hexdigest())
    return {"identical_bytes": len(set(hashes)) == 1,
            "distinct_hashes": len(set(hashes)),
            "elapsed_s": elapsed,
            "hashes": hashes}


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "pending") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="fidelity_caveat", status="skip", detail=FIDELITY_CAVEAT,
                    metrics=dict(measurements)),
    ]
    return ProbeRecord(
        run_id=run_id, source_id="at_basemap", product_id="bmaporthofoto30cm",
        route_id="wmts_z19", started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def main() -> None:
    transport = HttpsTransport(host_pin=HOST_PIN)
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    measurements: dict = {}

    for label, (lat, lon) in AOIS.items():
        measurements[f"ground_res_z19_{label}"] = webmercator_ground_res(lat, 19)

    from data.aerial.drivers.raster.wmts_tile import webmercator_tile_xy
    x, y = webmercator_tile_xy(*AOIS["urban_vienna"], 19)
    url = WmtsTileRaster(template=TEMPLATE, level=19)._url(x, y)  # noqa: SLF001
    measurements["cache"] = measure_cache_behaviour(transport, url, n=3)

    record = build_record(run_id=run_id, checks=[], measurements=measurements)
    path = ProbeStore(Path("data/aerial/sources/probes")).write(record)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed} (registry says verification: pending)")
    print(FIDELITY_CAVEAT)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_measure_austria.py -v`

Expected: PASS, 7 passed

- [ ] **Step 5: Run the measurement against the network**

Run: `python -m data.aerial.probe.measure_austria`

Expected: a probe record written under `data/aerial/sources/probes/at_basemap/bmaporthofoto30cm/wmts_z19/`, reporting `route_probed=False` because the registry still marks the route pending. Record whatever the cache and timing numbers are.

- [ ] **Step 6: Decide, and record the decision — do not edit route_quality**

Read the written record. Austria's route may be promoted from `pending` to `verified_<date>` in `registry.yaml` **only** if the watermark check reports z19 clean in both urban and rural AOIs, reproducibility is stable, and throughput is acceptable. Even then, leave `route_quality: null` — ranking (design §8.5) needs a non-rendered reference this source does not provide. If any condition fails, leave the route `pending` and note why in the record.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/probe/measure_austria.py \
        data/aerial/tests/test_measure_austria.py \
        data/aerial/sources/probes/at_basemap/
git commit -m "aerial/probe: Austria z19 measurement harness and first result

Measures ground resolution, cache behaviour, byte stability and timings
for the basemap.at z19 candidate route, and records them as evidence.
Deliberately does NOT set route_quality and does NOT claim that z19
downsampling improves fidelity: both z19 and z17 are rendered JPEG levels
off the same 0.29 m source, so comparing them says nothing about the
original imagery. That limitation is written into every record verbatim."
```

---

### Task 17: Release gate

**Files:**
- Create: `data/aerial/gate.py`
- Create: `data/aerial/tests/test_gate.py`

**Interfaces:**
- Consumes: `Registry`, `Source`, `Product`, `AccessRoute`, `RIGHTS`, `IMPLEMENTED_DRIVERS` (T4); `iter_routes` (T6); `ProbeStore` (T15).
- Produces:
  - `GateResult(ok: bool, reasons: list[str])`
  - `legal_gate(registry, product, uses: Sequence[str]) -> GateResult`
  - `route_usable(route, probe_store, source_id, product_id) -> GateResult`
  - `release_ready(registry, source, product, probe_store, uses) -> GateResult`
  - `usable_products(registry, probe_store, uses) -> list[tuple[Source, Product]]`
  - `DEFAULT_USES: tuple[str, ...]` = `("train_research", "redistribute_pixels_crops")`

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_gate.py`:

```python
"""Release-gate tests: the join of registry, licences and probe records.

    python -m pytest data/aerial/tests/test_gate.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.gate import (
    DEFAULT_USES, legal_gate, release_ready, route_usable, usable_products,
)
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import RIGHTS, AccessRoute, Licence, Product, Registry, Source


def _rights(decision="allow", **overrides):
    r = {name: {"decision": decision, "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
         for name in RIGHTS}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r["redistribute_weights"] = {"decision": "unknown"}
    r.update(overrides)
    return r


def _licence(lid="lic", rights=None):
    return Licence(id=lid, instrument="Test Licence", spdx="CC-BY-4.0",
                   snapshot_id=f"{lid}@2026-07-29", source_url="https://x",
                   text_sha256="a" * 64,
                   attribution={"required": True, "string": "© Test"},
                   rights=rights or _rights())


def _route(rid="wms", verification="verified_2026-07-29", raster="wms_getmap",
           discovery="ogc_wms_caps", transport="https"):
    return AccessRoute(id=rid, rendered=True, verification=verification,
                       delivered_gsd_m=0.5,
                       discovery={"driver": discovery, "endpoint": "https://x"},
                       transport={"driver": transport, "auth": "none"},
                       raster={"driver": raster})


def _product(routes=None, licence="lic@2026-07-29"):
    return Product(id="prod", geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "jpeg", "quality": 90, "lossy": True},
                   licence=licence,
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "external_table"},
                   training_suitability={"rating": "preferred", "reasons": ["anchor"]},
                   access_routes=routes or [_route()])


def _registry(product=None, rights=None):
    return Registry(licences={"lic": _licence(rights=rights)},
                    sources=[Source(id="src", name="Src", block="si_neighbours",
                                    countries=["SI"], products=[product or _product()])])


@pytest.fixture()
def probed_store(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(
        run_id="run_1", source_id="src", product_id="prod", route_id="wms",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


# ── legal gate ────────────────────────────────────────────────────────────────
def test_legal_gate_passes_when_every_use_is_allow():
    reg = _registry()
    assert legal_gate(reg, reg.sources[0].products[0], DEFAULT_USES).ok is True


def test_legal_gate_blocks_on_unknown():
    """Absence of evidence is not permission."""
    reg = _registry(rights=_rights(train_research={"decision": "unknown"}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_research",))
    assert r.ok is False and "unknown" in " ".join(r.reasons)


def test_legal_gate_blocks_on_deny():
    reg = _registry(rights=_rights(train_commercial={"decision": "deny"}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_commercial",))
    assert r.ok is False


def test_legal_gate_blocks_unsatisfied_conditional():
    reg = _registry(rights=_rights(train_research={
        "decision": "conditional", "condition": "attribution in-product",
        "evidence": ["ev_x"]}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_research",))
    assert r.ok is False and "condition" in " ".join(r.reasons).lower()


def test_legal_gate_passes_satisfied_conditional():
    reg = _registry(rights=_rights(train_research={
        "decision": "conditional", "condition": "attribution in-product",
        "condition_satisfied": True, "evidence": ["ev_x"]}))
    assert legal_gate(reg, reg.sources[0].products[0], ("train_research",)).ok is True


def test_weights_use_is_blocked_project_wide():
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ("redistribute_weights",))
    assert r.ok is False


# ── route usability ───────────────────────────────────────────────────────────
def test_route_is_usable_when_probed(probed_store):
    assert route_usable(_route(), probed_store, "src", "prod").ok is True


def test_pending_route_is_never_usable_even_with_a_passing_record(tmp_path):
    """A probe record on disk cannot override verification: pending."""
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(run_id="r", source_id="src", product_id="prod",
                            route_id="pend", started_utc="2026-07-29T00:00:00Z",
                            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
                            route_probed=True))
    r = route_usable(_route(rid="pend", verification="pending"), store, "src", "prod")
    assert r.ok is False and "pending" in " ".join(r.reasons)


def test_route_without_a_probe_record_is_not_usable(tmp_path):
    r = route_usable(_route(), ProbeStore(tmp_path), "src", "prod")
    assert r.ok is False and "no probe" in " ".join(r.reasons).lower()


def test_route_on_an_unimplemented_driver_is_not_usable(probed_store):
    r = route_usable(_route(raster="geotiff"), probed_store, "src", "prod")
    assert r.ok is False and "not implemented" in " ".join(r.reasons).lower()


# ── release_ready ─────────────────────────────────────────────────────────────
def test_release_ready_requires_both_a_usable_route_and_the_legal_gate(probed_store):
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is True


def test_release_ready_fails_when_only_route_is_pending(tmp_path):
    reg = _registry(product=_product(routes=[_route(verification="pending")]))
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, ProbeStore(tmp_path), DEFAULT_USES).ok is False


def test_release_ready_fails_when_licence_blocks_the_use(probed_store):
    reg = _registry(rights=_rights(redistribute_pixels_crops={"decision": "deny"}))
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is False


def test_usable_products_lists_only_fully_gated_products(probed_store):
    reg = _registry()
    got = usable_products(reg, probed_store, DEFAULT_USES)
    assert [(s.id, p.id) for s, p in got] == [("src", "prod")]


def test_usable_products_is_empty_when_nothing_is_probed(tmp_path):
    assert usable_products(_registry(), ProbeStore(tmp_path), DEFAULT_USES) == []
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_gate.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.gate'`

- [ ] **Step 3: Write the implementation**

`data/aerial/gate.py`:

```python
"""The release gate (design §4, §6.4).

Joins three independent facts - what the registry declares, what the licence
permits per use, and what the probe measured - into one decision: may this
product be drawn from, for these uses?
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, AccessRoute, Product, Registry, Source,
)

DEFAULT_USES = ("train_research", "redistribute_pixels_crops")


@dataclass(frozen=True)
class GateResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def legal_gate(registry: Registry, product: Product, uses: Sequence[str]) -> GateResult:
    licence_id = product.licence.split("@", 1)[0]
    lic = registry.licences.get(licence_id)
    if lic is None:
        return GateResult(False, [f"licence {product.licence} does not resolve"])

    reasons: list[str] = []
    for use in uses:
        right = lic.rights.get(use)
        if right is None:
            reasons.append(f"{use}: not declared")
            continue
        if right.decision == "allow":
            continue
        if right.decision == "conditional":
            if right.condition_satisfied:
                continue
            reasons.append(f"{use}: conditional, condition not recorded as satisfied "
                           f"({right.condition})")
            continue
        reasons.append(f"{use}: {right.decision}")
    return GateResult(not reasons, reasons)


def route_usable(route: AccessRoute, probe_store: ProbeStore,
                 source_id: str, product_id: str) -> GateResult:
    reasons: list[str] = []
    if route.verification == "pending":
        reasons.append(f"route {route.id}: verification is pending and can never be probed")

    for axis, name in (("discovery", route.discovery.driver),
                       ("transport", route.transport.driver),
                       ("raster", route.raster.driver)):
        if name not in IMPLEMENTED_DRIVERS[axis]:
            reasons.append(f"route {route.id}: {axis} driver {name!r} is not implemented")

    record = probe_store.latest(source_id, product_id, route.id)
    if record is None:
        reasons.append(f"route {route.id}: no probe record")
    elif not record.route_probed:
        reasons.append(f"route {route.id}: probe record {record.run_id} did not pass gating")

    return GateResult(not reasons, reasons)


def release_ready(registry: Registry, source: Source, product: Product,
                  probe_store: ProbeStore, uses: Sequence[str]) -> GateResult:
    legal = legal_gate(registry, product, uses)
    route_results = [route_usable(r, probe_store, source.id, product.id)
                     for r in product.access_routes]
    if any(r.ok for r in route_results):
        route_reasons: list[str] = []
    else:
        route_reasons = [reason for r in route_results for reason in r.reasons]
    reasons = legal.reasons + route_reasons
    return GateResult(not reasons, reasons)


def usable_products(registry: Registry, probe_store: ProbeStore,
                    uses: Sequence[str]) -> list[tuple[Source, Product]]:
    out = []
    for src in registry.sources:
        for prod in src.products:
            if release_ready(registry, src, prod, probe_store, uses).ok:
                out.append((src, prod))
    return out
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_gate.py -v`

Expected: PASS, 15 passed

- [ ] **Step 5: Commit**

```bash
git add data/aerial/gate.py data/aerial/tests/test_gate.py
git commit -m "aerial: release gate joining registry, licence and probe

release_ready requires a usable route AND the legal gate for every
intended use. unknown and deny both block, and an unsatisfied conditional
blocks - absence of evidence is not permission. A pending route stays
unusable even when a passing probe record exists on disk, and a route on
an unimplemented driver cannot be selected."
```

---

### Task 18: Feasibility planner

**Files:**
- Create: `data/aerial/plan.py`
- Create: `data/aerial/tests/test_plan.py`
- Create (output, committed): `data/aerial/sources/probes/_reports/feasibility_<UTC-date>.md`

**Interfaces:**
- Consumes: `Registry` (T4); `iter_routes`, `load_registry` (T6); `ProbeStore` (T15); `usable_products`, `release_ready`, `legal_gate`, `DEFAULT_USES` (T17).
- Produces:
  - `BLOCK_SHARES: dict[str, float]` = `{"si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}`
  - `TIER1_CROPS: int = 250_000`, `CROP_KM2: float = 1.048576`, `TIER1_KM2: float`
  - `block_targets(total_crops: int = TIER1_CROPS) -> dict[str, float]` — km² needed per block
  - `reachable_km2(registry, probe_store, uses, *, allow_only: bool) -> dict[str, float]` — km² per block, from products that pass the gate
  - `transfer_hours(km2: float, km2_per_hour: float) -> float`
  - `feasibility_report(registry, probe_store, uses=DEFAULT_USES) -> str` — markdown, stating allow-only and total figures side by side, and listing every block whose target is unmet
  - `COVERAGE_KM2: dict[str, float]` — declared per-product coverage used for the arithmetic, sourced from the design's verified table

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_plan.py`:

```python
"""Feasibility planner tests.

    python -m pytest data/aerial/tests/test_plan.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.plan import (
    BLOCK_SHARES, CROP_KM2, TIER1_CROPS, TIER1_KM2, block_targets,
    feasibility_report, transfer_hours,
)
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry


def test_block_shares_sum_to_one():
    assert sum(BLOCK_SHARES.values()) == pytest.approx(1.0)


def test_tier1_area_matches_the_spec_arithmetic():
    """250,000 non-overlapping 1024^2 @ 1 m crops = ~262,144 km^2."""
    assert TIER1_KM2 == pytest.approx(TIER1_CROPS * CROP_KM2)
    assert TIER1_KM2 == pytest.approx(262_144.0, rel=1e-6)


def test_block_targets_split_the_total_by_share():
    t = block_targets()
    assert t["naip"] == pytest.approx(TIER1_KM2 * 0.35)
    assert t["si_neighbours"] == pytest.approx(TIER1_KM2 * 0.20)
    assert sum(t.values()) == pytest.approx(TIER1_KM2)


def test_block_targets_scale_with_crop_count():
    assert block_targets(1000)["naip"] == pytest.approx(1000 * CROP_KM2 * 0.35)


def test_transfer_hours_is_area_over_rate():
    assert transfer_hours(1000.0, 250.0) == pytest.approx(4.0)


def test_transfer_hours_is_infinite_at_zero_rate():
    assert transfer_hours(1000.0, 0.0) == float("inf")


def test_report_names_every_block(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    for block in BLOCK_SHARES:
        assert block in md


def test_report_states_allow_only_and_total_side_by_side(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "allow-only" in md.lower()
    assert "total" in md.lower()


def test_report_flags_unmet_blocks_when_nothing_is_probed(tmp_path):
    """With no probe records nothing is release_ready, so every block is unmet."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "UNMET" in md


def test_report_records_excluded_and_pending_sources(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "hr_dgu" in md and "fr_ign" in md
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_plan.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.plan'`

- [ ] **Step 3: Write the implementation**

`data/aerial/plan.py`:

```python
"""Quota and feasibility report (design §12).

Answers the question Phase 0 exists to answer: is 250,000 crops reachable,
from which products, under which rights, and at what transfer cost?

    python -m data.aerial.plan
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

from data.aerial.gate import DEFAULT_USES, legal_gate, release_ready
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.schema import Registry

# Parent §3 block shares.
BLOCK_SHARES = {"si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}

TIER1_CROPS = 250_000
CROP_KM2 = (1024 * 1.0 / 1000.0) ** 2       # 1024 px @ 1 m -> 1.024 km square
TIER1_KM2 = TIER1_CROPS * CROP_KM2

# Candidate ground area per product, from the design's verified source table.
# These bound what a block COULD draw; the gate decides what it MAY draw.
COVERAGE_KM2 = {
    ("us_naip", "naip_visualization"): 8_080_000.0,
    ("us_naip", "naip_analytic"): 8_080_000.0,
    ("us_naip", "naip_source"): 8_080_000.0,
    ("si_dof", "dof050"): 20_273.0,
    ("at_basemap", "bmaporthofoto30cm"): 83_879.0,
}


def block_targets(total_crops: int = TIER1_CROPS) -> dict[str, float]:
    total_km2 = total_crops * CROP_KM2
    return {block: total_km2 * share for block, share in BLOCK_SHARES.items()}


def transfer_hours(km2: float, km2_per_hour: float) -> float:
    if km2_per_hour <= 0:
        return float("inf")
    return km2 / km2_per_hour


def reachable_km2(registry: Registry, probe_store: ProbeStore, uses: Sequence[str],
                  *, allow_only: bool) -> dict[str, float]:
    out = {block: 0.0 for block in BLOCK_SHARES}
    for src in registry.sources:
        for prod in src.products:
            gate = release_ready(registry, src, prod, probe_store, uses)
            if not gate.ok:
                continue
            if allow_only:
                lic = registry.licences[prod.licence.split("@", 1)[0]]
                if any(lic.rights[u].decision != "allow" for u in uses):
                    continue
            out[src.block] = out.get(src.block, 0.0) + \
                COVERAGE_KM2.get((src.id, prod.id), 0.0)
    return out


def feasibility_report(registry: Registry, probe_store: ProbeStore,
                       uses: Sequence[str] = DEFAULT_USES) -> str:
    targets = block_targets()
    allow = reachable_km2(registry, probe_store, uses, allow_only=True)
    total = reachable_km2(registry, probe_store, uses, allow_only=False)

    lines = [
        "# Phase 0 feasibility report",
        "",
        f"Generated: {time.strftime('%Y-%m-%d', time.gmtime())}",
        f"Uses evaluated: {', '.join(uses)}",
        "",
        f"Tier 1 target: **{TIER1_CROPS:,} crops = {TIER1_KM2:,.0f} km²** "
        f"of unique ground ({CROP_KM2:.6f} km² per crop).",
        "",
        "## Reachable area by block",
        "",
        "| Block | Target km² | Allow-only km² | Total km² | Status |",
        "|---|---:|---:|---:|---|",
    ]
    for block, target in targets.items():
        a, t = allow.get(block, 0.0), total.get(block, 0.0)
        status = "ok" if t >= target else "**UNMET**"
        lines.append(f"| {block} | {target:,.0f} | {a:,.0f} | {t:,.0f} | {status} |")

    lines += [
        "",
        "Allow-only counts products whose every evaluated use is unconditionally "
        "`allow`. Total additionally counts products relying on a satisfied "
        "`conditional`. A block is UNMET when no gated product can supply its target.",
        "",
        "## Products not yet release_ready",
        "",
    ]
    for src in registry.sources:
        for prod in src.products:
            gate = release_ready(registry, src, prod, probe_store, uses)
            if not gate.ok:
                lines.append(f"- `{src.id}/{prod.id}` — " + "; ".join(gate.reasons))

    lines += ["", "## Pending candidates (recorded, not usable)", ""]
    lines += [f"- {c}" for c in registry.pending_candidates]
    lines += ["", "## Excluded", ""]
    lines += [f"- `{k}` — {v}" for k, v in registry.excluded.items()]
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    store = ProbeStore(Path("data/aerial/sources/probes"))
    md = feasibility_report(registry, store)
    dest = Path("data/aerial/sources/probes/_reports")
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"feasibility_{time.strftime('%Y-%m-%d', time.gmtime())}.md"
    path.write_text(md)
    print(md)
    print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_plan.py -v`

Expected: PASS, 10 passed

- [ ] **Step 5: Generate the report**

Run: `python -m data.aerial.plan`

Expected: a markdown report naming every block, its target, allow-only and total reachable area, and every product not yet `release_ready` with reasons. With only NAIP/SI/AT in the registry, `eu_rest` and `southern` will read **UNMET** — that is the correct Phase 0 answer, not a bug.

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial/tests/ -v`

Expected: all tests pass across every module.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/plan.py data/aerial/tests/test_plan.py \
        data/aerial/sources/probes/_reports/
git commit -m "aerial: feasibility planner and Phase 0 report

Reports allow-only and total reachable km² per block side by side, so the
cost of relying on conditional sources is always explicit. Products that
are not release_ready are listed with their reasons rather than silently
omitted, and pending and excluded sources are named in the report. With
only the first source set registered, eu_rest and southern read UNMET -
the correct answer, and the input to deciding which source to add next."
```

---

## Self-Review

**Spec coverage.** Every section of the design maps to a task:

| Design § | Task |
|---|---|
| §3 repository layout | T2–T18 (file structure header) |
| §4 validation levels | T6 (`schema_valid`), T15 (`route_probed`), T17 (`release_ready`) |
| §5.1 product model, native vs delivered GSD | T4 |
| §5.2 composable drivers | T9 (registry), T10–T12 (implementations) |
| §5.3 verified sources | T7 |
| §5.4 pending, §5.5 excluded | T7 |
| §5.7 Austria probe | T12, T14, T16 |
| §5.8 environment findings | T9 (certifi, host pin) |
| §6 rights model | T4 (schema), T17 (gate) |
| §6.3 weights never inferred | T4 validator, T7 data test, T17 gate test |
| §6.5 licence identity | T4, T5, T7 |
| §7.1–7.2 read path | T2, T8 |
| §7.3 four hashes | T3 |
| §7.4 re-fetch record | T2 (`Provenance`), T10 |
| §8.1 probe checks | T13 |
| §8.2 overview fidelity | T13 |
| §8.3 gating checks | T13, T15 |
| §8.4 reproducibility vs previous run | T13 |
| §8.5 measured route ranking | T16 (deliberately leaves `route_quality` unset) |
| §9 acquisition dates | T2, T4, T11, T13 |
| §10 evidence store | T5, T7 |
| §11 Phase 0 driver scope | T9 `IMPLEMENTED_DRIVERS` |
| §12 deliverables | T18 |
| §13 open question 6 | T1 |
| Parent §4 GSD/never-upsample | T4 validator, T8 guards |
| Parent §6 metadata | T2 `Provenance` |
| Parent §9 watermark rule | T14 |
| Parent §10 split hygiene | T3 `geo_identity` |

**Placeholder scan.** One intentional placeholder remains: `PLACEHOLDER_REPLACED_BY_STEP_4` in the Task 7 YAML, which Task 7 step 4 computes and step 6 substitutes. Every other step contains executable content.

**Type consistency.** Names verified consistent across tasks: `NativeRead`/`NativeRequest`/`TargetRead`/`Provenance`/`GridSpec` (T2 → T8, T10, T12, T13); `CheckResult`/`GATING_CHECKS` (T13 → T14, T15, T16); `ProbeStore`/`ProbeRecord`/`compute_route_probed` (T15 → T16, T17, T18); `IMPLEMENTED_DRIVERS` (T4 → T6, T9, T17); `iter_routes`/`load_registry`/`DEFAULT_REGISTRY_PATH` (T6 → T7, T18); `release_ready`/`legal_gate`/`DEFAULT_USES` (T17 → T18). `Registry` gains `pending_candidates` and `excluded` in T7 step 3, before T18 reads them.

**Known coupling to resolve during execution.** Task 9's `test_registry_returns_a_real_driver_for_implemented_names` only exercises the transport axis, so it passes before T10–T12 land. `get_driver("raster", ...)` is not exercised until T10. If a subagent adds such a test early, mark it xfail and clear it in T10.

## Deferred work (not in this plan)

Adding ES PNOA, NZ LINZ, CH swisstopo, NL PDOK, DE Hessen and DE Bayern is config plus at most one driver each, and is the natural follow-on once Task 18 reports which blocks are UNMET. Resolving the `redistribute_weights` / `redistribute_model_outputs` rights needs a licence review, not code. Verifying the pending candidates needs research, not code.
