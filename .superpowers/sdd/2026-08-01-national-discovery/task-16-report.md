# Task 16 — stop querying the STAC catalogues per cell

**Status: DONE.** `--national --stop-after fetch --limit 50000` **ran to
completion in 84.5 minutes**, inside the bound. Its discovery stage took 67
minutes and produced **74,439 pool entries, 74,439 of them fetchable — 100%**.
(Its fetch stage then shed 74,269 crops when all eight provider hosts tripped
their circuit breakers on proxy timeouts — a transport problem downstream of
this task, reported in full in §7 and concern 12, not smoothed over.) The catalogue requests it costs went from **~18,269 to 137**, and the
137 are entirely the two routes deliberately left querying live. The three
item indexes that replaced them cost **1,614 requests, once**, so the first
run paid for them an order of magnitude over.

Full suite **1667 passed** (baseline 1595 + 72 new), nothing weakened, skipped
or deleted.

Two things were found on the way that are worth as much as the caching:
`stac_item_to_tile` was building a fresh PROJ pipeline per item — 63 minutes
of CPU on NAIP's 340,712 items, now 8.5 s and bit-identical (§4) — and a
refresh against an endpoint answering with an empty page would have destroyed
the working index it was refreshing (§8, red 4).

---

## 1. Which routes changed, which did not, and the measurement behind each

Measured first. `driver_tile_resolver` issues one query per 20 km bucket per
draw round, so a route's per-run query bill is bounded by *its own ground*, not
by the pool. Counted with every driver replaced by an instant fake, so the
draw proceeds exactly as it would against a perfect catalogue and the number is
the round trips a real run would pay (`--limit 2000`, seed 7, no refinement):

```
queries 897 over 4 products
  us_naip/naip_pc                554   (62%)
  de_niedersachsen/dop20         131
  nz_linz/nz_imagery             131
  ch_swisstopo/swissimage_dop10   81
  si_dof/dof050                    0
```

At 2,000 crops NAIP already carries 62% of the bill, and the gap widens with
scale because it is the only product whose ground is a continent: CONUS is
~20,000 buckets of 20 km against Switzerland's ~103 and Slovenia's ~50, so the
small footprints saturate after one round and NAIP does not. Task 12 predicted
~29,750 NAIP queries at 50,000 crops and Task 14 measured the consequence — a
`--limit 50000` run still inside `driver_tile_resolver` at 57 minutes, at ~1.1 s
per query with one open socket, killed.

| route | driver | per-run queries | requests per query (measured) | index cost, once | decision |
|---|---|---:|---:|---|---|
| `us_naip/naip_pc` | STAC `/search` | **~29,750** | 1.0 | 340,712 items, 341 requests, 321 s | **INDEXED** |
| `de_niedersachsen/dop20` | STAC `/items` | ~500 | **8.2** | 93,513 items, 94 requests, 159 s | **INDEXED** |
| `ch_swisstopo/swissimage_dop10` | STAC `/items` | ~450 | **9.6** | 117,860 items, 1,179 requests, 401 s | **INDEXED** |
| `si_dof/dof050` | WFS | ≤ ~200, **0 observed** | 1.0 | ~12 requests (not built) | left alone |
| `nz_linz/nz_imagery` | static catalogue | 242 queries = **26 GETs** | ~0.1 | already an index (Task 15) | left alone |
| `it_fvg`, `es_pnoa`, `nl_pdok` | rendered WMS/WMTS | **0** | — | — | left alone |

**The three rendered routes were never in scope and it is worth saying why.**
A WMS/WMTS route builds its request from the bbox alone; `SourcePlan.discovery`
is `None` for all three and `driver_tile_resolver` is never called for them.
There is no index to cache because there is no index.

**LINZ is already the same cure, applied one task earlier.** Task 15 replaced a
2,105-item walk with one `catalog.json` GET plus one per candidate collection:
26 requests index 24,990 items for a whole national run, built in memory on
first query. Adding a second, on-disk copy would add a staleness surface to a
route that currently has none, for no requests saved.

**Slovenia is the honest borderline case.** ~20,270 km² is ~50 buckets a pass,
at most ~200 queries a run, and it issued **zero** at `--limit 2000` because
the si_neighbours block filled from Switzerland and Italy first. Its WFS index
*is* cheap to harvest — `SI.GURS.DTS:PS_LIST5` answers `count=300`, so all
3,305 sheets are ~12 requests — but it needs a third harvest path on the one
driver class neither indexed route exercises, to remove under 0.7% of the
national bill. Left for when the number justifies it, and recorded in
`NOT_INDEXED` so it cannot be forgotten: a test requires every route with a
discovery driver to appear in exactly one of the two tables.

