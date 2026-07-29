---
pretty_name: "Slovenia Sentinel-2 → DOF Super-Resolution Corpus (v4)"
license: cc-by-4.0
language: [sl]
task_categories: [image-to-image]
tags:
  - super-resolution
  - remote-sensing
  - sentinel-2
  - orthophoto
  - multi-temporal
  - earth-observation
  - slovenia
size_categories: [n<1K]
---

# Dataset Card — Slovenia Sentinel-2 → DOF Super-Resolution Corpus (v4)

> **Datasheet** (Gebru et al., *Datasheets for Datasets*). A **dataset**, not a model. All numbers are
> drawn from the manifest (`manifest.{csv,parquet}`, 58 cols), the overnight QC reports
> (`overnight/task1–4*.json`), and the build spec (`docs/plans/slovenia_dataset_build_spec.md` §8–§10).
> Values that are **not measured/available are marked `UNKNOWN`** — they are not estimated.

---

## 1. Summary & intended use

A nationally-sampled, tightly co-registered **Sentinel-2 (10 m surface reflectance) → GURS DOF5 aerial
orthophoto (0.5 m)** paired corpus for Slovenia — **urban-focused but multi-class** — extended at **v4**
with (a) a **multi-temporal Sentinel-2 stack** (6 near-date burst + 4 seasonal medoids per tile) and
(b) an **OSM structural-prior raster**, then **expanded nationally** from 128 → 730 (v5) → **903 tiles**
(v6), sampled from all ≥10 %-built 1.28 km cells in Slovenia. CRS **EPSG:3794**
(D96/TM). **903 tiles, 7 MGRS granules.**

**v5 — synthetic Sentinel‑2 LR branch (additive).** Each tile also carries `lr_synth` `[3,128,128]`
float32 S2 reflectance, built **only from HR** (SEN2NAIP‑faithful degradation: sRGB‑linearise → per‑band
Gaussian blur σ=3.0/2.9/2.9 → bilinear ×4 → global DOF→S2 distribution harmonization → conservative
noise). Unlike `lr_coreg` (real S2, days–months off HR), `lr_synth` is **pixel‑faithful to HR by
construction** — use it for supervised ×4 fidelity; keep `lr_coreg` as the real‑S2 radiometry/domain
anchor (see `meta.temporal_gap_days` / `hr_acquisition_date_quality`). Shipped as `pairs/<cell>.synth.npz`
sidecars (non‑destructive). Full design + how‑to: `docs/plans/slovenia_synthetic_lr_v5.md`. Official GURS
per‑sheet acquisition dates ingested to `metadata/dof_dates_national.csv` (52,101 rows, 2009–2025).

**Resolution grading (read this before choosing a target).** Co-registration is graded per granule from
a PSR-calibrated geometric residual:

| level | status | use |
|---|---|---|
| **2.5 m, 5.0 m** | **earned fidelity** | pixel-faithful supervision (the recommended 4× task: 10 m → 2.5 m) |
| **1.25 m** | **PROVISIONAL** | geometrically supported (hardened residual 0.71–1.29 m) but **no human GCP validation** — treat as fidelity at your own risk, or as generative |
| **0.5 m** | **generative** | conditional generation only (40×/20× regime) — **never asserted as pixel-faithful** |

**Intended use:** research on **single-image and multi-frame super-resolution** and **conditioned
generative SR** (S2 → aerial), and on OSM/landcover-conditioned generation. The temporal stack supports
multi-view structure recovery; the OSM raster is a topology/semantic prior.

**Explicitly out of scope:** this is **NOT a measurement / metrology product**. Do not use for absolute
photogrammetric measurement, sub-0.5 m faithful reconstruction, or change detection (LR↔HR are not
date-matched — see §6). 0.5 m output is **generative**, not faithful.

---

## 2. Composition

- **903 paired tiles** (128 v1 urban/tail + 602 v5 national expansion + 173 v6 expansion), each a
  **1.28 km** core footprint (`bbox_core`) on the S2 grid (+4 S2-px read margin). Footprint **≈1,480 km²**
  (~0.7 % of Slovenia; the built-up-dense slice — see README coverage analysis).
