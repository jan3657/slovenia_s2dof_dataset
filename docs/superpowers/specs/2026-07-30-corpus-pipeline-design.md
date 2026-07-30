# Phase 1 — Corpus pipeline design

Authority: `Sd35l_aerial_dataset_v1.3.md` (frozen parent spec).
Predecessor: `docs/superpowers/specs/2026-07-29-aerial-source-registry-design.md` (Phase 0,
source registry and release gate — complete, 380 tests).
Source evidence: `.superpowers/research/{naip-access,eu-sources,alpine-sources,southern-sources}.md`
(all live-probed 2026-07-30).

Phase 0 answered *may we use this source*. Phase 1 answers *where do we cut, what do we
fetch, is it good enough, and which 250,000 crops ship*.

---

## 1. What Phase 1 must deliver

Parent §2: **250,000 crops**, 1024×1024 at 1.0 m, post-QC and post-dedup, plus 3,000
validation and 3,000 test. That is **262,144 km² of unique ground** at 1.048576 km² per crop.

Constraints that bind simultaneously, and therefore cannot be satisfied by independent
per-stage filtering:

| Constraint | Parent § | Shape |
|---|---|---|
| Block shares 20/30/35/15 | §3 | partition of the corpus |
| Scene family mix, 10 families | §7 | partition of the corpus |
| Season quotas **within each block** | §8 | per-block partition |
| Transition entropy ≥30% | §7 | global fraction |
| Anti-dominance caps per country / provider / programme | §3 | upper bounds |
| Splits 90/5/5 by geographic block, val/test capped at 3k | §10 | partition of the corpus |
| ≥10 km buffer between splits | §10 | spatial exclusion |
| Region/scene/season/provider balanced *within* each split | §10 | per-split partition |

**Design consequence.** Selection is one constrained allocation over a labelled candidate
pool, not a pipeline of filters. Everything before it produces *candidates with labels*;
the allocator decides what ships. This is why §6 below is a single stage and not four.

---

## 2. Decisions

### D1 — Crops are cut on a lattice in the source's own projected CRS

A crop is a 1024 m × 1024 m square whose corners are integer multiples of 1024 m in the
**native projected CRS of the product it comes from**, and its target grid is 1024×1024 at
exactly 1.0 m in that same CRS.

*Rationale.* No reprojection is ever applied to admitted imagery — only area-downsampling,
which is what parent §4 asks for. Reprojection would resample twice and rotate content;
`to_target_grid` already handles the pure-scale case correctly (T8). Every native route we
selected delivers a projected CRS (EPSG:26915 NAIP, 2193 NZ, 2056 CH, 3794 SI, 25832/31254
DE/AT). A lattice snapped to the CRS origin is deterministic, reproducible from the crop id
alone, and guarantees non-overlap within a product without a global index.

*Rejected:* a single global lattice (Web-Mercator or equal-area). It forces every source
through a reprojection, which parent §4's "area-antialiased downsampling" does not sanction,
and Web-Mercator's area distortion would make the km² accounting wrong by latitude.

*Cross-source overlap* (two countries, or two vintages of one country, covering the same
ground) is not handled by the lattice. It is handled by dedup (D4) on `geo_identity`, which
is already metre-based and CRS-agnostic by construction (T3).

### D2 — Split blocks are 20 km cells; the 10 km buffer is a discard band

Ground is partitioned into 20 km × 20 km **split blocks**, again snapped in the source CRS.
Each block is assigned to train/val/test by a deterministic hash of its block id, weighted
90/5/5. A crop is then **discarded** if it lies within 10 km of a block assigned to a
different split.

*Rationale.* Parent §10 requires a ≥10 km buffer, and the cheapest correct way to get one
is to throw ground away rather than to move it. A 20 km block loses at most the outer 10 km
ring, and only where the neighbour disagrees; with 90/5/5 weighting most neighbours agree,
so the real loss is small. Assignment by hash means the split is reproducible from the crop
id with no stored assignment table.

Parent §10 also requires that overlapping crops, all dates/resolutions of one location, and
adjacent source tiles stay in one split. Block assignment gives this for free: they share a
block, or they are ≥10 km apart and the buffer rule already separated them.

### D3 — The candidate pool is over-built ~1.7×

Target 250,000 shipped crops. QC rejection and dedup and buffer discard all remove
candidates *after* they are labelled. Pool target: **425,000 candidates**, i.e. ~445,000 km².
Available reachable ground measured 2026-07-30 is >2,000,000 km², so the pool is not
supply-limited in any block.

