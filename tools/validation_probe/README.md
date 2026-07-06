# `tools/validation_probe/` — corpus VALIDATION (not training, not a benchmark)

This directory holds **corpus-validation** utilities that characterise the schema-v5 synthetic branch
(`lr_synth`) and demonstrate the downstream consumption contract. **This repo generates the corpus; it
is not the model-development repo.** Nothing here is a trainer, a model, or part of the corpus build —
these are diagnostics, the corpus-side analogue of `data/slovenia/validate_sen2naip.py`.

| file | what it is |
|---|---|
| `qc_synth_vs_coreg.py` | Corpus statistics / **stronger QC**: per-split, per-band distribution stats + radial power-spectrum + edge-energy comparison of `lr_synth` vs `lr_coreg`, with NaN/inf/range checks. Pure NumPy. |
| `example_consume.py` | **Minimal dataset-consumption example** for the modelling repo to copy (loads main npz + synth sidecar, assembles the branches). Does NO training. |
| `probe_synth_sr.py` | **Lightweight learnability probe** (a few hundred steps, tiny CNN). Confirms `lr_synth` is usable as pixel-faithful supervision and mis-aligned `lr_coreg` is not. A diagnostic, **not a benchmark** — see the validation note in `docs/plans/slovenia_synthetic_lr_v5.md`. |
| `stage_a_diagnostic_results.json` | Recorded A/B/C diagnostic numbers (snapshot). |

The real loader/trainer integration (Stage-A `lr_source` selection + loss routing) lives in the
**modelling repo** `satellite_upscaling_new`, not here. The consumption contract this repo publishes is
`../../docs/CONSUMPTION_CONTRACT.md`.

Run (after `source scripts/_env.sh`):
```bash
python -m tools.validation_probe.qc_synth_vs_coreg --plot      # stronger QC (CPU, no model dep)
python -m tools.validation_probe.example_consume --name brezice_00
python -m tools.validation_probe.probe_synth_sr --arms A B C    # optional; needs the shared venv's torch
```
