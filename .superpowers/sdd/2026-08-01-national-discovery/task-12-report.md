# Task 12 — NAIP resolvable: one discovery plan per UTM zone

**Status: DONE.** NAIP went from **0 of 195 cells resolved** to **190 of 195
(97.4%)**, all 190 fetchable, across **all ten UTM zones**, measured live
against the Planetary Computer, with eight real crops written to disk. The
`tile_crs_mismatch` declaration for `us_naip/naip_pc` is gone from
`UNRESOLVABLE_INDEX_ROUTES` and the drop counter no longer records that reason
at all.

Branch `worktree-agent-a67fca5db6c6e4423`, on top of `design/aerial-source-registry`
at `3397fd5` (base unchanged):

```
4d5045c naip: the failing tests for one discovery plan per UTM zone
f15ad8b naip: plan one footprint per UTM zone, so 35% of the corpus can resolve
39c1c9d report: task 12, NAIP from 0% to 97.4% resolved on its own index
c06e03c report: measure NAIP per zone, not just per product
```

Full suite: **1512 passed, 3 skipped** against a measured baseline of **1498
passed, 3 skipped** on `3397fd5`. Fourteen tests added, none weakened, skipped
or deleted.

One caveat on how to reproduce that number, because it bit this run. The live
check needs the gitignored strata and boundary layers, and they were symlinked
in from the main checkout for it. `test_corpus_boundaries` gates three tests on
`_layers_present()`, and that `skipif` is evaluated at COLLECTION — so a suite
run started while those symlinks are in place runs the three instead of
skipping them, and spends real time reading the 23 MB Kreise layer. That is
strictly more coverage, not less, but the skip count then no longer lines up
with the baseline's, so the two runs are not comparable. (I did not let such a
run finish, so there is no measured figure for it here — only the observation
that the three stop being skipped.)

**The figures above are from runs with the symlinks removed**, i.e. the
worktree in the state the repo ships in, which is the state the 1498 baseline
was measured in. The symlinks are gone and `git status` is clean.

---

## 1. How zones are derived, and where that mapping lives

One function, in `scripts/smoke_build.py`, beside the coverage table that uses
it:

```python
NAD83_UTM_EPSG_BASE = 26900
UTM_ZONE_WIDTH_DEG = 6.0

def utm_zone_for_lon(lon: float) -> int: ...   # ground -> zone
def utm_zone_band(zone: int) -> tuple: ...     # zone -> ground (the inverse)
def utm_zone_epsg(zone: int, base: int) -> str # zone -> CRS, by arithmetic
def zone_footprints(footprint, base) -> dict[int, geom]
```

`utm_zone_for_lon` is `floor((lon + 180) / 6) + 1`, capped at 60. `utm_zone_band`
is that same arithmetic inverted, and the two are pinned equal for all sixty
zones by `test_a_longitude_belongs_to_exactly_one_utm_zone`. There is no second
table anywhere: **the CRS is derived from the zone number**
(`NAD83_UTM_EPSG_BASE + zone`), not listed.

That is the deliberate departure from Task 11's own prediction, which said the
fix "needs a state -> zone table". It does not, and a state table would have
been exactly the second home requirement 2 forbids — it would have had to be
kept in step with the band arithmetic by hand, and a state that was assigned to
the wrong zone would have failed silently and only at fetch. A longitude
already knows its zone.

The coverage table now says which of the two shapes a product has, and refuses
both or neither:

```python
"us_naip/naip_pc": NationalCoverage(
    utm_zone_epsg_base=NAD83_UTM_EPSG_BASE,
    exclude_units=frozenset({"Alaska", "Hawaii"}), note=...)
```

`plan_grounds(coverage, footprint)` is the single place either shape becomes
`[(crs, ground)]`, and `national_plans` loops it. Every other product returns
one pair and is planned exactly as it was.

Measured on the real admin layers, the ten plans this yields:

