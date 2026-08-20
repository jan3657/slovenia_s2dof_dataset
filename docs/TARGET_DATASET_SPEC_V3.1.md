# Target Dataset Specification — Paired Aerial Generation Corpus

**Version:** 3.1-final · **Supersedes:** 3.0-final, target_dataset_spec.md (2.0), dataset_spec_v2_aligned.md
**Date:** 2026-08-17

**Doctrine.** Where this document and a repo contract conflict, the repo contract wins and this
document must be amended. Where two repo contracts conflict, precedence is:
**ratified contract > frozen artifact > draft-for-freeze > this document.**
Authorities per section: `SD35_V1_EXPORT_SPEC_CORRECTED.md` (HR corpus);
`spec_s2in_v1.md` — **RATIFIED D-018** (S2 temporal representation; wins over the
draft-for-freeze `SIDECARS_V1_SPEC.md` wherever they disagree);
`SIDECARS_V1_SPEC.md` (S_core, sidecar plumbing, gates);
`spec_ccr_v3_semantic_slots.md` + `spec_v1_semantic_conditioning.md` (semantic layer, captions);
`slovenia_synthetic_lr_v5.md` (LR degradation lineage).

---

## 1. Sample definition

One sample = one `crop_id` (`{product_id}__epsg{code}__{ix}_{iy}`) joining the frozen HR corpus
row to versioned sidecars:

| # | Component | Kind | Home |
|---|---|---|---|
| 1 | HR aerial image | frozen corpus payload | `sd35_v1` PNG |
| 2 | Sentinel-2 temporal stack | sidecar payload | `s2stack_v1.0` npz (§5, S2IN-v1-equivalent) |
| 3 | S_core structural raster | sidecar payload | `s_core_v3.0` npz (§6) |
| 4 | Synthetic LR image | sidecar payload | `lr_synth_v2` npz (§4, to build) |
| 5 | DEM/terrain enrichment | sidecar payload | `dem_v1.0` (§7) |
| 6 | Post-export screening flags | QA sidecar | `screen_v1.0` (§8) |
| 7 | Semantic record (ccr_v3) + caption views + observer audit | **semantic sidecar** | `semantic_v1.0` (§9–§10) |
| 8 | Metadata conditioning record | join view | parquet ⋈ sidecar indexes (§11) |
| 9 | HR-assisted QC measurements | **QC-only table, deploy-unreadable** | `qc_hr_assisted_v1` (§5.6) |

**Join contract:** exact `crop_id`. The frozen HR export (`metadata.parquet`, PNGs, splits) is
never rewritten; every post-V1 field lives in a sidecar index and joins at load. The export's
embedded `ccr_v1` columns remain as shipped; the semantic layer's canonical record is the
`semantic_v1.0` sidecar (§9), with total upgrade functions (`ccr_v2_from_v1`, …) defining the
lineage from the frozen columns.

**Status vocabulary (two layers, defined):**
- **Index level** (all sidecars): `joined` = index row exists, payload state undetermined or
  in flight; `usable` = payload present, per-payload checksums valid, modality gates passed;
  `rejected` = terminal failure with reason code; `missing` = payload absent by encoded
  decision, reason code mandatory.
- **Modality level** beneath `usable`/`rejected`, where meaningful — S2: `ok` ≥ 6 valid frames,
  `degraded` 4–5, `rejected` < 4 (a `pre_s2_epoch` all-masked stack is `rejected` with its
  payload retained — §5.5). `degraded` does not apply to S_core.
- **Retryable-absence carve-out:** crops shed by retryable failures (timeouts, circuit-breaker)
  may temporarily lack an index row; all sheds must be retired to a terminal state **before the
  Phase-4 freeze census gate**. In the frozen artifact, missing is always an encoded state with
  a reason code.

## 2. Canonical grids

| Grid | Definition | Stored? |
|---|---|---|
| **HR grid** | 1024 × 1024 px @ 1.0 m, crop footprint, product-native projected CRS | yes (HR PNG, S_core, HR-grid masks) |
| **Native S2 grids** | 128 × 128 @ 10 m (B02/B03/B04/B08) and 64 × 64 @ 20 m (B05–B07, B8A, B11, B12, SCL, cloud-prob), S2 tiling grid, footprint + 128 m margin per side | yes (source of truth) |
| **Conditioning grid** | 128 × 128 @ 8.0 m, coincident with the HR footprint, matching the SD3.5 latent grid (1024 / 8) | reflectance: **no — loader-derived**. Derived QC masks on this grid (e.g. `change_conf_cond`, §5.4) **are** stored artifacts. |