- **Group counts:** **urban 266 · suburb/village 497 · tail (non-urban) 140** (tail = tree 78 · crop 32 ·
  bare/karst 24 · water 6).
- **Dominant WorldCover class:** tree 380 · crop 185 · bare 166 · built 123 · grass 41 · water 8.
- **7 MGRS granules:** 33TWM 341 · 33TVM 265 · 33TVL 185 · 33TWL 52 · 33TUL 26 · 33TUM 17 · 33TXM 17.
- **On disk:** **≈206 GB** total. The 128 v1 pairs are **compressed** (≈76 MB/pair); the 775 v5/v6 pairs are
  **uncompressed** `np.savez` (≈265 MB/pair — ~59× faster to write and faster to load; see §7). `np.load`
  reads both transparently; set `SLOVENIA_NPZ_COMPRESS=1` to write compressed.

**Per-pair `.npz` contents** (existing v1–v3 arrays unchanged; v4 keys added additively; `meta` is a
JSON string; sidecar `<cell>.json` mirrors `meta`):

| group | key(s) | shape | notes |
|---|---|---|---|
| HR (DOF) | `hr_0.5`≡`hr_core`, `hr_1.25`, `hr_2.5`, `hr_5` | `[3,2560²]`→`[3,256²]` | 0.5 m sRGB pyramid over `bbox_core` |
| LR main | `lr_coreg`, `lr_nir_coreg` | `[3,128²]`, `[128²]` | single co-registered S2 (v1 main; reflectance ×1, ~[0,0.6]) |
| LR raw | `lr`, `lr_nir`, `hr` | margin-extended | non-destructive originals |
| **Temporal (v4)** | `lr_temporal` | `[10,4,128,128]` uint16 | **6 burst + 4 seasonal medoids**, bands **B02/B03/B04/B08**, DN (reflectance = DN/10000) |
| | `lr_valid_mask` (`lr_loose_mask`) | `[10,128,128]` uint8 | per-pixel strict-clear SCL∈{4,5,6} (loose adds 7) |
| | `lr_frame_valid/role/method` | `[10]` | valid flag · role (0–5 burst,6–9 seasons) · reg-method code |
| | `lr_dates/days_from_ref/doy_sin_cos/quality/scene_ids` | `[10]`/`[10,2]`/`[10,16]`/`[10]`U160 | provenance + per-frame stats |
| | `lr_main_v4`,`lr_main_coreg_v4` (+NIR) | `[3,136²]`,`[3,128²]` uint16 | date-anchored main (raw + co-registered) |
| **OSM (v4)** | `osm_raster` | `[6,512,512]` uint8 | `road_centerline, road_corridor, building, water, rail, landuse` @2.5 m on `bbox_core` |

**Manifest (`manifest.csv`/`.parquet`, 903 rows × 58 cols)** — one row per tile; key fields:
`name, group, label, dom_class, mgrs_tile, center_e/n, wc_*, s2_scene_id, s2_datetime, cloud_pct,
s2_coverage, coreg_mode, anchor_psr, residual_m, trusted_scales, scales_fidelity_earned,
scales_provisional, grade, split, misreg_flag, quarantine, residual_m_hardened, trusted_scales_hardened,
temporal_schema, ablation_mode, reference_date, reference_date_precision, cas_cycle_year, main_scene_id,
main_source, n_frames_valid, n_burst_valid, n_seasonal_valid, mean_frame_ncc, n_anchor_fallback,
osm_rasterized`.

---

## 3. Provenance & licensing

| component | source | license |
|---|---|---|
| **HR — DOF5 orthophoto (0.5 m)** | GURS, via eprostor public WMS (`SI.GURS.ZPDZ`, EPSG:3794) | **CC-BY 4.0** |
| **LR — Sentinel-2 L2A** | Copernicus / ESA, via AWS Earth Search (harmonized COGs) | free & open (Copernicus) |
| **`osm_raster`** | OpenStreetMap, via **Geofabrik** Slovenia extract (local PBF) | **ODbL** (© OSM contributors) |
| **AOI scoring** | ESA **WorldCover 2021** (AWS open data) | CC-BY 4.0 |
| **National boundary** | GADM 4.1 Slovenia | academic use |