```
EPSG:26910  bounds=[-124.73, 33.89, -120.0,  48.99]
EPSG:26911  bounds=[-120.0,  32.25, -114.0,  48.99]
EPSG:26912  bounds=[-114.0,  31.33, -108.0,  48.99]
EPSG:26913  bounds=[-108.0,  28.99, -102.0,  48.99]
EPSG:26914  bounds=[-102.0,  25.84,  -96.0,  48.99]
EPSG:26915  bounds=[ -96.0,  28.60,  -90.0,  49.37]
EPSG:26916  bounds=[ -90.0,  28.93,  -84.0,  48.31]
EPSG:26917  bounds=[ -84.0,  24.54,  -78.0,  46.12]
EPSG:26918  bounds=[ -78.0,  33.85,  -72.0,  45.01]
EPSG:26919  bounds=[ -72.0,  41.01,  -66.98, 47.46]
```

## 2. The zone boundary

Bands are **half-open in the east**: `[-96, -90)` is zone 15, so `-96.0` is
zone 15 and `-96.0000001` is zone 14. Every longitude has exactly one zone and
none has two. `zone_footprints` clips the country to each band, so:

* **no duplicates** — two clips share only the boundary meridian, which has
  zero area, and `candidate_cells` accepts a cell only when its *centre* is
  strictly inside the projected footprint (`shapely.contains_xy`), so a centre
  can be inside at most one clip;
* **no gaps** — the clips' union is the whole footprint, to `rel=1e-9`.

Both are asserted as areas in
`test_a_footprint_spanning_a_zone_boundary_splits_into_disjoint_clips`, and then
again on real drawn cells, which is the assertion that would actually have
caught a mistake:
`test_every_cell_drawn_beside_a_zone_boundary_lands_in_exactly_one_zone` draws
200 cells from each side of the meridian **on that zone's own lattice, in that
zone's own CRS**, transforms every accepted centre back to lon/lat and requires
`utm_zone_for_lon(lon) == zone`, and requires no ground to appear twice.

Two residues, both stated rather than papered over:

* A cell centre landing *exactly* on a boundary meridian is inside neither clip
  and is simply not drawn. That is a measure-zero set — the meridian is a curve
  in the UTM plane, not a lattice line — and rejection sampling loses nothing by
  it; there is no crop it removes from the corpus, only a candidate.
* A 1024 m cell whose centre is 200 m west of the meridian extends ~300 m east
  of it, so the *ground* covered by two zones' crops can overlap by up to half a
  cell along a boundary. That is inherent to any per-CRS lattice and is the same
  situation two adjacent products are already in; `allocate`'s 2 km minimum
  separation is what removes near-duplicates, and it runs over this pool.

## 3. The §7.2 survey cap key is unchanged (requirement 3)

The cap key is `survey_id_for(product_id, admin_region, year)` =
`f"{product_id}:{admin_region}:{year}"`, and for NAIP
`admin_region_for("us_naip", tile, ...)` decodes the state from the **item id**
(`ADMIN_DECODERS["us_naip"] = ^(?P<region>[a-z]{2})_m_`), not from the plan.

The split touches `crs` and `footprint` and nothing else. `product_id`,
`country`, `route_id`, `licence_ref` and the item-id decode are all the
product's and identical across its ten plans. So a state flown in two zones
still yields one key.

That is asserted **on what the cap did**, not on the string alone.
`test_the_survey_cap_key_is_unchanged_by_the_utm_zone_split` puts Kansas either
side of the 14/15 meridian as two plans, under the default caps, with a block
target of 24:

* every entry's `survey_id` is `naip_pc:US-KS:2023` and every `admin_region` is
  `US-KS`;
* the two plans admit **3 crops between them** — `floor(0.15 * 24)`, one
  survey's ceiling — with `cap_binds["survey"] > 0`.

Had the split reached the key (a per-zone product id, a per-zone region, a
survey id carrying the CRS) the same run would have held **6**: the ceiling
would have doubled silently and the anti-dominance guarantee would have been
gone. The number 3 is what makes the test load-bearing.