Precise rule: **upsampled reflectance is never stored as data.** The loader derives (a) the
S2IN-v1 all-bands-on-10 m view (20 m → 10 m, method recorded, per `spec_s2in_v1.md` §2) and
(b) the 8 m conditioning view. Masks and QC products *computed on* the conditioning grid are
stored on it; that does not make the reflectance view stored.
Every stored raster carries its affine transform and CRS.

## 3. HR aerial image (frozen V1 corpus)

- 1024 × 1024 px RGB uint8 lossless PNG, effective GSD 1.0 m/px; 64,626 QC-pass
  dedup-surviving crops from 8 sources; splits train 59,007 / val 2,891 / test 2,728.
- Sources are ≤ 1 m orthoimagery products from public mapping programmes (national, federal,
  regional, municipal routes); area-antialiased to 1 m; sources coarser than 1 m never
  upsampled in.
- Native, delivered, and effective GSD recorded separately. **Delivered-GSD verification is
  mandatory per route:** an interpolation probe (area-average round-trip test) must prove
  delivered ≡ native before a route is promoted; routes that silently upsample are rejected.
- **Band identity is declared per source, never inferred from band count** (band 4 may be
  alpha or NIR depending on provider).
- **Per-source footprint/validity artifact is part of onboarding** (most probed routes ship no
  nodata mask; tile-edge padding must not ingest as ground).
- **Per-source `colour_pipeline` declaration** (sRGB assumption, DRA/display pipeline,
  linearisation validity) — consumed by §4 step 1 and by any linear-light resampling decision.
- HR acquisition precision as provider-evidenced: `acquired_precision ∈ {day, year, range,
  absent}`; mapping into the S2IN-v1 reference-date contract is defined in §5.3.

## 4. Synthetic LR image (`lr_synth_v2`, to build)

Deterministic degradation of the HR RGB producing a pixel-aligned LR↔HR pair whose statistics
match the **real-S2 conditioning view the model actually consumes**.

**Chain (order fixed; lineage `slovenia_synthetic_lr_v5.md`):**
1. **Linearise** per the source's declared `colour_pipeline` (mandatory first step);
2. per-band **fixed Gaussian blur preserving the physical PSF width** — σ is *converted, never
   fitted* (fitting confounds sensor blur with temporal mismatch and over-blurs):
   σ_px = v5's 3.0/2.9/2.9 (in 2.5 m px) × (2.5 m / 1.0 m) = **7.5 / 7.25 / 7.25 px on the
   1 m HR grid** (kernel ≈ 31, truncation matched to v5);
3. **bilinear downsample to the native 10 m S2 grid** — the chain simulates a 10 m sensor,
   not an 8 m one (the blur is the anti-alias);
4. **resample 10 m → 8 m conditioning geometry using the same operator the loader applies to
   real S2** (loader-equivalence is the point: synthetic and real LR must reach the model
   through an identical last hop);
5. **radiometric harmonisation** — per-band global monotonic quantile maps (v5 form),
   **source-aware**: one input map per HR source, all mapping *toward the common S2 domain*
   (harmonisation reduces provider leakage; aerial-provider style is carried by the style
   token (§11), never by synthetic LR). Fit **on the train split only**; target distribution =
   loader-derived real-S2 conditioning views of the same train crops, **burst frames only,
   valid-pixel-masked, BOA-offset-corrected before fitting**. Low-support sources use pooled
   fallback or shrinkage toward the pooled map (support threshold recorded in
   `degrade_params.json`);
6. **conservative calibrated additive Gaussian noise** (v5.1 calibration lineage; not
   shot+read).

**Output:** float32 reflectance-domain (never uint8/sRGB — quantising after harmonisation
defeats the harmonisation).

**Acceptance gates (all must pass before any LR-fidelity training consumes `lr_synth_v2`):**
- (a) **Implementation proof at old geometry:** the v5 SEN2NAIP validation re-run
  (`validate_sen2naip.py`, including the `--sanity-bad` collapse check) passes — SEN2NAIP has
  no 1 m→8 m product, so this gate proves the code, not the new geometry;
