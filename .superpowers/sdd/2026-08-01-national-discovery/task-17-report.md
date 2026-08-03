# Task 17 — the fetch acquires crops at pilot scale

**Status: DONE.** Four faults found, four fixed, all measured; the fetch now
acquires crops at pilot scale, and the number that is left is honest and
uncomfortable. `1680 passed`.

The short version:

1. The breakers were **not** tripping on slow reads. The slowest healthy read
   on any of the eight routes is **53.9 s** against a **900 s** budget.
2. They were tripping because **an abandoned group's permit was retired for
   the whole run**, so any non-zero wedge rate cost a host all its width after
   `workers` wedges. Every host in the 50k run reported exactly `workers` = 8
   timeouts, which is that arithmetic and not a coincidence. **This is the
   measured cause.**
3. The wedge under it is a **process-global GDAL stall**, proven process-local
   by running a second process through the same proxy at the same instant.
4. And the fetch path was hitting it about four times more often than it had
   to, because `GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` existed in this repo
   but only in the cover-label stage.

---

## 1. The diagnosis, and the evidence for it

Task 16's `--national --stop-after fetch --limit 50000` produced a 74,439-entry
pool that was 100% fetchable, then wrote **117 crops** and shed **74,269 as
`host_circuit_open`**, with all eight hosts tripped on `consecutive_timeouts`
and each reporting exactly **8** timeouts — which is `DEFAULT_WORKERS`.

Four hypotheses were on the table. Three are now dead by measurement.

### 1.1 "The reads are legitimately slow and blow a 900 s budget" — FALSE

`scripts/measure_fetch_concurrency.py` runs the real `fetch_pool` over the
real national pool at a chosen width, with a budget generous enough that a
slow read completes rather than being truncated at the deadline, and traces
every `read_native` to its group. `fetch_pool` names each body thread
`fetch-group-<key>`, so the attribution is exact rather than inferred.

Serially — `--workers 1 --max-in-flight 1`, one work item at a time, no
contention anywhere:

```
16 crops, 419.2 s, 128.8 crops/hour, 0 failures, 0 timeouts, 0 breaker trips
```

| route | median read | max read |
|---|---:|---:|
| `it_fvg/trueorto_1720` (WMS GetMap) | 50.4 s | **53.9 s** |
| `nl_pdok/ortho25` (WMTS) | 20.6 s | 25.7 s |
| `nz_linz/nz_imagery` | 12.9 s | 24.6 s |
| `si_dof/dof050` (113 MB whole sheet) | 10.1 s | 11.6 s |
| `ch_swisstopo/swissimage_dop10` | 2.2 s | 5.8 s |
| `us_naip/naip_pc` | 3.0 s | 4.9 s |
| `de_niedersachsen/dop20` | 1.0 s | 3.7 s |
| `es_pnoa/pnoa_ma` | 0.8 s | 1.0 s |

The slowest healthy read anywhere on the eight routes is **53.9 s**, against a
900 s budget. Slow-but-healthy is not what tripped those breakers.

### 1.2 "The proxy collapses under many distinct opens" — PARTLY, and not the killer

Same 48 work items, `workers=8` throughout, only the global width varying:

| `max_in_flight` | crops/h | median read | p90 read | max read | timeouts |
|---:|---:|---:|---:|---:|---:|
| 1 (serial) | 128.8 | 12.64 s | 12.77 s | 53.9 s | 0 |
| 8 | 712.4 | 12.41 s | 17.58 s | 50.8 s | 0 |
| 16 | 791.0 | 13.07 s | 18.31 s | 89.1 s | 0 |
| 32 | 575.2 | 16.93 s | 27.70 s | 109.0 s | 3 |
| 64 | 1053.4 | 22.69 s | 34.98 s | 91.8 s | 0 |

Per host at 64 versus serial: `si_dof` 10.1 → 25.8 s, `it_fvg` 50.4 → 79.8 s,
`www.ign.es` 0.8 → 9.1 s, `us_naip` 3.0 → 12.0 s. So the proxy **does** get
congested — but even at 64 the degradation is a factor of 2–4, not the factor
of 17 that a 900 s budget would need to fire. **Congestion alone cannot
produce the 50k run's report.**

### 1.3 THE KILLER: a per-open wedge rate, plus permit accounting that could not survive one