**swisstopo's index looks expensive until you count what a "query" costs
there.** `data.geo.admin.ch` caps every page at 100 items whatever `limit`
asks for, so 117,860 items cost 1,179 requests to harvest — apparently more
than the ~450 queries per run it removes. It is not: `StacItemsDiscovery`
follows `rel: next` until it has `limit` items, so **one bucket is not one
request**. Measured on 34 real Swiss buckets in §9, those 34 queries cost
**326 requests**, i.e. ~9.6 each; ~450 queries a run is therefore ~4,300
requests a run against 1,179 once. Niedersachsen is the same shape at ~8.2
requests per query. That is a fact this task discovered rather than assumed,
and it is why `http_requests` is now reported beside `queries` — for the two
paged routes, `queries` understates the endpoint's view by an order of
magnitude.

---

## 2. What was built

### `data/aerial/drivers/discovery/item_index.py`

The read side. `LocalItemIndex.search(aoi, vintage=, limit=)` has the same
signature as `StacDiscovery.search`, so `driver_tile_resolver` does not know
which one it is holding.

Three decisions carry the correctness:

**The cache holds mapped `SourceTile`s, not raw item documents.** They are
produced by the product's own driver through the same `stac_item_to_tile` call
its live `search` makes. Two mapping paths that could disagree would ship a
corpus that depends on which one drew it;
`test_a_harvested_tile_is_the_same_object_the_live_search_returns` is the
guard.

**Both bboxes are kept.** `SourceTile.bbox` in the item's own `tile_crs`, which
is what `match_cells_to_tiles` does coverage arithmetic in, and the item's own
spec-mandated WGS84 bbox, which is the frame a STAC service intersects a bbox
query against. Answering in the projected frame instead would return the
*envelope* of each reprojected query — slightly more tiles than the service
would, and a `no_covering_item` turned into a `tile_crs_mismatch` on every
UTM-zone boundary.

**`limit` is obeyed.** `driver_tile_resolver` reads an answer of exactly
`limit` items as truncated and drops those cells `index_truncated` rather than
reporting a survey gap. An index that ignored the cap would silently change
that judgement for every dense bucket.

Loading is **lazy** — the lock is verified at open, the 340,712 items are
parsed on the first query — so a run that draws no US cell pays nothing, the
same rule Task 15 gave LINZ.

### `scripts/fetch_item_indexes.py`

The fetch side, in the shape `fetch_strata_layers.py` and
`fetch_worldcover_tiles.py` already established: `--plan`, `--check`,
resumable, a `SOURCES.lock.json` that git tracks while the data is gitignored.

Two additions those two do not need:

* `--verify-live [--samples N]`, which compares the cache's **answer** against
  the live catalogue's on N sampled buckets. A timestamp cannot tell you
  whether a survey was republished; two answers can.
* an empty harvest is **refused**, not written. An empty index is
  indistinguishable at query time from a country with no imagery: every cell
  would drop `no_covering_item`.

### The resolver

`driver_tile_resolver` gained `index_root`, `now` and `allow_stale_index`. A
product with a usable cached index is served from it and its live driver is
never built. A product with none queries live exactly as before. The report
gained `http_requests` — per product and in total — because `queries` alone
cannot tell the two apart.

---

## 3. Staleness — the policy, stated

A cached index is a snapshot of a live catalogue. The choice is explicit in
three places and it **fails closed**.

**Age is the enforced control.** The lock records `fetched_at` and
`max_age_days` (default 30). Past that, `open_index` raises `ItemIndexStale`
and the cells drop under `index_stale` — counted, named, with the refresh
command in the note. `max_age_days` lives in the **lock**, not in the reader,
so retuning the default in code cannot silently revalidate a snapshot fetched
under the old one.

The refusal declines **both** alternatives on purpose:

* it does not answer from the old snapshot, which would resolve cells to hrefs
  a catalogue may already have withdrawn — the exact failure requirement 3
  names;
* it does not quietly fail over to per-bucket querying, which is correct and
  takes hours — the run this task exists to make finish.

`--allow-stale-index` is the explicit override, and
`tile_resolve.allow_stale_index` plus each product's `index.stale` flag record
that it was used.

**Absence and staleness are deliberately different.** A product with *no*
cached index queries live — a fresh checkout, and every AOI-path run in the
suite, still works. A product whose cache has *expired* is a thing that was
set up and has rotted, and it is loud.

**Drift is checked by comparing answers, not timestamps.**
`fetch_item_indexes.py --verify-live --samples N` draws N deterministic
buckets from the index's own extent, asks both, and names every tile id the
two disagree about. That tests the property the pipeline actually depends on.
`--check` is the offline gate: bytes, sha256, vintage and age, exit 1 on any
of them.

### The policy, run

On a COPY of the real Niedersachsen index with its lock aged 61 days, over 12
cells drawn from Germany's own footprint. Verbatim:

