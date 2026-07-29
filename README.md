# Slovenia Sentinel‑2 → DOF Super‑Resolution Dataset

Generation pipeline + the built corpus for a national, tightly co‑registered **Sentinel‑2 (10 m) →
aerial DOF (0.5 m)** super‑resolution dataset for Slovenia (urban‑focused, multi‑class). Factored out
of `satellite_upscaling_new` so the modelling repo stays tidy. **CPU + network only** — no GPU/training.

## Start here
- **Dataset card (use this to build models):** [`data/sat_data/slovenia_corpus/DATASET_CARD.md`](data/sat_data/slovenia_corpus/DATASET_CARD.md)
- **Full design + build log / decisions:** [`docs/plans/slovenia_dataset_build_spec.md`](docs/plans/slovenia_dataset_build_spec.md) (§1–§7 design; §8 coreg root‑cause+recipe; §9 national build; §10 overnight QC, viewer, OSM, dataset card)
- **Human alignment viewer (offline):** open `reports/assets/align_viewer/align_viewer.html`
- **Temporal-stack alignment viewer (offline, v4):** open `reports/assets/temporal_viewer/temporal_viewer.html`
  — judge which of the 10 LR frames per tile are fusion-grade vs should be dropped (timeline cross-fade +
  time-lapse, pick-a-base blink/swipe/diff, per-frame NCC + anchor-fallback colour-coding, SCL mask, OSM/DOF
  reference, nudge/zoom). 8 curated cells. **How to open:** double-click the HTML (loads `data.js` + folder
  PNGs); if your browser blocks `file://` subresources, run `python -m http.server` in that folder and open
  `http://localhost:8000/temporal_viewer.html`. Regenerate copies: `python -m data.slovenia.export_temporal_viewer`.

## The corpus
`data/sat_data/slovenia_corpus/` — **903 pairs** (128 v1 urban/tail + 602 v5 national
urban/suburb/village + 173 v6 expansion), 7 MGRS granules, ≈1,480 km².
`manifest.{csv,parquet}` (58 cols), per‑pair `pairs/<cell>.npz` — co‑registered S2→DOF pyramid +
v4 multi‑temporal stack + OSM raster + `S_oracle_core`. v1 pairs are compressed (~76 MB), v5/v6
uncompressed (~265 MB); **≈206 GB** total. Fidelity at 2.5 m & 5 m; 1.25 m provisional; 0.5 m generative.

**Splits: train 606 / val 73 / test 187 + 37 `excluded_expansion`.** The split is granule‑level (a whole
MGRS granule belongs to one split), so expansion cells landing in a held‑out granule are kept but assigned
to none of the three — they can go neither into val/test (that would change what the published splits mean)
nor into train (their granule is held out). Rule and rationale: `data/slovenia/stamp_split.py`.
**Expansion therefore grows train only**; val/test have been frozen at 73/187 since v5.

`pairs/_fork_incomplete/` holds **109 further cells as raw stage‑1 builds** (`hr`/`lr`/`lr_nir` only —
downloaded but never co‑registered), including 18 more Ljubljana and 12 more Maribor tiles. The expensive
downloads are already paid for; bringing them to parity needs coreg → temporal → OSM → pack_S → synth →
sv2. Not part of v6. Earlier validation artifacts: `slovenia_v0`, `slovenia_exp1`, `slovenia_prop`.

Check corpus completeness at any time with `python -m data.slovenia.report_parity` (seconds, reads only
npz zip directories) — `grade=fidelity` in the manifest describes the **coregistration lock only** and
says nothing about whether enrichment keys are present.

**Schema v5 — synthetic Sentinel‑2 LR branch (additive):** every tile also has `lr_synth`
`[3,128,128]` S2 reflectance built **only from HR** (so it is pixel‑faithful to HR by construction),
for supervised ×4 fidelity; the real `lr_coreg` branch is preserved as the radiometry/domain anchor
(not pixel‑aligned — see `meta.temporal_gap_days`). Shipped as `pairs/<cell>.synth.npz` sidecars
(non‑destructive; `lr_synth` is **not** embedded in the main npz). Validated against SEN2NAIP (SSIM 0.95).
Full design + how‑to: [`docs/plans/slovenia_synthetic_lr_v5.md`](docs/plans/slovenia_synthetic_lr_v5.md).

> **Scope:** this repo **generates and validates** the corpus — it is *not* the model‑training repo.
> The downstream consumption contract is [`docs/CONSUMPTION_CONTRACT.md`](docs/CONSUMPTION_CONTRACT.md);
> corpus‑side validation/QC lives in [`tools/validation_probe/`](tools/validation_probe/). The Stage‑A
> loader/loss‑routing reference implementation lives in the **modelling repo** `satellite_upscaling_new`.
> A small learnability diagnostic confirmed v5 (coreg‑only ≈ identity, synth‑only +~7 dB on aligned val
> — see the v5 doc §9, marked *diagnostic, not a benchmark*).

