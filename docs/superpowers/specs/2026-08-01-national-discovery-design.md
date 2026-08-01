# National-scale discovery design

Authority: `Sd35l_aerial_dataset_v1.3.md` (frozen parent spec), amended here —
see D1.
Predecessor: `docs/superpowers/specs/2026-07-31-pipeline-throughput-design.md`
(throughput and fetch liveness — complete).
Scope: the **50,000-crop pilot only**, by owner decision. The 250k candidate
index is deliberately NOT designed here; see §6.

---

## 1. The problem

`scripts/smoke_build.py` is a smoke harness. Its AOIs are hand-placed ~1 km
boxes with a fixed `tiles_per_aoi`, and across all eight release-ready products
it discovers **168 tiles**. With `PoolCaps.source_tile_max = 4` that is a
ceiling of ~672 crops.

It is already binding well below the smoke's own scale. At `--limit 300`,
`pool_targets` asked for 510 entries and discovery supplied **252**, with the
`source_tile` cap binding **1040** times. Raising `--limit` does not help:
`pool_targets()` scales with the request, supply does not. Measured at
`--limit 700`, the pool was 265 — barely more than at 300.

A 50,000-crop pilot needs ~85,000 candidate cells (1.7x overbuild). The gap is
two orders of magnitude, and it is a *discovery* gap, not a throughput one.

This also re-frames a symptom recorded earlier: the allocation deficits
(`eu_rest` 17/90, `southern` 6/45) and the 36 `eligible_exhausted` cells were
never a selection problem. The pool was starved from the start.

## 2. The measurement

GHS-SMOD E2020 R2023A is a **1 km equal-area** (Mollweide, ESRI:54009) global
settlement raster, **36 MB zipped**, CC BY 4.0, no account required. Because the
grid is equal-area, a cell count *is* a km² count.

Its classes are the degree-of-urbanisation gradient: 30 urban centre, 23 dense
urban cluster, 22 semi-dense urban cluster, 21 suburban, 13 rural cluster, 12
low-density rural, 11 very-low-density rural, 10 water.

Downloaded once, the corpus supply census runs locally in seconds. Built-up
ground (30+23+22+21) per block, against a 50k pilot at the frozen block shares
and the merged 36% built quota (D1):

| block | crops | built needed km² | built available km² | headroom |
|---|---:|---:|---:|---:|
| si_neighbours | 10,000 | 3,775 | 30,520 | 8.1x |
| eu_rest | 15,000 | 5,662 | 20,746 | 3.7x |
| naip | 17,500 | 6,606 | 190,501 | 28.8x |
| **southern** | 7,500 | 2,831 | **2,209** | **0.8x** |

**Recorded because it corrected a guess:** before measuring, this design assumed
`si_neighbours` would be the short block. It has 8x headroom. The block that
cannot be filled is `southern`, and the census took ten seconds to say so.

## 3. Decisions

### D1 — The five built families merge into one 36% quota

Parent spec §7 sets ten primary scene families, five of which are built:
suburban 12%, dense urban 8%, industrial 7%, transport 5%, construction 4%.
No cheap global layer distinguishes them — WorldCover collapses all built-up
into class 50, and GHS-SMOD's gradient separates density, not function.

The quota unit becomes **built 36%**, alongside agriculture 22%, forest 18%,
rural_village 15%, water 5%, mountain 4%. Six units, summing to 100%.

**Every crop still carries its ten-family RemoteCLIP label**, and the realised
sub-shares are reported in `shortfalls.json`. We stop *quota-ing* on the
sub-families; we do not stop *recording* them, so the `ccr_v1` conditioning slot
keeps its value and any drift stays visible rather than silent.

*This amends a frozen spec.* It is recorded as a V1.4 amendment with reasoning,
in the same manner as V1.3's removal of the 0.25 m floor — not a quiet edit.

*Rejected:* targeting industrial/quarry/construction via OSM `landuse` tags.
Precise where mapped, but it adds an Overpass or planet-extract dependency and
its completeness outside Western Europe is unverified. Revisit for 250k if the
realised sub-shares prove unusable.

### D2 — GHS-SMOD is the stratification layer; WorldCover refines only what is drawn

Two stages, in this order, because the order is what makes it fast:

1. **SMOD classifies every enumerated cell** by local array lookup — built,
   rural_cluster, water, or rural. The *scarce* class is targeted directly, so
   we never scan millions of cells hoping to encounter cities.
2. **WorldCover splits the rural cells only**, and only for cells actually
   drawn (~85,000), not for the millions enumerated: cropland/grassland →
   agriculture, tree/shrub → forest, bare/snow → mountain.

*Rationale.* A WorldCover-only census would need a windowed S3 read per
candidate cell — network-bound, hours. SMOD moves the expensive discrimination
into a 36 MB local raster and leaves WorldCover a bounded job on a set two
orders of magnitude smaller.

