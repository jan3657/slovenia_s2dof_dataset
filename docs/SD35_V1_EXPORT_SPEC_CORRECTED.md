# Dataset Specification — SD3.5L Aerial Adaptation Corpus

**Document status:** corrected description of the realised V1 export

**Export completed:** 2026-08-17

**Rows:** 64,626 post-QC, dedup-surviving crops

**Use profile:** `private_research` (`train_research` only); **not distributable**

> This document describes the realised HR aerial corpus in
> `/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1`. It is not a specification
> for the older Slovenia-only Sentinel-2 → DOF corpus described by the root
> `README.md`, and it does not claim that Sentinel-2 or structural tensors ship
> in this export.

## 0. Scope and source of truth

V1 is the HR-only aerial-adaptation dataset used for the SD3.5L F1 LoRA stage.
Each sample contains one canonical aerial RGB crop and one row of packaging
metadata. Sentinel-2 temporal stacks, `S_core`, synthetic LR, NIR, SAR, DEM,
and paired super-resolution conditions are separate future/downstream datasets.

For the realised export, the authority order is:

1. `export_report.json`, `metadata.parquet`, and the image files in the export;
2. `scripts/export_sd35_v1.py` and the corpus implementation under
   `data/aerial/corpus/`;
3. the frozen SD3.5L aerial-adaptation design documents.

The exporter-generated dataset card currently names
`Sd35l_aerial_dataset_v1.1.md`, while the repository also contains the newer
frozen V1.4 design. This lineage discrepancy must be resolved before any later
release is assigned a public version. It must not be hidden by relabelling the
existing bytes.

## 1. Canonical crop grid and geometry

| Parameter | Realised V1 value |
|---|---|
| Canonical/effective GSD | **1.0 m/pixel** |
| Raster size | **1024 × 1024 pixels** |
| Ground footprint | **1024 × 1024 m** (1.024 × 1.024 km) |
| Pixel format | lossless RGB uint8 PNG |
| Crop grid | non-overlapping 1024 m lattice in each product's native projected CRS |
| Grid origin | the origin of that projected CRS, snapped in 1024 m cells |
| Crop ID | `{product_id}__epsg{code}__{ix}_{iy}` |

The corpus does not force every source into EPSG:326xx/327xx. The realised
export includes product-native projected CRSs such as EPSG:3794, 2056, 28992,
2193, 25830/25832, 32633, and several 269xx zones. The bounding box and CRS are
recorded per crop.

Native source imagery must have `0 < native_gsd_m <= 1.0`. Finer imagery is
area-antialiased down to the 1 m canonical grid. The pipeline never promotes a
source coarser than 1 m into the corpus by upsampling. Native, delivered, and
effective GSD are separate metadata fields; only `effective_gsd_m` is always
1.0 m.

## 2. Per-sample contents

### 2.1 HR aerial image

Each row points to one `1024 × 1024` RGB PNG using `png_path`, relative to the
export root. The export images are hardlinks to the fetched store, not COGs and
not copied image payloads.

The realised sources are:

| Source | Crops |
|---|---:|
| `us_naip` | 35,835 |
| `es_pnoa` | 12,115 |
| `ch_swisstopo` | 4,099 |
| `nl_pdok` | 3,864 |
| `de_niedersachsen` | 3,078 |
| `it_fvg` | 2,322 |
| `si_dof` | 2,186 |
| `nz_linz` | 1,127 |

Acquisition precision is whatever the source can evidence (`day`, `year`, or
`range`). Dates may be absent and season may be `unknown`; no month, timestamp,
solar angle, or one-campaign-per-region requirement is invented when the
provider does not supply it.

### 2.2 Metadata row

`metadata.parquet` contains 47 columns. They cover:

- identity and provenance: `crop_id`, source/product/route/tile IDs, provider,
  survey and administrative region;
- geometry: CRS, bounding box, centroid, 10 km spatial cell, 20 km split block,
  and geographic identity;
