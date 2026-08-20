# Prompt — Correct the dataset specification against the realised project

Use the prompt below when asking an agent to revise the original
“Aerial Generation from Sentinel-2 + Structure” draft.

---

Audit and rewrite the supplied dataset specification as a proposal for a
**separately versioned Sentinel-2 + structure conditioning dataset joined to
the realised SD3.5L aerial-adaptation V1 HR export**. Preserve the intended
conditioning work, but do not rewrite history or claim that the sidecars
already exist. Do not preserve claims merely because they appear in the draft.

Use this authority order:

1. `/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1/export_report.json`,
   `metadata.parquet`, `DATASET_CARD.md`, and the exported images;
2. `scripts/export_sd35_v1.py` and `data/aerial/corpus/`;
3. `Sd35l_aerial_dataset_v1.4.md` for current design intent and
   `Sd35l_aerial_dataset_v1.1.md` for the version explicitly named by the
   exporter.

Do not use the root `README.md` as the contract for this export. It describes
a separate, older Slovenia-only Sentinel-2 → DOF corpus with 0.5 m generative
imagery and 2.5 m fidelity products.

Make all of the following corrections:

- Divide the document into two explicit contracts: (A) the immutable,
  already-built HR base and (B) the proposed S2/structure sidecar build. Mark
  every unimplemented sidecar field, threshold, format, and acceptance gate as
  proposed/open until a measured build freezes it.
- Change canonical GSD from 0.5 m to **1.0 m**.
- Change ground footprint from 512 × 512 m to **1024 × 1024 m**, while keeping
  the raster at 1024 × 1024 pixels.
- Replace the UTM-only grid rule with the product-native projected CRS rule.
  State that cells are snapped to a 1024 m lattice and IDs are
  `{product_id}__epsg{code}__{ix}_{iy}`.
- Replace HR COG GeoTIFF output with lossless RGB uint8 **PNG**. Preserve the
  distinction among native, delivered, and effective GSD. State that sources
  must be native 1.0 m or finer and are area-downsampled, never promoted from
  coarser imagery by upsampling.
- Replace the proposed ~30k/4–5-region base with the realised **64,626**
  post-QC dedup survivors across eight source products. The sidecar build may
  have a smaller eligible subset, but its target and attrition budget must be
  derived from an actual S2/OSM coverage census and reported as joined,
  missing, rejected, and usable counts—not assumed to be 30k. Include the
  realised source and split counts from `export_report.json`; do not invent
  target balance as achieved balance.
- Remove all claims that Sentinel-2 stacks, S2 masks, `s2cond`, OSM-derived
  `S_core`, DEM terrain, solar angles, separate facts JSON, or paired change
  labels ship in the HR V1 export. Define them as additive sidecars keyed by
  `crop_id`, with independent version/provenance/checksums and no mutation of
  the HR PNG or its frozen metadata row.
- Replace the draft's target-six/minimum-four temporal stack with the project
  convention of a fixed **`T=10`** stack (six near-date burst frames plus four
  seasonal representatives), padded and masked when fewer frames pass. Treat
  the exact search windows, cloud thresholds, band set, and seasonal-selection
  algorithm as values that must be measured and frozen for this global corpus;
  do not copy Slovenia-only thresholds without validating them.
- Correct all raster arithmetic. A 1,024 m footprint is about 102.4 native
  Sentinel-2 pixels at 10 m and cannot be represented by the draft's 64×64
  window. Likewise, 128×128 at 4 m covers only 512 m. Require one explicit
  geospatial transform and footprint per tensor, define context margins, and
  enforce `pixel_count × GSD = represented ground extent`. If conditioning is
  aligned to SD3.5's 128×128 latent grid over 1,024 m, its nominal spacing is
  8 m—not 4 m. Do not choose between a 10 m native grid, an 8 m latent-aligned
  grid, or another representation without an architecture and resampling
  decision.
- Keep raw Sentinel-2 reflectance in physical units with per-pixel masks,
  frame-valid flags, dates, roles, scene IDs, quality and registration
  metadata. Compute flexible spectral indices in the loader unless a measured
  requirement justifies storing them. Never present bicubic upsampling as new
  spatial information.
- Define registration per Sentinel-2 frame, with a deterministic fallback and
  recorded method/shift/score. A single region-level phase-correlation sample
  is not sufficient. Separate geospatial alignment from temporal/content
  mismatch and include change/confidence masks so real S2-to-HR pairs are not
  automatically treated as pixel-faithful supervision.
