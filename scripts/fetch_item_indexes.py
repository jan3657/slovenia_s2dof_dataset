"""Fetch each product's item index once, so a drawn cell resolves locally (Task 16).

Run from the repository root:

    python scripts/fetch_item_indexes.py --plan          # what, and how big
    python scripts/fetch_item_indexes.py                 # fetch (resumable)
    python scripts/fetch_item_indexes.py --check         # verify, exit 1 on drift
    python scripts/fetch_item_indexes.py --verify-live   # compare against the
                                                         # live catalogue

Writes, under data/aerial/corpus/item_index/:

    <source>__<product>.jsonl.gz   every item the product publishes, mapped by
                                   the product's OWN discovery driver
    SOURCES.lock.json              per index: endpoint, collection, vintage,
                                   item count, bytes, sha256, WHEN it was
                                   fetched, how long it may be trusted, and
                                   what the fetch cost in requests

The indexes are gitignored, like the GHSL rasters and the WorldCover mirror.
The lockfile is what git tracks.

WHY
---
`smoke_build.driver_tile_resolver` asks a product's catalogue one question per
20 km bucket. Task 11 made that scale with GROUND rather than with cells, which
is what made national resolution possible - but the constant is a network round
trip, measured 2026-08-02 at ~1.1 s through this site's proxy. NAIP's national
footprint is ~20,000 buckets and a pass draws up to four rounds: Task 14
measured a `--limit 50000` run still in `driver_tile_resolver` at 57 minutes
with ONE open socket, and killed it.

Reading the whole index once is bounded by ITEMS/page, not by ground x rounds,
and every page is a large sequential GET - the access pattern this proxy likes,
and the same argument the WorldCover mirror makes.

WHICH ROUTES, AND WHY NOT THE OTHERS
------------------------------------
Measured before deciding, which is the point: three of the eight release-ready
products carry ~99% of the query bill, and the other five are either already
answered locally or never query at all. `INDEXED_ROUTES` and `NOT_INDEXED`
below hold the numbers, one entry per route, and a test requires every route
with a discovery driver to appear in exactly one of them - a route in neither
is a route nobody measured.

STALENESS
---------
A cached index is a snapshot of a live catalogue. The lock records `fetched_at`
and `max_age_days`; past that the index refuses to open and the cells drop
under `index_stale` rather than being resolved to hrefs that may already have
been withdrawn. See `drivers/discovery/item_index.py`'s module header for why
the refusal fails closed in both directions.

Three ways to act on it, cheapest first:

  * `--check` - offline. Verifies bytes and sha256 against the lock and reports
    the age of every index. This is the release gate.
  * `--verify-live` - N sampled buckets per product, compared ANSWER against
    ANSWER with the live catalogue. This is the check worth running, because a
    timestamp cannot tell you whether a survey was republished; ~1.1 s per
    sample.
  * a plain re-run - re-fetches anything stale, corrupt or built for the wrong
    vintage, and skips what is present, fresh and verified.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# Run as `python scripts/fetch_item_indexes.py`, so sys.path[0] is scripts/ and
# the repo root is not importable. Every output path below is relative to the
# repo root as well, which is why the cwd is checked rather than guessed.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from data.aerial.drivers.discovery import item_index as ii   # noqa: E402
from data.aerial.probe import (                              # noqa: E402
    measure_au_qld as m_au, measure_naip_pc as m_naip,
    measure_niedersachsen as m_de, measure_swisstopo as m_ch,
    measure_uy_ideuy as m_uy,
)

INDEX_DIR = ii.ITEM_INDEX_DIR

#: NAIP is the one product the harness draws with a `vintage`, and the index
#: must be built for exactly that window or it answers a question it was not
#: fetched for. Taken from the same place the harness takes it -
#: `SourcePlan.vintage` - and pinned equal by a test rather than restated.
NAIP_VINTAGE = (2021, 2024)


@dataclass(frozen=True)
class IndexSpec:
    """One product's index: where it comes from, and the number that justifies
    fetching it at all."""

    product_key: str
    endpoint: str
    collection: str
    vintage: tuple[int, int] | None
    measurement: str
    max_age_days: int = ii.DEFAULT_MAX_AGE_DAYS


#: Routes whose per-cell query cost is worth removing, with the measurement.
#:
#: Held to the same discipline as `smoke_build.UNRESOLVABLE_INDEX_ROUTES`: an
#: entry exists because someone counted, and the count is written down.
INDEXED_ROUTES: dict[str, IndexSpec] = {
    "us_naip/naip_pc": IndexSpec(
        product_key="us_naip/naip_pc", endpoint=m_naip.ENDPOINT,
        collection=m_naip.COLLECTION, vintage=NAIP_VINTAGE,
        measurement=(
            "THE bill. Task 14 measured a `--limit 50000` run still inside "
            "driver_tile_resolver at 57 minutes; Task 12 predicted ~29,750 "
            "queries for NAIP at that scale, ~1.1 s each through this proxy, "
            "which is ~9 hours. CONUS is ~20,000 20 km buckets and a pass "
            "draws up to 4 rounds. Against that: measured live 2026-08-03, "
            "the whole 2021-2024 index is 340,712 items in 341 requests, "
            "134 s.")),
    "de_niedersachsen/dop20": IndexSpec(
        product_key="de_niedersachsen/dop20", endpoint=m_de.ENDPOINT,
        collection=m_de.COLLECTION, vintage=None,
        measurement=(
            "Niedersachsen is ~47,600 km2, so ~119 buckets per pass and at "
            "most ~500 queries per run (131 measured at --limit 2000) - ~9 "
            "minutes of round trips, every run. The whole index is 93,513 "
            "items in 94 requests, 142 s, measured live 2026-08-03. Cheaper "
            "once than the queries are per run, and it is the second driver "
            "class, which is how we know the mechanism is not NAIP-shaped.")),
    "ch_swisstopo/swissimage_dop10": IndexSpec(
        product_key="ch_swisstopo/swissimage_dop10", endpoint=m_ch.ENDPOINT,
        collection=m_ch.COLLECTION, vintage=None,
        measurement=(
            "Switzerland is ~41,285 km2, so ~103 buckets per pass and at most "
            "~450 queries per run (81 measured at --limit 2000) - ~8 minutes "
            "of round trips, every run. The whole index is 117,860 items in "
            "1,179 requests, 243 s, measured live 2026-08-03. This service "
            "caps every page at 100 items whatever limit is asked for, so it "
            "is the one route whose index costs MORE requests once than the "
            "queries it removes per run; it repays from the second run and it "
            "removes the wall clock from every run.")),
    "uy_ideuy/ideuy_cn_032": IndexSpec(
        product_key="uy_ideuy/ideuy_cn_032", endpoint=m_uy.ENDPOINT,
        collection=m_uy.ASSET_PROPERTY, vintage=None,
        measurement=(
            "The cheapest index in this table by an order of magnitude, and "
            "the only one whose whole catalogue is a single document: the "
            "national grid is ONE 8,586,739 B GeoJSON GET holding all 6,597 "
            "sheets, measured live 2026-08-03. Uruguay is ~176,000 km2, so "
            "~440 buckets per pass and up to ~1,800 queries per run against a "
            "manifest that is the same 8.6 MB every time - the driver would "
            "re-read it per instance, and the cache makes that once, on disk, "
            "with a lock over it. Indexed because it costs one request, not "
            "because the query bill is large.")),
    "au_qld/qld_sisp": IndexSpec(
        product_key="au_qld/qld_sisp", endpoint=m_au.ENDPOINT,
        collection="LatestStateProgram_AllUsers", vintage=None,
        measurement=(
            "The whole Queensland mosaic is 483 catalogue rows, of which 481 "
            "pass the open-aerial licence filter, returned in ONE request with "
            "exceededTransferLimit unset - measured live 2026-08-03. Against "
            "that: Queensland is ~1.73 M km2, so ~4,300 20 km buckets per pass "
            "and up to ~17,000 queries per run at ~1.1 s each through this "
            "proxy. This is the widest ground-to-index ratio of any product "
            "here and the index is a single page, so it is the clearest case "
            "in the table. It also matters for a second reason the others do "
            "not have: every live query is a chance for the licence filter to "
            "be applied to a catalogue that has changed underneath it, and one "
            "cached, locked, checksummed answer is one thing to verify rather "
            "than 17,000.")),
}

#: Routes with a discovery driver that are deliberately NOT indexed, and the
#: measurement that says so. The silent-starvation guard on this file is that
#: every route must be in exactly one of the two tables.
NOT_INDEXED: dict[str, str] = {
    "si_dof/dof050": (
        "Slovenia is ~20,270 km2 - ~50 buckets per pass, at most ~200 queries "
        "per run, and ZERO were issued at --limit 2000 because the block's "
        "quota filled from its neighbours first. That is under 0.7% of the "
        "national query bill. Its WFS index is genuinely cheap to harvest "
        "(PS_LIST5 answers count=300, so ~12 requests for all 3,305 sheets) "
        "and it would need a third harvest path, on the one driver class - "
        "wfs_feature - that neither of the indexed routes exercises. "
        "Deliberately left for when the number justifies it."),
    "nz_linz/nz_imagery": (
        "Already fetched once and read locally, by Task 15: 26 HTTP requests "
        "index 24,990 items across 15 surveys for a WHOLE national run, and "
        "the 242 driver queries measured over 300 cells cost 0 further "
        "requests. `StacStaticDiscovery(catalog_index=True)` builds that index "
        "in memory on first query. A second, on-disk copy would add a "
        "staleness surface to a route that has none."),
}


# --- the drivers -------------------------------------------------------------
def harvester_for_spec(spec: IndexSpec):
    """The product's OWN discovery driver, built by the same `SourcePlan` the
    AOI path and `--national` use, so the probe modules stay the one place an
    endpoint, collection or asset key is written down."""
    import scripts.smoke_build as sb

    plan = next((p for p in sb.build_plans() if p.key == spec.product_key), None)
    if plan is None or plan.discovery is None:
        raise SystemExit(f"{spec.product_key} has no discovery driver to harvest")
    return plan.discovery()


def specs_for(products=None) -> list[IndexSpec]:
    if not products:
        return [INDEXED_ROUTES[k] for k in sorted(INDEXED_ROUTES)]
    out = []
    for key in products:
        if key not in INDEXED_ROUTES:
            raise SystemExit(f"{key!r} is not an indexed route; known: "
                             f"{sorted(INDEXED_ROUTES)}")
        out.append(INDEXED_ROUTES[key])
    return out


# --- building ----------------------------------------------------------------
def _skip_reason(spec: IndexSpec, lock: ii.IndexLock | None, path: Path,
                 now: datetime) -> str | None:
    """Why this index need not be fetched again, or None to fetch it.

    A lock entry alone is not enough. A truncated file is the NORMAL outcome of
    an interrupted transfer of 340,000 items, and skipping on the filename
    would make it permanent - the same rule the WorldCover mirror follows.
    """
    if lock is None:
        return None
    if lock.vintage != spec.vintage:
        return None
    if lock.is_stale(now):
        return None
    if ii.verify_lock(lock, path):
        return None
    return f"present and verified ({lock.items} items, " \
           f"{lock.age_days(now):.1f} days old)"


def build_indexes(specs, *, root: Path, now: datetime, harvesters=None,
                  harvester_for=None, locked=None, refresh: bool = False,
                  log=lambda *a: None) -> dict[str, ii.IndexLock]:
    """Fetch each spec's index into `root`, skipping what is already good.

    RESUMABLE, and the lock is rewritten after EVERY product rather than once
    at the end: a lock written at the end means an interrupted fetch resumes
    from zero, because nothing on disk is verifiable without it.

    The harvester is injected (`harvesters` by key, or `harvester_for(spec)`)
    for the same reason `worldcover_refiner` takes `read_window=`: no unit test
    reaches the network.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    out = dict(locked or {})
    harvesters = dict(harvesters or {})
    for spec in specs:
        key = spec.product_key
        path = root / ii.index_filename(key)
        if not refresh:
            reason = _skip_reason(spec, out.get(key), path, now)
            if reason:
                log(f"{key}: {reason}")
                continue
        driver = harvesters.get(key)
        if driver is None:
            driver = (harvester_for or harvester_for_spec)(spec)
        t0 = time.monotonic()

        def progress(pages, requests, _key=key):
            if pages % 50 == 0:
                log(f"{_key}: {pages} pages, {requests} requests, "
                    f"{time.monotonic() - t0:.0f}s")

        log(f"{key}: harvesting {spec.endpoint} / {spec.collection}"
            + (f" vintage {spec.vintage}" if spec.vintage else ""))
        written = ii.write_index(
            path, driver.harvest(vintage=spec.vintage, on_page=progress)
            if _takes_on_page(driver) else driver.harvest(vintage=spec.vintage))
        seconds = time.monotonic() - t0
        if written.items == 0:
            # An empty index is indistinguishable, at query time, from a
            # country with no imagery: every cell would drop
            # `no_covering_item`. That is a broken fetch, not a discovery.
            #
            # Nothing is deleted here on purpose. `write_index` never promoted
            # its `.part`, so whatever index was already on disk is untouched
            # and still matches its lock - an endpoint answering with an empty
            # page must not take out the working copy on its way to reporting
            # the failure.
            raise SystemExit(
                f"{key}: harvest returned NO items from {spec.endpoint}. An "
                f"empty index would answer every bucket 'no covering item', "
                f"so it is refused rather than written.")
        lock = ii.IndexLock.of(
            path, product_key=key, endpoint=spec.endpoint,
            collection=spec.collection, vintage=spec.vintage,
            items=written.items, fetched_at=now,
            max_age_days=spec.max_age_days,
            http_requests=getattr(driver, "http_requests", 0),
            seconds=round(seconds, 1), bbox=written.bbox,
            tile_crs=written.tile_crs)
        out[key] = lock
        ii.write_locks(root, out)
        log(f"{key}: {lock.items} items, {lock.http_requests} requests, "
            f"{lock.bytes} bytes, {lock.seconds}s")
    return out