- (b) **Analytical gates at new geometry:** impulse/edge-response and geospatial-sampling
  tests confirm the realised PSF and grid chain match steps 2–4 as declared;
- (c) **Distributional gates at new geometry, per source:** distribution match, radial-PSD
  match, and edge-energy match against real conditioning views on train crops; numeric
  tolerances derived from **train-split real-vs-real bootstrap variability**, not invented;
- (d) the known v5 defect — **excess power above ~0.4 cyc/px vs real S2** — measured and
  bounded by a named numeric gate derived per (c).

**Dependency:** steps 4–5 and gates (c)–(d) require built `s2stack_v1.0` payloads (§15 DAG).
Determinism: fully reproducible from (`crop_id`, chain version, recorded seed); parameters
ship as `degrade_params.json`.

## 5. Sentinel-2 temporal stack (`s2stack_v1.0` ≡ S2IN-v1)

`s2stack_v1.0` is **deployment-equivalent to the ratified S2IN-v1 contract**
(`spec_s2in_v1.md`, RATIFIED D-018). The draft sidecar spec is corrected to this contract
**in place, before Phase 2** — no payloads exist yet, so no version bump. Any audit run at a
different representation is a named ablation, never a substitute.

### 5.1 Frame set (S2IN-v1 §1)
- **T = 10 per stack**: **6 near-date frames** — the closest cloud-admissible observations to
  `target_reference_date`, selected **alternately before/after** (bidirectional
  `causality_mode`, the S2IN-v1 default), **deduplicated by scene**; **4 seasonal anchors** —
  the closest cloud-admissible observation to **DOY 15-Jan, 15-Apr, 15-Jul, 15-Oct** of the
  reference year. Anchors are DOY-defined, not season-named: both hemispheres are handled
  identically, and no separate hemisphere rule exists. A scene selected by both rules occupies
  one slot; the near-date rule takes the next-closest admissible scene. Stack order:
  chronological.
- **Cloud admissibility:** scene cloud fraction over the **crop footprint** ≤ declared
  threshold (**default 0.35**, recorded in the stack manifest), computed from SCL/cloud
  probability over the crop window — never the whole-tile metadata value.
- **Missing frames are explicit:** no admissible scene for a slot (cloud, orbit gap,
  pre-2015-06 epoch) → **masked empty frame**, never imputed, never filled by relaxing
  admissibility. Burst gap is unbounded by design; per-crop max and median
  |days_from_reference| are recorded in the index and their distribution is a build-report
  deliverable (§15 gate 4).

### 5.2 Spectral contract and storage
- Bands B02/B03/B04/B08 (10 m) + B05/B06/B07/B8A/B11/B12 (20 m); per-frame raw SCL
  (20 m, nearest-neighbour at load), cloud/cirrus probability where the source provides it,
  data-coverage mask, `scene_id`, `scene_datetime`, orbit/tile id, `doy`,
  signed `days_from_reference`, `frame_valid` mask, resampling record.
- **Storage:** dual native grids per §2, one compressed npz per crop. The loader presents the
  S2IN-v1 all-bands-on-10 m view (method recorded) and the 8 m conditioning view.
- **Radiometry:** uint16 DN as delivered; per-frame L2A processing-baseline recorded; the
  baseline-04.00 **BOA offset recorded per frame and never silently applied** — offset
  handling is the loader's declared responsibility (and is applied before any harmonisation
  fit, §4 step 5).

### 5.3 Reference date (S2IN-v1 §4)
`target_reference_date` is always resolved before stack construction; an "absent reference"
mode does not exist. Fields: `target_reference_date` (ISO),
`target_reference_date_source ∈ {user, acquisition_metadata, system_default}`,
`target_reference_date_precision ∈ {day, month, range(start,end)}`.
Mapping from HR `acquired_precision`: `day → day`; `year → range(calendar year)`, reference =
window midpoint; `range → range`, reference = window midpoint; `absent → system_default`
under the build's recorded default rule (current: 2026-07-02-style fixed date recorded in the
build config and stamped into `_source`). **No archive clamping, ever** (§5.5). Both `_source`
and `_precision` are first-class model inputs (§11); G-DEPLOY calibration stratifies by them.

### 5.4 Registration and change products
- **Registration is geolocation-only** (S2IN-v1 §6): reprojection via geolocation metadata
  alone. **HR-assisted registration — any use of the HR image, gradients, or HR-derived tie
  points — is forbidden on the deployment-equivalent path.**