**Dataset version: v6.0** (`data/sat_data/slovenia_corpus/{VERSION,dataset_version.json}`) — the national
expansion to 903 tiles, brought to full parity (osm_raster + `S_oracle_core` + split + temporal) and frozen.
Schema is unchanged from v5 (v6 adds tiles, not keys), so the v5 consumption contract holds verbatim.
Release manifest `manifest_v6.0.csv`, integrity `CHECKSUMS_v6.0.sha256`, build log `PROVENANCE_v6.0.md`.
Freeze a version with `python -m data.slovenia.freeze_release --version <V>` — through v5.1 the release
artifacts were assembled by hand, which is how 903 tiles came to sit on disk while every doc said 730.

v5.1 (superseded, artifacts retained) added exact per‑sheet DOF dates, the opt‑in DOF050IR/NIR branch,
and the real‑S2 noise calibration.

### Recommended downstream usage (the important bit)
Full contract: [`docs/CONSUMPTION_CONTRACT.md`](docs/CONSUMPTION_CONTRACT.md). In short:
- **Supervised ×4 SR / full pixel (or diffusion) loss → use `lr_synth → hr_2.5`.** Aligned by
  construction, so pixel/perceptual/reconstruction losses are clean.
- **Do NOT apply a full pixel/HR loss to `lr_coreg → hr_2.5`.** Real S2 and HR are days–months apart
  (v5.1 exact dates: **93% of pairs >60 d apart**, median 101 d) — a pixel loss learns the mismatch.
  Use `lr_coreg` only as a **real‑domain branch** (weak/domain/cycle losses, or conditioning/domain
  exposure). Route the loss per sample on `meta.is_pixel_faithful`/`hr_acquisition_date_quality`.
- **Mixed (e.g. 70% synth / 30% coreg)** is fine *provided* coreg samples are excluded from / strongly
  down‑weighted in the pixel loss. Reference loader + routed loss live in the modelling repo
  (`satellite_upscaling_new/train/{dataset,train_stage_a}.py`); runnable example
  [`tools/validation_probe/example_consume.py`](tools/validation_probe/example_consume.py).
- **NIR (`lr_synth_nir`) is optional and absent by default** — check `meta.has_ir_or_nir` before reading.

## Pipeline (`data/slovenia/`, run from the project root after `source scripts/_env.sh`)
1. `select_aois.py`        — WorldCover‑scored AOIs on the EPSG:3794 grid, clipped to the national boundary → `aoi_manifest.csv`
2. `build_corpus.py`       — per‑cell DOF5(WMS) + leaf‑on S2(STAC) download, seam‑aware granule pick (`--shard k/n` for parallel)
3. `coregister_pairs.py <dir> --anchor-window 2024-02-15/2024-04-15 --force` — per‑granule leaf‑off **anchor** coreg + PSR‑calibrated grade
4. `make_manifest.py`      — manifest + QC + contact sheet
5. `overnight.py`          — integrity audit, geographic split, calibration hardening, radiometric characterization
6. `export_align_viewer.py`— curated alignment viewer + OSM (Overpass) truth layer
   (`calibrate_residual.py`, `diag_rootcause.py` are the coreg analyses behind §8.)

**Synthetic LR branch (schema v5)** — see [`docs/plans/slovenia_synthetic_lr_v5.md`](docs/plans/slovenia_synthetic_lr_v5.md):
1. `metadata_dof.py --download --join`  — ingest official GURS DOF date lists + **exact per‑tile dates**
   via the verified TTN5 sheet formula (718/730 `exact_sheet_date`; §11). No geometry file needed.
2. `harmonize_fit.py --max-pairs 470`   — fit the global DOF→S2 distribution harmonization (train split)
3. `validate_sen2naip.py --n 40`        — validate the degradation chain against SEN2NAIP (impl check)
4. `calibrate_noise.py --split train --compare` — calibrate the S2 noise model from real `lr_coreg` (§13)
5. `gen_synth_lr.py --sidecar --workers 8` — write `lr_synth` for all tiles (sidecar = non‑destructive)
6. `export_synth_viewer.py` / `tests/{test_synthetic,test_metadata_dof,test_nir}.py` — visual QC + unit tests
- Optional NIR (§12, opt‑in/off by default): `dof_nir.py --build --wms-url <IR> --layer <IR>` then
  `gen_synth_lr.py --sidecar --nir` → `lr_synth_nir` (DOF050IR band order IR,R,G; needs an IR endpoint).

To extend to the full national set / more cities: see spec §9 "How to scale" + §9 known‑limitations.

## Sources & licensing
GURS **DOF5** (CC‑BY 4.0) · Sentinel‑2 L2A via AWS Earth Search (Copernicus, free/open) ·
**OSM** Overpass (ODbL) · ESA **WorldCover** 2021 (CC‑BY 4.0) · GADM boundary. Attribution‑only.

## Notes
- Shares the `satellite_upscaling` venv; `scripts/_env.sh` sets the proxy + venv + cwd.
- Pre‑training to‑dos (see dataset card "Known limitations"): radiometric harmonization (recommended),
  per‑cell re‑register the 4 `misreg_flag` tiles, human GCP validation to lift 1.25 m provisional→earned.
