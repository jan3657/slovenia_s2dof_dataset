# Sidecar Specification V1 — `S_core_v3.0` + `s2stack_v1.0`

**Status:** DRAFT FOR FREEZE (user review pending)
**Applies to:** the realised SD3.5 V1 export, 64,626 crops at
`/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1`
(authoritative description: `docs/SD35_V1_EXPORT_SPEC_CORRECTED.md`)
**Satisfies:** `SD35_V1_EXPORT_SPEC_CORRECTED.md` §9 items 1–6 (independent
paired-conditioning specification)

This document freezes two additive, independently versioned sidecars joined to
the HR corpus by exact `crop_id`. Neither sidecar mutates any HR PNG, the
frozen `metadata.parquet`, or the frozen splits. The old Slovenia-only
`S_core_v2.1` (12×512×512 @ 2.5 m, HR-derived oracle channels) is **not**
carried forward; per its freeze contract this is a new version under a new
path, and `S_core_v2.1` sidecars are never overwritten.

## 0. Shared sidecar contract

- Join key: exact `crop_id` from `metadata.parquet`. Splits are inherited from
  the frozen HR split; sidecars never define splits.
- Output root: `/ceph/grid/home/jd3099/corpus/sidecars_v1/`
  (`s_core_v3/`, `s2stack_v1/`), one `.npz` per crop plus one parquet index
  per sidecar. Budget: ~200 GB peak, ~150 GB retained, against a measured
  ~402 GB home headroom (2026-08-17); a preflight quota check gates every
  bulk stage and aborts below 100 GB remaining.
- Every raster stored carries its own affine transform + CRS, and satisfies
  `pixel_count × GSD = represented ground extent` exactly.
- Version is a load-time contract: `meta.version == "S_core_v3.0"` /
  `"s2stack_v1.0"`. Changes require a new version + plan + sign-off.
- Failure accounting is per-crop and explicit: each sidecar's index records
  `joined / missing / rejected / usable` states; absence of a file is never
  the encoding of a decision.
- Checksums: per-file sha256 in the sidecar index; builder git commit +
  config hash recorded in a build report JSON.

## 1. `S_core_v3.0` — structural raster (HR-independent)