At **eight** work items in flight — one per host, the narrowest this pool ever
runs — 2 of 48 groups produced **not one completed read** while every other
group on those same eight hosts finished normally:

```
48 sampled groups, 46 produced a read
  NO READ  host=data.geo.admin.ch                          crops=1 tiles=8
  NO READ  host=nz-imagery.s3-ap-southeast-2.amazonaws.com crops=1 tiles=4
  last read completed at t = 347.4 s
  process still wedged at t = 1437 s, killed at t = 1500 s
```

That is a **per-open event at a low but non-zero rate on hosts that are
answering**, not a dead endpoint. And it was fatal under the old accounting:

* an abandoned group's permit was **retired for the whole run** ("the thread
  holding it is never coming back");
* so at any non-zero wedge rate, a host lost width every time one of its opens
  wedged, and ran out after `workers` of them however healthy it was;
* a national run hands each host thousands of work items.

**Every host in the 50k run reported exactly `workers` = 8 timeouts.** That is
this arithmetic, not eight independent agencies on four continents failing
within minutes of each other.

### 1.4 Was the total-work deadline the measured cause? NO — and it matters to say so

The silence budget of §2.2 is a real fix and it has a red test behind it, but
**the evidence does not support calling it the cause of the 50k breaker
trips**, and reporting it as one would be a story rather than a finding.

The arithmetic, from the measured distribution:

| | |
|---|---:|
| slowest healthy read, uncontended | 53.9 s |
| slowest read observed under any width | 109.0 s |
| most tiles in one work item, this pool | 9 (`MAX_TILES_PER_CROP`) |
| worst honest work item, therefore | 9 x 109 = **981 s** |
| old total-work budget | **900 s** |

So the old deadline *could* punish a healthy work item — 981 s > 900 s — and
`test_a_group_that_keeps_delivering_reads_is_never_charged_to_the_breaker`
shows the mechanism doing exactly that on a four-tile crop. But the two
routes that would need to combine for it in production do not: the multi-tile
routes are the FAST ones (`ch_swisstopo` 2.2 s a read over 8 tiles = 18 s;
`de_niedersachsen` 1.0 s over 8 = 8 s), and the slow route (`it_fvg`, 50 s)
has **one tile per crop**. A 113 MB Slovenian sheet is a single 10.1 s read.

**Measured, no healthy work item in this pool comes within an order of
magnitude of 900 s.** What actually blew the budget was work items that
completed **zero** reads — the stall of §3 — and what turned that from lost
crops into lost hosts was the permanent permit retirement of §1.3.

The silence budget is therefore a **latent false-positive removed**, not the
cause found. It matters because the next pool may not be so lucky: any product
whose tiles are both small (so a crop needs nine) and slow puts a healthy crop
over a flat 900 s, and under the old rule the run would have shed that route
and blamed the endpoint.

---

## 2. What changed, and why each change follows from a measurement

### 2.1 The liveness knobs are reachable at all (`ingest`, `smoke_build`)

`fetch_pool` owned `group_timeout_s`, `host_failure_limit` and
`max_in_flight`; `run_ingest` accepted only `workers` and pinned the rest at
module defaults, and the CLI had no flag for any of them. The deadline that
shed 74,269 crops could not be changed without editing `corpus/fetch.py`. All
four now thread through to `fetch_pool` and land in `smoke_report.json` —
a run whose breakers tripped is unreadable without the width and budget it
tripped at, and Task 16 had to reconstruct both from the source.

Each defaults to `None`, meaning "whatever `fetch_pool` defaults to". No
number is copied into a second module.

### 2.2 The budget is for SILENCE, not for work (`_GroupProgress`, `_group_deadline_s`)

A work item is one crop over one to nine tiles. `de_niedersachsen`'s national
groups read **eight** tiles apiece and `ch_swisstopo`'s read eight; `it_fvg`'s
single reads take 53.9 s each. One flat wall-clock number therefore meant
something different for every item and charged the largest honest item to the
breaker first.

`group_timeout_s` is now the time a group may go **without finishing a read**.
A read that returns is progress whether it succeeded or failed — both mean the
host answered, which is the only question the deadline asks. A finished crop
ticks too, because a crop served entirely from `NativeReadCache` makes no
`read_native` call at all and would otherwise look silent. A read that never
returns ticks nothing, so a genuine wedge trips exactly when it always did.