```
=== scripts/fetch_item_indexes.py --check, on the aged copy ===
exit 1
de_niedersachsen/dop20 index is stale: 61 days old, trusted for 30

=== the resolver, on real German ground ===
  allow_stale_index=False: resolved=0/12 dropped={'index_stale': 12} queries=0 HTTP=0
      index=None  refused={'de_niedersachsen/dop20': 'index_stale'}
      note: de_niedersachsen/dop20 item index is 61 days old and the lock trusts it
            for 30; a catalogue republishes, so its hrefs may already be withdrawn.
            Re-run scripts/fetch_item_indexes.py
  allow_stale_index=True:  resolved=4/12 dropped={'too_many_source_tiles': 8} queries=11 HTTP=0
      index={'source': 'cache', 'items': 93513, 'fetched_at': '2026-06-03T10:41:05Z',
             'age_days': 61.0, 'stale': True}  refused={}
```

Read the `queries=0` on the refusing line: it is not that the index answered
badly, it is that **no bucket was asked at all** — and no live query was
issued either. And read `'stale': True` on the override: a run that used an
old snapshot says so in its own report, per product, with the age.

**Two further refusals, kept separate from staleness.** `index_corrupt` when
the file does not match its lock — the shape of an interrupted transfer, which
would otherwise answer with a fraction of a country — and
`index_vintage_mismatch` when the plan asks for a wider date range than the
snapshot was fetched for. Collapsing either into `index_stale`, or into
`no_covering_item`, would report a broken cache as a survey gap. That is the
seventh silent-starvation bug, and it is not being added.

---

## 4. The find that was not in the brief: 63 minutes of PROJ

The first real harvest sat at **100% of one core and 24 KB/s of network** for
ten minutes, having written about a hundred of NAIP's 340,712 items. It was
neither the endpoint nor the proxy.

`stac_item_to_tile` reprojects every item's WGS84 bbox into its own CRS through
`rasterio.warp.transform_bounds`, which builds a fresh PROJ pipeline on every
call. Measured on this host:

```
rasterio, CRS strings   10.99 ms per NAIP item
rasterio, CRS objects   10.96 ms      (the obvious fix does not help)
pyproj, memoised         0.019 ms     577x
```

340,712 items × 10.99 ms is **63 minutes of pure CPU**. Memoised, the same
mapping takes **8.5 s** — 440× — and the harvest becomes network-bound as it
should be.

The property that had to be proved is not speed. This bbox **is** a tile's
identity: `identity.geo_identity` snaps it by the metre and parent §10's
cross-provider dedup key is built from it, so a value differing in the last
place would change which crops are called the same ground. pyproj's
`transform_bounds` densifies each edge with the same 21 points rasterio's does,
and the two agree **bit for bit**;
`test_the_memoised_transform_is_bit_identical_to_rasterios` pins that over five
CRSs — one per product in the corpus — against `rasterio.warp.transform_bounds`
itself rather than against a recorded constant.

This is on the live `search` path too, so every route that maps a STAC item now
pays less than it did.

---

## 5. The indexes: what they cost, and what they cost to use

Fetched live 2026-08-03 through this site's proxy, in one resumable run:

| product | items | HTTP requests | bytes (gz) | seconds |
|---|---:|---:|---:|---:|
| `ch_swisstopo/swissimage_dop10` | 117,860 | 1,179 | 6,935,700 | 400.6 |
| `de_niedersachsen/dop20` | 93,513 | 94 | 5,638,042 | 159.0 |
| `us_naip/naip_pc` | 340,712 | 341 | 22,102,879 | 320.7 |
| **total** | **552,085** | **1,614** | **34.7 MB** | **881** |

34.7 MB against the WorldCover mirror's 11.6 GB. A record compresses to ~60
bytes because gzip is very good at a column of near-identical hrefs.

`--check` re-verifies all three offline (bytes, sha256, vintage, age) in about
a second. `--verify-live --samples 8 --seed 3` compared 24 sampled buckets
against the live catalogues: **0 disagreements**.

What it costs to USE, measured on this host:

| product | verify + open | parse | peak RSS | per query |
|---|---:|---:|---:|---:|
| `ch_swisstopo` | 0.01 s | 2.3 s | +160 MB | 8.23 ms (529 tiles/query) |
| `de_niedersachsen` | 0.09 s | 1.7 s | — | 4.93 ms (328 tiles/query) |
| `us_naip` | 0.09 s | 6.8 s | +281 MB | **0.13 ms** (8.7 tiles/query) |

Peak RSS with all three loaded is 469 MB. Parsing is lazy — a run that draws
no cell on a product never pays for it.

---

## 6. Query counts, before and after

