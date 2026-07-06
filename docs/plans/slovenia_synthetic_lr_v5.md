# Slovenia corpus — schema v5: synthetic Sentinel‑2 LR branch

**Status:** implemented 2026‑06‑19. Additive over schema v3/v4 (nothing existing is rewritten).
**Code:** `data/slovenia/synthetic_config.py`, `synthetic_s2_degradation.py`, `harmonize_fit.py`,
`gen_synth_lr.py`, `metadata_dof.py`, `validate_sen2naip.py`, `export_synth_viewer.py`,
`tests/test_synthetic.py`.

---

## 1. Why a synthetic branch at all

The corpus has two things we want to learn ×4 super‑resolution from:

- **HR** — GURS DOF aerial orthophoto, 0.5 m, display **sRGB** (`hr_*` pyramid; `hr_2.5` = `[3,512,512]`).
- **real S2** — coregistered Sentinel‑2 L2A reflectance at 10 m (`lr_coreg` = `[3,128,128]`).

`lr_coreg` ↔ HR is **not pixel‑faithful supervision**: the aerial flight and the S2 pass are days–months
apart, so the pair disagrees on harvested fields, moved cars, new/changed buildings, vegetation phenology,
plus residual coregistration error (`coreg_residual_px` ≈ 1–3 px). Training a pixelwise ×4 model on
`lr_coreg → HR` bakes that disagreement into the loss.

**The fix:** build a second LR, `lr_synth`, **only from HR**, by emulating Sentinel‑2's degradation. Because
it never touches the real S2, it is **perfectly co‑registered to HR by construction** and is the
pixel‑faithful target. The real branch is kept to anchor real S2 radiometry / noise / deployment domain.

```
            ┌── lr_synth  (built from HR; pixel‑faithful ×4 supervision)        ← NEW (v5)
   HR ──────┤
            └── lr_coreg  (real S2; radiometry+domain anchor, NOT pixel‑aligned) ← preserved
```

## 2. The degradation chain (`synthetic_s2_degradation.py`)

```
HR display sRGB [0,1]  (hr_2.5, 2.5 m, 512²)
  (1) linearise sRGB ───────────────── blur must happen in LINEAR light, not gamma space
  (2) per‑band Gaussian blur ────────── SEN2NAIP σ = R 3.0 / G 2.9 / B 2.9 (NIR 3.4), kernel≈13
  (3) bilinear ×4 downsample ────────── to 10 m, 128²; NO extra anti‑aliasing (the blur is the AA)
  (4) distribution harmonization ────── global DOF→S2 per‑band monotonic quantile map
  (5) S2‑calibrated noise ───────────── conservative additive Gaussian (reproducible per tile)
→ lr_synth  [3,128,128] float32 Sentinel‑2 surface reflectance  (drop‑in twin of lr_coreg)
```

### Why fixed SEN2NAIP σ and **not** a DOF↔S2 fit
σ is a **physics‑informed prior**, taken from SEN2NAIP (`opensr_degradation/naipd/blur.py`:
`torchvision.GaussianBlur(13, sigma=…)` with R,G,B,NIR = 3.0, 2.9, 2.9, 3.4; the paper states the same).
We deliberately **do not** re‑fit σ by minimising MAE between Slovenian DOF and real S2: that MAE
confounds true sensor blur with temporal/content disagreement, and minimising it would **over‑blur** the
LR to "explain away" content it cannot match. The σ were optimised by SEN2NAIP for kernel size 13, so we
reproduce that kernel (`BLUR_TRUNCATE=2.0` → scipy radius ≈ 6).

### Why linearise sRGB before blurring
Blur is a physical area‑integration of **linear** radiance. Done in gamma space it mis‑shapes the edge
response, and the harmonization (step 4) is a per‑band *pointwise monotonic* map, so it **cannot** undo a
spatial error. Hence linearise → blur is non‑redundant. (DOF is delivered as 8‑bit display imagery; we
treat it as sRGB‑encoded and decode it. `gamma_mode` is configurable: `srgb` default, `g22`, or `linear`.)
Note the validation against SEN2NAIP uses `gamma_mode="linear"` because SEN2NAIP's HR is already
reflectance, not sRGB — that is the correct apples‑to‑apples space for *their* data, not ours.