- resolution and acquisition: native/delivered/effective GSD, acquisition
  range and precision, and season;
- quality and deduplication: valid fraction, quality score, QC status/reasons,
  canonical crop hash, dedup group, and survivor flag;
- rights and reconstruction: versioned `licence_ref`, `route_rendered`, and a
  JSON `refetch_record` containing the native window, transform, source CRS,
  source-file SHA-256, and route identity;
- labels and conditioning: scene-family fields, WorldCover proportions,
  entropy/transition fields, split, and `ccr_v1`;
- the relative `png_path`.

Missing acquisition dates and a disputed scene family are valid, explicitly
encoded states—not silent nulls to fill at training time.

### 2.3 Structured concept record (`ccr_v1`)

The structured concept record is stored as JSON in the `ccr_v1` Parquet
column. Every field carries provenance. It separates:

- caption slots: scene family, secondary families, three-bin settlement
  density, coarse terrain, land-cover nouns, material adjectives, phenology,
  vegetation subtype, cultivated flag, and snow; and
- metadata-conditioning fields: native/delivered/effective GSD, season and
  acquisition range/precision, style/provider, region block, and
  administrative region.

No rendered caption ships in V1. Captions are rendered downstream from
`ccr_v1`, allowing renderer changes without re-ingestion or re-export.

Known semantic gaps are represented rather than guessed: material adjectives
are empty; terrain has no DEM-derived relief; the snow flag is annual
WorldCover permanent snow/ice, not per-date Sentinel-2 SCL snow.

## 3. Labels and realised distribution

Land-cover proportions come from the eleven ESA WorldCover v200-2021 classes:
tree cover, shrubland, grassland, cropland, built-up, bare/sparse vegetation,
snow/ice, permanent water, herbaceous wetland, mangroves, and moss/lichen.
They are area-weighted, not simple pixel counts.

Scene family is produced by the versioned two-source rule:

1. WorldCover determines which of ten scene families are admissible.
2. RemoteCLIP ViT-L/14 scores the **HR crop** and chooses among them.
3. Low-confidence or low-margin cases are marked disputed.

RemoteCLIP is not ground truth. Because it reads the HR image, these labels
must not be described as HR-independent or used to support an anti-leakage
claim. Of the 64,626 rows, 62,497 have a primary family and 2,129 (3.29%) are
explicitly disputed with `family = null`.

The ten family values are `agriculture`, `forest`, `rural_village`,
`suburban`, `dense_urban`, `industrial`, `transport`, `water`, `mountain`, and
`construction`. The full export contains every QC-pass dedup survivor and is
not a quota-balanced 30k or 250k training subset. Its realised source and
family distributions must be read from `export_report.json` rather than
replaced with target percentages.

## 4. Quality control and deduplication

Every exported crop has `qc_status = pass` and `dedup_survivor = true`.
Per-crop QC checks cover:

- missing pixels and source borders;
- cloud, shadow, and haze signatures;
- axis-aligned mosaic seams;
- severe compression;
- false-colour and strong colour failures;
- oblique imagery; and
- measurable georeferencing shortfall/orthorectification error.

The missing-pixel limit is 2%, not 1%. Saturation is part of the measured
colour-failure gate and is not the draft's 0.5% per-channel rule. QA thresholds
are implementation constants backed by tests and measurement; a prose spec
must reference them rather than invent a second set.

Known QC limits remain declared: no reliable per-crop watermark detector,
incomplete detection of global orthorectification shifts, no general diagonal
seam detector, and sharpening halos measured but not gated. Route-level probes
and the source registry carry checks that cannot be established per crop.

Deduplication uses geographic identity, canonical crop hashes, perceptual
hashes, and image embeddings. Rejections are retained in build reports; the
realised export itself contains survivors only.

## 5. Splits

The realised split counts are:

| Split | Rows |
|---|---:|
| train | 59,007 |
| validation | 2,891 |
| test | 2,728 |

