"""One run of the ingest half: pool -> fetch -> QC -> dedup -> Parquet.

The output is what the selection/labelling half consumes: `candidates.parquet`
(one `CropCandidate` per candidate crop, rejections included), the crop PNGs,
and `ingest_report.json` naming every pool refusal, every cap that bound,
every fetch rejection reason and every QC rejection reason.

Nothing here decides what ships. Selection is a separate stage over this
table (design §1).
"""
from __future__ import annotations

import dataclasses
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from data.aerial.corpus.candidate import CropCandidate, write_parquet
from data.aerial.corpus.dedup import (
    DEDUP_GAPS, DedupReport, dedup_with_report, png_loader,
    ratings_from_registry,
)
from data.aerial.corpus.discover_pool import DEFERRED_CAP_REASONS
from data.aerial.corpus.fetch import (  # noqa: F401
    DEFAULT_GROUP_TIMEOUT_S, DEFAULT_HOST_FAILURE_LIMIT,
    DEFAULT_WORKERS, FetchReport, IngestRecord, fetch_pool, load_rgb,
    load_valid_mask, registry_driver_factory,
)
from data.aerial.corpus.parallel import ordered_map
from data.aerial.corpus.plan_pool import (
    DEFAULT_POOL_CAPS, PoolCaps, PoolResult, build_pool, pool_targets,
    write_pool,
)
from data.aerial.corpus.qc import QC_GAPS, run_qc
from data.aerial.gate import DEFAULT_USES
from data.aerial.sources.schema import Registry

CANDIDATES_FILENAME = "candidates.parquet"
REPORT_FILENAME = "ingest_report.json"
POOL_FILENAME = "pool.json"

# Lanes: one fetch job per source, running at the same time as the others.
#
# Everything a lane WRITES while running lives under `lanes/<source>/`. The
# first implementation left the reports at the root and copied them aside
# afterwards, which is a race and not a fix - both lanes write
# `ingest_report.json` in the same directory throughout, so the copy at the end
# keeps whichever write landed last and the other lane's counts, failures and
# build stamp are gone. Silently, and what survives looks complete.
#
# Three things stay shared, each safe for its own reason:
#   * `pool.json`  - read-only during a lane run; only discovery writes it.
#   * `crops/`     - crop filenames carry the product
#                    (`<product>__<crs>__<tile>`), so two lanes cannot target
#                    one path.
#   * crop sidecars - one file per crop, written by the lane that fetched it.
LANES_DIRNAME = "lanes"


def lane_state_root(out_root: Path, lane: str | None) -> Path:
    """Where a lane writes its own state. `None` keeps the single-run layout."""
    return Path(out_root) if not lane else Path(out_root) / LANES_DIRNAME / lane


def merge_lane_reports(out_root: Path) -> dict:
    """One report over every finished lane. Deterministic, and run after.

    Deterministic because lanes are read in sorted order and every aggregate is
    summed in that order - a merge that depended on directory iteration order
    would produce a different corpus record on a different filesystem.

    Called only once all lanes have exited: it makes no attempt to read a
    report that is still being written, and there is no partial-merge mode,
    because a merge that silently skipped a running lane would under-report the
    corpus and look complete doing it.
    """
    root = Path(out_root) / LANES_DIRNAME
    lanes = sorted(p.name for p in root.glob("*") if (p / REPORT_FILENAME).exists()) \
        if root.exists() else []
    if not lanes:
        raise ValueError(
            f"no lane reports under {root}: refusing to write a merged report "
            "over zero lanes, which would total zero crops and succeed - "
            "indistinguishable from every lane having failed")

    counts: Counter = Counter()
    rejections: Counter = Counter()
    per_lane: dict[str, dict] = {}
    profiles: dict[str, str] = {}
    for lane in lanes:
        payload = json.loads((root / lane / REPORT_FILENAME).read_text())
        per_lane[lane] = payload
        counts.update(payload.get("counts", {}))
        rejections.update(payload.get("fetch_rejections", {}))
        stamp = payload.get("build") or {}
        if stamp.get("build_profile"):
            profiles[lane] = stamp["build_profile"]

    distinct = sorted(set(profiles.values()))
    if len(distinct) > 1:
        raise ValueError(
            f"lanes were built under different profiles {distinct} "
            f"({profiles}); merging them would produce a corpus whose "
            "provenance is two different gates. Rebuild the odd lanes rather "
            "than merging across profiles.")

    return {"lanes": lanes,
            "counts": dict(sorted(counts.items())),
            "fetch_rejections": dict(sorted(rejections.items())),
            "build_profile": distinct[0] if distinct else None,
            "per_lane": per_lane}
