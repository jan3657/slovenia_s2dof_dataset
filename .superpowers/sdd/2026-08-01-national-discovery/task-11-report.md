# Task 11: make a drawn ground cell fetchable on item-index routes

**Status:** done, with two findings that are plan problems rather than
resolution problems and are reported rather than patched over.

National discovery drew 39,209 pool entries of which Task 8 measured 28.1%
fetchable: 2 of 2 on rendered routes, **0 of 36** on the four STAC products.
The cause was that spec D3's "query each route's own index" was implemented as
a hand-declared coverage box for every route, so a cell drawn from ground
geometry carried no asset href and there was nothing for `fetch_crop` to open.

A drawn cell now resolves against its route's own discovery driver, in
batches, and a cell that cannot be resolved is dropped with a counted reason.

---

## 1. Where the resolution step went, and why

**Two pieces, in two places, for one reason each.**

### The hook and all the accounting: `data/aerial/corpus/discover_pool.py`

Inside the draw, between classification and minting. Three things forced that
position:

* **The entry is where `href` and `tile` live.** Resolution has to happen
  before the `PoolEntry` exists, or the entry is minted wrong and corrected
  afterwards - and a corrected entry has already been counted against a quota
  and a cap.
* **A dropped cell must leave `remaining` untouched.** Only the draw loop can
  do that. A cell dropped at resolution does not consume its unit's quota, so
  the next round goes looking for that crop on other ground; a post-pass over
  a finished pool could only shrink it.
* **The shortfall reasons already live there.** Requirement 3 wants the drop
  counted against the product *and* against the quota unit it would have
  filled, and `_reason` is the one place a unit's shortfall is explained.

**Not `footprint_index.py`.** That module is pure geometry over one footprint.
It has no product, no route and no network, deliberately - `candidate_cells`
is the function the whole no-spin guarantee rests on - and giving it a
catalogue client would give it all three.

### The driver-backed resolver: `scripts/smoke_build.py`

`driver_tile_resolver` is next to `worldcover_refiner`, and for the same
reason: it is the one part that reaches the network, so `discover_pool` stays
a pure function with the reaching-out injected and every unit test passes a
fake. It builds each product's **own** discovery driver from the same
`SourcePlan.discovery` the AOI path uses (`StacItemsDiscovery`,
`StacDiscovery`, `WfsFeatureDiscovery`, `StacStaticDiscovery`), so the probe
modules stay the one place a route's endpoint, collection and asset key are
written down. There is no second STAC client.

The two *pure* halves stayed in the corpus module so they can be tested
without a wiring layer:

* `resolution_buckets(refs, bucket_m)` - group cells into query windows.
* `match_cells_to_tiles(crs, refs, tiles)` - pair a region's items with its
  cells locally, through `lattice.crop_cells_covered`, **the same coverage
  function `plan_pool.build_pool` uses**. Two enumeration paths that disagreed
  about what "covered" means would ship two different corpora from one design.

---

## 2. How batching works, and what it costs

A bucket is a square of `RESOLUTION_BUCKET_M = 20 x 1024 m` in the product's
own CRS, snapped by `lattice.cell_for_point`. Because the bucket is a whole
number of crop cells, **every crop cell lies inside exactly one bucket**, so an
item covering any part of a cell in that bucket necessarily intersects the
bucket's bbox and a single bbox query cannot miss it. One `driver.search` per
bucket per pass; the answer is matched to every cell in the bucket locally.

The consequence that matters: **the query count is bounded by the ground the
pool touches, not by the pool's size.** Once a product's drawn cells cover its
footprint's buckets, drawing more cells costs no more queries.

### Measured request count for a 1,000-cell pool

Cells drawn from each product's real national footprint with
`candidate_cells(seed=11, limit=1000)`, bucketed with the same function the
resolver batches with. `ceiling` is how many buckets the whole footprint could
ever hold - the hard upper bound on queries per pass at any pool size.

```
product                             cells  queries  q/cell  ceiling
ch_swisstopo/swissimage_dop10        1000      123    0.12      187
si_dof/dof050                        1000       69    0.07       96
de_niedersachsen/dop20               1000      139    0.14      255
us_naip/naip_pc                      1000      964    0.96    32092
nz_linz/nz_imagery                   1000      515    0.52     4949
```