Pool size is a parameter, not a constant of nature: the allocator (D6) reports every quota
cell it could not fill, and the answer to an unfilled cell is to enlarge the pool *in that
cell's stratum*, not globally.

### D4 — Dedup runs before selection, in two stages

1. **Geographic.** `geo_identity` (T3, metre-snapped, CRS-agnostic) collapses crops covering
   the same ground from different sources, vintages or lattices. First-wins by
   `training_suitability.rating` then by finer native GSD.
2. **Perceptual.** A pHash pre-filter followed by embedding cosine similarity on the
   survivors, catching the same ground shifted by less than a snap cell and near-identical
   ground (two adjacent identical orchards) that is *not* a geographic duplicate.

Dedup must precede selection because quotas are quotas on *unique* ground; deduping after
selection would silently under-fill every cell it touched.

### D5 — Scene labels come from two independent sources and must agree to be trusted

Parent §7 says RemoteCLIP is *not* ground truth. Therefore:

- **ESA WorldCover** (10 m, CC-BY-4.0, anonymous — verified) gives land-cover proportions
  per crop by area. This is measured, not inferred, and it is what the transition-entropy
  quota is computed from.
- **RemoteCLIP** (ungated on HF — verified) gives a scene-family posterior.
- The **primary family** is RemoteCLIP's argmax **when WorldCover's proportions are
  consistent with it**; otherwise the crop is labelled `family_disputed` and is excluded
  from quota units while remaining available as a secondary-labelled extra.

Consistency is a per-family predicate over WorldCover proportions (e.g. "dense urban"
requires built-up ≥ 0.5). Those predicates are data, in one table, so they can be audited
and changed without touching code.

### D6 — Selection is a deterministic stratified allocator with an explicit shortfall report

Quota cells are the cross product **block × scene family × season**. Targets come from
parent §3 × §7 × §8. The allocator:

1. computes an integer target per cell by largest-remainder apportionment, so the cell
   targets sum exactly to 250,000;
2. fills each cell from its candidates ordered by a QC quality score, subject to the
   anti-dominance caps of §3 evaluated incrementally;
3. re-apportions any shortfall to cells that can absorb it, **within the same block**, so a
   scene shortfall never silently changes the block shares;
4. emits a machine-readable shortfall report naming every cell it could not fill and by how
   much.

*Rejected:* an ILP/min-cost-flow formulation. It would be more optimal and far less
auditable; a shortfall would surface as an infeasibility rather than as a named cell. Parent
§3's anti-dominance rules are upper bounds, which greedy-with-repair honours exactly.

Transition entropy (§7, ≥30% of crops above an entropy threshold) is enforced as a
**post-fill repair**: if the selection is below 30%, swap low-entropy crops for high-entropy
alternates *within the same quota cell*, so no other constraint moves.

### D7 — Storage: lossless crops, columnar metadata, sharded

- Pixels: **PNG, 8-bit RGB, lossless**. Parent §9 rejects severe compression; a lossy
  corpus codec would be a dataset-level artefact exactly like the harmonisation §5 forbids.
- Layout: **WebDataset-style tar shards** of ~2,000 crops, so training reads sequentially.
- Metadata: **one Parquet table**, one row per crop, carrying every parent §6 field
  including the re-fetch record. Parquet because the allocator, the QC reports and the
  dataset card all need to group and count over it.
- The `ccr_v1` structured concept record (parent §11) is a column, stored per crop
  regardless of renderer, so captions can change without re-ingestion.

### D8 — Re-fetch record, not a native archive

Parent §4 withdrew the native archive. Every crop therefore stores source tile id, native
pixel window, overview level, transform, source CRS, `source_file_sha256` and route id —
the existing `Provenance` type (T2) already carries exactly this. It is written per crop and
is the only thing standing between V1 and the V2 0.25 m re-fetch pass, so it is a hard
schema requirement, not best-effort.

---

## 3. Sources Phase 1 builds against

Wave A takes the four STAC+COG routes plus Slovenia. These give range-read access, so a crop
is a partial read rather than a whole-sheet download, and they cover all four blocks.

| Source | Block | Discovery | Raster | Native GSD | Credential |
|---|---|---|---|---|---|
| `us_naip` PC blob | naip | STAC API v1 `/search` | cog | 0.3 / 0.6 m | none |
| `nz_linz` nz-imagery | southern | **static STAC catalog** | cog | 0.075–0.3 m | none |
| `ch_swisstopo` swissimage-dop10 | si_neighbours | **STAC v0.9 `/items`** | cog | 0.1 m | none |
| `de_niedersachsen` dop20 | eu_rest | STAC + COG | 0.2 m | none |
| `si_dof` dof050 native | si_neighbours | **WFS sheet index** | **whole-file GeoTIFF** | 0.5 m | none |