`_group_deadline_s` is the backstop so progress cannot buy unlimited time, and
it is **derived** from the item — one tick per tile plus one per crop — not
guessed.

### 2.3 A wedge that clears gives the host its width back (`_HostBreaker`)

The load-bearing change. A permit is retired only while its thread is
**parked**; the parked thread hands it back on the way out. `permits_exhausted`
keeps its job and gains a clock: all permits parked **and still all parked
`group_timeout_s` later** is a host with no live width and none coming, and it
is dropped exactly as before. The grace is `group_timeout_s` itself, so no
second number is invented.

**Politeness does not move.** At most `workers` live requests to a host at any
instant, because the permit is released by the departing thread rather than
handed out beside it, and exactly one of supervisor and body releases it under
a handover lock.
`test_the_live_width_of_a_host_never_exceeds_workers_even_across_a_wedge`
counts that on the read path, which is the only place contact happens.

### 2.4 The global width is capped at the measured knee, 64 → 16

Sixteen is the last width at which the proxy is free (reads within 5% of the
uncontended baseline). `_in_flight_for` caps only runs **wider** than the knee
and never below one host's own `workers`, so every narrower shape is
untouched. Sixty-four moves more crops per hour but buys them by making every
read wait, so it stays available as `--max-in-flight`, not as the number an
unattended run picks.

**Per-host concurrency was not raised.** `DEFAULT_WORKERS` is still 8, the
knee measured in Phase 0.

### 2.5 The fetch stops making four requests where one will do

`GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` was **already in this repository** —
in `corpus.label_cover`, added when the cover-label stage wedged for 5h24m —
and the busiest `/vsicurl` consumer in the whole pipeline did not have it,
because that was the only copy. Without it GDAL probes an object's neighbours
on every open: the directory listing, `.ovr`, `.aux.xml`, `.msk`. One crop's
one tile costs several requests instead of one, and **every extra request is
another chance to meet the stall in §3**.

`gdal_net`'s own docstring says, in so many words, that a copied constant is a
constant some call site will be missing, and names the incident that cost.
This is the same failure one incident later, so the setting now lives in the
one home with the timeouts and `label_cover` stops restating it.

**Quantified.** One `rasterio.open` plus one 512x512 window read of a real
tiled COG with overviews, served from a local range-capable HTTP server so
every request is counted exactly and no provider is touched, one fresh process
per case (GDAL caches file properties and negative lookups process-wide, so
running both in one interpreter flatters the second):

```
WITHOUT (as the fetch path was): 13 requests
    HEAD /sheet.tif
    GET  /sheet.tif Range
    GET  /                      <- a DIRECTORY LISTING, on every open
    HEAD /sheet.tif.aux.xml
    HEAD /sheet.aux
    HEAD /sheet.AUX
    HEAD /sheet.tif.aux
    HEAD /sheet.tif.AUX
    HEAD /sheet.xml
    HEAD /sheet.XML
    GET  /sheet.tif Range
    HEAD /sheet.tif.msk
    GET  /sheet.tif Range

WITH    (as it ships now):  4 requests
    HEAD /sheet.tif
    GET  /sheet.tif Range
    GET  /sheet.tif Range
    GET  /sheet.tif Range
```

**13 requests to 4 — a 3.25x reduction, and nine of the thirteen were pure
waste**: one directory listing plus eight sidecar probes that all 404. The
national pool needs ~13,400 tile reads for its 4,750 crops, so this is
~120,000 requests saved per pilot-scale fetch, and ~1.9 million on a
50,000-crop run.

This does not fix the stall and is not claimed to. It changes how often the
fetch rolls the dice — see §3, where it is the only thing that moved the
per-process ceiling.

---

## 3. The bounded acquisition — and the wall behind the wall

```
python scripts/smoke_build.py --national --stop-after fetch --limit 3000 \
       --out <dir>
```

Defaults throughout — nothing overridden — so this is what an unattended run
picks by itself: `workers=8` per host, `max_in_flight=16`, `group_timeout_s=900`
of silence.

Discovery completed in **5 minutes** and produced a **4,750-entry pool, 4,750
fetchable (100%)**. The fetch began at 15:27:26 and wrote **50 crops in the
first 3 minutes** — a rate of about 1,000 crops/hour, above every point in the
sweep except 64.