**A "query" is not a request, and that turns out to matter.**
`driver_tile_resolver` counts one query per 20 km bucket. For
`StacDiscovery` (NAIP) one query is one POST. For `StacItemsDiscovery` (CH,
DE) one query FOLLOWS `rel: next` until it has `limit` items — up to 1,000 —
so one bucket over dense ground is eight to ten requests. Both are in the
report now, side by side, because only the second is a number the endpoint
sees.

Measured on real ground, 40 cells drawn from each product's own national
footprint (seed 16), same cells, same resolver, only the answering path
differing:

| product | queries | **HTTP before** | **HTTP after** | seconds before | after |
|---|---:|---:|---:|---:|---:|
| `us_naip/naip_pc` | 40 | 40 | **0** | 5.6 | 7.3 |
| `de_niedersachsen/dop20` | 34 | **278** | **0** | 68.9 | 2.6 |
| `ch_swisstopo/swissimage_dop10` | 34 | **326** | **0** | 143.8 | 3.2 |

Every one of those AFTER wall clocks includes the whole index parse; a second
run of the same cells costs milliseconds.

The 50,000-crop numbers are in §7.

---

## 7. The deliverable: `--national --stop-after fetch --limit 50000`

```
python scripts/smoke_build.py --national --stop-after fetch --limit 50000 --out <dir>
```

**Discovery completed.** Started 12:23:29, the pool was written at 13:30:41 —
**4,020.6 s, 67 minutes**, on a host that was also running two full test
suites for part of it. This is the first time this pipeline has produced a
complete pilot-scale pool.

```
  pool 74439 entries, 74439 fetchable, 17 unit(s) short
  resolve ch_swisstopo/swissimage_dop10    8386/11887   dropped {'index_truncated': 50, 'no_covering_item': 139, 'too_many_source_tiles': 3312}
  resolve de_niedersachsen/dop20           3365/14690   dropped {'index_truncated': 96, 'no_covering_item': 12, 'too_many_source_tiles': 11217}
  resolve nz_linz/nz_imagery               5347/17961   dropped {'no_covering_item': 12614}
  resolve si_dof/dof050                    2349/2356    dropped {'no_covering_item': 7}
  resolve us_naip/naip_pc                  41027/41762  dropped {'no_covering_item': 531, 'tile_crs_mismatch': 24, 'too_many_source_tiles': 180}
```

**74,439 of 74,439 pool entries are fetchable — 100%.** Task 8 measured 28.1%
on this same question and Task 11 took it to "100% on resolvable routes"; this
is the whole national pool at pilot scale with nothing left unresolvable.

### Query counts, before and after

```
tile_resolve: queries 15844   buckets 15844   cells 88656   resolved 60474
              HTTP REQUESTS 137
              cached_indexes ['ch_swisstopo/...', 'de_niedersachsen/dop20', 'us_naip/naip_pc']
              refused_indexes {}          allow_stale_index False
```

| product | queries | index | **HTTP before** | **HTTP after** |
|---|---:|---|---:|---:|
| `us_naip/naip_pc` | 12,028 | cache | 12,028 | **0** |
| `de_niedersachsen/dop20` | 371 | cache | ~3,042 (8.2/query) | **0** |
| `ch_swisstopo/swissimage_dop10` | 319 | cache | ~3,062 (9.6/query) | **0** |
| `nz_linz/nz_imagery` | 3,015 | live | 26 | 26 |
| `si_dof/dof050` | 111 | live | 111 | 111 |
| **total** | **15,844** | | **~18,269** | **137** |

**~18,269 catalogue requests before, 137 after — a 133x reduction, and the
137 are entirely the two routes deliberately left live.** The three indexes
cost **1,614 requests once**, so the very first indexed run already paid for
itself an order of magnitude over.

At the ~1.1 s per query Task 14 measured mid-national-run, NAIP's 12,028
queries alone are **3.7 hours**; at the 0.14 s the Planetary Computer was
answering in today, 28 minutes. Niedersachsen's and swisstopo's 690 queries
measured 2.0 s and 4.2 s each in §9 — another 35 minutes between them. The
cached run spent, for all three, the time in the table in §5: three index
parses totalling 10.8 s and 12,718 local searches.

**Task 12's prediction of ~29,750 NAIP queries at 50,000 crops was high by
2.5x; the measured figure is 12,028.** The direction was right and the
conclusion was right, and the number should be corrected rather than repeated.

### WorldCover, one stage over — the check Task 14 asked for

```
reads 195240   labelled 191692   undecided 2247   spanning 1297   absent 4
failed 0       timeouts 0        abandoned 0      workers 16
tiles: local 193939, remote 0, missing_tiles {}
```

**Zero remote reads, zero timeouts, zero abandoned.** Task 14's run reported
164 remote reads, 4 timeouts and 24,834 cells shed because the mirror was
moved out from under it; with the mirror in place and the resolver no longer
holding the pass open, the refiner labels 191,692 cells without a socket. That
is what its report said would happen and it is now the observed thing.

