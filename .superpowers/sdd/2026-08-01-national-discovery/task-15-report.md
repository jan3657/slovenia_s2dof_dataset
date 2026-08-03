# Task 15 — LINZ resolvable: read the root catalogue instead of walking items

**Status: DONE.** LINZ went from **0 of 300 cells resolved** (declared
`index_unavailable`, never queried) to **92 of 300 (30.7%)**, all 92 carrying a
real Topo50 tile id, a real `.tiff` href and the flight's own dates, across
**9 regions and 12 §7.2 survey keys** — for **26 HTTP requests total**, against
2,105 per bucket before. Five real crops fetched from five different surveys,
5 of 5 written. `nz_linz/nz_imagery` is gone from
`UNRESOLVABLE_INDEX_ROUTES`, which is now empty.

Branch **`worktree-agent-a7045feeb03c5e9b1`**, on top of
`design/aerial-source-registry` at `bdc0f11` (base unchanged):

```
7ad60db linz: the failing tests for discovery through catalog.json
970c6c5 linz: discover through catalog.json, not by walking items
<final>  linz: correct the measured GET counts; task 15 report
```

Full suite: **1558 passed, 3 skipped** against a base of **1531 collected**
(1528 passed, 3 skipped) on `bdc0f11`. Thirty tests added, none weakened,
skipped or deleted. Verified by collection count, not by assertion:

```
$ python -m pytest data/aerial -q --collect-only | tail -1
1561 tests collected

$ python -m pytest data/aerial -q --collect-only \
    --ignore=data/aerial/tests/test_discovery_linz_catalog.py \
    --deselect ...4 new tests in test_smoke_build_national.py...
1531/1535 tests collected (4 deselected)
```

---

## 1. The GET count, before and after

### Before

`s3://nz-imagery` publishes no STAC API. The root catalogue's child links
carry no bbox, an item link carries no bbox either, and one `collection.json`
holds ~2,100 of them — so deciding whether ONE 20 km bucket was covered meant
fetching item documents one at a time. Task 11 measured **2,105 item GETs,
~10.7 min, against ONE of 823 collections**, and declared the route
unresolvable rather than pay it per pool.

### After

The catalogue already carried the answer. Measured live 2026-08-03 with this
product's own gate, from `StacStaticDiscovery.last_walk_stats`:

```
{
  "children_total":   823,
  "candidates":        25,      <- survive the HREF gate; each costs one GET
  "collection_gets":   25,
  "selected":          15,
  "rejected": {"gsd_out_of_band": 670, "leaf_not_selected": 127,
               "crs_not_native": 1, "category_excluded": 10},
  "http_gets_total":   26,
  "items_indexed":  24990
}
```

**26 HTTP requests index 24,990 items across 15 surveys and 10 regions, for
the whole run.** A static catalogue does not change while it is being read, so
the memo is not an optimisation — it is the property that makes the count
bounded by collections. On the realistic pool below, **242 driver queries
(buckets) cost 26 real HTTP GETs**; the 243rd would cost none.

| | requests | what bounds them |
| --- | ---: | --- |
| before, one bucket, one collection | 2,105 | **items** (1,409,008 in the bucket) |
| after, 300 cells over 242 buckets | **26** | **collections** (823 links, 25 candidates) |

The offline half is asserted, not just measured:
`test_the_get_count_is_bounded_by_collections_not_by_items` runs 80 further
queries after the first and requires the GET count to be unchanged, and
`FakeSession` raises `AssertionError` if an item document is ever requested.

---

## 2. Live check — 300 real NZ cells, real bucket

Cells drawn from LINZ's own national footprint (Natural Earth, through
`smoke_build.national_plans`), seed 15, resolution only — no strata, no quota,
so this measures exactly what task 15 changed.