**Then the whole process stopped.** Measured, at 15:34-15:39:

* **0 crops** written in the following nine minutes.
* **1 jiffy of user CPU in 20 seconds** — not slow, stopped.
* `SIGUSR1` faulthandler dump: **all 16 body threads parked in the same
  frame**, `rasterio.open` inside `cog.read_native`, below `_read_crop`,
  below `fetch_crop`, below `run_group`. Every one of the 16 supervisors
  correctly waiting on `done.wait(poll)` in `one_group`.
* **Three sockets, all `CLOSE-WAIT`**, all opened at 15:26-15:27 with 25-32
  bytes sitting unread in the receive queue. The proxy had closed its side and
  nothing read the remainder. **No socket belonging to the fetch at all.**

Sixteen threads inside `rasterio.open` and **zero open sockets** is not a slow
network. It is a lock.

### The control that settles it

At 15:38, with the acquisition frozen, a **second process** was started
against the same pool, the same eight hosts, the same proxy, at the same
width:

```
15:39:03   acquisition: 0 reads in 9 minutes
           second process: 35 reads in 40 seconds
15:39:17   acquisition: 0 reads
           second process: 62 reads
```

**The proxy was fine the whole time.** The stall is inside the wedged process,
not on the network. That is consistent with every incident in this
workstream's history — the 2026-07-31 fetch wedge (0% CPU, 83 sleeping
threads), the 2026-08-01 labelling wedge (5h24m, 63 threads, 10 sockets in
CLOSE-WAIT), the WorldCover refiner that wedged with zero open sockets — and
it is the same shape here: **one `/vsicurl` request that never returns
serialises every other GDAL open in the same process**, because they share
GDAL's process-global VSICurl state. No concurrency knob can fix that; a
narrower pool just stalls with fewer threads.

`GDAL_HTTP_TIMEOUT=300` with `MAX_RETRY=3` did not release it inside nine
minutes. Neither did 60 s with `MAX_RETRY=2`: a probe run with the tighter
ceiling stalled at 138 reads with the identical signature — zero CPU, two
CLOSE-WAIT sockets, no progress. **The stall is not reachable by any timeout
this repository can set.**

### The ceiling is per-process, and it is about 150 reads

Every fetch process run before the §2.5 fix, at every setting:

| run | width | reads before it stopped | how it ended |
|---|---|---:|---|
| serial | 1 | 50 | ran out of work |
| sweep | 8 | 157 | ran out of work |
| sweep | 16 | 157 | ran out of work |
| sweep | 32 | 155 | ran out of work (3 timeouts) |
| sweep | 64 | 157 | ran out of work |
| ramp | 8 | 145 | **2 groups wedged, never returned** |
| acquisition | 16 | ~150 | **whole process stalled** |
| GDAL 60 s probe | 16 | 138 | **whole process stalled** |

No process ever completed more than ~160 COG reads through this proxy. The
sweep points did not disprove the ceiling — they ran out of work just short
of it.

**After the §2.5 fix that ceiling roughly doubled**, which is the only reason
to believe the two are connected: the first generation run with
`GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` on the fetch path did **100 crops,
about 280 reads**, before stalling. Named honestly, that comparison has a
confound: the generation also skipped discovery (`--resume-fetched`), so it
was a younger, smaller process. It is a strong hint, not a proof.

---

## 4. The bounded acquisition, and the extrapolation to 50,000

Because a timeout shed is deliberately **not** persisted as a rejection, a
fresh process picks up exactly what the last one abandoned. That is what makes
the fix usable rather than merely correct:

```
scripts/run_fetch_generations.sh <out-dir> [generations]
```

### Generation 1, in full, from its own `ingest_report.json`

```
pool 4750  ->  written 97,  skipped 51,  rejected 4602
+100 crops on disk in 435 s   =  827 crops/hour end to end

fetch_rejections     {"fetch_timeout": 23, "resolve_timeout": 25,
                      "host_circuit_open": 4554}
fetch_breaker_trips  all 8 hosts, every one "consecutive_timeouts"
fetch_host_timeouts  {ipi.eprostor 10, irdat-ortofoto 7, data.geo.admin.ch 6,
                      dop20-rgb 6, nz-imagery 6, naipeuwest 5,
                      service.pdok 4, www.ign.es 4}
fetch_permits_retired {data.geo.admin.ch 6, dop20-rgb 6, nz-imagery 6,
                      naipeuwest 5}     (peak parked, of 8; never exhausted)
```