- Keep `S_core` as its own versioned sidecar. Do not copy the old
  Slovenia-only `S_core_v2.1` shape (`12×512×512` at 2.5 m) or the draft's
  six-channel 1 m tensor without an explicit new design. Freeze channel names,
  order, dtype, transform, vector snapshot, buffering rules, confidence and
  completeness semantics. Any HR-derived structure channel must be labelled
  train-time oracle/non-deployable and isolated from deployable conditioning.
- Replace separate per-tile fact and metadata JSON files with the actual
  47-column `metadata.parquet`. Describe `ccr_v1` and `refetch_record` as JSON
  columns and `png_path` as relative to the export root. Sidecar metadata may
  be stored alongside sidecar arrays, but it must join back to this row by
  exact `crop_id` and must not fork the HR facts contract.
- Replace the custom eight-class land-cover vocabulary with all eleven ESA
  WorldCover v200-2021 classes. Explain that proportions are area-weighted.
- Replace the deterministic `scene_class` rules with the actual two-source
  scene labeller: WorldCover defines admissible families and RemoteCLIP
  ViT-L/14 scores the HR image. List the ten family IDs and preserve disputed
  labels. Do not claim labels are independent of HR; RemoteCLIP consumes HR.
- State that 2,129 rows have disputed/null primary families. Do not say every
  row has a primary family.
- Explain the actual `ccr_v1` separation between caption slots and metadata
  fields, field-level provenance, and the fact that rendered captions do not
  ship. Preserve declared gaps: no material labels, no DEM relief, and no
  per-date SCL snow.
- Replace the draft's invented QA thresholds and seven-gate sequence with the
  implemented per-crop QC checks and declared limitations. In particular,
  missing pixels allow up to 2%, saturation is not gated at 0.5%, and there is
  no universally reliable per-crop watermark, global-shift, diagonal-seam, or
  sharpening-halo gate.
- Replace the whole-region test holdout and 5.12 km block scheme with the
  actual split contract: deterministic 20 km split blocks, 90/5/5 design,
  measured 10 km inter-split buffer, milestone block inheritance, and unseen
  blocks defaulting to train. Use realised counts train 59,007 / val 2,891 /
  test 2,728. Sidecars must inherit these values exactly; missing sidecars may
  reduce a split but must never reassign a crop or refill evaluation geography
  from train.
- Replace the proposed dataset directory tree with the realised layout:
  dataset card, metadata Parquet, export report, licence/attribution files,
  and `crops/{block}/{split_block_id}/{crop_id}.png`.
- Remove claims that this export ships WebDataset shards, a splits JSON,
  per-file SHA-256 values, a manifest-header hash, or byte-identical shard
  regeneration. The 30,082-row milestone has tar shards; the 64,626-row export
  is a hardlinked directory tree.
- Add the legal restriction prominently: this build is `private_research`,
  requested `train_research` only, and is **not distributable**. A later rights
  review does not retroactively upgrade this build.
- Limit the architecture acceptance contract to HR LoRA/adaptation, metadata
  conditioning, downstream caption rendering from `ccr_v1`, and blocked
  evaluation for the base. Add separate acceptance gates for the proposed
  temporal encoder and structural ControlNet only after their sidecar schemas
  and builds exist. Do not claim HR V1 alone can train them.
- Replace “all source rasters are immutable COGs” with the project's actual
  provenance model: sources can arrive through native COG/GeoTIFF, WMS, WMTS,
  or other vetted routes; every HR crop carries route identity and a refetch
  record. Derived HR PNGs are immutable for this version. A sidecar build must
  similarly record source assets, transforms, selection decisions, and
  checksums without assuming one transport format.
- Add independent rights checks for every new conditioning source. In
  particular, OSM-derived products carry ODbL obligations, and adding open S2
  or structure inputs does not make the private HR pixels distributable.
- Preserve the exporter/spec-version discrepancy as an explicit issue: the
  generated card names frozen V1.1, while V1.4 is the newest design document.
  Do not silently relabel existing bytes; require a deliberate lineage/version
  decision before publication.

The result must clearly distinguish three things: (a) the realised 64,626-row
HR export, (b) the older Slovenia-only paired corpus documented in the root
README, and (c) future S2/structure conditioning datasets. Never merge their
resolutions, modalities, sample counts, storage formats, or split rules.

Return both the corrected specification and a concise change log mapping each
removed or changed claim to its authoritative implementation evidence.