```
plan: nz_imagery crs=EPSG:2193 footprint bounds=(165.886, -52.6, 178.844, -34.144)
drew 300 cells from LINZ's national footprint (seed 15)

resolved=92/300 (30.7%)  dropped={'no_covering_item': 208}
driver queries (buckets)=242   REAL HTTP GETs=26   11.8s
tiles per resolved cell: [(1, 36), (2, 39), (4, 15), (6, 2)]
regions (9): {'NZ-canterbury': 22, 'NZ-southland': 22, 'NZ-wellington': 11,
              'NZ-hawkes-bay': 11, 'NZ-marlborough': 9, 'NZ-taranaki': 7,
              'NZ-tasman': 4, 'NZ-bay-of-plenty': 3, 'NZ-auckland': 3}
§7.2 survey keys (12): {'nz_imagery:NZ-canterbury:2025': 22,
  'nz_imagery:NZ-southland:2023': 22, 'nz_imagery:NZ-wellington:2024': 11,
  'nz_imagery:NZ-hawkes-bay:2023': 11, 'nz_imagery:NZ-marlborough:2021': 7,
  'nz_imagery:NZ-taranaki:2021': 7, 'nz_imagery:NZ-tasman:2024': 3,
  'nz_imagery:NZ-auckland:2024': 3, 'nz_imagery:NZ-bay-of-plenty:2016': 2,
  'nz_imagery:NZ-marlborough:2023': 2, 'nz_imagery:NZ-tasman:2022': 1,
  'nz_imagery:NZ-bay-of-plenty:2011': 1}
date precision: {'range': 92}

sample tiles:
  canterbury|canterbury_2025_0.25m/BV24_5000_0507
     gsd=0.25 acq=2025-02-04..2025-04-08 (range)
     https://nz-imagery.s3-ap-southeast-2.amazonaws.com/canterbury/canterbury_2025_0.25m/rgb/2193/BV24_5000_0507.tiff
  wellington|wellington_2024_0.25m/BP36_5000_0304
     gsd=0.25 acq=2024-04-02..2025-03-02 (range)
  southland|southland_2023_0.25m/CF11_5000_0802
     gsd=0.25 acq=2023-01-06..2024-04-13 (range)
```

Three things to read carefully.

**`no_covering_item: 208` (69%) is real and is the gate, not a bug.** The
footprint is Natural Earth's New Zealand; the discovery gate is the 0.25 m
programme, which covers about 37% of the ground the full 0.25–1.0 m rural band
does (measured by bbox union on a 0.05° grid: 8,918 cells against 24,172).
Those 208 cells are ground LINZ has not flown at 0.25 m. They are counted with
a reason, not silently pooled with nothing to fetch. See concern 1 for the
named, cheap way to recover most of them.

**Tiles per cell is 1, 2, 4 or 6 — never over 9.** That is the `min_tile_scale`
gate and the overlap ranking working. Without them a cell covered by both a
1:500 urban survey and a 1:5000 rural one would be handed 28 boxes and refused
`too_many_source_tiles`.

**12 survey keys over 9 regions**, and three regions appear twice —
`NZ-marlborough:2021` and `:2023`, `NZ-tasman:2022` and `:2024`,
`NZ-bay-of-plenty:2011` and `:2016`. That is requirement 4 demonstrated live.

### Five real crops, from five different surveys

Through the project's own `fetch_crop`, on `PoolEntry`s built by
`discover_pool._entry` — a handful, not an unattended run. One from each of
the first five distinct surveys rather than five from the first:

```
fetching 5 of 92 real crops
  nz_imagery__epsg2193__1542_5121              written    35.9s
  nz_imagery__epsg2193__1817_5341              written    41.9s
  nz_imagery__epsg2193__1225_4761              written    38.3s
  nz_imagery__epsg2193__1549_5219              written    28.0s
  nz_imagery__epsg2193__1853_5632              written    38.1s
```

**5 of 5 written**, 0.9–2.4 MB per PNG, 1024×1024. Inspected:
`nz_imagery__epsg2193__1549_5219.png` is sharp alpine scree and tussock with
individual erosion gullies resolved — exactly the morphological outlier the
southern block exists for, and absent from the Slovenian corpus.

---

## 3. The load-bearing proof — break the catalogue path, LINZ collapses

Same ground, same live bucket, same resolver; only the way the driver answers
a bbox question differs. Verbatim:

