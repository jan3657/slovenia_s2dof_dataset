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

---

# 7. Pilot scope amendment (2026-07-30, user-directed)

The first build is a **50,000-crop pilot**, not the parent spec's 250,000. Expansion to
250,000 is reserved for the combined Wave A + Wave B source pool. This is a build-order
decision, not a spec change: every parent §2–§11 rule still binds, at 1/5 the scale.

## 7.1 Targets

50,000 crops = **52,429 km²** of unique ground.

| Block | Share | Crops |
|---|---:|---:|
| si_neighbours | 20% | 10,000 |
| eu_rest | 30% | 15,000 |
| naip | 35% | 17,500 |
| southern | 15% | 7,500 |

**Block shares are enforced within each scene family**, which is stronger than D6's
independent marginals. The quota cell target is the exact product:

```
target[block][family] = 50_000 * block_share[block] * family_share[family]
```

so every one of the 10 scene families is itself 20/30/35/15 across blocks. Both marginals
are then satisfied by construction, and largest-remainder apportionment makes the 40 cell
targets sum to exactly 50,000. Smallest cell: `southern × construction` and
`southern × mountain` at **300 crops**.

Season is a *reported* dimension, not a third quota axis, for the pilot — see §7.4.

## 7.2 Anti-dominance caps

All caps are hard upper bounds evaluated incrementally during allocation, and every one
that binds is named in the shortfall report.

| Cap | Bound | Rationale |
|---|---|---|
| Provider | ≤ 50% of the block target | forces ≥2 real providers per block |
| Survey (programme × region × year) | ≤ 15% of the block target | one flight campaign cannot carry a block |
| Administrative region (state / canton / Land / province) | ≤ 20% of the block target | forces geographic spread inside a country |
| Source tile | ≤ 4 crops | a 45 km² NAIP quarter-quad could otherwise supply 43 |
| Spatial cell (10 km × 10 km) | ≤ 12 crops, **≤ 30 for si_neighbours** | stops adjacent/repetitive imagery dominating |
| Minimum crop separation | 2 km between selected crop centres | adjacency control the cell cap alone does not give |

Two calibrations are deliberate and must not be silently changed:

- **si_neighbours gets 30 crops per cell, not 12.** Parent §3 states this block is drawn at
  *"~30% sampling density"*. A 12% cap would be stricter than the parent spec's own stated
  design for the block, which is not rigour, it is a contradiction.
- **The provider cap does not apply to `naip` or `southern`.** Parent §3 *defines* those
  blocks as single programmes (USDA NAIP; NZ LINZ / verified-open southern). A provider cap
  there would make the block infeasible by construction. Anti-dominance in those two blocks
  is carried entirely by the survey, administrative-region, source-tile, spatial-cell and
  separation caps, which is stated in the dataset card rather than left implicit.

## 7.3 Feasibility, computed not assumed

Capacity = `floor(km² / 100) × effective_cell_cap`, then clipped by the provider cap.

**Correction (2026-07-30, found during selection planning).** The 2 km minimum-separation
cap and the per-cell cap interact, and §7.2 as first written did not account for it. At 2 km
separation a 10 km × 10 km cell admits at most ~25 crop centres, so the `si_neighbours`
cell cap of 30 is **geometrically unreachable** and `min_separation` — not `spatial_cell` —
is the cap that will actually bind there and be named in the shortfall report. The 12-crop
cap in the other three blocks is well below the packing limit and is unaffected. Capacities
below use an effective cap of 25 for `si_neighbours`; the figures previously stated were
~4% optimistic for that block and ~17% optimistic for IT FVG.

| Block | Target | Capacity | Slack | Providers |
|---|---:|---:|---:|---|
| si_neighbours | 10,000 | 11,975 | +1,975 | SI GURS 5,000; CH swisstopo 5,000; IT FVG 1,975 |
| eu_rest | 15,000 | 18,192 | +3,192 | DE Niedersachsen 5,712; ES PNOA 7,500; NL PDOK 4,980 |
| naip | 17,500 | 960,000 | +942,500 | USDA NAIP |
| southern | 7,500 | 35,964 | +28,464 | NZ LINZ |

**This forces Wave A to grow by three sources**, all of which use drivers that already
exist, so the cost is registry + licence + evidence + probe work only:

- **ES PNOA** (WMS, native UTM, CC-BY-4.0) — `eu_rest` reaches only 5,712 from Niedersachsen
  alone against a 15,000 target.
- **NL PDOK** (WMTS, native EPSG:28992) — even two providers cannot reach 15,000 under a 50%
  provider cap.
- **IT FVG** (WMS, native EPSG:32633, IODL 2.0) — `si_neighbours` lands on *exactly* 10,000
  from SI + CH, i.e. zero slack for QC and dedup attrition, which is not a margin.

## 7.4 Season: reported, never fabricated

Season is derived by `data/aerial/acquisition.py`: hemisphere-aware, and **`"unknown"`
whenever the date cannot support it** — year precision, missing dates, or any range crossing
a season boundary. `"unknown"` is a first-class label that the manifests and dataset card
report as its own category.

Measured consequences for the pilot, which the dataset card must state plainly:

| Source | Date quality | Season outcome |
|---|---|---|
| NAIP (PC) | real flight timestamps | usable; 64% Jun–Aug, near-zero winter |
| swisstopo | `YYYY-01-01T00:00:00Z` sentinel, 600/600 sampled | **all `unknown`** |
| NZ LINZ | collection flying-season ranges crossing seasons | mostly `unknown` |
| SI DOF | exact per-sheet dates via the TTN5 decode | usable |

Because no Wave A source can supply northern-hemisphere winter imagery, and because national
mapping agencies deliberately avoid snow, cloud and low sun, **the pilot will not claim
winter coverage.** Parent §8's "all seasons represented" is recorded as an explicit,
quantified shortfall rather than satisfied by relabelling. Snow that does occur — alpine
terrain in summer surveys — is labelled as snow per §8 and is not counted as winter.

## 7.5 What the pilot must ship

Beyond the crops themselves: per-crop provenance and re-fetch records (§6, D8), the licence
manifest with archived instruments and their sha256, source and route manifests, the QC
report including every rejection reason and count, distribution statistics for block × family
× season × provider × region, the split manifest with buffer accounting, and the shortfall
report naming every quota cell and every cap that bound. A statistic the pilot cannot
produce is a shortfall, and is reported as one.


## 7.6 Attrition risk and its named contingency

Capacity is an upper bound on *selected* crops, not on pool size. The two European blocks
carry only ~20% slack (si_neighbours +1,975 on 10,000; eu_rest +3,192 on 15,000). QC
rejection plus geographic dedup plus the split buffer discard can plausibly remove more than
that, and unlike a pool shortfall it cannot be answered by enlarging the pool — the caps are
already near their limit.

This is accepted as a real risk rather than designed away, because the alternative is
loosening a cap the user set deliberately. The contingency, in order of cost:

1. **IT Südtirol** (~7,398 km², CC0-grade, WMTS on a native EPSG:25832 grid) — now cheap,
   because Wave A already had to parameterise `WmtsTileRaster` off Web Mercator for NL PDOK.
   Adds ~1,850 to `si_neighbours`.
2. **AT Tirol** (WCS) and **AT Styria** (ArcGIS ImageServer), ~29,049 km² together — adds
   ~7,250, but needs two new raster drivers.

The trigger is measured, not guessed: if the allocator's shortfall report names
`si_neighbours` or `eu_rest` cells that no surviving candidate can fill, add sources in that
order and re-run. Ship the shortfall report either way.