### Why harmonization is distribution‑based, not pixelwise‑learned
A pixelwise harmonizer trained on misaligned DOF/S2 would learn the temporal/content mismatch. A per‑band
**monotonic quantile map** matches only the marginal histograms — it corrects colour/brightness/scale
without inventing pixel correspondences, so it is robust to local date/content disagreement. It is fit once,
corpus‑wide (`harmonize_fit.py`), and applied identically to every tile. Optional weak per‑cell refinement
(`harmonization_mode="per_cell_refine"`, α 0.1–0.3) is wired but **off by default**.

## 3. Implementation validation against SEN2NAIP (`validate_sen2naip.py`)

We degrade SEN2NAIP's **own** HR with our chain and compare to SEN2NAIP's published LR. This validates the
*implementation* (band order, σ, downsample, scaling, colour space) — it is **not** used to tune σ.

| run | SSIM | corr | MAE (refl) | verdict |
|---|---|---|---|---|
| our chain vs SEN2NAIP LR (n=30×3) | **0.946** | **0.982** | 0.0028 | PASS — no chain bug |
| sanity (spatial transpose) | 0.21 | 0.02 | 0.023 | collapses ⇒ the check is sensitive |

The small residual MAE is SEN2NAIP's own harmonization + signal‑dependent noise, which we apply
distribution‑wise instead. (SEN2NAIPv2 HR/LR: RGBN, DN/10000 reflectance, HR 520² / LR 130², ×4. Local
copy: `satellite_upscaling_new/data/sat_data/sen2naipv2/`.)

## 4. Official Slovenian (GURS) metadata — what was found (`metadata_dof.py`)

**Products** (CC‑BY 4.0; source = Cyclic Aerial Survey, orthorectified on lidar DMR since 2015):

| product | GSD | bands |
|---|---|---|
| DOF025 | 0.25 m | RGB |
| DOF050 | 0.50 m | RGB (**the corpus HR** — fetched via the `DOF5` WMS @0.5 m) |
| DOF050IR | 0.50 m | **3‑band false‑colour, order IR, R, G** — NIR first, **no blue** (verified) |

**Per‑sheet acquisition dates** are published **only** as static Excel "all dates" spreadsheets (no live
date API; the `DOF5` WMS has no time dimension). We download + normalise all three:

- `Vsi_datumi_DOF025_D96_okt_2025.xlsx`, `…DOF050…`, `…DOF050IR…` on `e-prostor.gov.si/fileadmin/struktura/Ortofoto/`.
- Columns `DATOTEKA` (sheet file, e.g. `A024062C.tif`), `DAT_POSN` (date — **mixed** Excel‑serial +
  literal `dd.mm.yyyy` text; both handled), `OPOMBE`. **No cycle/year column.**
- Ingested → `metadata/dof_dates_national.csv` (**52,101 rows**, years **2009–2025**, all parsed) +
  `…_latest.csv` (latest revision per sheet).

**Per‑tile join — known blocker.** Mapping a tile (EPSG:3794 centre) to its DOF date needs the **TTN5
sheet grid geometry**; the sheet‑name → coordinate formula is **not officially documented** and no
sheet‑index polygon layer is bundled. So the per‑tile join is **pluggable**:
`metadata_dof.py --join --sheet-index <TTN5 polygons>` does an exact spatial join (geopandas); without it
we fall back to the existing **CAS‑cycle year** (`date_precision='year_fallback'`, matching
`recover_dof_date.py`). The national date table is fully ingested either way — supplying a TTN5 sheet
index later upgrades every tile to an exact per‑sheet date with no re‑download.

**CLSS / POF / POFI (future, better HR).** GURS's new cyclic lidar (CLSS, 2023–2025, clss.si) ships **POF
"popolni ortofoto"** — a *true* orthophoto (building lean removed) + **POFI** (NIR), ~16 cm source GSD.
Potentially a sharper HR source than DOF025. Not integrated; documented as future work.