Read it this way: for the three products that resolve, a 1,000-cell pool costs
**69-139 driver queries**, and no pool of any size can cost more than 96-255.
A `StacItemsDiscovery` query pages internally at 100 items, so a dense bucket
is a few HTTP GETs inside one driver call; `WfsFeatureDiscovery` and
`StacDiscovery` are one HTTP request per driver call.

NAIP's 0.96 queries/cell is not a batching failure - it is CONUS being 240x
the area of Switzerland, so 1,000 scattered cells barely share a bucket. It is
moot in any case: see finding A. LINZ's 515 is moot for finding B.

Measured live on the 196-cell swisstopo draw below: **73 driver queries for 196
cells** (0.37 q/cell), against a footprint ceiling of 187.

---

## 3. Live check

`~200`-crop national pool over one STAC product (`ch_swisstopo/swissimage_dop10`,
`StacItemsDiscovery`, EPSG:2056) and one rendered product
(`it_fvg/trueorto_1720`, WMS, EPSG:32633), real footprints, real strata, real
catalogue, seed 11. Then six real crops fetched through `fetch_crop` - a
handful, not an unattended run.

```
plans: [('ch_swisstopo/swissimage_dop10', 'EPSG:2056', False), ('it_fvg/trueorto_1720', 'EPSG:32633', True)]
strata loaded in 13 s
targets: {'built': 122, 'agriculture': 75, 'forest': 61, 'rural_village': 51, 'water': 17, 'mountain': 14}

discovery in 295 s
entries=190 fetchable=190
  ch_swisstopo/swissimage_dop10      rendered=False offered= 196 resolved= 151 dropped=  45 admitted= 151 fetchable= 151 {'too_many_source_tiles': 41, 'no_covering_item': 3, 'index_truncated': 1}
  it_fvg/trueorto_1720               rendered=True offered=  39 resolved=  39 dropped=   0 admitted=  39 fetchable=  39 {}
  queries=73 buckets=73 cells=196 resolved=151
    ch_swisstopo/swissimage_dop10      queries=  73 cells= 196 resolved= 151 dropped={'too_many_source_tiles': 41, 'no_covering_item': 3, 'index_truncated': 1}

  sample ch_swisstopo/swissimage_dop10: tile_id=swissimage-dop10_2018_2565-1222 href=https://data.geo.admin.ch/ch.swisstopo.swissimage-dop10/swissimage-dop10_2018_2565-1222/swissimage-dop10_2018_

  sample it_fvg/trueorto_1720: tile_id=trueorto_1720#401#4934 href=https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows

fetching 3 of 151 ch_swisstopo/swissimage_dop10 crops
  swissimage_dop10__epsg2056__2505_1193                written                                                                 42.0s
  swissimage_dop10__epsg2056__2552_1235                written                                                                 37.3s
  swissimage_dop10__epsg2056__2552_1152                written                                                                 35.4s

fetching 3 of 39 it_fvg/trueorto_1720 crops
  trueorto_1720__epsg32633__401_4934                   written                                                                 54.9s
  trueorto_1720__epsg32633__315_4976                   written                                                                 55.7s
  trueorto_1720__epsg32633__351_4966                   written                                                                 56.8s
```

**6 of 6 crops written, including 3 from a STAC product where Task 8 measured
0 of 36.** The swisstopo entries carry a real item id and a real asset href on
`data.geo.admin.ch`; before this change they carried the STAC endpoint.

The `too_many_source_tiles` drops - 41 of 196, 21% - are real and are worth
naming: swisstopo publishes ~1000.2 m items against a 1024 m crop cell, so a
crop needs 4-9 of them, and the collection carries **several survey years over
the same ground** with no vintage filter on this plan. Where the years stack up
the cell needs more than `MAX_TILES_PER_CROP = 9` and is refused whole rather
than assembled from part of its tiles. That is `plan_pool`'s existing rule
applied consistently, not a new one; giving the swisstopo `SourcePlan` a
`vintage` (as NAIP already has) should recover most of them, and is a plan
change, not a resolution change.

The single `index_truncated` is the truncation guard firing on real data: one
bucket came back at the 1,000-item query limit, and its uncovered cell is
reported as "the answer was incomplete" rather than as ground nobody surveyed.

### Per product, live, 30 cells each