def _takes_on_page(driver) -> bool:
    import inspect

    try:
        return "on_page" in inspect.signature(driver.harvest).parameters
    except (TypeError, ValueError):                            # noqa: BLE001
        return False


# --- checking ----------------------------------------------------------------
def check_indexes(specs, *, root: Path, now: datetime, locked=None) -> list[str]:
    """Problems with the cache, as human-readable lines; empty when clean.

    An index a route NEEDS and the lock has never heard of is the first thing
    reported, for the same reason the WorldCover mirror reports a missing tile
    first: nothing else fails, the run merely goes back to paying ~1.1 s per
    bucket, and unless it is NAMED here that is indistinguishable from a slow
    catalogue.
    """
    root = Path(root)
    locked = ii.load_locks(root) if locked is None else locked
    problems: list[str] = []
    for spec in specs:
        key = spec.product_key
        lock = locked.get(key)
        if lock is None:
            problems.append(
                f"{key} has no cached item index; every cell on it would cost "
                f"a catalogue query. Run scripts/fetch_item_indexes.py")
            continue
        if lock.is_stale(now):
            problems.append(
                f"{key} index is stale: {lock.age_days(now):.0f} days old, "
                f"trusted for {lock.max_age_days}")
        if lock.vintage != spec.vintage:
            problems.append(
                f"{key} index was built for vintage {lock.vintage} and the "
                f"harness asks for {spec.vintage}")
        problems += ii.verify_lock(lock, root / ii.index_filename(key))
    return problems