Wave B broadens `eu_rest` for the style diversity parent §3 demands (ES PNOA, CZ ČÚZK,
DE NRW, FR BD ORTHO, NL PDOK) and adds AT Tirol / Styria and IT FVG / Südtirol. Wave B is a
separate plan; it needs OGC/WCS/ArcGIS/ATOM drivers that Wave A does not.

**Verified 2026-07-30 and load-bearing:**
- PC `/search` returns `proj:epsg`, `gsd` and an `image` asset on `naipeuwest.blob.core.windows.net` — the existing `stac` driver's item mapper works unchanged.
- swisstopo is `stac_version 0.9.0` with an `items` link and **no `/search`** — needs a paged-items discovery driver.
- `nz-imagery` is `stac_version 1.0.0`, a **static catalog** at `catalog.json` — needs a catalog-walking discovery driver.

---

## 4. Module map

```
data/aerial/
  drivers/discovery/stac_items.py     STAC /items pagination (swisstopo v0.9)
  drivers/discovery/stac_static.py    static catalog walk (nz-imagery)
  drivers/discovery/wfs_feature.py    WFS 2.0 feature index (SI sheet grid)
  drivers/raster/geotiff_file.py      whole-file GeoTIFF, incl. POST-bodied fetch
  corpus/
    lattice.py      crop + split-block lattices, crop ids            (D1, D2)
    plan_pool.py    candidate pool construction per block            (D3)
    fetch.py        resumable crop ingest: read -> 1 m -> PNG        (D1, D8)
    qc.py           per-crop rejection checks                        (§9)
    dedup.py        geographic then perceptual                       (D4)
    label_cover.py  WorldCover proportions + transition entropy      (D5)
    label_scene.py  RemoteCLIP family + agreement predicate          (D5)
    season.py       acquisition date -> season, per hemisphere       (§8)
    allocate.py     stratified allocator + shortfall report          (D6)
    splits.py       block hash assignment + buffer discard           (D2)
    ccr.py          ccr_v1 structured concept record                 (§11)
    package.py      shards, Parquet, dataset card, licence manifest  (D7)
```

Files that change together live together: everything that decides *which* crops ship is in
`corpus/`, and nothing in `corpus/` may bypass `gate.release_ready`.

---

## 5. Hard invariants

1. **No crop enters the pool from a product that is not `release_ready`.** The gate is
   called at pool construction and again at packaging; the second call is not redundant,
   because a licence snapshot can change between the two.
2. **No upsampling.** `delivered_gsd_m` finer than `native_gsd_m` is refused by
   `gate._upsample_reason`, which since V1.3 is the sole guard.
3. **Valid-mask travels with pixels** through every resample (T8), and a crop whose valid
   fraction is below `MIN_VALID_FRACTION` is rejected, never padded. This is what rejects
   the Slovenian band-4 footprint holes.
4. **A crop with no re-fetch record is a bug, not a degraded crop.** Packaging refuses it.
5. **Every rejection is recorded with a reason.** A QC report that only counts survivors
   cannot be audited, and parent §9's rejection list is a specification we must show we met.
6. **Determinism.** Given the registry, the probe records and the pool seed, the shipped
   corpus is reproducible. Lattice, split hash and allocator are all pure.

---

## 6. Known risks

- **NAIP season skew.** Measured: 64% of NAIP items are June–August, with almost nothing in
  winter or spring. Parent §8 requires season quotas *within each block*, so the naip block
  can offer "leaf-on vs late-season" but not four seasons. This is a real shortfall the
  allocator will name; the honest response is to record it in the dataset card, not to
  loosen §8.
- **Watermark detection is unresolved** after three failed attempts. Wave A uses only
  unrendered native routes, where the failure mode does not arise, so this does not block
  Phase 1. It does block ever admitting a rendered route.
- **Dedup at 425,000 candidates** is the one stage whose cost is superlinear if done naively.
  pHash bucketing before embedding comparison is the mitigation; if it proves insufficient
  the fallback is blocking by `geo_identity` cell first.
- **`WmsGetMapRaster` mislabels a 4th band as NIR.** Not on Wave A's path (no WMS route in
  Wave A) but it must be fixed before Wave B admits any WMS route.