Resolution alone, on cells drawn from each product's real national footprint -
no strata, no quota, so this measures only what Task 11 changed:

```
si_dof/dof050                  cells= 30 resolved= 30 queries= 25 dropped={}   1.0s
    tiles/cell=[1, 2, 4] crs=EPSG:3794 date=2025-01-01 (year) href=https://ipi.eprostor.gov.si/jv-api/v1/download-dof
de_niedersachsen/dop20         cells= 30 resolved=  8 queries= 26 dropped={'too_many_source_tiles': 22}  50.8s
    tiles/cell=[5, 6, 9] crs=EPSG:25832 date=2025-03-09 (day) href=https://dop20-rgb.s3.eu-de.cloud-object-storage.appdomain.cloud/325565832/2025-0
ch_swisstopo/swissimage_dop10  cells= 30 resolved= 23 queries= 28 dropped={'too_many_source_tiles': 7}  17.1s
    tiles/cell=[8] crs=EPSG:2056 date=2019-01-01 (year) href=https://data.geo.admin.ch/ch.swisstopo.swissimage-dop10/swissimage-dop10_2019_27
```

All three now carry a real per-tile identity, a real asset href and **the
flight's own date** - `2025-03-09` at `day` precision for Niedersachsen, where
the plan could only ever say `range` with no date at all.

**The counted drop found a live bug.** The first run of this table read
`si_dof/dof050 ... resolved=0 dropped={'index_error': 30}`, and the recorded
exception said why:

```
HTTPError: 400 Client Error: Bad Request for url: https://ipi.eprostor.gov.si/wfs-si-gurs/wfs?...&count=1000&bbox=...
```

Measured: `SI.GURS.DTS:PS_LIST5` answers `count=300` and returns 400 for
`count=400`, so the resolver's default limit of 1,000 made **every Slovenian
cell** an error. Fixed with `RESOLUTION_QUERY_LIMITS`, a per-route override, so
the fix does not cost swisstopo the hundreds of 1 km items it needs in the same
bucket. Worth stating plainly: requirement 3 is not paperwork - a pool that had
silently lost Slovenia is precisely the failure mode this project keeps
finding, and the drop counter surfaced it in the first live run.

---

## 4. The fetchable fraction, before and after

A national pool over **all eight products**, real footprints, real strata, real
catalogues, one seed (11), drawn twice: once with `tile_resolver=None` (the
pre-Task-11 behaviour, exactly) and once resolved. Discovery only - nothing is
fetched. Run at a 1,000-crop target so the answer is a measurement rather than
an overnight job; the FRACTION does not depend on the pool's size.

```
=== BEFORE (no resolution, pre-Task-11 behaviour) === 19 s
entries=952 fetchable=51 (5.4% of pool)
  ch_swisstopo/swissimage_dop10      rendered=False offered=  190 resolved=    0 dropped=    0 admitted=  170 fetchable=    0 {}
  de_niedersachsen/dop20             rendered=False offered=  286 resolved=    0 dropped=    0 admitted=  255 fetchable=    0 {}
  es_pnoa/pnoa_ma                    rendered=True  offered=   31 resolved=   31 dropped=    0 admitted=   31 fetchable=   31 {}
  it_fvg/trueorto_1720               rendered=True  offered=   20 resolved=   20 dropped=    0 admitted=   20 fetchable=   20 {}
  nl_pdok/ortho25                    rendered=True  offered=    0 resolved=    0 dropped=    0 admitted=    0 fetchable=    0 {}
  nz_linz/nz_imagery                 rendered=False offered=  143 resolved=    0 dropped=    0 admitted=  143 fetchable=    0 {}
  si_dof/dof050                      rendered=False offered=    0 resolved=    0 dropped=    0 admitted=    0 fetchable=    0 {}
  us_naip/naip_pc                    rendered=False offered=  333 resolved=    0 dropped=    0 admitted=  333 fetchable=    0 {}

=== AFTER (resolved against each route's own index) === 561 s
entries=476 fetchable=476 (100.0% of pool)
  ch_swisstopo/swissimage_dop10      rendered=False offered=  196 resolved=  151 dropped=   45 admitted=  151 fetchable=  151 {'too_many_source_tiles': 41, 'no_covering_item': 3, 'index_truncated': 1}
  de_niedersachsen/dop20             rendered=False offered=  286 resolved=   63 dropped=  223 admitted=   63 fetchable=   63 {'too_many_source_tiles': 219, 'index_truncated': 2, 'no_covering_item': 2}
  es_pnoa/pnoa_ma                    rendered=True  offered=  223 resolved=  223 dropped=    0 admitted=  223 fetchable=  223 {}
  it_fvg/trueorto_1720               rendered=True  offered=   39 resolved=   39 dropped=    0 admitted=   39 fetchable=   39 {}
  nl_pdok/ortho25                    rendered=True  offered=    0 resolved=    0 dropped=    0 admitted=    0 fetchable=    0 {}
  nz_linz/nz_imagery                 rendered=False offered=  143 resolved=    0 dropped=  143 admitted=    0 fetchable=    0 {'index_unavailable': 143}
  si_dof/dof050                      rendered=False offered=    1 resolved=    0 dropped=    1 admitted=    0 fetchable=    0 {'index_error': 1}
  us_naip/naip_pc                    rendered=False offered=  333 resolved=    0 dropped=  333 admitted=    0 fetchable=    0 {'tile_crs_mismatch': 333}
  queries=178 over 178 bucket(s) for 959 cell(s)
    ch_swisstopo/swissimage_dop10      queries=   73 cells=  196 resolved=  151
    de_niedersachsen/dop20             queries=  104 cells=  286 resolved=   63
    nz_linz/nz_imagery                 queries=    0 cells=  143 resolved=    0
    si_dof/dof050                      queries=    1 cells=    1 resolved=    0
    us_naip/naip_pc                    queries=    0 cells=  333 resolved=    0
```