Attribution-only for the imagery; **`osm_raster` carries OSM's ODbL share-alike** — keep that obligation
if redistributing the OSM-derived layer. **Collection:** fully automated from open OGC/STAC services; no
human annotation. **CRS:** EPSG:3794 (D96/TM) throughout. **No personal/sensitive data.**

**Date anchoring (important).** GURS exposes **no per-sheet DOF acquisition date** (confirmed: the DOF5
WMS is a single static mosaic with no temporal dimension). Tiles are therefore anchored to the **CAS
(Ciklično aerofotografiranje Slovenije) cycle year** (2024), `date_match_path = cas_fallback_2024`,
`reference_date_precision = year_fallback` for all enriched tiles. **The true LR↔HR day-level date match
is `UNKNOWN`** and is **not** claimed (see §6).

---

## 4. Preprocessing & registration

**Main co-registration (v1–v3).** Per **MGRS granule**, the S2→DOF shift is measured on the clearest
**leaf-off** anchor scene (where leaf-on is radiometrically flat) and applied to all the granule's tiles;
the residual is mapped to a fidelity grade via a **PSR-calibrated** curve (joint fit R² = **0.729**,
n = 7 granules). Per-granule anchor **PSR 1.41–2.78**; **hardened residual 0.71–1.29 m** (median 1.14 m).
`n_1p25_newly_earned = 0` — **1.25 m stays provisional**; absolute GCP tie-point validation is **required
and not automated** here.