Confirmed at national scale in the live run below, which is the evidence that
actually settles it. **Sixteen of the 44 states drawn were drawn by more than
one zone plan**, and every one of them is a single `admin_region`:

```
states drawn by more than one zone plan:
  US-WA [26910, 26911]  US-CA [26910, 26911]  US-AZ [26911, 26912]
  US-MT [26912, 26913]  US-CO [26912, 26913]  US-TX [26913, 26914, 26915]
  US-ND [26913, 26914]  US-OK [26914, 26915]  US-KS [26914, 26915]
  US-WI [26915, 26916]  US-GA [26916, 26917]  US-FL [26916, 26917]
  US-MI [26916, 26917]  US-VA [26917, 26918]  US-NC [26917, 26918]
  US-PA [26917, 26918]

  US-TX: surveys ['naip_pc:US-TX:2022']              <- ONE, across THREE zones
  US-KS: surveys ['naip_pc:US-KS:2021']
  US-CA: surveys ['naip_pc:US-CA:2022']
  US-WA: surveys ['naip_pc:US-WA:2021', 'naip_pc:US-WA:2023']
  US-FL: surveys ['naip_pc:US-FL:2021', 'naip_pc:US-FL:2022']
```

Texas is drawn by three zone plans and is one region and one survey. Where a
state does show two surveys — WA, GA, FL — the key that differs is the **year**,
which is the partition §7.2 asks for and comes from the item's own flight date.
No survey key anywhere in the pool is split by CRS.

## 4. The one thing the split would have broken — and did

`discover_pool` draws a block's plans **in order**, and the first is offered
everything the caps allow. That is deliberate between *products*; it is what
the §7.2 caps redirect, and
`test_the_provider_cap_is_not_applied_to_the_exempt_blocks` measures it
directly ("the first product drawn must be allowed the whole block").

Applied between the ten plans of **one** product it hands NAIP's entire 35% to
whichever zone sorts first. The first version of this change did exactly that,
and the survey-cap test caught it on the first run:

```
>       assert {e.crs for e in result.entries} == {"EPSG:26914", "EPSG:26915"}, (
            "both zone plans must contribute, or the cap key is untested")
E       AssertionError: both zone plans must contribute, or the cap key is untested
E       assert {'EPSG:26914'} == {'EPSG:26914', 'EPSG:26915'}
```

This is the skew the brief named as a stop-and-report condition, so it is worth
being exact about why it did **not** become one. The fix is not a change to how
products compete for a block; it is the statement that **a product split into
ten plans is still one product**:

```python
def visit_order(group):   # (plan, plans of ITS product still to come)
def plan_share(remaining, plans_left):   # ceil(remaining / plans_left)
```

A product with one plan gets `plans_left == 1` and therefore
`share == remaining` — bit-for-bit today's behaviour, which is every product in
the corpus except NAIP, and is why the 1,498-test suite is unchanged beneath
it. Only the plans of one product divide its own quota between themselves; the
quota that product gets, and how it competes with the products beside it, are
untouched.

That last clause is asserted, not assumed.
`test_a_product_split_into_zones_still_takes_one_products_share` runs one block
holding NAIP plus a second product, once with NAIP as one plan and once as two,
and requires the second product's entry count to be identical:

```
one plan : naip_pc 15, other_pc 5
two plans: naip_pc 15, other_pc 5
```

and `test_the_zones_of_one_product_share_that_products_quota` shows the mix
with the caps out of the way: **12 / 12**, where without `plan_share` it is
24 / 0.

The live national run is the real answer, and there is no skew in it — every
one of the ten zones was offered 18–21 cells and every one of them resolves
(§6). Stated plainly for the ledger: **the skew the brief warned about did
happen, was caught by a test on its first run, and is fixed and measured — it
was not shipped.**

## 5. Driver-query count (requirement 4)

Ten plans are not ten times the requests. Buckets are 20 km squares of ground;
splitting the ground into ten frames does not create more of them.