**5.4% -> 100.0% of the pool fetchable.** The pool is half the size, and that
is the point: every entry that left it was one that could not have been
fetched, and each one is counted with a reason instead of discovered by a
`RasterioIOError` in an overnight run.

Two things to read carefully:

* **The BEFORE fraction here is 5.4%, not Task 8's 28.1%**, and both are real.
  Task 8 measured the full 39,209-entry pool; this is a 952-entry pool on one
  seed, where the item-index products are drawn first in each block and soak up
  the quota before the rendered ones are reached (`es_pnoa` gets 31 cells
  before, 223 after). The comparison that is apples-to-apples is *this* pair -
  same seed, same footprints, same census, resolution the only difference.
* **`us_naip` and `nz_linz` cost 0 queries** and lose all 476 of their cells,
  by declaration rather than by discovery - see the two findings below. That is
  50% of the block shares. `si_dof` shows `index_error: 1` here; that was the
  GURS `count` bug, found by this very counter and fixed in `c015285`.

The whole national resolution cost **178 driver queries for 959 cells** -
0.19 queries per cell, and bounded above by the buckets its footprints hold
whatever the pool's size.

---

## 5. Two findings: routes resolution cannot serve

Both were measured live on 2026-08-02, both are declared in
`smoke_build.UNRESOLVABLE_INDEX_ROUTES` with the measurement that justifies not
asking, and both drop their cells under a real reason rather than pooling them
with nothing to fetch.

### A. `us_naip/naip_pc` - the index answers in a CRS the crop is not cut in

```
NAIP: 6 item(s); national plan lays its lattice in EPSG:5070
  ia_m_4109328_sw_15_030_20230902_20 tile_crs=EPSG:26915 gsd=0.3
  ia_m_4109328_se_15_030_20230902_20 tile_crs=EPSG:26915 gsd=0.3
  ...
```

NAIP is flown per state in that state's UTM zone, and every item declares it.
`NATIONAL_COVERAGE['us_naip/naip_pc']` lays the crop lattice in EPSG:5070
because a single national footprint has no native CRS. `fetch` windows a crop
out of its tile by raw bbox arithmetic in ONE CRS (design D1: nothing
reprojects), so **no NAIP item can be paired with a NAIP crop as planned
today**. This was already true before Task 11 - those crops carried the STAC
endpoint and could not have been fetched either - but it was invisible.

The index is fine; the plan is one plan short. **The fix is one
`DiscoveryPlan` per UTM zone** over the states flown in it. That is not a
resolution change: it needs a state -> zone table, and it needs
`national_plans` to allow several plans per product (`plan.key` is currently
assumed unique in three places). Not smuggled into this task.