The export does **not** use one held-out region. Splits originate from
deterministically assigned 20 km `split_block_id` blocks with a 90/5/5 design
and a measured 10 km inter-split crop buffer. For this full export, every crop
in a block already present in the frozen milestone inherits that block's
milestone split; blocks absent from the milestone default to train. This keeps
locations together and preserves the frozen evaluation geography.

No fixed caption/ControlNet ablation ID lists ship in this export.

## 6. Export layout

```text
sd35_v1/
├── DATASET_CARD.md
├── metadata.parquet
├── export_report.json
├── licences.json
├── attribution.json
└── crops/
    └── {block}/{split_block_id}/{crop_id}.png
```

`metadata.parquet` plus `png_path` is the consumption contract. The realised
export is a hardlinked directory tree; it is not the draft's COG hierarchy and
does not contain S2, structure, facts, per-tile metadata JSON, split JSON, or
WebDataset shards. The earlier 30,082-row milestone package has tar shards,
but those are not the format of this 64,626-row export.

The export records `canonical_crop_hash` and a source-file SHA-256 inside the
refetch record. It does not currently claim a SHA-256 for every exported PNG,
a manifest-header hash, or byte-identical shard regeneration.

## 7. Rights and permitted use

This exact build was made under the `private_research` profile, requesting
`train_research` rights only. It is **not distributable**. The presence of
`licences.json` and `attribution.json` does not upgrade the build's rights.
A distributable corpus would require a new build under the release profile,
with the legal gate evaluated for redistribution at build and package time.

## 8. Architecture contract

V1 directly supports:

- HR-only SD3.5L aerial LoRA/adaptation training;
- metadata conditioning from the metadata portion of `ccr_v1`;
- deterministic downstream caption rendering from the slot portion of
  `ccr_v1`; and
- geographically blocked validation/test evaluation.

V1 does not by itself support a temporal EO encoder, S2 ControlNet,
structural ControlNet, temporal-change supervision, or paired SR fidelity
training. Those components require separately versioned datasets joined to
the HR crop identity and split contract.

## 9. Separate future conditioning specifications

A future paired-conditioning specification must be frozen independently and
must not pretend its modalities already ship in V1. At minimum it must decide
and validate:

1. Sentinel-2 stack definition (the project roadmap currently anticipates
   `T = 10`: six near-date burst frames plus four seasonal representatives),
   bands, masks, temporal selection, padding, and missing-frame encoding;
2. S2-to-HR co-registration and change/confidence masks;
3. `S_core` channel vocabulary, raster resolution, OSM snapshot/vintage, and
   completeness semantics;
4. how S2 and structure sidecars join to `crop_id` without changing the
   frozen HR splits;
5. storage, checksums, failure accounting, and acceptance gates; and
6. a distinct dataset version and build profile.

All proposed raster shapes must satisfy their stated ground extent. The HR
footprint is 1,024 m, which is about 102.4 native Sentinel-2 pixels at 10 m.
The draft's 64×64 S2 window therefore cannot cover it. Likewise, 128×128 at
4 m covers only 512 m; a 128×128 tensor spanning the full HR crop corresponds
to 8 m spacing. A future spec must explicitly choose the native S2 grid,
context margins, and any model-aligned resampling grid, with transforms stored
for each representation.

The sidecar pattern should be additive and non-destructive: join by exact
`crop_id`, inherit the frozen split, version and checksum the sidecar
independently, record missing/rejected sidecars, and never rewrite the HR PNG
or metadata row. Real S2 frames can be temporally/content mismatched to the HR
observation, so a registration score alone must not label them pixel-faithful.
The structure schema also needs a fresh design for this 1 m global corpus; the
older Slovenia-only `S_core_v2.1` shape and its HR-derived oracle channels
cannot be copied silently.

Until that specification and build exist, no S2/structure modality, 4 m
conditioning raster, DEM terrain label, solar metadata, or structural metric
may be listed as a V1 deliverable.