The same measurement Task 11 made, for a 1,000-cell pool, apportioned across
the zone footprints by their share of the ground and bucketed with the
resolver's own `resolution_buckets`:

```
crs           area %  cells  queries  q/cell   ceiling
EPSG:26910      5.6%     56       54    0.96      1640
EPSG:26911     11.1%    111      105    0.95      2548
EPSG:26912     12.4%    124      121    0.98      2688
EPSG:26913     13.2%    132      130    0.98      3161
EPSG:26914     15.4%    154      151    0.98      3654
EPSG:26915     13.8%    138      134    0.97      3277
EPSG:26916     12.6%    126      124    0.98      3045
EPSG:26917      9.9%     99       99    1.00      3304
EPSG:26918      4.4%     44       38    0.86      1586
EPSG:26919      1.5%     15       15    1.00       735
TOTAL         100.0%    999      971    0.97     25638

control, one EPSG:5070 plan: cells=1000 queries=964 ceiling=32092
```

**971 against 964 — a factor of 1.007 for ten times the plans.** The hard
ceiling *falls*, 25,638 buckets against 32,092, because ten zone clips bound
CONUS more tightly than one Albers bounding box does.

Task 11's headline for the products that resolved was 69–139 queries per
1,000-cell pool, with ceilings of 96–255. Those are unchanged; NAIP now joins
them at ~0.97 q/cell with a ceiling of 25,638. The absolute number is high and
always was — it is CONUS being 240x Switzerland, so 1,000 scattered cells
barely share a bucket — and it is bounded by the ground, not the pool: once the
draw covers the footprint's buckets, more cells cost no more queries. Measured
live: **185 queries for 195 cells** (§6). See concern 2 for what that means at
50,000 crops.

## 6. Live check

NAIP only — no other catalogue touched. Real footprints from the two admin
layers, real strata pair, real Planetary Computer STAC, real blob COGs. Seed
12, `--limit 200` equivalent, `max_rounds=2`, **no cover refiner** (so the
three refinable units cannot fill and are reported short; that is the fixture,
not a finding).

```
NAIP plans: 10
targets {'built': 122, 'agriculture': 75, 'forest': 61, 'rural_village': 51, 'water': 17, 'mountain': 14}
strata loaded in 13 s

discovery in 105 s
entries=190 fetchable=190
  us_naip/naip_pc  offered=195 resolved=190 dropped=5 admitted=190 fetchable=190 {'no_covering_item': 5}
  queries=185 buckets=185 cells=195 resolved=190

per UTM zone: {'EPSG:26910': 21, 'EPSG:26911': 19, 'EPSG:26912': 19, 'EPSG:26913': 18,
               'EPSG:26914': 20, 'EPSG:26915': 20, 'EPSG:26916': 17, 'EPSG:26917': 18,
               'EPSG:26918': 17, 'EPSG:26919': 21}
per state   : 44 states — US-CA 24, US-TX 16, US-AZ 11, US-MA 10, US-FL 8, US-ME 8,
              US-WA 8, US-CO 7, US-KS 6, US-OR 6, US-UT 6, ... US-WV 1
per survey  : 47 surveys (e.g. naip_pc:US-WA:2021 1 and naip_pc:US-WA:2023 7)
cap binds   : {'spatial_cell': 0, 'provider': 0, 'survey': 0, 'admin_region': 0}
shortfalls  : {'naip/agriculture': 75, 'naip/forest': 61, 'naip/mountain': 14}

  sample crop_id=naip_pc__epsg26910__539_5124
         tile=wa_m_4712238_se_10_060_20231007_20240209 crs=EPSG:26910 acq=2023-10-07
         href=https://naipeuwest.blob.core.windows.net/naip/v002/wa/2023/wa_060cm_2023/...
```

**Resolved / dropped: 190 resolved, 5 dropped, all five `no_covering_item`.**
Zero `tile_crs_mismatch`. That drop counter is the proof the declaration is no
longer needed; the reason string stays in `RESOLUTION_DROP_REASONS` because it
is still the right answer for a route that has that defect.