Cells are dropped under `tile_crs_mismatch` **without querying**: the
alternative is ~10,000 POSTs to the Planetary Computer per national run to
rediscover the same fact per bucket.

### B. `nz_linz/nz_imagery` - there is no query to batch

```
nz-imagery: root catalog has 2 child collection(s), listed in 2.0 s (href_prefixes=('/southland/southland_2023_0.25m/rgb/', '/canterbury/canterbury_2025_0.25m/rgb/'))
  one collection.json: 0.93 s, 2105 item links, and NO bbox on any of them
  5 item documents: 0.31 s each
  => testing one bucket against ONE collection costs 2105 GETs ~ 10.7 min; the driver's own max_items cap is 500
```

`s3://nz-imagery` publishes no STAC API and no spatial index. The root
catalog's **823** child links carry no bbox; an item link carries no bbox
either; so deciding whether one 20 km bucket is covered means fetching item
documents one at a time - **2,105 GETs, ~10.7 minutes, against ONE of 823
collections**, and the driver's own `max_items=500` cap truncates before it
finishes even that. A 1,000-cell NZ pool spans **515 buckets**, and the bucket
holds 1,409,008 objects.

This is the case the brief anticipated: **the walk IS the query, so there is
nothing to batch.** Resolving NZ nationally is on the order of 10^6 HTTP
requests against a public bucket. The fix is an index LINZ publishes, or one
built once and cached - not a resolver that pays this per pool. Cells are
dropped under `index_unavailable`.

Note the second-order effect: the probe's driver carries `href_prefixes` for
exactly two surveys, so even a full walk would resolve only the ground those
two cover.

---

## 6. TDD evidence

Failing test first, committed before any implementation
(`7882aa8 discovery: fail on a drawn cell that carries no asset href`):

```
FAILED test_a_cell_inside_an_items_footprint_resolves_to_that_items_href
FAILED test_resolution_is_batched_not_one_query_per_cell
FAILED test_the_resolved_pool_is_deterministic_under_seed
FAILED test_when_the_index_answers_nothing_the_fetchable_count_collapses
FAILED test_a_rendered_route_needs_no_index_and_is_counted_fetchable
FAILED test_without_a_resolver_an_item_index_route_is_reported_unfetchable
6 failed, 1 passed, 20 deselected in 20.21s
```

(`AttributeError: 'DiscoveryResult' object has no attribute 'fetchable'` - the
concept did not exist yet.)

Tests added, all against fakes, no network:

| test | what it pins |
| --- | --- |
| `test_a_cell_inside_an_items_footprint_resolves_to_that_items_href` | the item's href, id and **its own flight date** reach the entry |
| `test_a_cell_no_item_covers_is_dropped_and_the_drop_is_counted` | half the ground in the index: 4 admitted, 4 dropped, counted per product, per reason, in `refusals` and in the unit's shortfall reason |
| `test_resolution_is_batched_not_one_query_per_cell` | 40 crops from 60 cells cost <= `MAX_DRAW_ROUNDS` resolver calls, and a call carries more than one cell |
| `test_the_resolved_pool_is_deterministic_under_seed` | same seed and same item list gives the same `(crop_id, href)` list; a different seed does not |
| `test_when_the_index_answers_nothing_the_fetchable_count_collapses` | the load-bearing proof, below |
| `test_an_item_in_another_crs_than_the_crop_lattice_is_dropped_not_paired` | a cross-CRS item is refused, not paired with a crop `fetch` could never window out of it |
| `test_a_rendered_route_needs_no_index_and_is_counted_fetchable` | WMS/WMTS are not dropped for failing to resolve |
| `test_without_a_resolver_an_item_index_route_is_reported_unfetchable` | the pre-Task-11 path is kept but is now a NUMBER (`kept_unfetchable`), not a silence |
| `test_one_index_query_serves_every_cell_in_its_region` | 20 cells in one bucket cost ONE query |
| `test_queries_scale_with_the_ground_touched_not_with_the_pool_size` | three regions cost three queries |
| `test_a_truncated_index_answer_is_not_reported_as_missing_ground` | `index_truncated`, not `no_covering_item` |
| `test_an_index_that_cannot_be_queried_drops_its_cells_with_that_reason` | `index_error`, with the exception text kept |
| `test_a_route_declared_unresolvable_is_never_queried` | a declared route is not walked at its price |
| `test_every_route_declared_unresolvable_names_a_real_product_and_reason` | that table cannot become a place a product is quietly switched off |
| `test_the_discovery_report_carries_the_resolved_and_dropped_counts` | requirement 4 reaches the report |