*Note:* the WorldCover read path is the one Task 10 just bounded
(`label_cover.read_cover_window`, 120 s deadline, shed after 3 consecutive
stalls). This design consumes that guarantee rather than re-inventing it.

### D3 — Footprints come from each route's own index, never from hand-placed boxes

Per route family:
- **STAC** (swisstopo, NAIP, Niedersachsen, NZ LINZ): bbox query against the
  catalogue, paged.
- **WFS** (si_dof): the sheet index is already an enumeration.
- **WMS/WMTS** (es_pnoa, it_fvg, nl_pdok): no item index exists, so the
  advertised `GetCapabilities` extent, intersected with the admin boundary,
  becomes a lattice of windows — the existing `lattice.py` already mints
  non-overlapping 1024 m cells in a given CRS.

Admin boundaries come from `data/aerial/corpus/boundaries/admin_ne10m.geojson`,
which carries `iso_a2` and is already a build dependency.

### D4 — The southern block is under-SOURCED, and this design does not hide it

`southern` is 15% of the corpus and has exactly **one** release-ready source,
`nz_linz`. The census shows all of New Zealand holds less built-up ground than
the share demands — before accounting for LINZ's imagery footprint being
smaller than the country.

No sampler can fix this. The options are to promote an Australian source or to
rebalance the shares, and both are owner decisions outside this design. What
this design DOES commit to: the shortfall is computed and reported **before
fetching**, from the census, rather than discovered after hours of network.

Candidates already investigated in-repo but not registered: NSW (`nsw.json`,
CC BY 3.0 AU — note CKAN's own `isopen: false` flag is unreliable for CC BY)
and QLD (`qld.json`, an ArcGIS rendered basemap, which collides with the
watermark concerns in `BLOCKERS.md`). Neither is `release_ready`; promoting one
runs through the existing probe and gate machinery, not through this spec.

### D5 — Enumeration is bounded and seeded, not exhaustive

Enumerating every 1024 m cell over NAIP's footprint is ~8.9 million cells. We
do not need them. Per block, draw a seeded random sample of candidate cells
sized to the block's target with headroom, classify by SMOD, and keep drawing
until each quota unit is filled or its supply is provably exhausted.

"Provably exhausted" is decidable *before* drawing, from the census: if a
block's SMOD supply for a family is below its target, the shortfall is reported
up front and the loop does not spin against an unreachable quota. This is the
failure mode the fetch work spent a day removing; it is not being reintroduced
in the sampler.

### D6 — The pool is persisted by the existing codec

`plan_pool.write_pool`/`read_pool` (Task 9) already serialise a whole
`PoolResult` losslessly, and `run_ingest(pool=...)` already consumes one.
Discovery's output is a `PoolResult`. Nothing new is invented for persistence.

## 4. What must not change

| invariant | how it is held |
|---|---|
| crops non-overlapping (§4) | `lattice.py` mints non-overlapping cells; unchanged |
| `crop_id` identity | unchanged — (product_id, crs, lattice indices) |
| pool caps (§7.2) | `PoolCaps` unchanged; discovery supplies candidates, the allocator still enforces |
| fetch liveness | untouched; discovery produces a pool and stops |
| licence hygiene | GHS-SMOD is CC BY 4.0, quoted from JRC's own `copyright.txt`; recorded in the registry with an evidence file like any other source |
| ten-family labels | still assigned and recorded per crop (D1) |

## 5. Testing

- **No test may reach the network.** SMOD is a local raster in tests, built as a
  small synthetic array rather than the real 36 MB file.
- **Census determinism:** a fixed synthetic SMOD and a fixed boundary produce a
  fixed census, asserted exactly.
- **Sampler determinism:** same seed, same footprint, same candidate set — the
  invariant the whole pipeline is built on.
- **Shortfall is reported, not spun on:** a block whose supply is below target
  must report the shortfall and terminate, and the test must fail if the loop
  spins. Prove it load-bearing by removing the pre-check and showing the test
  hangs or exhausts its draw budget.
- **Quota mapping:** each SMOD class and each WorldCover class maps to exactly
  one quota unit, asserted over the full class list so a new class cannot
  silently fall through.

## 6. Out of scope

- **The 250k candidate index.** The owner scoped the 50k as a throwaway
  rehearsal, so no stable-under-extension index and no split-leak-proofing
  across future draws. Both become mandatory for the real 250k build and should
  be designed with the pilot's measurements in hand.
- **Promoting an Australian source** (D4) — registry and gate work.
- **OSM/Overture functional classes** (D1) — revisit only if the realised built
  sub-shares prove unusable.
- **Season quotas.** §8 is unchanged and orthogonal to where cells are drawn.