# --- the live comparison ------------------------------------------------------
@dataclass
class Drift:
    """What N sampled buckets said, locally and live."""

    compared: int = 0
    disagreements: list[str] = field(default_factory=list)


def sample_boxes(bbox, *, samples: int, seed: int, size_deg: float = 0.02
                 ) -> list[tuple[float, float, float, float]]:
    """Deterministic sample bboxes inside `bbox`. Seeded, so a disagreement can
    be reproduced from the report."""
    west, south, east, north = bbox
    rng = random.Random(seed)
    out = []
    for _ in range(samples):
        x = rng.uniform(west, east)
        y = rng.uniform(south, north)
        out.append((x - size_deg / 2, y - size_deg / 2,
                    x + size_deg / 2, y + size_deg / 2))
    return out


def compare_live(index, live, *, samples: int = 20, seed: int = 0,
                 limit: int = 1000, log=lambda *a: None) -> Drift:
    """Compare the cache's ANSWER with the live catalogue's, bucket by bucket.

    The drift check that is worth the requests. A timestamp cannot tell you
    whether a survey was republished; comparing the tile ids two answers
    contain can, and it tests exactly the property the pipeline depends on.
    """
    drift = Drift()
    vintage = index.lock.vintage
    for aoi in sample_boxes(index.lock.bbox, samples=samples, seed=seed):
        cached = {t.tile_id for t in index.search(aoi, vintage=vintage,
                                                  limit=limit)}
        remote = {t.tile_id for t in live.search(aoi, vintage=vintage,
                                                 limit=limit)}
        drift.compared += 1
        if cached != remote:
            only_live = sorted(remote - cached)
            only_cache = sorted(cached - remote)
            drift.disagreements.append(
                f"{tuple(round(v, 4) for v in aoi)}: live has "
                f"{only_live[:5]} the cache does not; cache has "
                f"{only_cache[:5]} live does not")
            log(drift.disagreements[-1])
    return drift