---

## 7. The load-bearing proof, verbatim

### The measurement: break the index, watch fetchability go

```
$ python proof.py
index answers 8 items    entries= 8 fetchable= 8 offered= 8 resolved= 8 dropped= 0 by_reason={}
index answers 4 items    entries= 4 fetchable= 4 offered= 8 resolved= 4 dropped= 4 by_reason={'no_covering_item': 4}
    refusal: no_covering_item: the route's own index returned no item, or no set of adjacent items, that covers this whole
    shortfall southern/built: (s) were drawn and then dropped at resolution: no_covering_item (4). Those cells are ground the census counted and the route's own index could not serve, so no draw budget will recover them.
index answers NOTHING    entries= 0 fetchable= 0 offered= 8 resolved= 0 dropped= 8 by_reason={'no_covering_item': 8}
    refusal: no_covering_item: the route's own index returned no item, or no set of adjacent items, that covers this whole
    shortfall southern/built: (s) were drawn and then dropped at resolution: no_covering_item (8). Those cells are ground the census counted and the route's own index could not serve, so no draw budget will recover them.
```

### The guard is load-bearing: two mutations, each one caught

A guard's test has passed with the guard removed three times on this branch, so
the guard was removed on purpose, twice, and the suite was run.

**Mutation 1** - the drop removed, cells paired with a synthetic tile anyway
(`if False and not answer.tiles:`):

```
>       assert not broken.entries
E       AssertionError: assert not (PoolEntry(crop_id='nz_linz_aerial__epsg2193__1714_5300', ...
E        +  where ... = DiscoveryResult(... ProductResolution(key='nz_linz/nz_linz_aerial', route_rendered=False, offered=8, resolved=8, dropped=0, admitted=8, fetchable=0, dropped_by_reason={}, reason=''),)).entries

FAILED test_a_cell_no_item_covers_is_dropped_and_the_drop_is_counted
FAILED test_when_the_index_answers_nothing_the_fetchable_count_collapses
FAILED test_an_item_in_another_crs_than_the_crop_lattice_is_dropped_not_paired
3 failed, 24 deselected in 1.10s
```

**Mutation 2** - fetchability counted for every admitted entry regardless of
whether it has an asset (`if True:` instead of `if plan.route_rendered or
tiles:`):

```
>       assert result.fetchable == 0
E       assert 8 == 0
E        +  where 8 = DiscoveryResult(...).fetchable
FAILED test_without_a_resolver_an_item_index_route_is_reported_unfetchable
1 failed, 26 passed in 4.04s
```

Both mutations reverted; `git diff` clean; 27 passed.

---

## 8. Files changed

| file | change |
| --- | --- |
| `data/aerial/corpus/discover_pool.py` | `tile_resolver` hook; `CellResolution`, `ProductResolution`, `_ResolutionLedger`; `resolution_buckets`, `match_cells_to_tiles`; `RESOLUTION_DROP_REASONS`; two-phase draw (queue, then resolve-and-accept); `DiscoveryResult.resolution` and `.fetchable`; resolution note in the shortfall reason; `_entry` takes real tiles |
| `scripts/smoke_build.py` | `driver_tile_resolver`, `RESOLUTION_QUERY_LIMIT`, `RESOLUTION_QUERY_LIMITS`, `UNRESOLVABLE_INDEX_ROUTES`; resolver wired into `national_discovery`; `pool_fetchable`, `resolution`, `resolution_drop_reasons`, `tile_resolve` in the discovery report; per-product resolve line on stdout |
| `data/aerial/tests/test_corpus_discover_pool.py` | 9 tests (19 -> 28) |
| `data/aerial/tests/test_smoke_build_national.py` | 9 tests (14 -> 23) |

Suite: **1,483 -> 1,501 collected**, 18 added, none weakened, skipped or
deleted. Final full run on the final tree:

```
$ python -m pytest data/aerial -q
1501 passed, 18 warnings in 374.82s (0:06:14)
```

`footprint_index.py` is unchanged - see section 1.

---

## 9. Self-review