```
=== GROUND A: southland, which the OLD driver names in HREF_PREFIXES ===
  AFTER  catalogue index         resolved=6/8  dropped={'no_covering_item': 2}  HTTP GETs=26    10.9s
       -> tile=southland|southland_2023_0.25m/CB08_5000_0107 gsd=0.25 date=2023-01-06 (range)
       -> href=https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/southland_2023_0.25m/rgb/2193/CB08_5000_0107.tiff
  BEFORE item walk               resolved=6/8  dropped={'no_covering_item': 2}  HTTP GETs=503   160.3s
       -> tile=CB08_5000_0107 gsd=0.25 date=2023-01-06 (range)
       -> href=https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/southland_2023_0.25m/rgb/2193/CB08_5000_0107.tiff

=== GROUND B: taranaki, ordinary NZ ground the old driver does not name ===
  AFTER  catalogue index         resolved=8/8  dropped={}  HTTP GETs=26    10.6s
       -> tile=taranaki|taranaki_2021-2022_0.25m/BH29_5000_1003 gsd=0.25 date=2021-11-23 (range)
       -> href=https://nz-imagery.s3-ap-southeast-2.amazonaws.com/taranaki/taranaki_2021-2022_0.25m/rgb/2193/BH29_5000_1003.tiff
  BEFORE item walk               resolved=0/8  dropped={'no_covering_item': 8}  HTTP GETs=3     0.9s

=== BREAK THE CATALOGUE PATH: catalog.json unreachable ===
  catalogue 404                  resolved=0/8  dropped={'index_error': 8}  HTTP GETs=1     1.0s
       error: HTTPError: 404 Client Error: Not Found for url: https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog-DELIBERATELY-BROKEN.jso
  catalogue 404, ground B        resolved=0/8  dropped={'index_error': 8}  HTTP GETs=1     0.3s
```

Read it in three parts.

* **Ground A is the item walk's best case** and it still loses 19× on requests
  and 15× on wall clock. That ground is inside one of the two surveys the
  probe hard-codes in `HREF_PREFIXES`, and the cells sit on the survey's first
  item rows — the walk finds them early and stops.
* **Ground B is the collapse.** Ordinary New Zealand ground the two prefixes
  do not name: **8/8 against 0/8**. The item walk returns a fast, confident,
  empty answer, because the prefixes bound it to two of 823 collections. Widen
  the prefixes and the answer stops being fast (Task 11 measured ~620
  collection fetches, ~20 min, for a two-AOI question with loose prefixes) and
  still costs 2,105 item GETs per collection to decide coverage.
* **Breaking the catalogue itself** takes LINZ to 0/8 under `index_error`,
  with the exception text kept — a drop with a reason, not a silence, and not
  `no_covering_item`, which would have read as ground nobody surveyed.

The offline half reaches no network:
`test_the_root_catalogue_is_read_once_and_no_item_document_is_ever_fetched`
fails the moment an item URL is requested, and
`test_ground_no_selected_collection_covers_returns_nothing_rather_than_guessing`
pins the empty answer.

---

## 4. How it works, and where each decision lives

### `data/aerial/drivers/discovery/linz_tile_grid.py` — the identifier is the geometry

The NZ analogue of this project's TTN5 sheet formula, and the reason no item
document is ever fetched. Every item is `{sheet}_{scale}_{index}` on the NZ
Topo50 grid: 24,000 × 36,000 m sheets, NW origin (988000, 6234000) at sheet
`AS00`, a **24-letter alphabet that skips I and O**, and `50000/scale` tiles
per sheet edge numbered 1-based from the NW corner.

`tile_bounds` decodes; `tile_ids_in` is the exact inverse, so a bbox question
becomes a set-membership test against the ids the collection lists — the
catalogue's statement of which tiles exist, which the arithmetic cannot know
because surveys have edges and holes.

Verified against the pixels, not against itself:

```
CB08_5000_0107  decoded (1194400.0, 5042400.0, 1196800.0, 5046000.0)
                COG     (1194400.0, 5042400.0, 1196800.0, 5046000.0)   err 0.0000 m
BS24_5000_0703  err 0.0000 m      BQ29_2000_0409  err 0.0000 m
8 item documents' own WGS84 bboxes, 4 scales:  max err 0.0000000 deg (< 0.01 m)
round-trip tile_ids_in(tile_bounds(id)) over all 284 modern RGB collections:
                                                   0 failures
```

The three COG bounds are pinned in the test file as `LIVE_COG_BOUNDS` and
nothing in them is derived from the formula under test.

### `stac_static.StacStaticDiscovery(catalog_index=True)` — one client, two ways to ask

Not a second STAC client. The same class, sharing `_get_json`, `_doc_cache`
and every helper, gains a second way to answer a bbox query. The item walk is
untouched and still the default; the probe harness keeps using it, which is
right for a probe — it reads real item documents for two named surveys and
checks that they say what the collection says.

`_href_candidates()` is the only place the walk is bounded, and it bounds it
before any collection is read. `_build_index()` fetches the survivors once and
keeps a distilled `_IndexedCollection` — the whole documents are **not** kept,
because 685 of them hold 620,000 item links and the driver lives for a whole
national run.

### The gate — requirement 3

A band and a grid, not a ceiling:

| gate | value | why |
| --- | --- | --- |
| `collection_leaf` | `rgb` | excludes 127 `/rgbnir/` collections — a genuinely 4-colour-band product this RGB one is not |
| `tile_epsg` | 2193 | excludes the one EPSG:3793 Chatham Islands survey; `fetch` windows a crop by raw bbox arithmetic in one CRS |
| `collection_gsd_min_m/_max_m` | 0.25 / 0.25 | **the registry's own `native_gsd_m` for this product**, pinned equal by a test |
| `collection_categories` | rural + urban aerial photos | excludes 375 historic film scans, 24 event-response ancillary flights, 2 satellite mosaics — from `linz:geospatial_category`, not from regexing titles |
| `min_tile_scale` | 2000 | 1:500 tiles are 240 × 360 m, so a 1024 m cell needs up to 24 against a cap of 9 |

The GSD gate is a **band** on purpose. `<= 0.25 m` alone would admit the
0.04–0.2 m Urban Aerial Photos programme, whose crops would then carry a
`native_gsd_m` the manifest `package.py` writes from the registry contradicts.

**Overlapping surveys were the trap that costs cells, not requests.** Measured
over 300 sampled points, a point in New Zealand sits inside a median of 10 (max
21) modern collections' bboxes, and `crop_cells_covered` counts every box it is
handed. Returning them all refuses the cell `too_many_source_tiles`. `search`
therefore ranks the survivors — finest native GSD, then most recent flight,
then coarsest Topo50 grid, then slug for determinism — and lets a lower-ranked
survey contribute only over ground no better-ranked one already covers.
`test_two_overlapping_surveys_do_not_stack_tiles_over_one_cell` is the guard.

### Requirement 2 — parse the href, verify against the collection

`parse_collection_href` reads region, slug, years, GSD and CRS from the path
and is used **only** to decide which collections are worth one GET each. The
collection document settles everything, and the disagreements are recorded in
`last_walk_stats['href_disagreements']` rather than swallowed.

Measured over all 685 RGB collections at 1.0 m or finer:

| field | disagreements |
| --- | ---: |
| gsd (href vs `gsd`) | **0** of 685 |
| region (href vs `linz:region`) | **0** of 685 |
| slug (href vs `linz:slug`) | **0** of 685 |
| **years (href vs temporal interval)** | **57** of 685 |

Five of those 57 are inside the 15 collections this product selects, and they
are live in the run above:

```
"bay-of-plenty_2015-2017_0.25m": "href years (2015, 2017) vs collection interval 2016-2017",
"hawkes-bay_2023-2024_0.25m":    "href years (2023, 2024) vs collection interval 2023-2025",
"marlborough_2023_0.25m":        "href years (2023,)      vs collection interval 2023-2024",
"southland_2023_0.25m":          "href years (2023,)      vs collection interval 2023-2024",
"wellington_2024_0.25m":         "href years (2024,)      vs collection interval 2024-2025"
```