# The fetch-only run's report, kept under a name NO later stage writes.
# `REPORT_FILENAME` is written by every run, and the two halves of a split run
# share an out_root by design - on this cluster the login and compute nodes
# share /ceph, so it is the same file. The resuming half skipped every crop, so
# its report carries `fetch_written: 0` and empty `fetch_host_timeouts`,
# `fetch_permits_retired` and `fetch_breaker_trips`. Without this second copy, a
# 250k fetch that lost two hosts to the breaker and shed their backlog would end
# with nothing anywhere recording that a host died - and `fetch.fetch_pool`'s
# docstring is explicit that those fields are the only record there is.
FETCH_REPORT_FILENAME = "ingest_report.fetch.json"


@dataclass(frozen=True)
class IngestResult:
    pool: PoolResult
    fetch: FetchReport
    candidates: tuple[CropCandidate, ...]
    qc_rejections: dict
    dedup: DedupReport | None
    # None when the run stopped after fetch: there is no table yet, and naming
    # a path nothing was written to would be worse than saying so.
    parquet_path: Path | None
    report_path: Path
    # "" for a run that went the whole way, "fetch" for one that stopped at the
    # network boundary. Read the report, not just the counts: a fetch-only run
    # and a run whose QC rejected every crop both report zero candidates.
    stopped_after: str = ""
    # Where the fetch-only run's own copy of the report went; None for a run
    # that did not stop after fetch. See FETCH_REPORT_FILENAME.
    fetch_report_path: Path | None = None


def _qc_one(args: tuple[Path, IngestRecord]) -> CropCandidate:
    """One crop's QC. Module-level and pure so it can cross a process
    boundary."""
    out_root, record = args
    rgb = load_rgb(out_root, record)
    valid = load_valid_mask(out_root, record)
    # Both: `provenance` is the primary read, which is what the shipped
    # candidate table carries; `provenances` is every read the crop was
    # assembled from, which is what the orthorectification check has to
    # measure. Handing it the primary alone reads the other tiles' share
    # of a mosaicked crop as missing ground - 48 of 242 crops on the first
    # complete live run, including all 14 ch_swisstopo.
    verdict = run_qc(rgb, valid, geometry=record.geometry,
                     provenance=record.provenance, bbox=record.bbox,
                     provenances=record.provenances or (record.provenance,))
    return record.to_candidate(
        qc_status=verdict.status, qc_reasons=verdict.reasons,
        quality_score=verdict.score, dedup_group="", dedup_survivor=False)


def qc_candidates(records: Sequence[IngestRecord], *,
                  out_root: Path,
                  workers: int | None = None) -> tuple[CropCandidate, ...]:
    """Run the full §9 check suite over every ingested crop and turn each into
    a `CropCandidate`. Dedup fields are left blank for the dedup stage.

    Parallel across processes: at 1.9 s/crop this was the largest serial cost
    in the pipeline, 132.6 h at 250k. Results come back in input order, so
    `candidates.parquet` is byte-identical to the serial build."""
    return ordered_map(_qc_one, [(out_root, r) for r in records],
                       workers=workers)