### Deviation we flagged
opensr‑degradation's **code** applies harmonization *before* the blur (a pointwise gamma on full‑res HR);
the **paper** (and our design) harmonizes *after* downsample. Ours is correct for a *distribution* map: we
match the **LR** histogram, so the map must be fit and applied on the LR, after blur+downsample. Documented,
intentional.

## 5. Schema v5 additions (all additive)

New npz arrays (in the main `pairs/<cell>.npz` with `--embed`, or in `pairs/<cell>.synth.npz` sidecar):

| key | shape | dtype | meaning |
|---|---|---|---|
| `lr_synth` | `[3,128,128]` | float32 | synthetic S2 LR, reflectance — **drop‑in twin of `lr_coreg`** |
| `lr_synth_nir` | `[128,128]` | float32 | synthetic NIR LR (only if a DOF050IR NIR HR is present; off by default) |
| `lr_synth_unharmonized` | `[3,128,128]` | float32 | debug: linear‑light pre‑harmonization (`--debug`) |
| `lr_synth_linblur` | `[3,128,128]` | float32 | debug: same as above (alias) |

New `meta` fields (sidecar `.json` / sidecar npz `meta`): `synth_schema_version=5`, `lr_synth_units`,
`lr_synth_band_order`, `synth_degradation_mode`, `synth_sigma_rgb`, `synth_sigma_nir`, `synth_gamma_mode`,
`synth_downsample`, `synth_harmonization_mode`, `synth_harmonization_version`, `synth_noise_*`; the
real‑S2 temporal‑gap block `s2_scene_id` / `s2_date` / `hr_date` / `hr_acquisition_date` /
`hr_acquisition_date_quality` / `temporal_gap_days` / `s2_cloud_fraction` / `coreg_residual_px`; and HR
provenance `hr_source_product` / `hr_source_resolution_m` / `has_ir_or_nir` / `source_sheet_id`.

> `temporal_gap_days` is only meaningful when `hr_acquisition_date_quality == "exact_date"` (i.e. after a
> TTN5 sheet‑index join). With the CAS‑year fallback the HR date is the campaign centre, so the gap is
> indicative only — the quality flag tells consumers which.

**Untouched:** `lr`, `hr`, `lr_coreg`, `lr_nir*`, `hr_0.5/1.25/2.5/5`, `lr_temporal`, `lr_*` temporal keys,
`osm_raster`, `S_oracle_core`, and all existing meta.

## 6. How to run (uv venv; `source scripts/_env.sh` first)

```bash
# 0. (one‑off) deps added for v5
uv pip install --python "$VIRTUAL_ENV" openpyxl          # Excel date lists

# 1. official DOF metadata: download national date tables + per‑tile join (CAS‑year fallback)
python -m data.slovenia.metadata_dof --download
python -m data.slovenia.metadata_dof --join              # add --sheet-index ttn5.gpkg for exact dates

# 2. fit the global DOF→S2 harmonization (train split only → no val/test leakage)
python -m data.slovenia.harmonize_fit --max-pairs 470

# 3. validate the degradation chain against SEN2NAIP (implementation check, not σ tuning)
python -m data.slovenia.validate_sen2naip --n 40
python -m data.slovenia.validate_sen2naip --n 40 --sanity-bad   # must collapse

# 4. dry run on a few tiles + visual QC
python -m data.slovenia.gen_synth_lr --limit 8 --debug --sidecar
python -m data.slovenia.export_synth_viewer --debug-from-sidecar --n 8

# 5. full corpus (≈730 tiles). Sidecar = fast + non‑destructive (default we shipped):
python -m data.slovenia.gen_synth_lr --sidecar --workers 8
#    …or embed lr_synth INTO the main npz (true drop‑in for the consumer, rewrites each file):
python -m data.slovenia.gen_synth_lr --workers 4

# tests
python -m data.slovenia.tests.test_synthetic
```

### Consuming `lr_synth`
- **embed mode:** the consumer swaps `z["lr_coreg"]` → `z["lr_synth"]` in the same npz — both are
  `[3,128,128]` reflectance, so the existing Stage‑A path (`build_control` bicubic×4 + gamma) is unchanged.
- **sidecar mode:** `np.load(pairs/<cell>.synth.npz)["lr_synth"]` (else fall back to `lr_coreg`).