The file wins every time. `southland_2023_0.25m` flew into April 2024;
`hawkes-bay_2023-2024_0.25m` flew into February 2025. Had the §7.2 survey year
been taken from the slug, the crop's recorded flight window and its survey key
would have disagreed with the source's own metadata. The band is also
re-applied to the *authoritative* `gsd`, so a slug that understated its own GSD
could not smuggle a coarser survey past the gate.

---

## 5. How the §7.2 survey cap key is derived — requirement 4

The key is unchanged machinery:
`survey_id_for(product_id, admin_region, acquired_start)` =
`f"{product_id}:{admin_region}:{year}"`. What changed is that all three now
come from the collection, and each from the right field:

* **product** — `nz_imagery`, the plan's, untouched.
* **region** — the collection's own `linz:region`, carried onto the tile id as
  `<region>|<id>`, the convention `attribution.py` already documented for
  `StacPropertyRegion`. `ADMIN_DECODERS['nz_linz']` was
  `TileIdPatternRegion(^([a-z-]+?)_\d{4})` and is now that class.
* **year** — `acquired_start.year`, from the collection's temporal interval,
  which is the flight, not the slug.

**The region must not come from the survey name, and that is not a detail.**
`waimakariri_2024_0.25m` and `waimakariri_2025_0.25m` are *district* names;
both collections declare `linz:region: canterbury`. `REQUIRED_GRANULARITY`
asks for the region. Decoding the name would have split canterbury's cap
across three keys and let each of them fill 15% of the block.
`test_the_region_comes_from_the_collection_not_from_the_survey_name` pins it,
and the live run shows both waimakariri surveys resolving under
`NZ-canterbury`.

**A region flown in two years is two surveys**, live above:
`NZ-marlborough:2021` and `NZ-marlborough:2023`, `NZ-tasman:2022` and
`NZ-tasman:2024`, `NZ-bay-of-plenty:2011` and `NZ-bay-of-plenty:2016`.
`test_the_survey_cap_key_counts_a_region_flown_twice_as_two_surveys` asserts
it offline through the real `admin_region_for` and `survey_id_for`.

One honest consequence, stated rather than found later: `waimakariri_2025`
(Oct 2025) and `canterbury_2025` (Feb 2025) are two distinct surveys that
produce ONE key, `nz_imagery:NZ-canterbury:2025`. That is §7.2's definition
read literally — product × region × year — and it makes the cap bind harder,
never looser.

---

## 6. Date precision — the bonus, and the conclusion

**It is genuinely mixed, so precision is derived per collection and never
declared for the product. The blanket `range` is gone as a blanket, and it is
still the answer for most LINZ ground.**