* **A resolved entry now takes its identity from the index, not the plan** -
  tile id, href, the coarsest contributing gsd, and `merge_acquisition` over
  the real flight dates, exactly as `plan_pool.build_pool` does. That is a
  behaviour change beyond "attach an href", and it is the right one: the
  per-tile date is the one thing an index knows that a footprint never can, and
  it partitions the §7.2 survey cap by real survey year instead of by
  `NATIONAL_ACQUIRED_PRECISION = "range"`. It also means a resolved crop can
  now be `day`-precision, which `season_for` and the season quota will see.
* **`source_tile` is still deferred, and its stated reason was stale.** The old
  text claimed every entry carries a tile id no other entry shares - true only
  while tiles were synthetic. Now several crops can share a resolved tile and
  the cap COULD bind. It is still deferred, because a cap that binds for some
  products and cannot bind for others is not one guarantee, and `allocate`
  enforces it downstream over real tiles. The constant and the module header
  were corrected rather than left to rot.
* **The refiner loop's `progressed` now means "queued", not "admitted".** A
  batch whose every cell is cap-blocked used to end the refinement loop after
  one chunk; it now runs until `planned` saturates. Both are bounded by
  `sum(remaining)` per pass, so the WorldCover read count is bounded the same
  way, but it is a real semantic change and is called out here rather than
  discovered later.
* **A dropped cell is marked `seen`.** The index's answer about that ground
  will not change inside one run, so re-offering it next round would spend
  another query to be told the same thing. The cost is that a transient
  `index_error` retires that cell for the run - deliberate, and the reason
  says which it was.
* **Rendered routes are never offered to the resolver**, so `it_fvg`,
  `es_pnoa` and `nl_pdok` cannot be broken by a catalogue problem.
* **A resolver that returns no tiles and no reason raises.** An anonymous drop
  is the exact silence requirement 3 exists to prevent, and it would otherwise
  be one typo away.
* **Determinism** rests on the buckets being sorted and the cells keeping draw
  order. It does NOT rest on the catalogue returning items in a stable order:
  `crop_cells_covered` breaks area ties by list index, so a service that
  reordered two equal-area tiles could swap which one is `tile` and which is
  `extra_tiles`. `plan_pool` has the same property; the crop's ground and id
  are unaffected.

## 10. Concerns

1. **NAIP (35% of the pilot) and LINZ (15%) resolve nothing** - findings A and
   B. Both have named fixes and both are plan changes. Until they land, the
   national pool is the half of its blocks that `si_neighbours` and `eu_rest`
   carry - measured: 476 of the 959 cells offered were dropped by those two
   declarations alone - and it says so per product instead of failing at fetch.
2. **swisstopo loses 21% of its cells to `too_many_source_tiles`** because the
   collection stacks several survey years over the same ground with no vintage
   filter on this plan, and **Niedersachsen loses 78%** to the same rule -
   22 of 30 in the per-product check, 219 of 286 in the national one.
   Cheapest recovery in the project: give both `SourcePlan`s a `vintage`, as
   NAIP already has, and re-measure. This is not a Task 11 regression - it is
   `plan_pool`'s existing `too_many_source_tiles` rule reaching national
   discovery for the first time, because until now there were no real tiles
   here to count.
3. **Query cost is per pass, not per run.** `MAX_DRAW_ROUNDS = 4`, so a
   product whose units fill slowly can pay its bucket ceiling up to four times.
   Measured on the live check it took one pass; a national run should be
   watched the first time.
4. **`RESOLUTION_QUERY_LIMIT = 1000` was hit once in 73 buckets.** The guard
   reports it rather than hiding it, but a denser product could truncate more
   often; the honest fix is a smaller bucket for that product, which is a
   parameter already.
5. **The 2 km separation and the source-tile cap still run in `allocate`**, and
   this pool now carries real tiles for the first time, so that stage will
   actually bind on this path. It has not been exercised end to end here.
6. **The before/after table was measured before the `si_dof` `count` fix**, so
   it shows Slovenia contributing 1 cell and losing it to `index_error`. The
   fix is verified separately and live - 30 of 30 cells resolved, section 3 -
   but the national table has not been re-run with it; a re-run costs about
   ten minutes of census and would move the numbers slightly in Slovenia's
   favour. The 5.4% -> 100.0% headline does not depend on it.