**Temporal stack (v4).** Per tile, pinned to the CAS cycle year: `main` = the legacy clear-summer frame
(burst slot 0); **6 near-date burst** frames (±60→±90 d, ranked by closeness then clear fraction) + **4
seasonal medoids** (one real observation per season, reduced-feature medoid — no edge-blurring mean).
Each frame is **per-frame sub-pixel refined** to an HR gradient reference; on a low-confidence match it
**falls back to the per-granule anchor shift** (which is the summer→DOF shift, so a leaf-off frame
inherits the main's alignment minus inter-frame jitter — the intended behaviour, not a defect).

| role | n frames | per-frame refined | mean NCC |
|---|---|---|---|
| burst | 691 | 89 % | 0.485 |
| summer | 126 | 91 % | 0.502 |
| spring | 118 | 89 % | 0.507 |
| winter (leaf-off) | 118 | 76 % | 0.417 |
| autumn (leaf-off) | 122 | 77 % | 0.445 |

Per-tile `mean_frame_ncc`: median **0.49** (range −0.025 … 0.715); **0** frames left unshifted.

**OSM raster (v4).** Roads/rail/waterways/buildings/water/landuse read from the Geofabrik PBF, reprojected
to EPSG:3794, rasterized per tile on the `bbox_core` 2.5 m grid → `osm_raster [6,512,512]`. Because it is
rasterized in the master CRS it is **georeferenced-aligned by construction** (no co-registration). It is a
**coarse structural prior** and is **kept separate** from any structure *label* (see §6).

---

## 5. Splits

**Geographic, leakage-safe — held out by whole MGRS granule** (random tiling would leak across the LR/HR
pair). Seed `1234`.

**Granule→split assignment is fixed across v1, v5 and v6** (cells inherit their granule's split — existing
splits are byte-unchanged, so no leakage and earlier results stay reproducible).

| split | granules | pairs | urban | suburb/village | tail |
|---|---|---|---|---|---|
| **train** | 33TVM, 33TWM | **606** | 198 | 320 | 88 |
| **val** | 33TWL, 33TUL | **73** | 29 | 41 | 3 |
| **test** | 33TVL, 33TUM, 33TXM | **187** | 38 | 136 | 13 |
| `excluded_expansion` | 33TVL, 33TUM, 33TUL, 33TWL, 33TXM | **37** | 1 | 0 | 36 |

**`excluded_expansion` — read this before filtering.** 37 v6 cells fall in **held-out** granules. They are
built and shipped but belong to **no** split: adding them to val/test would change what those splits mean
(published v5 numbers would stop being comparable), and adding them to train would leak a held-out granule
into training — the exact failure the granule-level split exists to prevent. **Consumers must select
`split == "train"`, not `split != "test"`.** The rule is implemented in `data/slovenia/stamp_split.py`.

A consequence worth stating plainly: **expansion grows train only.** v6 added 136 usable cells to train
and 37 excluded; **val/test have been frozen at 73/187 since v5**, so v6 buys training data, not
evaluation power. If you need a larger or better-balanced test set, the splits must be re-cut from
scratch across all 903 cells (at which point `excluded_expansion` disappears and earlier numbers are no
longer comparable) — that is a deliberate, breaking decision, not a maintenance step.

> **Caveat:** still only 7 granules. The v5 expansion **rebalanced toward suburb/village** (now the
> majority class) and pushed **test to ~26 %** because the test granule 33TVL is settlement-dense. `water`
> remains train-only and `karst-rock` concentrates in test — treat val/test as held-out *regions*, not
> class-balanced benchmarks. Per-class/per-split counts: see `manifest.csv`.

---

## 6. Limitations & risks (read before training)

1. **Cross-sensor + cross-date content / phenology mismatch → hallucination risk.** LR (S2) and HR (DOF)
   are different sensors **and not day-matched** (DOF date `UNKNOWN`; CAS-year anchoring only). Transient
   content (crops, construction, vegetation state) can differ between LR and HR. A generative model **can
   hallucinate plausible-but-wrong** seasonal/structural detail at 0.5/1.25 m. **Do not train change
   detection** on LR↔HR.
2. **Radiometric gap is unharmonized.** S2 = surface reflectance, DOF = 8-bit display sRGB. Per-class
   cross-modal linear R² is **low/variable** — urban 0.48, water 0.63, forest 0.29, karst 0.13, farmland
   0.08 (**farmland even has a negative slope**). A fitted transform is saved at
   `overnight/task4_radiometric_transform.json` but **NOT applied**; **harmonization is advisable** (expect
   to need per-class or learned/histogram matching, not one global linear map).
3. **Per-granule shift propagation is not per-cell verified.** One anchor shift per granule is applied to
   all its tiles; good to ~1 px, not exact.
4. **4 `misreg_flag` tiles** (their own leaf-on lock disagrees with the granule shift by ~1 S2 px):
   `celje_03, tail_crop_06, tail_tree_00, tail_water_04` — exclude from 2.5 m faithful targets or
   re-register per-cell.
5. **1.25 m is PROVISIONAL** — geometrically supported, **no human GCP validation** (`UNKNOWN` absolute
   accuracy).
6. **v4 temporal gaps:** **`kamnik_03`, `postojna_00` have no temporal stack** (a specific S2 scene
   chronically hangs the COG source; they *do* have `osm_raster`). **`novagorica_00`, `velenje_01`** are
   **poorly registered** in the temporal stack (`mean_frame_ncc` ≈ −0.025 / 0.061) and rely entirely on
   the anchor fallback.
7. **Multi-frame fusion benefit is conditional.** Inter-frame NCC is modest; gains from temporal fusion
   depend on it and are not guaranteed for every tile.
8. **Narrow geographic prior.** Slovenia only — a temperate Central-European morphology; **no** desert/
   tropical/megacity. **Single HR epoch** (one CAS cycle).
9. **`osm_raster` ≠ structure label.** It is a coarse OSM-derived *prior*; it is **not** a surveyed
   structure ground-truth (a separate GURS-vector S-core label is the intended target source and is out of
   scope here). Do not supervise structure directly against `osm_raster`.
10. **DOF building lean.** Classic DOF (not true-ortho) → tall buildings may lean near sheet seams.
11. **Provenance note (maintenance):** per-cell `own_psr`/`own_shift_m` are `UNKNOWN` for the 124
    non-misreg tiles (a sidecar-only QC diagnostic lost during a v4 sidecar rewrite; re-derivable by
    re-running `overnight.py` task 1). All other QC fields were restored from the overnight reports.

---

## 7. Recommended evaluation

- **Use the geographic (whole-granule) test split**, never random tiles.
- For **generative** targets (0.5 m, and 1.25 m treated as generative): **perceptual / distributional /
  hallucination-aware metrics** — **LPIPS, CLIPScore/CLIP-IQA, FID/KID, NIQE** — **NOT PSNR/SSIM**
  (pixel metrics reward blur and penalize plausible-but-shifted detail, which is exactly the regime here).
- For the **earned-fidelity 4× task (10 m → 2.5 m)**: pixel metrics (PSNR/SSIM/L1) are admissible **but**
  pair them with a perceptual metric and **exclude the 4 `misreg_flag` tiles** from faithful scoring.
- Report **per-class** and **per-split** breakdowns (urban dominates; water is train-only).
- For temporal/fusion ablations, use `lr_frame_valid` + `lr_valid_mask` and report results vs. the
  single-frame baseline (`lr_main_coreg_v4`).

---

## 8. Versioning & maintenance

**Version history.** v0/exp1/prop (validation) → **v1** single-date co-registered corpus + pyramid +
geographic split + QC → **v4** adds the multi-temporal S2 stack (`temporal_schema = "v4_temporal_fixed"`,
`temporal_schema_version = 4`; the npz `schema_version` field stays `3` for v1–v3 compatibility) and the
`osm_raster` prior → **v5** national expansion to 730 tiles (uncompressed atomic writes via
`data/slovenia/npz_io.py`) → **v6** expansion to **903 tiles**, brought to full parity and frozen
(`PROVENANCE_v6.0.md`). v6 adds **tiles, not keys** — the schema and the consumption contract are
unchanged from v5.

**Coverage (v6.0):** build+coreg+OSM+`S_oracle_core`+split+synth/sv2 sidecars **903/903**. Verify with
`python -m data.slovenia.report_parity` — and note that `grade=fidelity` reflects the **coregistration
lock only**: during v6 all 173 new cells were `grade=fidelity` while missing `osm_raster` and
`S_oracle_core` entirely, so grade is not an enrichment-completeness signal.

**Regenerate / extend** (CPU + network only; from project root after `source scripts/_env.sh`):
`select_aois.py`/`select_national.py` → `drive_build.py` (hang-guarded `build_corpus`) →
`coreg_reuse.py` → `enrich_temporal.py --drive` → then **`./scripts/finalize_expansion.sh`**, which runs
`rasterize_osm` → `pack_S` → `stamp_split` → `make_manifest` and reports parity before and after. Freeze
the result with `python -m data.slovenia.freeze_release --version <V>`. The temporal config (bands, T,
ablation A–E, thresholds) lives in `data/slovenia/temporal_config.py`; v0 uses bands B02/B03/B04/B08 (the
6 extra 20 m bands are wired as `BANDS_V1`, not yet enabled).
**If temporal tiles are pending** (the S2 proxy drops COG range-reads intermittently):
`./scripts/run_mopup.sh [ROUNDS] [CELL_TIMEOUT]` — bounded, proxy-fail-fast, re-runnable; pending list in
`overnight/temporal_pending.json`. It rewrites main npz in place, so it must **not** run concurrently with
`finalize_expansion.sh`.

**Known operational notes.** S2 COG reads go via a proxy that intermittently drops connections (hence the
`--drive` per-cell hard-timeout, resumable mode); the storage backend can transiently misreport free
inodes under parallel load (run one enrichment process at a time).

**Maintainer / contact:** `jandrole2@gmail.com`. **Citation / DOI:** `UNKNOWN` (not yet assigned).
**Funding:** `UNKNOWN`. Version **v6.0**, dated **2026-07-29**.