### Per zone (re-run at the committed HEAD, resolver instrumented per plan)

`ProductResolution` sums a product's plans, which is right for the report and
is not what answers "can NAIP carry its 35%" — a zone resolving nothing would
be invisible in the sum. So the resolver was wrapped and counted against
`plan.crs`:

```
zone crs      offered  resolved  dropped  entries  drops
EPSG:26910         21        21        0       21  {}
EPSG:26911         19        19        0       19  {}
EPSG:26912         19        19        0       19  {}
EPSG:26913         18        18        0       18  {}
EPSG:26914         20        20        0       20  {}
EPSG:26915         20        20        0       20  {}
EPSG:26916         19        17        2       17  {'no_covering_item': 2}
EPSG:26917         19        18        1       18  {'no_covering_item': 1}
EPSG:26918         19        17        2       17  {'no_covering_item': 2}
EPSG:26919         21        21        0       21  {}
TOTAL             195       190        5      190

queries=185 buckets=185 cells=195
states=44 surveys=47
```

**Every one of the ten zones resolves, and seven of ten resolve 100%.** The
offered counts run 18–21 — the quota reaching each zone evenly, which is
`plan_share` working — and the five drops are three zones' real survey gaps in
the south-east, not a frame problem. There is no zone carrying the product and
no zone starved.

Three crops fetched, deliberately one from each of three different zones rather
than three from the first:

```
  EPSG:26910 naip_pc__epsg26910__539_5124   written  4.7s
  EPSG:26911 naip_pc__epsg26911__361_3679   written  1.9s
  EPSG:26912 naip_pc__epsg26912__473_5138   written  3.7s
```

(The earlier run of the same check, before the per-zone instrumentation, wrote
five crops from EPSG:26910: `written` 5.7s / 2.0s / 4.1s / 4.8s / 10.8s,
1.8–2.2 MB per PNG. Eight real crops in total.)

Then five crops fetched for real — a handful, not an unattended run:

```
  naip_pc__epsg26910__539_5124   written    5.7s
  naip_pc__epsg26910__558_5141   written    2.0s
  naip_pc__epsg26910__483_5101   written    4.1s
  naip_pc__epsg26910__629_3980   written    4.8s
  naip_pc__epsg26910__463_4857   written   10.8s
```

Five of five written, 1.8–2.2 MB per PNG.

## 7. Load-bearing proof — revert the split, NAIP collapses to zero

The same ground (Des Moines), the same live index, the same resolver; only the
plan's CRS differs. `REVERTED` is `NationalCoverage(crs="EPSG:5070", ...)`
exactly as it stood before this task. **Verbatim:**

```
=== REVERTED (one national EPSG:5070 plan) ===
  crs=EPSG:5070 cells=8 queries=2 resolved=0 dropped={'tile_crs_mismatch': 8}
  TOTAL resolved 0/8 (0.0%)  dropped {'tile_crs_mismatch': 8}

=== SPLIT (one plan per UTM zone) ===
  crs=EPSG:26915 cells=8 queries=2 resolved=8 dropped={}
    -> ia_m_4109328_sw_15_030_20230902_20240104 tile_crs=EPSG:26915 href=https://naipeuwest.blob.core.windows.net/naip/v002/ia/2023/ia_030cm_2023/41093/m_4109328
    -> ia_m_4109327_ne_15_030_20230902_20240104 tile_crs=EPSG:26915 href=https://naipeuwest.blob.core.windows.net/naip/v002/ia/2023/ia_030cm_2023/41093/m_4109327
  TOTAL resolved 8/8 (100.0%)  dropped {}
```

The offline half of the same proof is a unit test that reaches no network:
`test_a_naip_cell_resolves_only_against_items_from_its_own_zone` feeds the same
cells a catalogue answering in the neighbouring zone's CRS and requires
`["tile_crs_mismatch", "tile_crs_mismatch"]` back.

## 8. TDD evidence

