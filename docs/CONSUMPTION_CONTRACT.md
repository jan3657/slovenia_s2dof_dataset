# Slovenia corpus — downstream consumption contract (schema v5)

Handoff for the **modelling repo** (`satellite_upscaling_new`). This corpus repo generates pairs; it
does not train models. This document is the stable contract for how to consume schema-v5.

**Applies to dataset v6.0 (903 tiles).** v6 added tiles, not keys — every key, shape, dtype and routing
rule below is unchanged from v5.1, so no consumer change is required. Two things to know:

- **Select `split == "train"`, not `split != "test"`.** v6 introduced a fourth split value,
  **`excluded_expansion`** (37 tiles), for expansion cells that fall in held-out granules. They belong to
  no split — see `DATASET_CARD.md` §5. A `!= "test"` filter silently pulls them into training and leaks a
  held-out granule.
- **35 of 903 tiles have no `lr_temporal`.** `temporal_schema` is blank for exactly those tiles and the
  manifest agrees with the arrays, so gate multi-frame paths on `temporal_schema` (or on the key's
  presence) rather than assuming it. train 606 / val 73 / test 187.

## Paths

```
data/sat_data/slovenia_corpus/
  manifest.csv                     # split (train/val/test/excluded_expansion), misreg_flag, quarantine, …
  manifest_v6.0.csv                # frozen release copy (+ CHECKSUMS_v6.0.sha256, dataset_version.json)
  pairs/<cell>.npz                 # main pair (real S2 + HR pyramid + temporal + OSM + S-core)
  pairs/<cell>.synth.npz           # schema-v5 SIDECAR: {meta, lr_synth}   ← synthetic LR + v5 metadata
  pairs/<cell>.sv2.npz             # S_struct v2.1 SIDECAR: {S_oracle_core_v2, channels, meta_v2}
  harmonization/dof2s2_global_v1.json
  metadata/dof_dates_national.csv  # official GURS per-sheet acquisition dates (52k rows)
```

Sidecars are the **source of truth** for `lr_synth` (non-destructive; main npz untouched). A future
embed mode may also place `lr_synth` inside the main npz — consumers should try the sidecar first, then
fall back to a `lr_synth` key in the main npz.

## Keys (exact)

Main npz `pairs/<cell>.npz`:
| key | shape | dtype | meaning |
|---|---|---|---|
| `hr_2.5` | `[3,512,512]` | float32 | HR target, DOF **display sRGB in [0,1]** @2.5 m (the ×4 SR target) |
| `lr_coreg` | `[3,128,128]` | float32 | **real** S2 RGB **reflectance** @10 m — domain anchor, **NOT pixel-aligned** to HR |
| `lr_nir_coreg` | `[128,128]` | float32 | real S2 NIR reflectance (optional) |
| `hr_0.5/1.25/2.5/5` | `[3,·,·]` | float32 | HR pyramid (sRGB [0,1]) |
| `osm_raster` / `S_oracle_core` | `[K,512,512]` | uint8 | structure priors (`meta.osm_layers` / `meta.S_oracle_core_channels`) |
| `meta` | — | json | original corpus metadata |

Sidecar `pairs/<cell>.synth.npz`:
| key | shape | dtype | meaning |
|---|---|---|---|
| `lr_synth` | `[3,128,128]` | float32 | **synthetic** S2 RGB **reflectance** @10 m — built ONLY from HR ⇒ **pixel-faithful** to HR |
| `lr_synth_nir` | `[128,128]` | float32 | **optional** synthetic S2 NIR (only if HR NIR / DOF050IR was built; σ_NIR=3.4). Absent by default. |
| `meta` | — | json | full v5 metadata (corpus meta + synth provenance + temporal-gap block) |

`lr_synth` is the same units/scale as `lr_coreg` (S2 reflectance, DN/10000 convention; ~[0, 0.5]) — a
**drop-in twin**. v5 `meta` adds: `synth_*` provenance, `s2_date`/`hr_date`/`temporal_gap_days`/
`hr_acquisition_date_quality`/`s2_cloud_fraction`/`coreg_residual_px`, `hr_source_product`,
`source_sheet_id`.