## 7. Configuration & ablations (`SynthConfig`)
- degradation: `fixed_sen2naip_sigma` (default) | `jittered_sigma` (`sigma_jitter_frac`).
- `gamma_mode`: `srgb` (default) | `g22` | `linear`.
- harmonization: `global` (default) | `none` | `per_cell_refine` (α default 0.2, off).
- NIR: `nir_enabled` (default False — no DOF050IR imagery fetched yet; band order IR,R,G is encoded).
- noise: `noise_enabled` (default True), per‑band reflectance σ, reproducible per‑tile RNG.

## 8. Known limitations / open issues
1. **Per‑tile DOF dates** need a TTN5 sheet‑index geometry to move past CAS‑year fallback (national table
   already ingested; join is one command away once a sheet index is supplied).
2. **No DOF NIR HR** downloaded → `lr_synth_nir` disabled. DOF050IR (IR,R,G) is available; fetching it is
   future work (the NIR code path + σ=3.4 are ready).
3. **HR is DOF050 (0.5 m)**, not DOF025 (0.25 m). `hr_2.5` is a downsample of the 0.5 m HR, which is the
   correct 2.5 m grid for the SEN2NAIP ×4 prior; DOF025/CLSS‑POF would give a crisper HR if re‑downloaded.
4. **Noise model is conservative additive Gaussian**, not SEN2NAIP's learned signal‑dependent noise; tune
   `noise_sigma_refl` from real S2 if synth looks too clean.
5. **sRGB assumption for DOF** is not officially documented as sRGB; the downstream distribution
   harmonization makes the pipeline robust to this, and `gamma_mode` is configurable.

## 9. Validation: downstream learnability (DIAGNOSTIC, not a benchmark)

A small Stage-A diagnostic confirmed the schema-v5 hypothesis: **coreg-only barely improved over
identity, while synth-only improved strongly on aligned validation.** This supports using `lr_synth`
as pixel-faithful supervision and `lr_coreg` only as a real-domain branch in downstream model training.

A tiny ×4 SR refiner (a few hundred steps, run via the modelling repo's Stage-A loader; reproducible
corpus-side with `tools/validation_probe/probe_synth_sr.py`) was trained per LR source and evaluated on
a fixed val set using **aligned synth controls** (so the metric reflects true SR fidelity, not content
agreement):

| arm | train source | val PSNR (aligned) ↑ | val L1 ↓ |
|---|---|---|---|
| identity (upsampled LR, no SR) | — | 14.46 | 0.315 |
| **A** | `lr_coreg` (real S2, mis-aligned) | **14.85** | 0.283 |
| **B** | `lr_synth` (pixel-faithful) | **22.23** | 0.103 |
| **C** | mixed 70/30, coreg loss weight 0 | **22.16** | 0.105 |

> ⚠️ **This is a diagnostic, NOT a benchmark.** Tiny model, few steps, small subset, on a shared node.
> It is evidence that the corpus supports the intended learning — not a model result. Real training
> lives in the modelling repo. Numbers snapshot: `tools/validation_probe/stage_a_diagnostic_results.json`.

Reading: coreg-trained (A) barely beats the no-op identity baseline — you essentially cannot learn
pixel-faithful ×4 SR from temporally-misaligned real S2, which is the whole motivation for `lr_synth`.
Synth (B) gains ≈ +7 dB; mixed (C) matches B on fidelity while the real branch (weight 0) adds domain
exposure. Frequency/edge QC (`tools/validation_probe/qc_synth_vs_coreg.py`) shows `lr_synth` is
distribution- and spectrum-consistent with real S2 per split, with 0 NaN/inf/range issues.

## 10. Roadmap (next corpus-side priorities — NOT this repo becoming a trainer)

1. ✅ **DONE — TTN5 exact-date join** → exact per-tile DOF acquisition dates (§11). No geometry file
   needed: a verified closed-form sheet-name→EPSG:3794 formula. 718/730 tiles now `exact_sheet_date`.
2. ✅ **DONE (wired) — DOF050IR / NIR branch** (band order IR,R,G) → `lr_synth_nir` (σ=3.4); opt-in,
   default off; needs a DOF050IR endpoint or supplied HR-NIR sidecars (§12).