def write_ingest_report(result: IngestResult, path: Path) -> Path:
    cache = result.fetch.cache_stats
    # The §7.2 caps this pool could NOT evaluate, and why. `cap_binds` holds
    # exactly the caps that WERE enforced - a deferred cap is absent from it
    # rather than sitting at 0, because a 0 reads as "enforced, never bound" -
    # so without these two keys a reader sees four caps and has no way to tell
    # whether the fifth held or was never applied. `build_pool` enforces all
    # five and reports an empty list; `discover_pool` defers `source_tile`
    # (see its DEFERRED_CAP_REASONS) and reports it here with its sentence.
    # Written as an empty list rather than omitted when nothing is deferred:
    # an absent key reads as an old report, not as a complete one.
    deferred = tuple(getattr(result.pool, "deferred_caps", ()) or ())
    payload = {
        "pool_refusals": [{"source_id": r.source_id, "product_id": r.product_id,
                           "reason": r.reason} for r in result.pool.refusals],
        "cap_binds": dict(result.pool.cap_binds),
        "deferred_caps": list(deferred),
        "deferred_cap_reasons": {name: DEFERRED_CAP_REASONS[name]
                                 for name in deferred
                                 if name in DEFERRED_CAP_REASONS},
        "shortfalls": dict(result.pool.shortfalls),
        "fetch_rejections": dict(result.fetch.rejections),
        # Liveness, not quality: how many work items each host swallowed whole
        # and which hosts were dropped from the schedule for it. Without these
        # a run short on crops because one endpoint died is indistinguishable
        # from one short on crops because the coverage was not there, and the
        # only other record of it is a watchdog dump nobody kept.
        "fetch_host_timeouts": dict(result.fetch.host_timeouts),
        "fetch_permits_retired": dict(result.fetch.host_permits_retired),
        "fetch_breaker_trips": dict(result.fetch.breaker_trips),
        # Whether a dropped host came back, and what that bought. "The run
        # finished" and "the run finished because a host recovered" are
        # different facts, and only the second says the cooldown earns its
        # place. Omitted when these were added, which left three production
        # passes judged on fields that were not on disk - and an absent field
        # reads exactly like a zero.
        "fetch_breaker_recoveries": dict(result.fetch.breaker_recoveries),
        "fetch_deferred_retried": int(result.fetch.deferred_retried),
        "fetch_deferred_shed": int(result.fetch.deferred_shed),
        "qc_rejections": dict(result.qc_rejections),
        "qc_gaps": list(QC_GAPS),
        # Which stage barrier the run stopped at, "" for none. A fetch-only run
        # reports zero candidates and no QC or dedup rejections, and so does a
        # run where every crop failed QC; this is what tells them apart.
        "stopped_after": result.stopped_after,
        "dedup": (result.dedup.as_dict() if result.dedup is not None
                  else {"geographic": None, "perceptual": None,
                        "total_removed": 0}),
        "dedup_gaps": list(DEDUP_GAPS),
        # `FetchReport.cache_stats` is required, not optional: one fetch per
        # source tile is a guarantee this pipeline makes, and the only way an
        # auditor can check it is the hit/miss ledger reaching the report.
        "cache": dataclasses.asdict(cache) if cache is not None else {},
        "counts": {
            "pool_entries": len(result.pool.entries),
            "fetch_written": result.fetch.written,
            "fetch_skipped": result.fetch.skipped,
            "fetch_rejected": result.fetch.rejected,
            "candidates": len(result.candidates),
            "qc_pass": sum(1 for c in result.candidates if c.qc_status == "pass"),
            "dedup_survivors": sum(1 for c in result.candidates if c.dedup_survivor),
        },
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def run_ingest(*, registry: Registry, probe_store, tiles_by_product=None,
               out_root: Path, seed: int,
               targets: Mapping[str, int] | None = None,
               caps: PoolCaps = DEFAULT_POOL_CAPS,
               boundaries=None, driver_for=None,
               workers: int = DEFAULT_WORKERS,
               max_in_flight: int | None = None,
               # The breaker's two bounds. Reachable from here because they
               # are per-SOURCE facts, not global constants: a source reading
               # ~105 Mpx per crop needs a longer group budget and more
               # patience than one reading 2.9, and the defaults suit the
               # second. Left unset they are `fetch_pool`'s own.
               group_timeout_s: float = DEFAULT_GROUP_TIMEOUT_S,
               host_failure_limit: int = DEFAULT_HOST_FAILURE_LIMIT,
               qc_workers: int | None = None,
               dedup_workers: int | None = None,
               uses: Sequence[str] = DEFAULT_USES,
               pool: PoolResult | None = None,
               stop_after_fetch: bool = False,
               state_root: Path | None = None) -> IngestResult:
    """One ingest run: pool -> fetch -> QC -> dedup -> Parquet.

    The run can be SPLIT AT THE FETCH BOUNDARY, so the network stage and the
    CPU/GPU stages can run on different machines - which is what this cluster
    forces, its compute nodes reaching IPv4-only hosts only through a proxy and
    its login nodes having no GPU.

      * `stop_after_fetch=True` stops once the bytes are down, before QC. The
        crops and their sidecars are on disk and `ingest_report.json` is
        written, so the fetch's outcome - liveness fields included - is
        recorded on the machine that did the fetching. No candidate table is
        written and `parquet_path` is None.
      * `pool=` resumes from a pool built earlier, INSTEAD of building one.
        This is not an optimisation, it is the whole point: `build_pool` is
        derived from `tiles_by_product`, which is discovery output, which is a
        network call, and the resuming machine's discovery is a DIFFERENT
        network call that may legitimately answer differently. Passing the
        pool the fetch ran on (`plan_pool.read_pool(out_root / POOL_FILENAME)`)
        is what makes the split half byte-identical to the whole. When `pool=`
        is given, `tiles_by_product`, `targets`, `caps`, `seed`, `uses` and
        `boundaries` are not consulted at all - the pool is a decision already
        taken, not one to re-take.

    A run that BUILDS its pool persists it to `out_root / POOL_FILENAME`; a run
    handed one leaves that file exactly as the fetching machine wrote it.
    """
    out_root = Path(out_root)
    if pool is None:
        if tiles_by_product is None:
            raise ValueError(
                "run_ingest needs either tiles_by_product, to build a pool from "
                "discovery, or pool=, to resume the pool an earlier run fetched")
        if boundaries is None:
            # Six of the nine Wave A sources carry no region field of any kind,
            # so without a resolver `admin_region_for` refuses every one of
            # their crops - loudly and countably, but the pool comes back
            # empty. The licensed layers are the production default; pass
            # `boundaries=` explicitly only to substitute a different resolver.
            # Inside this branch because a resumed run builds no pool and must
            # not require boundary layers the fetching machine already applied.
            from data.aerial.corpus import boundaries as boundaries_module
            boundaries = boundaries_module.load_wave_a_boundaries()

        pool = build_pool(
            registry=registry, probe_store=probe_store,
            tiles_by_product=tiles_by_product,
            targets=dict(targets) if targets is not None else pool_targets(),
            seed=seed, caps=caps, boundaries=boundaries, uses=uses)
        # Stamp the pool with the profile it was discovered under. Derived
        # from `uses` rather than passed separately, so the gate that selected
        # these crops and the stamp that records it cannot describe different
        # runs. Without this a pool built here was unstamped, and resuming it
        # tripped `check_resumed_pool_profile` - which is the guard working,
        # but pointing at a gap here rather than at a real mismatch.
        from data.aerial.corpus.package import build_stamp, profile_for_uses
        write_pool(pool, out_root / POOL_FILENAME,
                   stamp=build_stamp(profile_for_uses(uses)))

    # Where this RUN's own records go. Defaults to out_root, so a single run is
    # laid out exactly as before; a lane passes its own directory so two lanes
    # never write one filename. Crops, sidecars and the pool stay at out_root
    # regardless - they are shared on purpose.
    state = Path(state_root) if state_root is not None else Path(out_root)
    state.mkdir(parents=True, exist_ok=True)

    if driver_for is None:
        driver_for = registry_driver_factory(registry)
    report = fetch_pool(pool.entries, driver_for=driver_for, out_root=out_root,
                        workers=workers, max_in_flight=max_in_flight,
                        group_timeout_s=group_timeout_s,
                        host_failure_limit=host_failure_limit)

    if stop_after_fetch:
        # The network half is done. Everything below is CPU work over crops
        # that are now on disk, and the per-crop sidecars carry it to whichever
        # machine runs it next.
        result = IngestResult(pool=pool, fetch=report, candidates=(),
                              qc_rejections={}, dedup=None, parquet_path=None,
                              report_path=state / REPORT_FILENAME,
                              stopped_after="fetch",
                              fetch_report_path=state / FETCH_REPORT_FILENAME)
        # TWICE, deliberately: once where an operator looks for a run's report,
        # and once under a name the resuming run does not write. See
        # FETCH_REPORT_FILENAME - the second copy is the fetch's only surviving
        # record of which hosts died under it.
        write_ingest_report(result, result.report_path)
        write_ingest_report(result, result.fetch_report_path)
        return result

    candidates = qc_candidates(report.records, out_root=out_root,
                               workers=qc_workers)
    dedup_report: DedupReport | None = None
    if candidates:
        # out_root=out_root is what turns on the parallel pHash path (Task 4):
        # dedup_with_report only builds a process pool for the representative
        # hashes when it has a filesystem root to hand the pool's workers, since
        # the closure `png_loader(out_root)` below cannot itself cross a process
        # boundary. Without out_root here this call silently falls back to
        # computing every representative's hash inline in this process - the
        # 3.3 h -> ~0.10 h speedup at 250k depends on this one kwarg.
        candidates, dedup_report = dedup_with_report(
            candidates, ratings=ratings_from_registry(registry),
            image_loader=png_loader(out_root), out_root=out_root,
            workers=dedup_workers)

    qc_rejections = Counter(reason for c in candidates for reason in c.qc_reasons)
    parquet_path = write_parquet(candidates, state / CANDIDATES_FILENAME)
    result = IngestResult(pool=pool, fetch=report, candidates=candidates,
                          qc_rejections=dict(qc_rejections),
                          dedup=dedup_report,
                          parquet_path=parquet_path,
                          report_path=state / REPORT_FILENAME)
    write_ingest_report(result, result.report_path)
    return result