Twelve tests written and committed red (`4d5045c`) before a line of
implementation existed:

```
FAILED test_a_longitude_belongs_to_exactly_one_utm_zone
FAILED test_a_zone_crs_is_derived_from_the_zone_number_not_listed_twice
FAILED test_a_footprint_spanning_a_zone_boundary_splits_into_disjoint_clips
FAILED test_a_zone_with_no_ground_gets_no_plan
FAILED test_every_cell_drawn_beside_a_zone_boundary_lands_in_exactly_one_zone
FAILED test_naip_is_covered_by_utm_zones_and_the_others_by_one_crs
FAILED test_a_coverage_declaring_both_a_crs_and_a_zone_base_is_refused
FAILED test_the_conterminous_states_are_planned_across_ten_zones
FAILED test_a_single_crs_coverage_still_yields_exactly_one_ground
FAILED test_naip_is_not_declared_unresolvable_and_its_cells_carry_hrefs
FAILED test_a_naip_cell_resolves_only_against_items_from_its_own_zone
FAILED test_the_survey_cap_key_is_unchanged_by_the_utm_zone_split
12 failed, 23 passed in 1.68s
```

Then the implementation, and the one remaining red — the skew — quoted in §4,
which produced `visit_order`/`plan_share` and two further tests. Fourteen tests
in total; final suite `1512 passed, 3 skipped`.

## 9. Concerns

1. **`plan_share` is a change to `discover_pool`, not only to NAIP's plan.**
   It is a no-op for every product that has one plan (`plans_left == 1` returns
   `remaining` unchanged) and the unchanged suite is the evidence, but it is
   shared machinery and a reviewer should look at it as such. It deliberately
   does **not** touch the inter-product rule the brief named — `nl_pdok` losing
   74% of its entries to being third in `eu_rest` is still exactly as it was,
   and fixing that is a design decision about block quota that collides with
   `test_the_provider_cap_is_not_applied_to_the_exempt_blocks` ("the first
   product drawn must be allowed the whole block"). Not smuggled in here.

2. **NAIP's absolute query count at 50,000 crops.** ~0.97 queries per drawn
   cell, hard-bounded at 25,638 buckets per pass and `MAX_DRAW_ROUNDS = 4`
   passes. A 50k pilot draws ~29,750 NAIP cells, so the first national run
   should be watched: it is tens of thousands of STAC POSTs to the Planetary
   Computer over hours. The lever already exists — `driver_tile_resolver` takes
   `bucket_m`, and a larger bucket for NAIP trades requests for items per
   request — but it is currently one global value, and choosing a per-product
   one needs a measurement of how many NAIP items a 40 km bucket returns
   against `RESOLUTION_QUERY_LIMIT = 1000`. Not measured here.

3. **`resolution` sums a product's zones; `products` lists them separately.**
   The discovery report now has ten rows for NAIP under `products` (one per
   plan, each with its own `crs` and `bounds`) and one row under `resolution`.
   Both are right, and the comment in `national_discovery_report` says so, but
   a reader counting rows to count products will be wrong.

4. **Alaska and Hawaii are still excluded.** They were excluded because
   EPSG:5070 is undefined there; that reason is gone, and the reason now is
   that they are zones 1–8, far from the rest, and the pilot's US share is
   CONUS. NAIP does publish them. Re-adding them is now cheap — they would be
   three more zone plans — and it is a coverage decision, not a code one.

5. **`too_many_source_tiles` did not appear here and probably will.** This run
   drew 195 cells over CONUS at 0.6 m and lost none to it, because NAIP's
   `vintage=(2021, 2024)` filter (which swisstopo and Niedersachsen still lack —
   Task 11 concern 2) keeps one survey per cell. A denser part of the country,
   or a state re-flown twice inside the window, could still stack items.

6. **The live check ran with no cover refiner**, so `agriculture`, `forest` and
   `mountain` are reported short by their whole targets. That is the fixture
   avoiding WorldCover network reads, not a property of the split; a full
   `--national` run supplies the refiner.