- `change_conf_cond [10,128,128] uint8`, stored on the conditioning grid: per-frame
  **S2-internal agreement with the burst reference composite** (normalised feature
  difference). It is an agreement mask — **not displacement, not registration confidence**;
  feature definition and normalisation are pinned in the build config.
- `change_suspect` (per-crop scalar in the index): computed from **burst frames only** —
  seasonal frames legitimately disagree with a burst-dominated reference, and their
  disagreement must not imply bad registration or invalid data. Numeric thresholds (per-pixel
  and area fraction) are pre-registered from train-split distributions before Phase 3 and
  recorded in the sidecar params. Evaluation/filter convenience only.

### 5.5 Epoch handling (S2IN-v1 §7)
Crops acquired before 2015-06-27 have no admissible scenes: their stacks ship **all-masked**
with `missing_reason: "pre_s2_epoch"` (index status `rejected`, payload retained). They are
excluded from calibration denominators, and S2-dependent facts abstain on them in
`caption_deploy`. **The census's 2019 archive-start re-anchoring is retired.**

### 5.6 HR-assisted QC (separate, deploy-unreadable)
Phase-3 HR-vs-S2 measurements (`reg_score`, `reg_shift_px`, any HR-referenced check) live in
`qc_hr_assisted_v1` — a QC table that deployment-equivalent consumers **cannot read**
(same mechanical posture as the semantic G-FIREWALL). QA and evaluation only; never a model
input; never joined into a training loader.

### 5.7 Census consequence
The Phase-0 census selector diverges from S2IN-v1 (5% vs 35% cloud rule, season-window vs
DOY-anchor logic, no alternating/dedup selection, 2019 clamping). Its predictions
(100% `ok`, fallback_share 0.284) are **not freeze estimates**. **Re-run the census with the
S2IN-v1-aligned selector before Phase 2**; the §15 coverage gate applies to the re-run.

## 6. S_core structural raster (`s_core_v3.0`)