Measured live 2026-08-03 over all 284 modern RGB collections at 1.0 m or finer
(the population the survey's "2-day window" observation came from):

| interval span (end − start) | collections |
| --- | ---: |
| ≤ 1 day | 58 |
| > 1 and ≤ 2 days | 3 |
| > 2 and ≤ 7 days | 16 |
| > 7 and ≤ 31 days | 44 |
| > 31 and ≤ 92 days | 68 |
| > 92 and ≤ 366 days | 62 |
| > 366 days | 33 |
| **of which: start and end on the SAME CALENDAR DAY** | **45** |

So the survey's finding is confirmed — a blanket `range` is pessimistic for
about a sixth of the modern catalogue — and it does not generalise: 163 of 284
span more than a month and 33 span more than a year. `interval_precision`
therefore returns `day` only when the collection's own interval opens and
closes on the same calendar day, and `range` otherwise.

Two guards, both of which cost precision rather than buy it:

1. **A window under two days is not a day.** Sixteen collections span ≤ 2
   days without opening and closing on one calendar date — 13 that span under
   24 hours but cross midnight, and 3 that span 1–2 days — and all sixteen
   stay `range`. `season_for` and the §8 quotas see a range, which is what a
   range is.
2. **A same-day interval its own href contradicts stays `range`.** Four
   collections declare a single instant while their slug says the survey ran
   across two years — `auckland_2010-2011_0.125m` claims one moment on
   2011-09-05, `waimakariri_2015-2016_0.075m`, `palmerston-north_2012-2013`,
   `whanganui_2015-2016`. That is a disagreement, and a date claim is never
   strengthened over one. 41 of the 45 survive this guard.

**Inside this product's 0.25 m gate the practical answer is: almost none.**
One of the 15 selected collections is day-precision — `nelson_2022_0.25m`,
flown 2022-12-28, 80 items — and the 300-cell draw returned
`date precision: {'range': 92}`, i.e. no day-precision crop at all. The
mechanism is right and tested; the ground it applies to at 0.25 m is 80 tiles.
It becomes material only if the band widens (concern 1): 41 of the 284 modern
collections qualify, 40,576 items, 37 of them urban.

Nothing was weakened to gain quota. Every crop in the live run still carries
`range`, exactly as before — the difference is that it now says so because its
own collection says so, not because the product declared it.

---

## 7. TDD evidence

Thirty tests written and committed red (`7ad60db`) before a line of
implementation existed:

```
ImportError while importing test module 'data/aerial/tests/test_discovery_linz_catalog.py'
E   ModuleNotFoundError: No module named 'data.aerial.drivers.discovery.linz_tile_grid'
ERROR data/aerial/tests/test_discovery_linz_catalog.py
!!!!!!! Interrupted: 1 error during collection !!!!!!!

FAILED test_linz_is_not_declared_unresolvable_and_its_cells_carry_hrefs
FAILED test_the_linz_plan_drives_the_catalogue_index_not_the_item_walk
FAILED test_linz_collections_are_selected_by_the_registrys_own_native_gsd_range
FAILED test_a_linz_cell_resolves_to_a_real_tiff_href_through_the_resolver
4 failed, 45 deselected in 1.45s
```

Then the implementation, and two reds it produced that changed the design:

* `AdminRegionUnresolvedError: no region unit for source 'nz_linz' tile
  'canterbury|waimakariri_2024_0.25m/BS24_5000_0703'` — which is what forced
  `ADMIN_DECODERS['nz_linz']` onto the collection's `linz:region` (§5).
* `assert rej["gsd_out_of_band"] == 2` → `3` — the 10 m satellite mosaic
  `north-island_20230220_10m` parses fine and is rejected on GSD, not as an
  unparseable href. The test was wrong and a deliberately malformed child
  (`./LICENSE`) was added so `href_unparsed` stays exercised.

| test | what it pins |
| --- | --- |
| `test_a_tile_id_decodes_to_the_bounds_its_own_cog_carries` ×3 | the decode against three live COGs' own bounds |
| `test_the_sheet_alphabet_skips_i_and_o` | the 24-letter alphabet; 26 shifts every sheet past H by 36 km |
| `test_every_tile_the_grid_enumerates_decodes_back_to_the_box_asked_for` | `tile_ids_in` is the exact inverse of `tile_bounds`, and misses nothing |
| `test_a_one_metre_box_inside_a_tile_enumerates_exactly_that_tile` | no over-enumeration |
| `test_a_tile_id_that_is_not_on_the_topo50_grid_is_refused` | four malformed ids raise rather than produce a plausible bbox |
| `test_the_index_digit_width_follows_the_scale` | 1:500 is 3 digits per axis, coarser scales 2 |
| `test_the_root_catalogue_is_read_once_and_no_item_document_is_ever_fetched` | requirement 1; an item GET is a test failure |
| `test_the_get_count_is_bounded_by_collections_not_by_items` | 80 further queries cost zero further requests |
| `test_the_walk_stats_account_for_every_child_link` | selected + rejected = 823; nothing vanishes |
| `test_the_href_names_region_years_gsd_and_crs` | the parse, incl. two-year and full-date slugs, and `None` for nonsense |
| `test_where_the_href_and_the_collection_disagree_the_file_wins_and_it_is_counted` | requirement 2, with the disagreement recorded |
| `test_a_collection_outside_the_gsd_band_is_dropped_with_a_counted_reason` | four rejection reasons counted separately |
| `test_a_collection_whose_tiles_cannot_fill_a_crop_cell_is_dropped_counted` | `tile_grid_too_fine` |
| `test_two_overlapping_surveys_do_not_stack_tiles_over_one_cell` | the finer survey wins the ground; nothing stacks |
| `test_a_tile_carries_its_collections_licensor_region_gsd_and_asset_href` | tile id, bbox, gsd, `.tiff` href, licensor |
| `test_the_survey_cap_key_counts_a_region_flown_twice_as_two_surveys` | requirement 4, through the real `survey_id_for` |
| `test_the_region_comes_from_the_collection_not_from_the_survey_name` | waimakariri is canterbury |
| `test_a_same_day_collection_carries_day_precision_and_a_season_long_one_does_not` | a 2-day window is not a day |
| `test_a_collection_flown_inside_one_day_is_allowed_to_say_so` | `day`, where the metadata supports it |
| `test_a_same_day_interval_that_its_own_href_contradicts_stays_conservative` | never strengthen a date over a disagreement |
| `test_a_collection_declaring_no_licensor_is_refused_not_attributed_to_the_host` | requirement 5, on the one compliance obligation |
| `test_ground_no_selected_collection_covers_returns_nothing_rather_than_guessing` | empty, not invented |
| `test_a_vintage_filters_on_the_collections_own_interval` | vintage against the file |
| `test_the_item_walk_is_still_available_for_the_probes_two_aoi_check` | the old path is default and untouched |
| `test_linz_is_not_declared_unresolvable_and_its_cells_carry_hrefs` | the declaration is gone |
| `test_the_linz_plan_drives_the_catalogue_index_not_the_item_walk` | `build_plans` actually wires it |
| `test_linz_collections_are_selected_by_the_registrys_own_native_gsd_range` | the gate is the registry's, not a second number |
| `test_a_linz_cell_resolves_to_a_real_tiff_href_through_the_resolver` | end to end through `driver_tile_resolver` |

---

## 8. Files changed

| file | change |
| --- | --- |
| `data/aerial/drivers/discovery/linz_tile_grid.py` | **new.** Topo50 decode and its inverse, verified against live COG bounds |
| `data/aerial/drivers/discovery/stac_static.py` | `catalog_index` mode: `CollectionHref`, `parse_collection_href`, `collection_interval`, `interval_precision`, `collection_item_ids`, `COLLECTION_REJECT_REASONS`, `_IndexedCollection`, `_href_candidates`, `_build_index`, `index`, `licensors_for`, `_rank`, `_search_index`, `_overlaps`, `_interval_matches` |
| `data/aerial/corpus/attribution.py` | `ADMIN_DECODERS['nz_linz']` → `StacPropertyRegion('linz:region')` |
| `data/aerial/probe/measure_nz_linz.py` | `COLLECTION_GSD_MIN_M`, `COLLECTION_CATEGORIES`, `MIN_TILE_SCALE` |
| `scripts/smoke_build.py` | `_nz_driver` builds the catalogue-index driver; `UNRESOLVABLE_INDEX_ROUTES` is now empty |
| `data/aerial/tests/test_discovery_linz_catalog.py` | **new**, 26 tests |
| `data/aerial/tests/test_smoke_build_national.py` | 4 tests |

`discover_pool.py` is unchanged. This task needed no change to the resolution
layer at all — Task 11 built it correctly and Task 12 proved it generalises;
LINZ needed a driver that could answer, which is what it now has.

---

## 9. Self-review

* **`UNRESOLVABLE_INDEX_ROUTES` is now empty, and was left in place rather
  than deleted.** It is the one place a route may be switched off and it is
  guarded by a test requiring every key to name a real product and carry a
  measurement. An empty table is a statement — every release-ready route can
  now answer for its own ground — and it stays cheap to use if one stops.
* **The item walk is untouched and still the default.** `catalog_index=False`
  is bit-for-bit the old behaviour, which is why the 1,531-test suite is
  unchanged beneath this. The probe harness deliberately keeps walking: it
  reads real item documents for two named surveys, which is the check that
  would catch the catalogue *lying* about what its items contain.
* **The overlap rule is conservative across scales and exact within one.** Two
  same-scale surveys tile identically, so the better-ranked one's tiles
  exclude the other's exactly. Across scales a partial overlap costs the
  lower-ranked tile entirely. That can leave a sliver of ground unclaimed at a
  scale boundary — it costs a candidate, never a stacked cell, and no crop in
  the 300-cell run needed more than 6 tiles.
* **`licensors_for` is a linear scan over 15 collections.** Correct and
  trivial at this size; it would want a dict if the band widened to 85.
* **Determinism** rests on `tile_ids_in` returning a sorted enumeration and on
  `_rank` ending in the slug. It does not rest on the catalogue listing its
  children in a stable order — the rank is total and computed from values, not
  from position.
* **A dropped collection never reaches the ledger as a dropped CELL.** The two
  are separate counters on purpose: `last_walk_stats['rejected']` says why a
  survey is not in the index, and `ProductResolution.dropped_by_reason` says
  why a cell found nothing. Collapsing them would report a gate decision as a
  survey gap.
* **The catalogue index is built lazily, on first query.** A national run that
  never draws an NZ cell pays nothing; one that draws a single cell pays all
  26 GETs. That is the right side to err on — the alternative is paying per
  bucket, which is the bug this task fixes.

---

## 10. Concerns

1. **The 0.25 m gate is the binding constraint on LINZ's coverage, and
   widening it is a registry change, not a discovery change.** 208 of 300
   cells were dropped `no_covering_item` because LINZ has not flown that
   ground at 0.25 m. Measured: the full **rural 0.25–1.0 m band** is 85
   collections over **16 regions** and 117,508 items, against 15 collections
   over 10 regions and 24,990 items today — **2.7× the bbox-union ground**.
   Two things must move together to take it: `registry.yaml`'s
   `nz_imagery.native_gsd_m` from `{0.25, 0.25}` to `{0.25, 1.0}` (the
   licence's own attribution condition already reasons about "the 436
   declaring a gsd in [0.25, 1.0] m", and design §4 withdrew the 0.25 m
   floor), and `delivered_gsd_m`, which is a fixed 0.25 on the route and would
   be a 4× upsample from a 1.0 m survey. Deliberately not smuggled in here.
2. **`no_covering_item` at 69% is honest but blunt.** It does not distinguish
   "no survey covers this ground at 0.25 m" from "a survey covers it but its
   `capture-area.geojson` excludes it". LINZ publishes that exact footprint
   per collection as a metadata asset, and reading it would turn a bbox
   over-select into a real footprint at one extra GET per collection. Not
   done: it is a second geometry source and it needs its own measurement.
3. **The index is per driver instance, and `driver_tile_resolver` builds one
   per product per run.** Correct for a run. A process that built the driver
   twice would pay 26 GETs twice; nothing does today.
4. **The Topo50 decode assumes sheet columns are two digits.** True across the
   whole live catalogue (`sheet_name` returns `None` past 99, and the
   round-trip over 284 collections is clean), but it is an assumption about NZ
   sheet numbering rather than a proof.
5. **`interval_precision` trusts a same-day interval.** For the 41 collections
   that pass both guards, every item in the collection is claimed to have been
   flown that day. That is exactly as strong as the collection's own claim —
   the item documents repeat the collection interval verbatim, measured — but
   it is a claim about a whole survey from one field. It affects 80 items
   inside today's gate and would affect 40,576 if the band widened.
6. **The live check ran with the gitignored boundary layers symlinked in from
   the main checkout.** They were removed before the full-suite run and before
   every commit; `git status` is clean and the main checkout was not written
   to. Task 12's caveat applies and was respected: `test_corpus_boundaries`
   gates three tests on `_layers_present()` at COLLECTION time, so a suite run
   started with those symlinks in place would not be comparable to the
   baseline. The **1558 passed, 3 skipped** figure is from a run with them
   gone.