# --- the command line ---------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(INDEX_DIR),
                        help="where the indexes and their lockfile live")
    parser.add_argument("--product", action="append", default=[],
                        help="index only this product key; repeatable")
    parser.add_argument("--plan", action="store_true",
                        help="report what would be fetched, and fetch nothing")
    parser.add_argument("--check", action="store_true",
                        help="verify the indexes against the lockfile only")
    parser.add_argument("--refresh", action="store_true",
                        help="re-fetch even an index that is present, fresh "
                             "and verified")
    parser.add_argument("--verify-live", action="store_true",
                        help="compare sampled buckets against the live "
                             "catalogue; costs one query per sample")
    parser.add_argument("--samples", type=int, default=20,
                        help="buckets per product for --verify-live")
    parser.add_argument("--seed", type=int, default=0,
                        help="seed for the --verify-live sample")
    parser.add_argument("--max-age-days", type=int, default=None,
                        help="override how long a NEWLY fetched index may be "
                             "trusted; recorded in the lock, so a later reader "
                             "obeys what the fetch decided")
    return parser


def main(argv=None, *, harvester_for=None, now=None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root)
    now = datetime.now(timezone.utc) if now is None else now
    specs = specs_for(args.product)
    if args.max_age_days is not None:
        specs = [IndexSpec(**{**s.__dict__, "max_age_days": args.max_age_days})
                 for s in specs]

    if args.plan:
        for spec in specs:
            print(f"{spec.product_key}: {spec.endpoint} / {spec.collection}"
                  + (f" vintage {spec.vintage}" if spec.vintage else "")
                  + f", trusted {spec.max_age_days} days")
            print(f"    {spec.measurement}")
        for key, note in sorted(NOT_INDEXED.items()):
            print(f"{key}: NOT indexed")
            print(f"    {note}")
        return 0

    if args.check:
        problems = check_indexes(specs, root=root, now=now)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1
        locks = ii.load_locks(root)
        for spec in specs:
            lock = locks[spec.product_key]
            print(f"{spec.product_key}: {lock.items} items, {lock.bytes} bytes, "
                  f"{lock.age_days(now):.1f} days old (trusted "
                  f"{lock.max_age_days})")
        print(f"item indexes unchanged: {len(specs)} product(s)")
        return 0

    if args.verify_live:
        worst = 0
        for spec in specs:
            index = ii.open_index(spec.product_key, root=root, now=now,
                                  allow_stale=True)
            live = (harvester_for or harvester_for_spec)(spec)
            drift = compare_live(index, live, samples=args.samples,
                                 seed=args.seed, log=print)
            print(f"{spec.product_key}: {drift.compared} buckets compared, "
                  f"{len(drift.disagreements)} disagreement(s), index "
                  f"{index.lock.age_days(now):.1f} days old")
            worst = max(worst, 1 if drift.disagreements else 0)
        return worst

    if Path(args.root) == INDEX_DIR and Path.cwd().resolve() != _REPO_ROOT:
        raise SystemExit(f"run from the repository root ({_REPO_ROOT}); the "
                         f"default output path is relative to it")
    locks = build_indexes(specs, root=root, now=now,
                          harvester_for=harvester_for,
                          locked=ii.load_locks(root), refresh=args.refresh,
                          log=lambda *a: print(*a, flush=True))
    total_items = sum(locks[s.product_key].items for s in specs)
    total_requests = sum(locks[s.product_key].http_requests for s in specs)
    print(f"{len(specs)} index(es), {total_items} items, "
          f"{total_requests} HTTP requests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