- **Grid:** HR grid, 6-channel uint8, one compressed npz per crop.
- **Channels (all deploy-available and HR-independent; no channel may be derived from the HR
  image — S_v2's HR-ExG vegetation channel is the prohibited precedent):**
  1. Building footprints (binary)
  2. Roads, major (class-buffered)
  3. Roads, minor (class-buffered)
  4. Railways (buffered)
  5. Water (polygons + buffered waterways)
  6. Distance transform to nearest structure in 1–5 (uint8, fixed clip)
- **Vegetation is intentionally absent**; the semantic/caption path is hypothesised to carry
  that load. Pre-registered as **ABL-VEG** (§12) with a within-corpus decision rule. If the
  registered threshold is breached, a deploy-safe vegetation channel block
  (WorldCover-derived, never HR-derived) is specced into `s_core_v4`.
- **Source:** dated Geofabrik OSM snapshots, recorded per build; per-crop vintage gap to HR
  acquisition recorded where an HR date exists. OSM binds the corpus to **ODbL obligations**
  (§14).
- **Completeness:** per-crop estimate (OSM building area vs WorldCover built-up);
  `osm_incomplete = 1` where built-up > 0.15 and building coverage < 0.03. A recorded field,
  never a filter.

## 7. DEM/terrain sidecar (`dem_v1.0`)

Copernicus DEM GLO-30 enrichment: per-crop **median slope** (gold-calibrated), mean elevation,
relief. Sole downstream consumer: the ccr_v3 `terrain` slot (flat / rolling / hilly / steep at
2.5° / 8.0° / 14.5° median-slope edges). Versioned peer sidecar with a named owner; joined by
`crop_id`; never an unversioned enrichment bucket. Any further enrichment lane on disk
(`enrichment_64k*`, `enrichment_10k*`) must be promoted to a named, versioned sidecar or
declared scratch before freeze.

## 8. Post-export screening sidecar (`screen_v1.0`)

Promotion of the post-export screening pass (`screen_sd35_v1.py`, `screen_flags.parquet`) to a
versioned QA sidecar. Flags only; never mutates splits, QC status, or the export; consumers
opt in per flag. **Flags are HR-derived: any use of a screen flag to define an evaluation
subset must be declared at freeze** (train-side filtering is a recorded choice; post-hoc eval
filtering is silent selection and is prohibited).

## 9. Semantic sidecar (`semantic_v1.0` — the ratified ccr_v3 contract)

The CCR is **slots-canonical**; captions and all label views are rendered from it. The
canonical record lives in this sidecar, not in the frozen export.

- **Contents:** ccr_v3 slot tables (index.parquet), the caption parquet
  (keyed `crop_id` × `CAPTION_POLICY_VERSION`), and `observer_raw/` — the immutable
  audit-only VLM output store required by the ratified schema. Own version, build profile,
  and legal gate.
- **Slot registry (current):** scene family + secondary families; settlement density (3 bins:
  rural < 0.10 / low_density < 0.35 / dense); `terrain` (4 bins from `dem_v1.0`);
  `season_calendar` (calendar fact + precision; real phenology lives in the S2-derived
  `s2_temporal` slot); `cropland_present` (cover ≥ 0.20; no fallow concept);
  `snow_at_window` (SCL-derived; currently UNDERPOWERED → abstains); `hr_texture`;
  `cover_proportions` (ESA WorldCover v200-2021, 11 classes, area-weighted, explicit zeros);
  the `hr_observer_*` VLM fact family (objects, relations, geometry, materials,
  acquisition-visual) with its validation gates; vector slots (roads / buildings / water /
  orientation) with **positive-detection-only** semantics; `settlement` with its declared
  evidence fallback; `target_reference_date` (§5.3). Land-cover nouns and vegetation subtype
  are not slots — they render from `cover_proportions` at caption time. Material adjectives
  exist only as firewalled `hr_observer_materials` facts.
- **Provenance:** every slot carries
  `evidence_class ∈ {external_map, external_vector, s2_evidence, metadata, hr_pixels, hr_vlm}`
  (the full frozen enum — the firewall predicate is defined over it), per-slot provenance,
  dual hashes (`evidence_hash`, `semantic_hash`), honest missingness (`missing_reason`),
  `epoch_lag` where applicable.
- **G-FIREWALL (mechanical):** deploy-side consumers cannot read `hr_pixels`/`hr_vlm` slots.
  Deploy profile **D1**: ≥ 0.95 precision-when-emitted with abstention; UNDERPOWERED slots
  abstain. G-DEPLOY round 1: `vegetated_at_window` approved; snow and leaf-off abstain.
- **Scene-family labeller (honest characterisation):** WorldCover leads with an admissible
  family set; RemoteCLIP chooses among admissible (rule inverted 2026-07-31). Measured
  accuracy **~41–57%**; the four built-up families are structurally confusable; 3.29% of rows
  `family = null`. A weak label in every consumer; `evidence_class = hr_pixels` (it reads the
  HR crop) — it never supports an HR-independence claim.
- **Observer v4:** the VLM pass populating `hr_observer_*` at 64k scale **requires a ratifying
  decision record before its outputs are consumed**; until ratified, its columns are
  provisional and `caption_hr` renders without them.

## 10. Captions (derived views, never corpus ground truth)

- Rendered from the CCR under a pinned **`CAPTION_POLICY_VERSION`**; stored in the
  `semantic_v1.0` caption parquet for training convenience, always traceable and
  re-renderable via `rendered_from = semantic_hash`.
- **Views:** `caption_hr` (train-side; may read HR-derived slots) and `caption_deploy`
  (deploy-side; firewalled, abstention ledger). **Lengths:** `caption_clip` (≤ 77 tok) and
  `caption_t5` (≤ 154 tok).
- **Rendering rules (ratified V1.4 §11 + measured E-ladder):** slot-varied rendering is
  mandatory — a single invariant template string is prohibited; paraphrase augmentation is
  prohibited (benefit is alignment; paraphrase measurably hurts); style/genre anchor wording
  ("satellite imagery", "terrain texture") is banned; hedge language is prohibited;
  disputed/abstaining slots are omitted entirely.
- **Per-stage caption policy (which view trains which stage):**

| Training stage | Caption view | Whole-caption dropout | Per-slot dropout |
|---|---|---|---|
| Aerial LoRA / base adaptation (Phase A) | `caption_hr` | 10% (measured) | 0% (measured — per-slot dropout hurts) |
| S2 / structural ControlNets | **`caption_deploy`** (inference-rendered) | **50%** (Spec V1 §3.4) | 0% |
| Evaluation & G-DEPLOY | `caption_deploy` | — | — |

The train/deploy caption asymmetry is thereby confined to Phase A by design, not left as an
undesigned distribution shift in the deploy-critical stages.

## 11. Metadata conditioning record (join view)

Assembled at load from the HR row, the semantic sidecar, and sidecar indexes — never a
mutation of the frozen parquet. Every field has a declared unknown-encoding; **no field is
imputed at training time**; unknowns enter via the learned-null embedding / CFG contract
(Spec V1 §2.3, zero-init metadata MLP on the pooled/timestep path).

| Field | Source | Unknown encoding |
|---|---|---|
| `native_gsd_m`, `delivered_gsd_m`, `effective_gsd_m` | HR row | null → learned null |
| `acquired_precision`, `acq_start`, `acq_end` | HR row | `absent` state |
| `provider`/`style` token | HR row (`source_id`; the 8-value vocabulary is v1 of the style axis; finer style axes — true-ortho, leaf-off, codec — are a future versioned extension) | dedicated unknown token |
| `region_block` (`split_block_id`), admin region, centroid lat/lon, `crs_epsg` | HR row | null → learned null |
| `season` | derived from `target_reference_date` | `unknown` |
| `target_reference_date_source`, `_precision` | s2stack index (§5.3) | never unknown by construction |
| S2 summary: valid-frame count, median \|days_from_reference\| | s2stack index | null → learned null |
| `osm_incomplete`, S2 status, `change_suspect` | sidecar indexes | flag semantics, never filters |

**Deploy-time semantics:** at inference, GSD and provider/style are free control knobs with
declared defaults; the request carries `requested_reference_date`, the system records
`effective_reference_date` and a clamp reason **only if an inference profile clamps**
(training-side clamping does not exist — §5.5). No `archive_clamped` source value: source and
clamping are different concepts.

## 12. Splits and ablation registry

- Splits inherited unchanged from the frozen V1 contract (20 km blocks, 90/5/5, 10 km buffer,
  milestone inheritance). Sidecar builds must demonstrate 100% split inheritance; nothing
  downstream of V1 may reassign a split.
- **Fixed ablation ID lists are a Phase-4 freeze deliverable** (unreconstructible after
  results exist):
  - `ABL-CAPTION` — caption utility.
  - `ABL-SCORE-DROP` — S_core dropout.
  - `ABL-LR-SYNTH-REAL` — synthetic vs real LR.
  - `ABL-VEG` — vegetation load transfer, **within-corpus spoke design**:
    **V0** baseline (no veg channel, captions on) · **V1** primary treatment (veg channel on,
    identical captions) · **T0** secondary diagnostic (no veg channel, captions off).
    Primary decision = **V1 vs V0** (does spatial vegetation conditioning add value beyond the
    caption pathway); V0 vs T0 separately measures caption contribution. Crop IDs, split,
    ordering, seeds, optimizer, budget, and dropout policy held fixed across arms. **Before
    running:** freeze the channel definition — binary ⇒ name it `vegetated_landcover` (static
    WorldCover class membership, not current greenness); if the question is
    forest/crop/grass discrimination, declare a typed WorldCover channel block as the single
    variable instead. A fourth arm (veg on / captions off) only if the interaction question
    becomes a decision target. The old Slovenia corpus is never a baseline (incommensurable
    model, plane, and S_core). Any ≥12k-step arm requires the held-out ~3k smoke (I5).
  - `ABL-CN-INTERFERENCE` — double-ControlNet interaction: (i) gradient/activity assertions
    for both branches (a dead zero-conv path once faked a conditioning null); (ii)
    fixed-checkpoint 2×2 inference ablation — both / S2-only / S_core-only / neither.
    Matched retraining is commissioned **only if** this detects interference; inference
    toggles alone cannot establish training-time interference.

## 13. Storage and consumption contract

```text
<export filesystem, read-only>
sd35_v1/                               # frozen HR corpus — never rewritten
├── metadata.parquet                   # 47 cols incl. frozen ccr_v1 columns, splits
├── export_report.json
└── crops/{block}/{split_block_id}/{crop_id}.png

~/corpus/sidecars_v1/                  # separate filesystem; budget §13a
├── s_core_v3/     {index.parquet, osm_snapshot_manifest, npz/{crop_id}.npz}
├── s2stack_v1/    {index.parquet, build_report.json, npz/{crop_id}.npz}
├── lr_synth_v2/   {index.parquet, degrade_params.json, npz/{crop_id}.npz}
├── dem_v1/        {index.parquet}
├── screen_v1/     {index.parquet}
├── semantic_v1/   {index.parquet (ccr_v3 slots), captions.parquet, observer_raw/}
└── qc_hr_assisted_v1/ {index.parquet}     # deploy-unreadable (§5.6)
```

- Consumption contract: `metadata.parquet` ⋈ sidecar `index.parquet` files on `crop_id`.
  Training code discovers samples only through these tables. Deployment-equivalent loaders
  must be mechanically unable to join `qc_hr_assisted_v1` or `hr_pixels`/`hr_vlm` slots.
- **Compression is mandated** (`savez_compressed` or equivalent): S_core raw is
  6 × 1024² × 64,626 ≈ 406 GB and fits the budget only compressed (est. 25–60 GB).
- **13a. Budget:** aggregate across all sidecars ≤ **200 GB peak / ~150 GB retained**
  (s2stack ≈ 90–105 GB, S_core compressed, lr_synth ≈ 13 GB, others small) against measured
  ~402 GB headroom (2026-08-17); preflight quota check gates every bulk stage, abort < 100 GB.
- Each index carries per-payload sha256; each sidecar ships a build report with **realised**
  (not target) distributions and full failure accounting. Versions are literal; each sidecar
  has its own build profile and legal gate.

## 14. Rights and legal gates

- `sd35_v1` was built under the **`private_research`** profile (`train_research` only) and is
  **not distributable**; `licences.json` / `attribution.json` do not upgrade rights. Any
  distributable corpus requires a new build under the release profile with the legal gate
  re-evaluated at build and package time.
- **S_core inherits ODbL obligations** from OSM; these propagate to any artifact containing
  or derived from S_core rasters.
- **NC-licensed HR sources block corpus redistribution**; `ml_training` rights are never
  asserted `yes` (conditional at best, by design).
- Source promotion from the survey registry requires the **five mandatory human promotion
  transforms** and a **licence-snapshot hash recorded before fetch**.
- Rights never transfer between the HR corpus and sidecars in either direction.

## 15. Build order, acceptance gates, freeze deliverables

**Build DAG (binding order):**

```text
Phase 0 close: S2IN-v1-aligned census re-run (§5.7) + IPv6 soak
  ├─ Phase 1  S_core_v3.0 rasterisation
  ├─ Phase 2  s2stack_v1.0 fetch fleet (corrected contract, §5)
  │     ├─ Phase 3  registration/change pass → qc_hr_assisted_v1 + change products
  │     ├─ lr_synth_v2 harmonisation fit + gates (§4 — hard dependency on s2stack)
  │     └─ semantic s2_temporal / snow_at_window slot estimators
  ├─ dem_v1.0 → ccr_v3 terrain slot
  └─ observer v4 pass → ratification record → hr_observer_* consumable → caption_hr final
All semantic products precede the semantic_v1.0 freeze; retryable-shed retirement precedes
the census gate; Phase 4 freeze last.
```

**Acceptance gates (binding, with the frozen spec's numbers):**
1. **Geometry:** all `usable` payloads reproject onto the HR footprint within tolerance on a
   **1% sample, < 0.5 px**.
2. **Census:** every `crop_id` accounted for in every sidecar index with status + reason code
   (post shed-retirement).
3. **S_core visual check:** **200-crop stratified** rasterisation review — **reviewer: the
   user** (visual verdicts are the user's only; I2).
4. **S2 coverage:** `ok`-rate ≥ 90% against the **re-run** census; < 80% halts the build for
   cause analysis. Build report includes the burst-gap distribution (§5.1).
5. **Determinism:** rebuild from recorded inputs reproduces payload checksums on a
   **50-crop** byte-reproduction sample.
6. **Non-mutation:** the frozen export tree is byte-identical before and after every sidecar
   build.

**Additional freeze deliverables:** ablation ID lists (§12); `lr_synth_v2` gates (§4);
observer-v4 ratifying decision record (§9); `SIDECARS_V1_SPEC.md` corrected to S2IN-v1 and
frozen with user sign-off (§5); census re-run results (§5.7); screen-flag evaluation-usage
declaration (§8); enrichment-lane promotion or scratch declaration (§7); resolution of the
V1.1-vs-V1.4 dataset-card lineage before any public version.
