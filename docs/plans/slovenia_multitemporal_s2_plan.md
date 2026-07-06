# Plan: Multi-temporal Sentinel-2 stack for the Slovenia S2→DOF corpus (schema v4)

## Context

The corpus today stores **one** S2 acquisition per tile (clearest leaf-on summer, `lr`/`lr_coreg`),
explicitly **not** date-matched to the aerial DOF (`dof_date=None`, `date_match_path=cas_fallback_2024`;
card Limitation #4). We want each tile to carry **one date-aligned "main" frame plus a multi-temporal
S2 stack** that an **LR→S structure predictor** can use to recover persistent geometry (roads, building
blocks, land-cover) that a single 10 m frame cannot. Appearance/season is handled downstream
(BlurCN / current LR); the temporal stack is structural evidence, so **alignment quality matters more
than radiometry** and frames need not be one season.

Decisions locked with the user:
- **Stack (Q1):** "Burst + seasonal" — default **T=10** = 6 near-date burst + 4 seasonal medoids.
- **Main frame (Q2):** **Recover the DOF/CAS acquisition date first**, then re-pick the main S2 to the
  nearest clear acquisition; that recovered date is the burst window center.
- **Coreg (Q3):** **Per-frame sub-pixel refine to an HR-derived reference**, with the per-granule
  anchor shift as QC fallback + ablation baseline.
- **Storage (Q4):** **Fixed-T** arrays with **per-pixel** SCL masks + frame-valid flags + rich per-frame
  meta. Padding to T; deterministic, fully traceable.

## Scope

**In scope:** temporal S2 selection + multi-band read + per-pixel SCL masks; DOF/CAS date recovery;
per-frame registration; fixed-T schema v4 (additive, non-destructive); OSM raster prior (separate
field — the card already lists rasterization as the next step); manifest + dataset-card updates;
ablation config A–E.

**Deferred (schema slot reserved + documented, NOT generated here):** `S_oracle_core` — it is the
*target* of the downstream LR→S model and needs an S-label definition/sources not present in this repo.
We reserve the key and provenance fields; OSM raster + WorldCover fractions already in `meta` are the
structural priors that would later seed it.

## Reused machinery (do not rewrite)

| Need | Reuse | Location |
|---|---|---|
| STAC search + bbox reproject + windowed COG read | `_reproject_bbox`, `_read_s2_item`, `list_s2_candidates` | `build_pair.py:63‑123` |
| Seam-aware **same-granule** restriction | `covering_s2` logic + `mgrs_tile` (tile filter `f"_{tile}_"`) | `build_corpus.py:39‑64`, `coregister_pairs.py:75` |
| Sub-pixel shift apply + margin crop | `_shift2d` (`ndimage.shift`, cubic), margin-clamp/crop block | `coregister_pairs.py:125‑126, 321‑343` |
| FFT phase-correlation / NCC surface + PSR + coarse-to-fine | `_ncc_surface`, `_surface_psr`, `measure_anchor_shift`, `_match_ncc_c2f` | `coregister_pairs.py:183‑234, 553‑560` |
| Per-granule iteration + anchor record + additive npz rewrite | `process_granule_anchor`, `apply_and_write`, `anchor_<g>.coreg.json` | `coregister_pairs.py:319‑376, 447‑541` |
| Overpass OSM fetch | OSM fetch path | `export_align_viewer.py` |
| Manifest columns | `COLS` + `row_from_meta` (`.get()`-tolerant, no schema gate) | `make_manifest.py:30‑72` |
| Grid (immutable, reuse exactly) | `bbox_core`, `bbox_read`, `margin_s2px=4`, `s2_transform`, `dof_transform` | already in every `pairs/<cell>.npz` `meta` |

The npz is permissive (no `schema_version` assertion anywhere) and the established pattern is to
**rewrite the npz with extra keys, preserving `lr`/`hr`** (`coregister_pairs.py:368`). We follow it.

## New modules (mirror the existing one-script-per-stage layout)

1. **`data/slovenia/temporal_config.py`** — dataclass + JSON presets. All thresholds/windows/bands and
   the **ablation mode (A–E)** live here; nothing hardcoded. Defaults: `T=10`, burst `N=6`, burst
   window `±60d` → expand `±90d` if `<6` clear; seasons winter(Jan–Mar)/spring(Apr–May)/summer(Jun–Aug)/
   autumn(Sep–Nov); bands v0 `[B02,B03,B04,B08]`, v1 `+[B05,B06,B07,B8A,B11,B12]`; clear-pixel SCL set
   `{4,5,6,7}` (veg/bare/water/unclassified), reject `{3,8,9,10,11}` (shadow/cloud/cirrus/snow).
   Role map: 0–5 burst, 6 winter, 7 spring, 8 summer, 9 autumn.

2. **`data/slovenia/recover_dof_date.py`** — per-cell DOF/CAS reference date.
   - Map each AOI center (EPSG:3794) → GURS **CAS** cycle/year and best-available acquisition date via
     the GURS/e-prostor (INSPIRE) metadata service; fall back tiers, each tagged with precision:
     `exact_date` → `campaign_window` (CAS summer campaign center) → `year_fallback` (cycle-year mid).
   - Writes `reference_date` + `reference_date_precision` + `cas_cycle` per cell to a sidecar
     (`overnight/dof_dates.json`) and into `meta` (replacing `dof_date=None`/`cas_fallback_2024`).
   - **Risk flagged below** — day-level dates may be unavailable nationwide; the pipeline degrades to
     the campaign window without breaking, and the burst still centers on the best estimate.

3. **`data/slovenia/s2_temporal.py`** — the configurable selection/read library.
   - `read_s2_frame(item, bbox_read, s2_px, bands)` — generalizes `_read_s2_item` to all configured
     bands **+ SCL**; 20 m assets window-read and resampled to the **same 10 m grid** (bilinear for
     reflectance, **nearest** for SCL); keeps DN as **uint16** (scale 10000 recorded in meta).
   - `derive_masks(scl)` — per-pixel valid/cloud/shadow/snow masks + per-tile fractions.
   - `select_burst(tile, bbox_read, s2_px, ref_date, cfg)` — STAC search in window, **same-granule
     filter**, rank by `(clear_fraction desc, |days_from_ref| asc, scene_id)` (deterministic), take 6.
   - `select_seasonal_medoids(tile, ..., year, cfg)` — per season, fetch clear candidates, compute the
     **medoid** (real frame minimizing L1 distance to the season's per-pixel median over valid pixels;
     tie-break date then scene_id) — a real observation, **no edge-blurring averaging**.
   - Returns ordered frame records (bands, masks, role, date, scene_id, quality) padded to `T`.

4. **`data/slovenia/enrich_temporal.py`** — orchestrator (post-hoc, per-granule, additive; mirrors
   `coregister_pairs.py` anchor flow). For each `pairs/<cell>.npz`:
   - Read existing `meta` → reuse `bbox_read`, `s2_px`, `margin_s2px`, `mgrs_tile`, transforms.
   - Get `reference_date` from `recover_dof_date`.
   - Build frames via `s2_temporal`; **frame 0 = nearest-clear main** (date-aligned).
   - **Registration:** build a per-tile HR-derived **gradient/edge reference** once (downsample
     `hr_core`→working 10 m, gradient magnitude — stable structure, not season). For each frame run
     `measure_anchor_shift`/`_surface_psr` + `_match_ncc_c2f` vs that reference; **QC** (PSR/NCC
     threshold, |shift|≤margin, clear-fraction, agreement with granule prior); apply with `_shift2d`
     (cubic bands, nearest masks) + margin-crop. **Fallback** to the granule anchor shift (from
     existing `anchor_<g>.coreg.json`) on QC fail; record `method ∈ {per_frame_refine, anchor_fallback,
     unshifted}` per frame.
   - Assemble fixed-T tensors (below), pad missing slots with zeros + flags, **rewrite npz additively**
     (keep `lr`,`hr`,`lr_coreg`,`hr_*`,`meta`; mirror date-aligned main into `lr_coreg`/`lr_nir_coreg`
     and record the legacy summer `s2_scene_id` in `meta.legacy_main_scene_id`).
   - `--shard k/n`, `--cells`, `--groups`, `--force` (copy `build_corpus.py:124‑131` semantics).

5. **`data/slovenia/rasterize_osm.py`** — extend the `export_align_viewer.py` Overpass fetch to **all
   128** cells, then `rasterio.features.rasterize` roads(centerline)/road-corridor/building/water/rail/
   landuse onto the canonical grid (configurable `osm_gsd`, default the 2.5 m / 512 grid) → `osm_raster`
   `[K_osm,Hs,Ws]` uint8, **separate field, never inside `lr_temporal`**. Store its affine in `meta`.

6. **Edit `data/slovenia/make_manifest.py`** — append temporal columns to `COLS`/`row_from_meta`:
   `reference_date, reference_date_precision, cas_cycle, main_scene_id, n_burst_valid,
   n_seasonal_valid, n_frames_valid, mean_frame_ncc, n_anchor_fallback, temporal_schema, ablation_mode,
   osm_rasterized`.

7. **Edit `DATASET_CARD.md` + `docs/plans/slovenia_dataset_build_spec.md` (§11)** — schema v4 table,
   fixed-T loader example (mask use, loader-side normalization + index computation, role/`doy_sin_cos`
   encodings), ablation matrix, and updated Limitations (DOF-date precision, frames-padded tiles).

## Schema v4 (`schema_version=4`, `temporal_schema="v4_temporal_fixed"`) — additive npz keys

| key | shape | dtype | notes |
|---|---|---|---|
| `lr_temporal` | `[T,C,128,128]` | uint16 | reflectance DN (scale 10000); C=4 (v0) or 10 (v1); padded frames = 0 |
| `lr_valid_mask` | `[T,128,128]` | uint8 | 1=clear valid (per-pixel, from SCL+dataMask) |
| `lr_frame_valid` | `[T]` | uint8 | 1=real frame, 0=padded |
| `lr_frame_role` | `[T]` | int16 | 0–5 burst, 6–9 seasons |
| `lr_dates` | `[T]` | int32 | YYYYMMDD (0=pad) |
| `lr_days_from_ref` | `[T]` | int16 | days from `reference_date` |
| `lr_doy_sin_cos` | `[T,2]` | float32 | day-of-year sin/cos |
| `lr_quality` | `[T,Q]` | float32 | cloud/shadow/snow/valid fractions, selection_score, ncc_score, shift_dx/dy in HR-px & S2-px |
| `lr_scene_ids` | `[T]` | str (object) | S2 product id, `""`=pad |
| `osm_raster` | `[K_osm,Hs,Ws]` | uint8 | separate prior (own transform in meta) |
| `S_oracle_core` | — | — | **reserved/deferred** (slot + meta only) |

Existing `lr/lr_nir/lr_coreg/lr_nir_coreg/hr/hr_core/hr_*/meta` are **untouched** (non-destructive).
`meta` gains: `temporal_schema, reference_date{,_precision}, cas_cycle, main_scene_id,
legacy_main_scene_id, band_names, reflectance_scale, T, C, ablation_mode, frame_methods[], osm_transform,
osm_layers`. **Indices (NDVI/NDWI/MNDWI/NDBI/NDRE) are computed in the loader**, not stored (keeps
storage small + flexible). Storage: ≈5 MB/pair added (uint16) → ~0.65 GB over 128 pairs (vs 8.6 GB).

## Ablation support (config-only, same schema)

A single nearest main · B 6-burst · C 4-seasonal · D **6+4 (default)** · E dense 12-month (`T=12`, monthly
medoids). Mode selects which slots are filled; unused slots padded + masked. Coreg ablations
(georef-only / granule-shift-all / per-frame / per-frame+QC=default D) toggled in `temporal_config.py`.

## Build order

1. `recover_dof_date.py` → reference dates (inspect precision distribution before proceeding).
2. `enrich_temporal.py --cells ljubljana_centre,tail_tree_00 --force` (smoke test on 1 urban + 1 tail).
3. Verify (below), confirm determinism, then `--shard k/8` across the full 128 (network-bound; ~14k
   windowed COG reads — shard like the corpus build).
4. `rasterize_osm.py` (all 128).
5. `make_manifest.py` → refreshed manifest; update card + spec.

## Risks / unknowns (resolve during build, not silently)

- **DOF/CAS date recovery may not yield day-level dates nationwide** → degrade to campaign window /
  cycle year, tagged by `reference_date_precision`; burst still centers on best estimate. Validate
  what GURS metadata actually exposes in step 1 before committing the main re-pick.
- **Earth Search asset keys for 20 m bands + SCL** — verify the band→asset map once
  (`red/green/blue/nir`, `rededge1/2/3`, `nir08`, `swir16/swir22`, `scl`) against a live item.
- **Cloudy tiles** may have `<6` clear burst even at ±90 d → padded slots + QC flags (not failure).
- **Margin (4 S2 px)** bounds the applied shift; frames needing larger shift get `insufficient_margin`
  flag + fallback (same as current coreg).

## Verification

- **Shapes/flags:** load a smoke-test npz; assert `lr_temporal` `[10,C,128,128]`, masks/flags present,
  `lr_frame_valid.sum()` = real frames, padded slots all-zero + role/date sane.
- **Registration:** print per-frame `ncc_score`, `shift_*px`, method; confirm `per_frame_refine`
  dominates and fallbacks are flagged; spot-check a burst frame overlaid on `hr_2.5` (extend
  `export_align_viewer.py` or a quick montage) shows roads/edges aligned, not blurred.
- **Determinism:** run `enrich_temporal.py` twice on the same cell → identical `lr_scene_ids`/`lr_dates`.
- **Masks:** `lr_valid_mask` zeros over a known-cloudy frame; per-tile fractions match SCL.
- **Manifest/card:** new columns populate; loader example in the card runs end-to-end (fixed-T tensor +
  mask + loader-side normalization/indices).
- Run from project root after `source scripts/_env.sh` (shares the `satellite_upscaling` venv).