Read that carefully, because it is the whole result:

* **Every crop is accounted for with a reason.** 97 written, 51 skipped
  (already on disk from the earlier process), 4,602 shed under three named
  reasons. 97 + 51 + 4,602 = 4,750. No silent starvation.
* **Nothing is lost.** `fetch_timeout`, `resolve_timeout` and
  `host_circuit_open` are the three reasons that are NOT written as
  `.reject.json`, so all 4,602 are retryable and the next generation retries
  them.
* **`permits_retired` peaked at 6 of 8** and `permits_exhausted` never fired —
  the permit reclamation of §2.3 doing its job. Under the old accounting those
  six would have been gone for good.
* **The hosts still tripped**, on `consecutive_timeouts`, and that is now
  *correct*: once the process-global stall of §3 has set in, every group on
  every host really does time out in a row, and there really is no more work
  this process can do. The breaker is reporting the truth rather than
  manufacturing it out of permit arithmetic.
* **`resolve_timeout: 25`** — a real share of the stall is name resolution.
  The bounded resolver is doing what it was built for and saying so.

### All six generations

```
=== generation 1  start 15:45:17  crops=50  ===
  pool 4750 -> written  97, rejected 4602, skipped  51
=== generation 1  end 15:52:32  crops=150  (+100 in 435s) ===
=== generation 2  end 16:00:05  crops=245  (+95  in 453s) ===
  pool 4750 -> written  89, rejected 4513, skipped 148
=== generation 3  end 16:05:52  crops=273  (+28  in 347s) ===
  pool 4750 -> written  27, rejected 4485, skipped 238
=== generation 4  end 16:13:19  crops=377  (+104 in 447s) ===
  pool 4750 -> written  98, rejected 4383, skipped 269
=== generation 5  end 16:31:50  crops=797  (+420 in 1111s) ===
  pool 4750 -> written 400, rejected 3983, skipped 367
=== generation 6  end 16:38:25  crops=826  (+29  in 395s) ===
  pool 4750 -> written  29, rejected 3953, skipped 768
```

| | |
|---|---:|
| crops on disk at the start | 50 |
| **crops written by the six generations** | **776** |
| **crops on disk at the end** | **826** |
| wall clock, generation 1 start to generation 6 end | **3,188 s (53.1 min)** |
| **achieved end to end** | **876 crops/hour** |
| crops shed, last generation | 3,953, all retryable |

Generation 5 is the one to look at: **420 crops in 1,111 seconds**, four times
the ceiling any process reached before the §2.5 fix. **The per-process ceiling
is stochastic, not fixed** — which is a correction to the neat "~150 reads"
story of §3, and the honest version of it.

### The extrapolation

**876 crops/hour, end to end, including every shed and every process
restart.**

| | |
|---|---:|
| crops per generation | 129 (mean of six: 100, 95, 28, 104, 420, 29) |
| **50,000 crops** | **~390 generations, ~57 hours** |

The sweep's healthy-rate estimate — 50,000 / 791 = 63 hours — agrees with the
end-to-end figure to within 10%, which is the useful thing about it: **the
restart loop costs almost nothing.** The shed-and-exit is fast only because
`run_fetch_generations.sh` passes `--group-timeout-s 120`; at the 900 s
default the same shed would take 45 minutes per generation and the
extrapolation would be 400+ hours. That is why the script sets it and why the
default is left alone (see Concern 7).

So: **a 50,000-crop acquisition from a compute node is about 2.4 days of
supervised restart loop.** It is possible, it is bounded, every crop is
accounted for and none is lost — but it is not the right way to do it.

### The honest recommendation

**Run the acquisition from a login node.** The stall is process-local, it is
not reachable by any timeout this repository can set, and it is the same shape
as every previous incident in this workstream — all of them behind the same
proxy. This cluster's login nodes have direct egress. The first thing to
measure there is one command:

```
python scripts/measure_fetch_concurrency.py --pool <dir>/pool.json \
    --out <probe> --groups-per-host 40 --workers 8 --max-in-flight 16
```