3. ✅ **DONE — stronger `lr_synth` vs `lr_coreg` QC** (`tools/validation_probe/qc_synth_vs_coreg.py`:
   per-band stats + radial PSD + edge energy + HF fraction).
4. **DOF025 / CLSS POF investigation** as a crisper HR source (POF is a true orthophoto, ~16 cm). OPEN.
5. ✅ **DONE — noise-model calibration from real S2** (§13). Result: the conservative fixed σ is already
   well-calibrated; calibration is shipped as an opt-in that confirms (does not overturn) the default.

Out of scope for this repo: full Stage-A/Stage-B training, real-cycle loss development, long training
scripts as corpus commands, model-specific experiment logic. Those belong in the modelling repo; the
consumption contract is `docs/CONSUMPTION_CONTRACT.md`.

## 11. Exact per-tile DOF dates — TTN5 sheet formula (`metadata_dof.py`)

The GURS national date table (`metadata/dof_dates_national.csv`, 52,101 rows, fully parsed to exact
dates) lists a date per **1:5000 sheet**; the only missing link was sheet-name → footprint. There is
**no official downloadable sheet-index geometry** (the GURS WMS `SI.GURS.ZPDZ` exposes only the raster
`DOF5`; the vector "Razdelitev na liste" lives behind the JGP SPA / a dead-TLS mirror). Instead the
sheet name decodes via a **closed-form grid formula** (Yugoslav/GURS Gauss-Krüger trigonometric-section
nomenclature carried into D96/TM):

```
name = [L][AA][BB][PC][rev?]   e.g. D051062C   PC=product (62 DOF050 / 58 DOF025 / 59 DOF050IR)
sub-sheet 2250 m (E) × 3000 m (N);  parent 1:50000 section 22500 × 15000 = 10×5 sub-sheets (BB 1..50)
L = parent E-column A..L (A=west);  AA = parent N-row 1..12 (1=south);  origin SW = (E0,N0)=(373000,29000)
decode: pe=E0+(col-1)·22500 ; pn=N0+(AA-1)·15000 ; bc=(BB-1)%10 ; br=(BB-1)//10
        e_min=pe+bc·2250 ; n_max=pn+15000−br·3000 ; box=(e_min, n_max−3000, e_min+2250, n_max)
```

**Verification (this is the source of truth — the arithmetic is not officially published):** 3304/3304
DOF050 sheets round-trip centre→name→centre; the 5 city checks (Ljubljana/Brežice/Maribor/Koper/Murska
Sobota) land on real dated sheets; the generated grid reproduces Slovenia's bbox; **718/730 corpus tiles
decode to existing dated sheets**. The 12 misses are all border tiles (cols A/B west, K east; e.g.
`novagorica_00`) whose nearest real sheet is ≥1.76 km away — genuine frontier, correctly kept as
`year_fallback`. Per-sheet "latest" date = the served DOF5 mosaic: the national latest-year split is
near-perfect thirds (2023 ≈ 2024 ≈ 2025 ≈ 1100 each) — the signature of the CAS 3-year rolling cycle.

Footprint straddle: a 1280 m tile often crosses a sheet boundary (553/730), but 90 % of straddlers have
identical dates across sheets and 97 % within 16 days; the tile **centre** picks the date and
`footprint_straddle` flags the rest. Output: `metadata/dof_metadata_percell.json` (+`.csv`,
`dof_join_qc.json`) — `hr_acquisition_date` + `date_precision` (`exact_sheet_date`|`year_fallback`) +
`source_sheet_id`. These flow into the sidecar meta, making `temporal_gap_days` meaningful (e.g.
`celje_00` HR 2025-05 vs S2 2024-06 → −305 d — concrete proof `lr_coreg` is not pixel-faithful).

```
python -m data.slovenia.metadata_dof --join                      # exact dates, TTN5 formula (default)
python -m data.slovenia.metadata_dof --join --sheet-index x.gpkg  # override w/ a supplied geometry
```

## 12. Optional NIR branch — DOF050IR (`dof_nir.py`, `--nir`)

