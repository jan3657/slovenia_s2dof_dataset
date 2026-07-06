# Slovenia corpus — v5.1 release provenance (2026-06-19)

Schema-v5.1 is **additive and non-destructive**: it adds exact DOF dates, an opt-in NIR branch, and a
real-S2 noise calibration on top of v5. The `lr_synth` arrays are byte-identical to v5 (degradation is
deterministic); only sidecar **meta** was refreshed with exact dates. Main `pairs/<cell>.npz` are
untouched (verified: every main npz mtime predates every sidecar; 0 mains modified during the build).

## Exact commands used (reproducible build order)

```bash
source scripts/_env.sh

# 1. Exact per-tile DOF acquisition dates — TTN5 sheet formula (no geometry file needed).
#    (national date table already ingested via:  python -m data.slovenia.metadata_dof --download)
python -m data.slovenia.metadata_dof --join
#    → metadata/dof_metadata_percell.{json,csv}, metadata/dof_join_qc.json
#    718/730 exact_sheet_date, 12 frontier year_fallback; dates 2023-06-17 … 2025-05-02

# 2. Real-S2 noise calibration + held-out mode-comparison QC.
python -m data.slovenia.calibrate_noise --split train --max-pairs 200 --compare
#    → noise/s2_noise_calib_v1.json  (residual-matched σ ≈ 0.0013/0.0015/0.0016; best match = none →
#      the conservative fixed default is validated, not overturned)

# 3. Regenerate all synth sidecars with exact-date meta (default = fixed_gaussian noise, RGB-only).
python -m data.slovenia.gen_synth_lr --sidecar --force --workers 8
#    → pairs/<cell>.synth.npz × 730  (lr_synth unchanged; meta now carries exact dates + provenance)

# 4. Release artifacts: per-tile manifest, checksums, VERSION, dataset_version.json (this build step).
#    → manifest_v5.1.{csv,parquet}, CHECKSUMS_v5.1.sha256, VERSION, dataset_version.json

# 5. QC + tests.
python -m tools.validation_probe.qc_synth_vs_coreg --max-per-split 0     # 0 numeric issues
python -m data.slovenia.export_synth_viewer --cells <diverse 8> --out reports/assets/synth_viewer_v5.1
python -m data.slovenia.tests.test_synthetic        # 14/14
python -m data.slovenia.tests.test_metadata_dof     # 11/11
python -m data.slovenia.tests.test_nir              # 7/7

# OPTIONAL — NIR branch (off by default; needs a DOF050IR source, see docs §12 — currently no
# non-interactive GURS endpoint, so supply --wms-url/--layer or hr_nir sidecars):
# python -m data.slovenia.dof_nir --build --wms-url <IR_WMS> --layer <IR_LAYER>
# python -m data.slovenia.gen_synth_lr --sidecar --nir
```

## Verification results (this build)

- **Sidecar coverage:** 730/730 (`manifest_v5.1.csv`, `missing_sidecars=0`).
- **Main NPZ untouched:** newest main mtime 2026-06-19 01:02 < oldest sidecar 15:20; 0 mains rewritten.
- **Date join:** 718 `exact_sheet_date` + 12 `year_fallback`; formula round-trip 3304/3304; per-year
  136/333/249 (CAS 3-year rolling cycle). `temporal_gap_days` real: 93% of pairs >60 d apart (median 101).
- **Noise:** all 730 sidecars `fixed_gaussian` σ=0.0015; calibration `s2noise_immerkaer_v1` shipped.
- **QC:** 0 NaN/inf/range across 730 sidecars; synth medians track real S2; 8 visual panels.
- **Tests:** 32/32 pass.
- **Checksums:** `CHECKSUMS_v5.1.sha256` = sha256 of 730 sidecars + 6 artifacts; see `dataset_version.json`
  `checksums_rollup_sha256` for the manifest fingerprint.

## What changed vs v5
1. `metadata_dof.py` — verified TTN5 sheet-name→EPSG:3794 formula → exact per-sheet dates (no `--sheet-index` needed).
2. `dof_nir.py` (+ `gen_synth_lr --nir`) — opt-in DOF050IR/NIR branch (`lr_synth_nir`, σ=3.4); source-blocked, off by default.
3. `calibrate_noise.py` (+ `gen_synth_lr --noise-mode`) — real-S2 noise calibration; default stays `fixed_gaussian`.

Full design: `docs/plans/slovenia_synthetic_lr_v5.md` §11–13. Consumption: `docs/CONSUMPTION_CONTRACT.md`.
