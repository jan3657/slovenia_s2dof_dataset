# Slovenia corpus — v6.0 release provenance (2026-07-29)

v6.0 **adds tiles, not keys**: 903 tiles (v5.1's 730 + 173 expansion), schema unchanged from v5, so
`docs/CONSUMPTION_CONTRACT.md` holds verbatim. What v6.0 really is, is a **close-out**: the 173 expansion
cells were built, co-registered and given synth/sv2 sidecars back on 2026-07-21, but were never finished or
declared. This release finishes them and freezes the result.

## What was actually wrong (worth recording, so it isn't repeated)

1. **The expansion was never declared.** 903 cells sat on disk while `VERSION` said `5.1`,
   `dataset_version.json` counted 730, and `DATASET_CARD` / `CONSUMPTION_CONTRACT` / `README` all quoted
   730. A consumer following the contract would silently have used 730 of 903 tiles. Release artifacts had
   always been assembled by hand ("step 4" in `PROVENANCE_v5.1.md`), so there was nothing to re-run.
   → fixed by `data/slovenia/freeze_release.py`.
2. **`finalize_expansion.sh` silently finalized nothing.** It derived its cell list from
   `glob(pairs/nat_*.npz)`, which matched none of the `exp_*` expansion cells — so the 173 cells never got
   `osm_raster` or `S_oracle_core` at all. The same glob also matched the additive `.sv2.npz`/`.synth.npz`
   sidecars: the third and fourth instance of a bug class already patched in `coregister_pairs.py` and
   `run_mopup.sh`.
   → cell discovery now goes through `npz_io.pair_paths()`, the single place that rule lives; the script
   also gained the OSM and `pack_S` steps it had been missing, and reports parity before and after.
3. **Nothing reported enrichment coverage.** All 173 cells were `grade=fidelity` — grade describes the
   **co-registration lock**, not enrichment — so `osm_raster`/`S_oracle_core` being wholly absent was
   invisible in the manifest.
   → `data/slovenia/report_parity.py` (full 903-cell scan in ~0.5 s; reads npz zip directories only).
4. **The split rule was unreproducible.** `split=excluded_expansion` was on 37 cells but the string existed
   nowhere in the repo — stamped by an ad-hoc uncommitted command.
   → `data/slovenia/stamp_split.py`; re-deriving it reproduces the on-disk splits exactly (73/606/187/37).
5. **One cell advertised temporal data it did not have.** `exp_urban_044`'s JSON sidecar claimed
   `temporal_schema=v4_temporal_fixed` with 10 valid frames while its npz had no temporal arrays — a write
   killed between the npz and the sidecar. The manifest would have promised `lr_temporal` to consumers.
   → detected by `report_parity` (`stale_temporal_meta`), cleared with `--clear-stale-temporal`.

## Exact commands used (reproducible build order)

```bash
source scripts/_env.sh

# 1. OSM structural prior for the 173 new cells (offline; local Geofabrik cache).
python -m data.slovenia.rasterize_osm --cells "$EXP_CELLS" --workers 6
#    → done=173 skipped=0 failed=0

# 2. S_oracle_core oracle label (needs osm_raster from step 1).
python -m data.structure.pack_S --cells "$EXP_CELLS"
#    → packed=173 skip=0 bad=0

# 3. Exact per-sheet DOF dates re-joined over the WHOLE corpus (was only ever run over 730).
python -m data.slovenia.metadata_dof --join
#    → 885/903 exact_sheet_date (98.0%), 18 frontier year_fallback, 0 suspicious dates
#      (the 12 pre-existing fallbacks are unchanged; 167 of the 173 new cells gained exact dates)

# 4. Refresh synth sidecar meta for the new cells so they carry those exact dates.
#    Restricted to exp_* on purpose, to leave the v5.1 sidecars alone (see the checksum note below;
#    one further v5.1 cell had to be regenerated afterwards for internal consistency).
python -m data.slovenia.gen_synth_lr --sidecar --force --cells "$EXP_CELLS" --workers 6
#    → ok=173
python -m data.slovenia.gen_synth_lr --sidecar --force --cells nat_u_020_082
#    → ok=1  (year_fallback placeholder date moved; sidecar realigned to the join artifact)

# 5. Splits + quarantine/misreg defaults (granule-level; rule in stamp_split.py).
python -m data.slovenia.stamp_split
#    → 730 unchanged, 173 changed (split values identical — this filled blank quarantine/misreg booleans)

# 6. Integrity: drop temporal meta not backed by arrays, then refresh the manifest.
python -m data.slovenia.report_parity --clear-stale-temporal    # cleared exp_urban_044
python -m data.slovenia.make_manifest

# 7. Freeze.
python -m data.slovenia.freeze_release --version 6.0 --release-date 2026-07-29 --summary "..."
#    → manifest_v6.0.{csv,parquet}, CHECKSUMS_v6.0.sha256 (909 entries), VERSION, dataset_version.json
```

Steps 1–2 and 5–7 are what `./scripts/finalize_expansion.sh` now does in one go.

## Verification results (this build)

- **Parity 868/903 complete.** `hr_2.5` 903 · `lr_coreg` 903 · `osm_raster` 903 · `S_oracle_core` 903 ·
  synth sidecars 903 · sv2 sidecars 903 · **`lr_temporal` 868**.
- **Splits:** train 606 / val 73 / test 187 / `excluded_expansion` 37 — re-derived from
  `overnight/task2_split.json` and matching what shipped. Manifest `quarantine` now `False` 903/903
  (was blank on 173) and `osm_rasterized` `True` 903/903 (was `False` on 173).
- **Dates:** 885 `exact_sheet_date` + 18 `year_fallback`; range 2023-06-17 … 2025-05-02; per-year
  170/387/328; 699 tiles straddle >1 sheet (centre sheet's date used); 0 suspicious.
- **`CHECKSUMS_v5.1.sha256` no longer verifies in full — expected, not corruption.** 3 of its 736 entries
  changed, and the reason for each is known:
  - `metadata/dof_metadata_percell.json`, `metadata/dof_join_qc.json` — regenerated **in place** by the
    corpus-wide re-join (step 3). The new files are a strict **superset**: all 730 v5.1 cells are present.
  - `pairs/nat_u_020_082.synth.npz` — this cell's **`year_fallback` placeholder** date shifted
    2024-07-15 → 2024-07-31 (same sheet `B054162`, still `year_fallback`, i.e. explicitly not an exact
    date). Its sidecar was regenerated so the shipped corpus does not contradict its own join artifact.
  **729/730 v5.1 synth sidecars are byte-identical** (verified by `sha256sum -c` against the v5.1 list),
  and every one of the 730 was cross-checked against the new join: only the single cell above differs on
  date/quality/sheet. If you need v5.1 bit-exact, take it from git history — the corpus dir is a build
  artifact and shared metadata files are regenerated in place by design.
- **S_struct v2.1 untouched:** `sha256sum -c logs/sv2_baseline_sha256.txt` → 3/3 OK, confirming the
  in-place `osm_raster`/`S_oracle_core` writes stayed inside the 173 `exp_*` cells. The 173 expansion sv2
  sidecars were built 2026-07-21 by the same frozen builder (`builder_sha256 db759bbe708410ca`).
- **Tests:** 32/32 pass.
- **Checksums:** `CHECKSUMS_v6.0.sha256` = 903 synth sidecars + `manifest_v6.0.csv` + 5 metadata artifacts
  (909 entries), rollup `511e11166dcfdc11…` in `dataset_version.json`.

## Known gaps (carried, not hidden)

- **35 tiles lack `lr_temporal`** (7 `exp_*`, 26 `nat_*`, `kamnik_03`, `postojna_*`). The IJS proxy fails
  multi-MB COG range requests with `CPLE_AppDefined … response_code=0`. Diagnosed 2026-07-29: reproduces on
  a **single sequential cell** with zero concurrency, and survives `GDAL_HTTP_MAX_RETRY=6` +
  `CPL_VSIL_CURL_CHUNK_SIZE=512k` + forced HTTP/1.1; a small 256×256 window read succeeds, so the proxy
  chokes on large ranges specifically, not on availability. Environmental, not a code defect. Recover with
  `./scripts/run_mopup.sh` when the proxy is healthy — the manifest and the arrays now agree exactly, so
  these 35 are honestly reported rather than silently promised. (v5.1 shipped at 672/730; v6.0 is 868/903.)
- **`gates_sv2` has not been re-run over 903 cells.** The G0/G2 gate figures in `DATASET_CARD_SV2.md` are
  the approved 730-cell v2.1 run and are reported unchanged. See that card's scope note.
- **Val/test unchanged at 73/187.** Expansion grows **train only** (see `DATASET_CARD.md` §5); v6 buys
  training data, not evaluation power.
- **`pairs/_fork_incomplete/` — 109 further cells as raw stage-1 builds** (`hr`/`lr`/`lr_nir`, never
  co-registered), including 18 more Ljubljana and 12 more Maribor tiles. Downloads already paid for; not
  part of v6.

## What changed vs v5.1
1. +173 tiles (730 → 903); footprint ≈1,196 → **≈1,480 km²**; on disk ≈160 → **≈206 GB**.
2. Exact-date join extended corpus-wide: 718/730 → **885/903**.
3. New tooling: `report_parity.py`, `stamp_split.py`, `freeze_release.py`; `finalize_expansion.sh` rewritten.
4. Sidecar-glob rule centralized in `npz_io.pair_paths()` (fixes `pack_S`, `rasterize_osm`,
   `finalize_expansion`; consolidates the earlier `coregister_pairs`/`run_mopup` patches).