**Exact HR dates (v6.0).** `hr_acquisition_date_quality` is **`exact_sheet_date`** for 885/903 tiles
(per-sheet GURS DOF date via the TTN5 formula in `metadata_dof.py`; `source_sheet_id` populated). The
remaining 12 frontier tiles keep `year_fallback`. **`temporal_gap_days` is meaningful only when
`hr_acquisition_date_quality == "exact_sheet_date"`** (it can be large or negative — real S2 and HR are
days–months apart; that is the whole point of treating `lr_coreg` as non-pixel-faithful). `meta` also
carries `footprint_straddle` (tile spans >1 sheet; date is the centre sheet's).

**Noise.** `lr_synth` carries a small additive Gaussian (`synth_noise_mode`, default `fixed_gaussian`
σ≈0.0015 reflectance, per-tile-seeded → reproducible). Calibration against real S2 (`noise/
s2_noise_calib_v1.json`) confirmed this default is already well noise-matched (`synth_noise_mode`,
`synth_noise_sigma_rgb`, `synth_noise_calibration_version` record what was used).

**NIR.** `lr_synth_nir` is optional and **absent unless** the DOF050IR HR-NIR branch was built. Band
source is DOF050IR (IR,R,G; band 0 = IR). It is currently **un-harmonized** (no DOF→S2 NIR map yet), so
treat it as approximate until `harmonize_fit --fit-nir` is run. Check `meta.has_ir_or_nir` /
`meta.lr_synth_nir_key` before reading it.

## Recommended downstream usage

- **Supervised ×4 SR / full pixel (or diffusion) loss → use `lr_synth → hr_2.5`.** Aligned by
  construction, so pixel/perceptual/reconstruction losses are clean.
- **Do NOT apply a full pixel/HR reconstruction loss to `lr_coreg → hr_2.5`.** The pair is
  temporally/content mismatched (see `temporal_gap_days`, `coreg_residual_px`); a full pixel loss
  learns the mismatch.
- **If you use `lr_coreg`,** use it as a **real-domain branch** with weak/domain/cycle losses only
  (e.g. distribution/colour matching, adversarial/domain terms, cycle-consistency) — or purely for
  conditioning/domain exposure (e.g. with control-drop), not as a pixel target.
- **Mixed** is reasonable (e.g. 70% synth / 30% coreg) **provided** the coreg samples are excluded from
  (or strongly down-weighted in) the pixel loss. Route the loss per sample (see pseudocode).

## Example loader pseudocode (NOT a trainer)

```python
import json, numpy as np
def load_v5(corpus, name, prefer_synth=True):
    main = np.load(f"{corpus}/pairs/{name}.npz", allow_pickle=True)
    hr = main["hr_2.5"]                       # [3,512,512] sRGB [0,1]
    lr_coreg = main["lr_coreg"]               # [3,128,128] real S2 reflectance (NOT aligned)
    side = f"{corpus}/pairs/{name}.synth.npz"
    lr_synth, meta = None, json.loads(str(main["meta"]))
    try:
        sz = np.load(side, allow_pickle=True)
        lr_synth = sz["lr_synth"]; meta = json.loads(str(sz["meta"]))   # v5 meta lives in the sidecar
    except FileNotFoundError:
        pass
    use_synth = prefer_synth and lr_synth is not None
    return {
        "hr": hr,
        "lr": lr_synth if use_synth else lr_coreg,
        "is_pixel_faithful": bool(use_synth),     # ← drives loss routing
        "temporal_gap_days": meta.get("temporal_gap_days"),
    }

# loss routing (per sample): full weight on faithful (synth), weak/zero on real (coreg)
# w = 1.0 if is_pixel_faithful else real_pixel_loss_weight   # default real weight 0.0 in mixed mode
# loss = (w * per_sample_pixel_loss).sum() / w.sum().clamp_min(eps)
```

A runnable version of the loader example is `tools/validation_probe/example_consume.py`. The full
Stage-A reference implementation (loader flags + routed loss) lives in the modelling repo:
`satellite_upscaling_new/train/{dataset,train_stage_a}.py`, doc `docs/slovenia_v5_lr_source.md`.