### Realised family mix

`sum(blocks[].final) - sum(shortfalls)` per unit, the reconciliation Task 14
defined:

| unit | target | realised | share | design share |
|---|---:|---:|---:|---:|
| built | 30,600 | 20,712 | 31.7% | 36% |
| agriculture | 18,700 | 18,092 | **27.7%** | 22% |
| forest | 15,300 | 14,773 | **22.6%** | 18% |
| rural_village | 12,750 | 6,865 | 10.5% | 15% |
| water | 4,250 | 3,440 | 5.3% | 5% |
| mountain | 3,400 | 1,422 | 2.2% | 4% |
| TOTAL | 85,000 | 65,304 | | |

Per product, from `per_source_pool`:

```
us_naip 38,481   es_pnoa 12,600   ch_swisstopo 6,199   nz_linz 5,034
nl_pdok 4,188    de_niedersachsen 3,166   it_fvg 2,511   si_dof 2,260
```

All eight release-ready products are in the pool, including `si_dof`, which
drew nothing at all at `--limit 2000` and here resolves **2,349 of 2,356**
cells (99.7%) — the highest rate of any route, and the direct answer to §1's
question about whether leaving it live was safe.

Agriculture and forest come in **above** design share; the three units that
were empty before Task 14 all fill. `rural_village` and `mountain` land short
and the reason is in `shortfalls`, which attributes them by block:
`si_neighbours/rural_village` 1,612, `southern/rural_village` 1,846,
`eu_rest/rural_village` 2,427, and mountain 983 + 405 + 320 + 270. Those are
ground and cap effects, not resolution: no unit's shortfall traces to a cell
that could not be resolved, because 100% of the pool is fetchable.

### The fetch half — the command completed, and it did not fetch 74,439 crops

**The whole command ran to completion in 84.5 minutes** (discovery 4,026.5 s +
ingest 1,045.9 s), inside the bound, and exited on its own:

```
  pool 74439 -> written 117, rejected 74322, skipped 0
  stopped after fetch; resume with --resume-fetched --out <dir>
```

**117 crops written and 74,322 rejected** — and the reason is neither
discovery nor the pool:

```
fetch_rejections   {"host_circuit_open": 74269, "fetch_timeout": 34,
                    "resolve_timeout": 17, "valid_fraction_below_minimum": 2}
fetch_breaker_trips {8 hosts, every one "consecutive_timeouts"}
fetch_host_timeouts {data.geo.admin.ch: 8, dop20-rgb...: 8, naipeuwest...: 8,
                     nz-imagery...: 8, irdat-ortofoto...: 5, ipi.eprostor: 4,
                     service.pdok.nl: 4, www.ign.es: 4}
```

**All eight hosts tripped their circuit breakers on consecutive timeouts,
within a few minutes of each other.** Eight independent providers on four
continents do not fail simultaneously; the site proxy saturated under 16
workers pulling from all of them at once. What the run then did is exactly
what the liveness work of Tasks 13-14 built it to do: it shed the remaining
74,269 crops under a **named** reason, listed every host and its timeout
count, wrote both reports, told the operator how to resume, and exited — at
zero real crops lost, since `--resume-fetched` re-offers them.

So the honest state of the deliverable:

* **Discovery — the thing Task 16 exists to fix — completes, in 67 minutes,
  and produces a 74,439-entry pool that is 100% fetchable.** That is the first
  time this pipeline has done it.
* **Fetching those 74,439 crops is the next bottleneck and it is a transport
  problem, not a discovery one.** It is the same proxy this workstream has
  been working around since Task 13, and it is now the only thing between this
  pool and a pilot-scale corpus on disk.

`main()` flushes `smoke_report.json` between the two stages, so the discovery
numbers above were on disk before the fetch began and would have survived a
kill at the bound.

---

## 8. TDD evidence

**Full suite: 1667 passed, 393.9 s.** Baseline 1595 + 72 new; nothing
weakened, skipped or deleted, and the suite has no skips at all.

Sixty-seven tests written and committed **red** in `fb889ff`, before a line of
implementation existed; five more were added afterwards, each for a specific
red or a specific bug found while building (below).

```
ImportError while importing test module 'data/aerial/tests/test_discovery_item_index.py'
E   ImportError: cannot import name 'item_index' from 'data.aerial.drivers.discovery'
ERROR data/aerial/tests/test_discovery_item_index.py
ERROR data/aerial/tests/test_fetch_item_indexes.py
ERROR data/aerial/tests/test_smoke_build_item_index.py
!!!!!!!!!!!!!!!!!!! Interrupted: 3 errors during collection !!!!!!!!!!!!!!!!!!!!
3 errors in 0.74s
```

Baseline verified by collection count, not by assertion:

```
$ python -m pytest data/aerial -q --collect-only | tail -1
1662 tests collected

$ python -m pytest data/aerial -q --collect-only \
      --ignore=data/aerial/tests/test_discovery_item_index.py \
      --ignore=data/aerial/tests/test_fetch_item_indexes.py \
      --ignore=data/aerial/tests/test_smoke_build_item_index.py | tail -1
1595 tests collected
```

1662 was the count at the time of that check; the final count is 1667, and the
number that matters is the one on the right: removing the three new files
leaves exactly the 1,595 the brief names.

**Four reds that changed the design or found a bug**, all after the
implementation existed:

1. `assert stats["resolved"] == 200` → `199`. Two hundred buckets spread over
   ONE axis run 8,000 km east and leave EPSG:2193's valid domain, where
   `transform_bounds` stops returning a usable box. The test was wrong about
   NZTM, not the index; it now spreads over both axes and says so.
2. The first real harvest, which is what found the **63 minutes of PROJ** in
   §4. Not a test failure — a measurement that turned into
   `test_the_memoised_transform_is_bit_identical_to_rasterios`.
3. `TypeError: 'NoneType' object is not iterable` from
   `LocalItemIndex.search`, raised while formatting the refusal for a dated
   index asked for `vintage=None`. The refusal was right and its message
   crashed;
   `test_asking_a_dated_index_for_EVERY_year_is_refused_in_words` pins it.
4. Reading the write path back: `write_index` promoted its `.part` before
   anyone looked at the item count, and `build_indexes` then unlinked the
   result on an empty harvest — so a refresh against an endpoint answering
   with an empty page would have **destroyed the working index** on its way to
   reporting the failure.
   `test_an_empty_refresh_does_not_destroy_the_index_it_was_refreshing` is the
   red that found it.

What the seventy-two tests pin, by theme:

| theme | examples |
|---|---|
| the answer is the same answer | `..._is_the_same_object_the_live_search_returns`, `..._whose_wgs84_bbox_intersects_the_aoi`, `..._only_TOUCHES_the_aoi_edge_is_returned`, `..._capped_at_limit_so_truncation_reads_the_same`, `..._in_another_crs_are_returned_not_filtered` |
| the cost is zero | `..._makes_no_http_request_however_many_are_asked` (500 searches, fake session raises), `..._costs_no_http_requests_however_many_buckets`, `test_every_discovery_driver_the_harness_builds_counts_its_own_requests` |
| the age is enforced | `..._past_its_max_age_refuses_to_open`, `test_max_age_is_a_property_of_the_LOCK_not_of_the_reader`, `..._drops_its_cells_with_a_counted_reason`, `..._does_not_silently_fall_back_to_querying_live`, `..._is_used_when_the_operator_asks_for_it` |
| nothing is silently dropped | `test_every_route_with_an_index_is_either_cached_or_deliberately_not`, `..._carries_the_measurement_that_justifies_it`, `..._left_alone_says_in_numbers_why`, `..._harvests_nothing_is_refused_rather_than_written` |
| it is resumable and verifiable | `..._skips_an_index_that_is_present_and_verified`, `..._truncated_index_is_refetched_rather_than_made_permanent`, `test_check_names_*` (missing / stale / drifted / wrong vintage) |
| the vintage cannot lie | `..._built_for_exactly_the_vintage_the_harness_asks_for`, `..._the_snapshot_does_not_cover_is_refused_not_answered`, `..._for_EVERY_year_is_refused_in_words` |
| the bbox is bit-identical | `test_the_memoised_transform_is_bit_identical_to_rasterios` (five CRSs, against rasterio itself) |

---

## 9. The load-bearing proof — break the cache, the route says so

Same ground, same 40 cells per product, same resolver; only the way a bucket
question is answered differs. Verbatim:

```
=== us_naip/naip_pc  crs=EPSG:26915  40 cells from its own national footprint (seed 16) ===
  AFTER  cached index        resolved=40/40  dropped={}  queries=40  REAL HTTP=0    7.3s
  BEFORE live catalogue      resolved=40/40  dropped={}  queries=40  REAL HTTP=40   5.6s
  SAME ANSWER on 40/40 cells
  BROKEN truncated index     resolved=0/40   dropped={'index_corrupt': 40}  queries=0  REAL HTTP=0  0.0s

=== de_niedersachsen/dop20  crs=EPSG:25832 ===
  AFTER  cached index        resolved=13/40  dropped={'too_many_source_tiles': 27}  queries=34  REAL HTTP=0    2.6s
  BEFORE live catalogue      resolved=13/40  dropped={'too_many_source_tiles': 27}  queries=34  REAL HTTP=278  68.9s
  SAME ANSWER on 40/40 cells
  BROKEN truncated index     resolved=0/40   dropped={'index_corrupt': 40}  queries=0  REAL HTTP=0  0.0s

=== ch_swisstopo/swissimage_dop10  crs=EPSG:2056 ===
  AFTER  cached index        resolved=28/40  dropped={'no_covering_item': 1, 'too_many_source_tiles': 11}  queries=34  REAL HTTP=0    3.2s
  BEFORE live catalogue      resolved=28/40  dropped={'no_covering_item': 1, 'too_many_source_tiles': 11}  queries=34  REAL HTTP=326  143.8s
  SAME ANSWER on 40/40 cells
  BROKEN truncated index     resolved=0/40   dropped={'index_corrupt': 40}  queries=0  REAL HTTP=0  0.0s
```