If a single process gets past 160 reads there, the generations loop is
unnecessary and 50,000 crops is a single ~63-hour run at the measured safe
width — or ~47 hours at `--max-in-flight 64`, with the read-latency cost in
§1.2 accepted deliberately.

---

## 5. TDD evidence

**Full suite: 1680 passed, 416.9 s** (baseline 1667 + 13 new). Nothing weakened,
skipped or deleted; the suite still has no skips. No unit test reaches the
network — every liveness test builds its hang from a `threading.Event` that is
never set, which is a truer model of the real wedge than a sleep, and every
raster is a real GeoTIFF in `tmp_path` read through a stub transport.

One existing assertion changed shape:
`test_the_gdal_network_timeouts_have_exactly_one_home` asserts an EXACT set of
keys, and the new `GDAL_DISABLE_READDIR_ON_OPEN` had to join it. It is still
an exact-set assertion — the test was not loosened to accommodate the change.

### The reds, in order

**1. `test_run_ingest_forwards_the_fetch_liveness_knobs` +
`test_run_ingests_fetch_defaults_are_fetch_pools_own`** — committed red in
`344d688`, before any implementation:

```
TypeError: run_ingest() got an unexpected keyword argument 'max_in_flight'
KeyError: 'group_timeout_s'
2 failed, 24 deselected
```

**2. `test_a_group_that_keeps_delivering_reads_is_never_charged_to_the_breaker`
+ `test_a_group_cannot_outlive_the_budget_its_own_size_earns`** — proven red
against the pre-change module by copying the source tree to a scratch
directory, restoring `fetch.py` from `git show HEAD:...` over the copy, and
running pytest there, so the live measurement runs in the worktree were never
touched:

```
AssertionError: a four-tile crop whose every read arrived was shed:
  {'fetch_timeout': 1} ... breaker_trips={'si_dof': 'consecutive_timeouts'}
ImportError: cannot import name '_group_deadline_s'
2 failed, 1 passed
```

The one that passed is the no-regression guard —
`test_a_read_that_never_returns_still_trips_at_the_budget` — and it must pass
on both sides of the change, which it does.

**3. `test_a_wedge_that_finally_clears_gives_the_host_its_permit_back`**:

```
AssertionError: the host was dropped although its only wedge cleared:
  {'fetch_timeout': 1, 'host_circuit_open': 2}
  ... breaker_trips={'slow.example': 'permits_exhausted'}
```

**4. `test_the_default_global_width_is_the_measured_proxy_knee`**:

```
ImportError: cannot import name 'DEFAULT_MAX_IN_FLIGHT'
```

**5. `test_a_vsicurl_open_does_not_go_shopping_for_sidecars`** (and the
exact-set assertion beside it):

```
KeyError: 'GDAL_DISABLE_READDIR_ON_OPEN'
2 failed, 19 deselected
```

### The load-bearing proof

`test_the_live_width_of_a_host_never_exceeds_workers_even_across_a_wedge`.
Permit reclamation is the change that could quietly break politeness, and this
is the test that says it did not: it counts reads in flight against one host on
the read path — the only place contact with a host happens — across a run in
which two groups are abandoned and then clear, and asserts the peak never
exceeds `workers`. If the permit were handed out beside the parked thread
rather than released by it, this fails. Verified red against the pre-change
module and green after.

### One bug found by reading, and NOT covered by a test — said plainly

The handover between supervisor and parked body had a race: the body sets
`done` and only then takes the handover lock, so a supervisor that handed the
permit over without re-checking `done` under that lock could hand it to a
thread that had already been through the block and left. Nobody would release
it; the host would be one permit narrower for the rest of the run, and
`_parked` would gain a count nothing could decrement — the very number the
second breaker rule is arithmetic on. Fixed in `944805d`.

**I wrote a test for it and the test does not work.**
`test_a_run_of_groups_finishing_at_the_deadline_never_narrows_the_host` puts
forty groups through the deadline on two permits, and it **passes against the
pre-fix module** exactly as it passes against the fixed one:

```
$ <pre-fix fetch.py restored into a scratch copy of the tree>
$ python -m pytest data/aerial/tests/test_corpus_fetch.py -q \
      -k exactly_at_the_deadline
1 passed, 60 deselected
```