`lr_synth_nir` [128,128] is built from a near-infrared HR channel exactly like RGB but with σ_NIR=3.4.
The NIR HR comes from GURS **DOF050IR** (0.5 m false-colour, band order **IR,R,G**, no blue): band 0 =
IR → `hr_nir_2.5`. It is **opt-in and default-off**; RGB-only generation is byte-for-byte unchanged.

`dof_nir.py` fetches DOF050IR over a tile's `bbox_core` on the SAME EPSG:3794 grid as the RGB HR (so the
IR is pixel-aligned to `hr_2.5` by construction) and writes a non-destructive `pairs/<cell>.hrnir.npz`
sidecar. `verify_ir()` cross-checks alignment + band order in one shot: DOF050IR band 1 is RED, so
`corr(IR[1], hr_2.5[R]) ≈ 1` proves both alignment and the IR-first order. `gen_synth_lr --nir` then
reads HR NIR from the main npz **or** the `.hrnir.npz` sidecar, degrades it, and stores `lr_synth_nir`
in the `.synth.npz` sidecar; a cell with no HR NIR is **skipped** (not an error) unless `--nir-strict`.

**Source status — verified BLOCKER (2026-06):** there is **no non-interactive official endpoint** for
DOF050IR. Live GetCapabilities of all four GURS WMS services (public ZPDZ, INSPIRE, DTS, cadastre)
expose RGB-only orthophoto layers (DOF050 / DOF025 / OI overview) — zero IR layers; the ISO-19139
metadata lists no Atom/WCS download for OI, and the only free per-sheet path is the **Keycloak-login**
JGP app (DOF050 RGB only). The IR product is produced (band order **IR, R, G** — confirmed by the GURS
metadata; 0.5 m; CC-BY 4.0) but free machine access doesn't exist: a user must place a **manual data
order** (`gic.gu@gov.si`) or use the login app. So the branch is opt-in and needs a DOF050IR
`--wms-url/--layer` (if one appears) or HR-NIR sidecars supplied directly; the fetch raises a clear
error otherwise and nothing else breaks. (`lr_synth_nir` is currently un-harmonized — NIR distribution
harmonization needs paired HR-NIR + real-S2 NIR `lr_nir_coreg`, a small follow-up via
`harmonize_fit --fit-nir`.)

```
python -m data.slovenia.dof_nir --build --wms-url <IR_WMS> --layer <IR_LAYER> --limit 4   # opt-in fetch
python -m data.slovenia.gen_synth_lr --sidecar --nir                                      # adds lr_synth_nir
```

## 13. Noise calibration from real S2 (`calibrate_noise.py`, `--noise-mode`)

Estimates a robust, reproducible, NON-LEARNED noise model from real `lr_coreg`. Per band it measures the
Immerkær (Laplacian-MAD) noise floor of real S2 (`σ_real`) and of the noiseless synth (`σ_synth0`), and
the residual-matched additive σ = √max(0, σ_real²−σ_synth0²). It also fits an optional signal-dependent
`var = a + b·μ` (per-window Immerkær, not raw window variance — the latter would measure content).

**Result (held-out val, Immerkær residual σ vs real S2):** noiseless synth already ≈ real S2
(R .0021/G .0015/B .0015 vs real R .0020/G .0016/B .0014); the conservative fixed σ=0.0015 and the
calibrated σ (≈ .0013/.0015/.0016) both land just above real, signal-dependent overshoots. So the
**degradation chain is already well noise-matched** and the conservative default is validated, not
overturned. `noise_mode ∈ {none, fixed_gaussian (default), calibrated_gaussian, signal_dependent}`;
calibration artifact `noise/s2_noise_calib_v1.json` (versioned) carries σ's + the mode-comparison QC.
Recommendation: **keep `fixed_gaussian` default**; `calibrated_gaussian` is available and ≈ equal.

```
python -m data.slovenia.calibrate_noise --split train --max-pairs 200 --compare     # fit + QC
python -m data.slovenia.gen_synth_lr --sidecar --noise-mode calibrated_gaussian \
       --noise-calibration data/sat_data/slovenia_corpus/noise/s2_noise_calib_v1.json
```