**Grid:** 1024 × 1024 @ 1.0 m, identical footprint and CRS as the crop's HR
raster (the crop's native projected CRS, transform recorded). dtype uint8.

**Channels (order frozen; no channel may be derived from the HR image):**

| # | name | definition |
|---|---|---|
| 0 | `building` | OSM building footprints, binary {0,255} |
| 1 | `road_major` | highway ∈ {motorway, trunk, primary, secondary} (+ their `_link`s), buffered to class-representative halfwidth |
| 2 | `road_minor` | highway ∈ {tertiary, residential, service, track, unclassified, living_street}, buffered |
| 3 | `rail` | railway track classes, buffered (3.5 m halfwidth, as v2) |
| 4 | `water` | water polygons (natural=water, sea) + waterways buffered by class |
| 5 | `dist_structure` | distance transform to nearest positive pixel in channels 0–4, in metres, 1 DN = 1 m, clipped at 255 m |

Buffer halfwidths reuse the measured `ROAD_HALFWIDTH` /
`WATERWAY_HALFWIDTH` tables from `data/slovenia/rasterize_osm.py`, with
`width=`/`lanes=` tag overrides where present; the exact table used is
frozen into the build report. Channels 0–4 are binary {0,255}; rasterization
`all_touched=False` for polygons, `True` for line features.

**Vector source:** one dated global OSM snapshot per sidecar version,
materialised as same-date Geofabrik regional extracts covering the eight
product footprints (US regions, ES, CH, NL, DE-Niedersachsen, IT-Nordest,
SI, NZ). Recorded: snapshot date, per-extract URL + replication sequence +
sha256. Overpass is prohibited as a build source. Per crop, where the HR row
has a date (`acquired_precision ∈ {day, range}`), the vintage gap
`osm_snapshot_date − hr_acquisition_midpoint` is recorded in days.

**Completeness:** per crop, `osm_building_frac` (OSM building area ÷ crop
area) is compared against the WorldCover built-up proportion already in
`metadata.parquet` (`cover_proportions["built_up"]`, 0 when absent). Crops
with built-up > 15% and OSM building coverage < 3% carry
`osm_incomplete = 1`. **The flag is a recorded field, not a filter** — no
crop is dropped for incompleteness.

**Per-crop npz contents:** `S` [6,1024,1024] uint8, `channels` [6] str,
`transform` [6] float64, `crs` str, `meta` (JSON: version, crop_id,
snapshot date, vintage gap, per-channel coverage fractions,
`osm_building_frac`, `osm_incomplete`, builder commit).

**Index parquet columns:** crop_id, state (usable/missing/rejected),
osm_incomplete, osm_building_frac, builtup_frac, vintage_gap_days,
per-channel coverage, sha256.

## 2. `s2stack_v1.0` — Sentinel-2 temporal stack (real EO input)

**Frames:** T = 10 = 6 near-date burst frames + 4 seasonal representatives
(one per meteorological season), all L2A, tensor order strictly
chronological after selection.

**Selection:**
- Reference date = HR acquisition midpoint of `acquired_start/end`
  (`precision = year` → year midpoint).
- Burst: the 6 accepted frames nearest the reference date.
- Seasonal: within each meteorological season of the reference year window,
  the least-cloudy accepted in-season frame. Seasons are
  **hemisphere-aware**: NZ (lat < 0) uses southern meteorological seasons.
- Acceptance per frame: cloud+shadow fraction over the crop footprint ≤ 5%
  (SCL classes {3,8,9,10,11} + cloud-probability corroboration).
- A frame is used in at most one slot; frames are never duplicated to fill
  slots.

**Bands (10, this order at load time):** B02, B03, B04, B08 at 10 m; B05,
B06, B07, B8A, B11, B12 delivered by the loader resampled 20 → 10 m.
uint16 reflectance × 10000 (L2A DN as served, harmonisation offset per
processing baseline recorded, not applied silently). L2A processing-baseline
version recorded per frame.

**Storage is native-resolution only (source of truth); derived grids are
loader-computed.** Rationale: never store upsampled pixels as data, and the
8 m conditioning view is a deterministic function of the native arrays.

1. **Native 10 m grid (stored):** 128 × 128 @ 10 m on the S2 granule's own
   UTM grid (pixel-aligned), covering 1280 m centred on the crop — the
   1024 m HR footprint (102.4 native px) plus ≥ 128 m context margin.
   Bands B02, B03, B04, B08.
2. **Native 20 m grid (stored):** the coincident 64 × 64 @ 20 m window.
   Bands B05, B06, B07, B8A, B11, B12, plus SCL and cloud-probability at
   their native 20 m.
3. **Conditioning grid (derived, not stored):** 128 × 128 @ 8.0 m covering
   exactly the 1024 m HR footprint in the crop's CRS, aligned to SD3.5's
   128×128 latent grid. Its transform IS stored per crop, and the
   resampling recipe (bilinear for reflectance, nearest for masks, 20 m
   bands upsampled at load) is frozen here; the reference loader in this
   repo is the normative implementation.

**Per-frame sidecars (stored at native 20 m):** SCL (uint8), cloud-
probability (uint8 %), validity mask (uint8, from SCL classes + cloud-prob
threshold, derivation frozen in the build report); plus per frame:
acquisition datetime (UTC), relative orbit, MGRS tile, processing baseline,
scene id, cloud/shadow fraction over the footprint.

**Missing-frame encoding:** fixed-T arrays; absent slots have
`frame_valid = 0` and zeroed reflectance. Never duplicated, never resampled
from another date.

**Status:** ≥ 6 valid frames → `ok`; 4–5 → `degraded`; < 4 → `rejected`
(sidecar still written with what was found; state recorded in the index).

**Registration:** per-crop S2↔HR registration score = phase correlation on
the conditioning grid (S2 burst-median gradient vs HR luminance gradient
downsampled to 8 m). The score and shift are **recorded QC metadata only**;
the stored rasters stay on their geodetic grids (no pixel shifting), and a
registration score alone never labels a frame pixel-faithful. Each frame
additionally carries a change/confidence mask: per-pixel agreement of the
frame against the burst-median composite (normalised feature difference,
uint8), so temporally mismatched content is maskable at train time.

**Source and transport (measured 2026-08-17 on vfp002):**
- STAC search: `earth-search.aws.element84.com/v1` via the IJS proxy (no
  AAAA record; searches are batched per MGRS tile × product survey, so this
  is a small, cheap control plane).
- COG data plane: **direct IPv6, no proxy** — asset hrefs rewritten to
  `sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com` (AAAA-enabled).
  Measured from a compute node: 16 KB in 0.87 s, 2 MB in 1.9 s, 20 MB in
  3.1 s (~6.5 MB/s/stream). This bypasses both known proxy failure modes
  (multi-MB range failures, indefinite libcurl hangs). Fallback if IPv6
  egress regresses: proxy path with reads capped ≤ 1 MB and hard
  subprocess timeouts. GDAL/vsicurl tuning frozen in the build report.

**Per-crop npz contents:** `s2_10m` [10,4,128,128] uint16,
`s2_20m` [10,6,64,64] uint16, `scl_20m` [10,64,64] uint8,
`cloudprob_20m` [10,64,64] uint8, `valid_20m` [10,64,64] uint8,
`frame_valid` [10] uint8, `frame_role` [10] (burst/seasonal code),
`frame_datetime` [10] str, `frame_orbit`/`frame_baseline`/`scene_ids`,
`change_conf_cond` [10,128,128] uint8 (computed and stored on the
conditioning grid), `transform_10m`, `transform_20m`, `transform_cond`,
`crs_native`, `crs_cond`, `reg_score`, `reg_shift_px`, `meta` JSON.
Raw ≈ 2.1 MB/crop; compressed ≈ 1.3–1.6 MB/crop → **≈ 90–105 GB total**.

**NDWI note:** raw B03/B08 (and B11) ship in every frame, so NDWI and any
other index are loader-computed; no index is stored.

## 3. Acceptance gates (both sidecars)

1. **Geometry gate:** for a 1% random sample, stored transform × pixel
   indices reproduce the metadata bbox to < 0.5 px; conditioning grid
   corners coincide with the HR crop corners exactly.
2. **Census gate:** index states sum to 64,626 with zero unaccounted crops;
   report gives joined/missing/rejected/usable per source_id and per split.
3. **S_core content gate:** on a 200-crop stratified visual sample, OSM
   channels overlay the HR PNG plausibly (alignment sanity, no CRS flips);
   per-channel coverage distributions reported per source.
4. **S2 status gate:** `ok` fraction ≥ 90% overall is the target; any source
   below 80% `ok` triggers investigation before freeze. `rejected` crops are
   enumerated, not silently absent.
5. **Determinism gate:** re-running the builder on 50 random crops
   byte-reproduces the npz payload (given same snapshot/scene inputs).
6. **Non-mutation gate:** sha256 of 100 random HR PNGs + `metadata.parquet`
   unchanged before/after the build.

## 4. Explicitly out of scope

DEM/terrain, solar angles, SAR, NIR aerial, synthetic LR, captions, any
HR-derived conditioning channel, and any change to the HR export or its
splits. `S_core_v2.1` remains frozen and untouched for its own consumers.