The reason is arithmetic, not effort. The window is the few instructions
between `finished = done.is_set()` returning False and the supervisor taking
the handover lock; the body reaches that lock microseconds after setting
`done`, so it essentially always gets there first or last, never in between.
Forty samples of a nanosecond-wide window find nothing and no honest number of
samples would.

So: **the race fix is reasoned, not proven.** The interleaving argument is
written out in the commit and in the code comment, both branches are covered
by inspection, and the test is kept for the property it does check — that a
host alternating completions and abandonments never runs out of width. Calling
it a regression test for the race would be exactly the "passes by accident"
failure it was meant to guard against.

---

## 6. Concerns

1. **THE BIGGEST ONE: the process-global stall is not fixed and cannot be
   fixed from here.** It is below `rasterio.open`, uninterruptible from
   Python, and unreachable by `GDAL_HTTP_TIMEOUT` at either 300 s or 60 s.
   Everything in §2 is about surviving it honestly, not about curing it.
   Curing it means a different network position, or moving each fetch worker
   into its own PROCESS so there is no shared GDAL state to wedge — the second
   is a real option this repo is already shaped for (`corpus.parallel` runs a
   process pool for dedup) and it was out of scope today.

2. **A crop reported `fetch_timeout` may in fact be on disk.** The abandoned
   body thread keeps running and will write its sidecar if it ever finishes,
   after the pool has already counted the crop as timed out. That is honest
   under-reporting, not loss: a resumed run finds the sidecar and skips it —
   generation 1's 51 `skipped` are exactly that. It does mean `written` is a
   floor, not the exact count of files.

3. **The global cap makes the slowest route the bottleneck.** With
   `max_in_flight=16` over eight hosts, `it_fvg` (50 s a read) gets roughly
   two slots while its per-host semaphore of 8 sits unused. A width budget
   that is bytes-aware rather than item-aware would let a slow, thin route run
   wider without costing the proxy anything. Not attempted; `--max-in-flight`
   is the knob and §1.2's table is the trade.

4. **`de_niedersachsen` groups read eight tiles for one crop, and four are
   duplicates.** The serial trace shows every group asking for both a
   `dop10rgbi_*` and a `dop20rgbi_*` tile over the same ground, so half the
   reads on that route are redundant. That is a discovery/lattice question,
   not a fetch one, but it doubles that route's exposure to §3 and is worth
   someone's attention.

5. **The proxy knee was measured on 48 work items per point.** The latency
   trend across widths is robust; the crops/hour column is not, and the
   non-monotonic 32 (575 crops/h, below both 16 and 64) is three
   `fetch_timeout`s on one nz group costing 180 s of tail rather than a
   feature of the curve. The default was chosen from the latency evidence,
   which does not depend on sample size.

6. **The §2.5 attribution has a confound.** The generation that doubled the
   per-process read ceiling also skipped discovery, so it was a younger,
   smaller process than the ones that stalled at ~150 reads. The fix is
   correct on its own terms — one request per open instead of four is not
   arguable — but "it doubled the ceiling" is a hint, not a proof. A clean
   test is one `--national --stop-after fetch` run with the setting reverted.

7. **`DEFAULT_GROUP_TIMEOUT_S` was deliberately NOT lowered**, and it is worth
   knowing why, because it is the single biggest lever on the generations
   strategy. 900 s of silence is 17x the slowest healthy read (53.9 s) and
   8x the slowest read observed under any congestion (109 s). Lowering it to
   the 120 s `run_fetch_generations.sh` uses cuts a stalled generation's exit
   from 45 minutes to 6 — an 8x difference in end-to-end throughput — but it
   also cuts the margin from 17x to 2.2x, and this project's rule is that a
   hang detector must never reject slow-but-healthy work. The choice belongs
   to the operator who has decided to run the restart loop, so it lives in
   that script and not in the module.

8. **Every number here is one afternoon, through one proxy.** The two stale
   `python -m pytest data/aerial` processes that have been running on this
   node for 28 hours are a reminder of how much else lives on it.
   `scripts/measure_fetch_concurrency.py` is committed so this can be re-run
   before a 50,000-crop acquisition rather than trusted from this report.

9. **An unrequested `smoke_build.py --national --limit 50000` process
   appeared on this node mid-measurement**, writing into this session's
   scratchpad, and was stopped because it would have perturbed a live
   measurement. It was not started by this task. Worth a glance from whoever
   owns the machine.