Read it in three parts.

**The answers are identical, cell for cell, on all three products** — not the
same count, the same tiles: 120 of 120 cells got the same tuple of tile ids
from the cache as from the live catalogue, including the ones that resolved to
nothing and *why* they resolved to nothing. `too_many_source_tiles` and
`no_covering_item` come back in the same numbers, which is the check that
matters: a cache that returned slightly more or slightly fewer tiles per
bucket would move exactly those two counts and would still look healthy.

**The cost does not survive the comparison.** Zero requests against 40, 278
and 326 — and the two paged routes are the interesting ones, because their
"34 queries" were never 34 requests. Wall clock 45× on swisstopo and 26× on
Niedersachsen, *including* the full index parse in the cached figure.

**Breaking the cache produces a named refusal, not a survey gap.** A truncated
index — the normal shape of an interrupted transfer — takes every product to
0 of 40 under `index_corrupt`, with **zero queries issued**: the index does
not open, so it never answers half a country. It is not `no_covering_item`,
which would have read as ground nobody flew, and it is not a fallback to live
querying, which would have hidden the broken cache behind an hours-long run.

The offline half reaches no network:
`test_a_search_makes_no_http_request_however_many_are_asked` replaces the
pooled session with one that raises, then issues 500 searches.

---

## 9a. Operational note for the merge

The three indexes are gitignored (34.7 MB), so merging brings the lockfile and
not the data. They currently sit in this worktree at
`data/aerial/corpus/item_index/`. Either move them into the main checkout or
re-fetch — the re-fetch is 1,614 requests and **881 s**, and it is verifiable
against the lockfile that IS merged:

```
python scripts/fetch_item_indexes.py          # ~15 min, resumable, skips what verifies
python scripts/fetch_item_indexes.py --check  # offline: bytes, sha256, vintage, age
```

Task 14's lesson applies and was respected here: **do not move them while a
run is reading them.** The gitignored strata rasters, WorldCover tiles and
boundary layers were symlinked in from the main checkout for the live work and
**removed before the final suite run and before every commit**; the main
checkout was never written to. `git status` is clean apart from this report,
and the 1667/1595 collection counts are identical with the symlinks present
and absent, so the suite figure does not depend on them.

**The indexes expire on 2026-09-02** (30 days from `fetched_at`). After that a
national run drops every cell on those three products under `index_stale`,
loudly, and one command fixes it. That is the design, not an oversight.

## 10. Self-review

* **The item walk and the live drivers are untouched and still the default
  when no cache exists.** `driver_tile_resolver(drivers=...)` also switches
  the cache lookup off entirely, so a unit test's fake catalogue can never be
  shadowed by whatever happens to be on this host's disk. That is why the
  1,595-test baseline is unchanged underneath.
* **The three refusals are three, not one.** `index_stale` (the snapshot
  expired), `index_corrupt` (the file does not match its lock) and
  `index_vintage_mismatch` (the plan asks wider than the fetch) are separate
  entries in `RESOLUTION_DROP_REASONS` with separate counters. Folding any of
  them into `no_covering_item` would report a broken cache as a survey gap;
  folding them into each other would send an operator to the wrong fix.
* **`NOT_INDEXED` is a table, not a comment.** The same discipline
  `UNRESOLVABLE_INDEX_ROUTES` is held to: a test requires every product with a
  discovery driver to appear in exactly one of the two tables, and every entry
  in either to name a number. A route nobody measured cannot sit there quietly
  paying per bucket.
* **Requests are counted at the driver, including on the routes that were left
  alone.** `StacStaticDiscovery` and `WfsFeatureDiscovery` did not carry the
  counter and would have reported zero, which would have made this task's
  central claim look better than it is *and* unfalsifiable. LINZ's counter
  sits inside `_fetch_json` so its document memo cannot make a request
  invisible.
* **The lock records what the fetch cost, not only what it produced.**
  `http_requests` and `seconds` per index, which is what makes "swisstopo
  costs 1,179 requests once" a fact in a file rather than a claim in a report.
* **An empty harvest is refused rather than written.** An index of zero items
  answers every bucket `no_covering_item`, i.e. looks exactly like a country
  with no imagery. That is the seventh silent-starvation bug and it is
  deliberately not being added.

## 11. Concerns

1. **The 30-day `max_age_days` is a judgement, not a measurement.** Nobody has
   measured how fast these three catalogues actually change. The mechanism to
   turn it into a measurement now exists and is cheap — `--verify-live` over a
   month would say whether 30 days is loose or tight — but it has been run
   once, on a zero-day-old index, where agreement proves only that the two
   paths agree.
2. **`--verify-live` samples uniformly over the index's bounding box, which
   over-samples empty ground.** NAIP's bbox corners are Canada and Mexico;
   a sample landing there gets "nothing" from both sides, which is agreement
   that proves little. Drawing the sample from the index's own item
   distribution would be strictly stronger and is a few lines.
3. **Memory.** 469 MB peak with all three indexes parsed, ~1.4 KB per item,
   linear. Widening NAIP's vintage or LINZ's GSD band would grow it
   proportionally. Sharding the index by whole degree and loading per bin is
   the obvious fix if it ever binds; nothing needs it at 552,085 items.
4. **All three indexes carry the same `fetched_at`**, stamped once when the
   fetcher starts rather than per product, so an index fetched 13 minutes into
   an 881-second run looks 13 minutes older than it is. That is the safe
   direction for a control that fails closed, and it is still wrong.
5. **The NAIP harvest moves ~1 GB of item JSON for a 22 MB index.** The STAC
   `fields` extension would cut it by about 45% (measured: 3,101 bytes per
   item full, 1,697 with `links`/`geometry` excluded), but a service that does
   not implement `fields` may reject the body outright, and the exclusion list
   has to be kept in step with every field the mapping reads. Not done; the
   harvest is now network-bound at ~1 s per 1,000 items, which is tolerable.
6. **Slovenia and LINZ still query live**, by decision (§1), so a national run
   is not request-free. §7 gives the residue against the 1,614 the indexes
   cost once.
7. **A cached index cannot notice a WITHDRAWN item**, only a stale one. If a
   provider republishes a survey under new ids inside the 30-day window,
   discovery counts those cells as resolved and the fetch discovers the 404 —
   which is counted, but one stage too late. `--verify-live` is the check that
   would catch it, and it is opt-in.
8. **The `too_many_source_tiles` rate on Niedersachsen is high** — 27 of 40
   cells in the proof — and it is not a Task 16 effect: the cache and the live
   catalogue agree on it exactly. DOP20 tiles are 1 km against a 1,024 m crop
   cell, so a cell that straddles a tile corner needs four and one nudged off
   the lattice needs nine. Worth a look by whoever owns the lattice, not here.
9. **The live comparisons in §9 were run against catalogues that were
   answering well today.** NAIP's live queries came back in 0.14 s each, not
   the ~1.1 s Task 14 measured mid-national-run. The wall-clock ratios in this
   report are therefore *conservative* for NAIP and honest for the two paged
   routes, where the cost is requests rather than latency.
10. **LINZ is now the largest remaining query count in a national run —
    3,015 of 15,844 — while costing 26 requests.** It is not a cost problem;
    it is a *resolution* problem: `no_covering_item` on 12,614 of 17,961
    cells, which is Task 15's own concern 1 (the 0.25 m gate) at national
    scale. Worth naming here because the resolve line looks alarming next to
    the others and the cause is not this task's.
11. **`de_niedersachsen` drops 11,217 of 14,690 cells `too_many_source_tiles`
    (76%)**, and the cache and the live catalogue agree on that exactly
    (§9). DOP20 tiles are 1 km against a 1,024 m crop cell, so a cell that
    straddles a tile corner needs four and one off the lattice needs nine. It
    is the largest single drop reason in the whole run and it is a lattice
    question, not a discovery one.
12. **THE NEXT BOTTLENECK IS THE FETCH, AND IT IS THE PROXY.** All eight
    provider hosts tripped their circuit breakers on consecutive timeouts
    within minutes of each other, and 74,269 of 74,439 crops were shed
    `host_circuit_open`. Eight providers on four continents do not fail
    together; 16 workers pulling from all of them through one institutional
    proxy do. The guard worked - named hosts, named reason, both reports
    written, a resume path, no crop permanently lost - but nobody should read
    "117 written" as a statement about the pool. Worth its own task, and the
    obvious first knob is per-host concurrency rather than a global worker
    count.
13. **`rural_village` and `mountain` still land short** (10.5% against 15%,
    2.2% against 4%). Nothing in `shortfalls` traces to an unresolved cell —
    the pool is 100% fetchable — so this is ground and cap, and it is the
    same shape Task 14 reported. Whoever picks it up should start from
    `si_neighbours/rural_village` 1,612 and `southern/rural_village` 1,846.

---

