"""Packaging: shards, one Parquet table, every manifest, and the dataset card
(design D7, §7.5).

Two rules from design §5 are enforced here and nowhere else:

  * invariant 1 - `gate.release_ready` is called AGAIN at packaging. It is not
    redundant: a licence snapshot can change between pool construction and
    packaging, and the corpus is only releasable under the licences that hold
    when it is written.
  * invariant 4 - a crop with no re-fetch record is a bug, not a degraded
    crop. Packaging refuses it.

Design §7.5: a statistic the pilot cannot produce is a shortfall and is
reported as one. Every report here therefore has a shortfall channel, and the
QC report accounts for EVERY candidate exactly once - a report that counts
only survivors cannot be audited.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq
from PIL import Image

from data.aerial.corpus.allocate import CAP_NAMES
from data.aerial.corpus.ccr import CANONICAL_GSD_M, ccr_gaps, ccr_to_json
from data.aerial.corpus.label_cover import (
    MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS,
)
from data.aerial.corpus.qc import QC_GAPS
from data.aerial.corpus.splits import BUFFER_M, MAX_BALANCE_TV
from data.aerial.gate import DEFAULT_USES, release_ready

SHARD_SIZE = 2_000
SHARD_NAME = "crops-{index:05d}.tar"
# Fixed tar member metadata: shards must be byte-reproducible, and mtime, uid
# and umask are exactly the things that would otherwise vary between runs.
_TAR_MODE = 0o644


class PackagingRefused(RuntimeError):
    """Packaging found a reason the corpus may not be written as a release."""


class CorruptCrop(PackagingRefused):
    """A crop's bytes on disk no longer parse as the image its sidecar claims.

    Distinct from `PackagingRefused` because the remedy is different: a rights
    refusal needs a licence decision, whereas this needs the crop re-fetched.
    """


# Directory names that assert publication. A non-distributable build written
# into one of these is refused, because the name outlives everyone's memory of
# how the directory was produced.
_RELEASE_DIR_NAMES = frozenset({"release", "releases", "public", "published",
                                "dist", "distribution"})


def profile_for_uses(uses: Sequence[str]) -> str:
    """Which declared profile asserts exactly these rights.

    Derived rather than passed alongside `uses`, so the stamp written into a
    package cannot describe a different run from the gate that produced it -
    the two would drift the moment someone added a caller. A `uses` tuple
    matching no profile is refused: a package that cannot state what it was
    built for must not be written at all.
    """
    from data.aerial.gate import USE_PROFILES
    want = tuple(uses)
    for name, declared in USE_PROFILES.items():
        if tuple(declared) == want:
            return name
    raise PackagingRefused(
        f"uses {list(want)} match no declared build profile "
        f"({sorted(USE_PROFILES)}); refusing to package work whose intended "
        "rights cannot be named")


def build_stamp(profile: str) -> dict:
    """What a build records about the rights it was built under.

    Written into the pool, the ingest and smoke reports, every manifest and the
    dataset card. It is a fact about what was BUILT, which is why it is
    recorded at build time and checked - unchanged - at release time.
    """
    from data.aerial.gate import profile_is_distributable, uses_for_profile
    return {"build_profile": profile,
            "distributable": profile_is_distributable(profile),
            "intended_uses": list(uses_for_profile(profile))}


def verify_distributable(stamp: Mapping) -> None:
    """Refuse to publish anything not built under a distributable profile.

    Checked BEFORE any licence, and that order is the design. A later licence
    review could establish redistribution rights for every source in the
    corpus and the answer must still be no: the crops were fetched through a
    gate that only ever asked about research use, and rights obtained
    afterwards do not retroactively license a fetch that never claimed them.
    The remedy is a rebuild under the release profile, not a licence upgrade -
    so the message says so, because otherwise the natural next move is to go
    get the rights and try again, which is precisely the unsound path.

    An absent stamp is refused rather than assumed benign, the same rule
    `legal_gate` applies to rights: absence of evidence is not permission.
    """
    from data.aerial.gate import USE_PROFILES, profile_is_distributable

    if not stamp or "build_profile" not in stamp:
        raise PackagingRefused(
            "no build stamp: this corpus predates the build-profile record, so "
            "it cannot be shown to have been built under the release gate. "
            "Rebuild under the release profile before publishing anything.")

    profile = stamp["build_profile"]
    if profile not in USE_PROFILES:
        raise PackagingRefused(
            f"unknown build profile {profile!r}; known: {sorted(USE_PROFILES)}")

    declared = bool(stamp.get("distributable"))
    actual = profile_is_distributable(profile)
    if declared != actual:
        raise PackagingRefused(
            f"build stamp and profile disagree: distributable={declared} but "
            f"profile {profile!r} is distributable={actual}. A corrupt or "
            "hand-edited stamp is not resolved in favour of the permissive "
            "reading.")

    uses = tuple(stamp.get("intended_uses") or ())
    if actual and not any(u.startswith("redistribute_") for u in uses):
        raise PackagingRefused(
            f"stamp claims distributable but its intended_uses {list(uses)} "
            "contain no redistribution right; a manifest cannot assert a "
            "distributability its own recorded uses do not support")

    if not actual:
        raise PackagingRefused(
            f"corpus was built under the {profile!r} profile "
            f"(intended_uses={list(uses)}, distributable=false) and may not be "
            "published, released, redistributed or frozen for release. The "
            "crops were fetched through a gate that asked only about research "
            "use, so establishing redistribution rights now does NOT make this "
            "build publishable - REBUILD under the release profile instead.")


@dataclass(frozen=True)
class ShardRecord:
    name: str
    crop_ids: tuple[str, ...]
    sha256: str
    bytes: int


def refetch_record(candidate) -> dict:
    p = candidate.provenance
    if p is None:
        raise PackagingRefused(
            f"{candidate.crop_id}: no re-fetch record. Design §5 invariant 4: a "
            f"crop with no re-fetch record is a bug, not a degraded crop.")
    return {"source_id": p.source_id, "product_id": p.product_id,
            "route_id": p.route_id, "tile_id": p.tile_id,
            "native_window": list(p.native_window), "level": p.level,
            "transform": list(p.transform), "crs": p.crs,
            "source_file_sha256": p.source_file_sha256,
            "licence_ref": p.licence_ref, "route_rendered": p.route_rendered,
            "delivered_gsd_m": p.delivered_gsd_m}


def build_rows(candidates: Sequence, *, cover: Mapping, scene: Mapping,
               seasons: Mapping, splits: Mapping, ccr: Mapping) -> list[dict]:
    by_id = {c.crop_id: c for c in candidates}
    rows = []
    for crop_id in sorted(splits):
        c = by_id[crop_id]
        cv, sc = cover[crop_id], scene[crop_id]
        lon, lat = c.centroid_lonlat
        rows.append({
            "crop_id": crop_id, "source_id": c.source_id,
            "product_id": c.product_id, "route_id": c.route_id,
            "tile_id": c.tile_id, "block": c.block, "provider": c.provider,
            "survey_id": c.survey_id, "admin_region": c.admin_region,
            "crs": c.crs, "bbox_west": c.bbox[0], "bbox_south": c.bbox[1],
            "bbox_east": c.bbox[2], "bbox_north": c.bbox[3],
            "lon": lon, "lat": lat, "spatial_cell_id": c.spatial_cell_id,
            "split_block_id": c.split_block_id, "geo_identity": c.geo_identity,
            "canonical_crop_hash": c.canonical_crop_hash,
            "native_gsd_m": c.native_gsd_m, "delivered_gsd_m": c.delivered_gsd_m,
            "effective_gsd_m": CANONICAL_GSD_M,
            "acquired_start": c.acquired_start.isoformat() if c.acquired_start else None,
            "acquired_end": c.acquired_end.isoformat() if c.acquired_end else None,
            "acquired_precision": c.acquired_precision,
            "valid_fraction": c.valid_fraction, "quality_score": c.quality_score,
            # parent §6 requires QC status and the dedup hashes per crop, so
            # the shipped table carries them even though every shipped crop
            # passed QC and survived dedup by construction.
            "qc_status": c.qc_status, "qc_reasons": json.dumps(list(c.qc_reasons)),
            "dedup_group": c.dedup_group, "dedup_survivor": c.dedup_survivor,
            "licence_ref": c.licence_ref, "route_rendered": c.route_rendered,
            "family": sc.primary_family, "family_disputed": sc.disputed,
            "secondary_families": json.dumps(list(sc.secondary_families)),
            "scene_model_id": sc.model_id,
            "cover_proportions": json.dumps({k: v for k, v in cv.proportions}),
            "entropy_bits": cv.entropy_bits, "is_transition": cv.is_transition,
            "worldcover_version": cv.worldcover_version,
            "season": seasons[crop_id], "split": splits[crop_id],
            "ccr_v1": ccr_to_json(ccr[crop_id]),
            "refetch_record": json.dumps(refetch_record(c), sort_keys=True),
            "png_path": c.png_path,
        })
    return rows


def verify_release_ready(registry, probe_store, rows: Sequence[Mapping], *,
                         uses: Sequence[str] = DEFAULT_USES) -> dict:
    """Design §5 invariant 1's SECOND gate call. A licence snapshot can change
    between pool construction and packaging, so this is not redundant."""
    products = sorted({(r["source_id"], r["product_id"]) for r in rows})
    index = {(s.id, p.id): (s, p) for s in registry.sources for p in s.products}
    checked, reasons = [], []
    for key in products:
        if key not in index:
            reasons.append(f"{key[0]}/{key[1]}: not in the registry")
            continue
        src, prod = index[key]
        result = release_ready(registry, src, prod, probe_store, uses)
        checked.append({"source_id": key[0], "product_id": key[1],
                        "ok": result.ok, "reasons": list(result.reasons)})
        if not result.ok:
            reasons.extend(f"{key[0]}/{key[1]}: {r}" for r in result.reasons)
    if reasons:
        raise PackagingRefused(
            "release gate refused at packaging time: " + "; ".join(reasons))
    return {"uses": list(uses), "products": checked}


def _tar_add(tar: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(payload)
    info.mtime = 0
    info.mode = _TAR_MODE
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.type = tarfile.REGTYPE
    tar.addfile(info, io.BytesIO(payload))


def write_shards(rows: Sequence[Mapping], out_dir: Path, *, crops_root: Path,
                 shard_size: int = SHARD_SIZE) -> tuple[ShardRecord, ...]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["crop_id"])
    shards = []
    for index in range(0, len(ordered), shard_size):
        chunk = ordered[index:index + shard_size]
        name = SHARD_NAME.format(index=index // shard_size)
        path = out_dir / name
        # Built under a unique temporary name and renamed into place only once
        # complete. A build that dies partway through otherwise leaves a
        # truncated tar sitting at a finished shard's name, where it looks real
        # to anything listing the directory and reaches the digest check as a
        # corrupt corpus rather than as an interrupted build.
        fd, tmp_name = tempfile.mkstemp(dir=str(out_dir), prefix=name + ".",
                                        suffix=".part")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            _fill_shard(tmp, chunk, crops_root)
            tmp.replace(path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        digest, size = _digest_file(path)
        shards.append(ShardRecord(name=name,
                                  crop_ids=tuple(r["crop_id"] for r in chunk),
                                  sha256=digest,
                                  bytes=size))
    return tuple(shards)


def _fill_shard(path: Path, chunk, crops_root: Path) -> None:
    """Write one shard's members. Separated so the atomic-rename dance around
    it stays readable."""
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tar:
        for row in chunk:
            # `.json` before `.png` so the whole member list is sorted:
            # WebDataset groups by basename and does not care, but a sorted
            # listing is one less thing that can differ per run.
            sidecar = json.dumps(dict(row), sort_keys=True).encode()
            _tar_add(tar, f"{row['crop_id']}.json", sidecar)
            png = (Path(crops_root) / row["png_path"]).read_bytes()
            _verify_png(png, row["crop_id"])
            _tar_add(tar, f"{row['crop_id']}.png", png)


def _verify_png(payload: bytes, crop_id: str) -> None:
    """Re-check a crop's PNG structure against the bytes about to be shipped.

    `fetch._atomic_write` is mkstemp+replace with no `fsync` on either the file
    or its directory, so on CephFS a node loss can commit the rename ahead of
    the data. That leaves a truncated PNG whose sidecar records a successful
    fetch, and nothing between fetch and here ever re-read those bytes.

    `verify()` checks the chunk CRCs - which is what catches truncation - for
    ~2.8 ms, against ~17 ms to decode the pixels in full. Over a million crops
    that is 47 minutes rather than 4.7 hours, for the same answer to the
    question actually being asked.
    """
    try:
        Image.open(io.BytesIO(payload)).verify()
    except Exception as exc:
        raise CorruptCrop(
            f"crop {crop_id!r} failed PNG verification ({exc}); its sidecar "
            f"records a successful fetch, so the file was damaged after it was "
            f"written. Refusing to ship it - delete the crop and its sidecar to "
            f"have the next fetch re-acquire it.") from exc


def _digest_file(path: Path, block: int = 1 << 20) -> tuple[str, int]:
    """sha256 and size of a file, streamed.

    `smoke_build` sizes shards as `limit // 2` - two shards for the whole
    corpus however large - so reading one into a `bytes` to hash it allocates
    47 GB at the 50k milestone and 943 GB at 1M. Nothing about a digest needs
    the bytes resident; `freeze_release` already streams in 1 MiB blocks.
    """
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as handle:
        while chunk := handle.read(block):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def write_metadata_table(rows: Sequence[Mapping], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["crop_id"])
    columns = list(ordered[0]) if ordered else []
    table = pa.table({c: [r[c] for r in ordered] for c in columns})
    pq.write_table(table, path)
    return path


def licence_manifest(registry, licence_store, refs: Sequence[str], *,
                     uses: Sequence[str] = DEFAULT_USES,
                     scene_model_id: str | None = None) -> dict:
    entries = []
    for ref in sorted(set(refs)):
        licence_id = ref.split("@", 1)[0]
        lic = registry.licences.get(licence_id)
        if lic is None:
            raise PackagingRefused(f"licence {ref} does not resolve in the registry")
        if ref != lic.snapshot_id:
            raise PackagingRefused(
                f"crop licence ref {ref} is not licence {licence_id}'s current "
                f"snapshot {lic.snapshot_id}")
        snapshot = licence_store.load(lic.snapshot_id)
        licence_store.verify(lic.snapshot_id)
        entries.append({
            "licence_ref": ref, "instrument": lic.instrument, "spdx": lic.spdx,
            "snapshot_id": lic.snapshot_id, "source_url": snapshot.source_url,
            "retrieved_on": snapshot.retrieved_on, "sha256": snapshot.sha256,
            "attribution_required": lic.attribution.required,
            "attribution_string": lic.attribution.string,
            "attribution_condition": lic.attribution.condition,
            "rights": {use: (lic.rights[use].decision if use in lic.rights
                             else "unknown") for use in uses},
        })
    strat = []
    for s in registry.stratification_sources:
        lic = registry.licences.get(s.licence.split("@", 1)[0])
        strat.append({"id": s.id, "name": s.name, "licence_ref": s.licence,
                      "instrument": lic.instrument if lic else None,
                      "attribution_string": s.attribution_string,
                      "role": "label source, no pixels redistributed"})
    return {
        "uses": list(uses), "corpus_licences": entries,
        "stratification_sources": strat,
        "labelling_models": [{
            "model_id": scene_model_id,
            "licence_status": "unverified",
            "note": ("The RemoteCLIP checkpoint's licence is not established by "
                     "an archived instrument. Scene-family labels derived from "
                     "it ship with the corpus; this is recorded as a shortfall, "
                     "not as a licence claim."),
        }] if scene_model_id else [],
    }


def attribution_obligations(registry, rows: Sequence[Mapping]
                            ) -> tuple[dict, ...]:
    """What each SOURCE obliges the redistributor to say, and under which
    instrument.

    Per source, not per licence: two sources can share an instrument and still
    owe different strings, and one source's obligation can be conditional in a
    way a bare attribution string cannot express. NZ LINZ is the case that
    forces this - the licensor is declared PER SURVEY, 37 distinct ones over
    the 436 usable collections, and LINZ is the licensor for only 279 of them,
    so a blanket "LINZ" credit is wrong for the other 157. That obligation
    lives in the licence's `attribution.condition` and must be rendered, not
    flattened into the string.
    """
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for r in rows:
        counts[(r["source_id"], r["licence_ref"])] += 1
    names = {s.id: s for s in registry.sources}
    out = []
    for (source_id, ref), n in sorted(counts.items()):
        lic = registry.licences.get(ref.split("@", 1)[0])
        src = names.get(source_id)
        out.append({
            "source_id": source_id,
            "source_name": src.name if src else None,
            "block": src.block if src else None,
            "licence_ref": ref,
            "instrument": lic.instrument if lic else None,
            "attribution_required": lic.attribution.required if lic else None,
            "attribution_string": lic.attribution.string if lic else None,
            "condition": lic.attribution.condition if lic else None,
            "crops": n,
        })
    return tuple(out)


def source_route_manifest(registry, rows: Sequence[Mapping]) -> dict:
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for r in rows:
        counts[(r["source_id"], r["product_id"], r["route_id"])] += 1
    index = {(s.id, p.id): (s, p) for s in registry.sources for p in s.products}
    out = []
    for (source_id, product_id, route_id), n in sorted(counts.items()):
        src, prod = index.get((source_id, product_id), (None, None))
        route = None
        if prod is not None:
            route = next((r for r in prod.access_routes if r.id == route_id), None)
        out.append({
            "source_id": source_id, "product_id": product_id,
            "route_id": route_id, "crops": n,
            "block": src.block if src else None,
            "countries": list(src.countries) if src else [],
            "native_gsd_m_min": prod.native_gsd_m.min if prod else None,
            "native_gsd_m_max": prod.native_gsd_m.max if prod else None,
            "delivered_gsd_m": route.delivered_gsd_m if route else None,
            "route_rendered": route.rendered if route else None,
            "verification": route.verification if route else None,
        })
    return {"sources": out}


def qc_report(all_candidates: Sequence, alloc, split_result,
              rows: Sequence[Mapping]) -> dict:
    """Every candidate lands in exactly one bucket. A report that counts only
    survivors cannot be audited (design §5 invariant 5)."""
    shipped = {r["crop_id"] for r in rows}
    discarded = dict(split_result.discarded)
    buckets: dict[str, int] = defaultdict(int)
    accounted = 0
    for c in all_candidates:
        accounted += 1
        if c.crop_id in shipped:
            buckets["shipped"] += 1
        elif c.crop_id in discarded:
            buckets["split_" + discarded[c.crop_id].split(":", 1)[0]] += 1
        elif c.crop_id in alloc.excluded:
            buckets["excluded_" + alloc.excluded[c.crop_id].split(":", 1)[0]] += 1
        elif c.crop_id in alloc.selected:
            buckets["selected_then_dropped"] += 1
        else:
            buckets["not_selected"] += 1
    reasons: dict[str, int] = defaultdict(int)
    for c in all_candidates:
        for reason in c.qc_reasons:
            reasons[reason] += 1
    if sum(buckets.values()) != accounted:  # pragma: no cover - guard
        raise PackagingRefused("QC accounting does not balance")
    return {"candidates": accounted, "buckets": dict(sorted(buckets.items())),
            "qc_rejection_reasons": dict(sorted(reasons.items())),
            "cap_rejections": {
                name: sum(dict(cell.rejections).get(name, 0) for cell in alloc.cells)
                for name in CAP_NAMES},
            "declared_qc_gaps": list(QC_GAPS),
            "thresholds": {"min_cover_fraction": MIN_COVERED_FRACTION,
                           "transition_entropy_bits": TRANSITION_ENTROPY_BITS}}


def distribution_stats(rows: Sequence[Mapping]) -> dict:
    dims = ("block", "family", "season", "provider", "admin_region")
    out: dict[str, dict] = {}
    for dim in dims:
        counts: dict[str, int] = defaultdict(int)
        for r in rows:
            counts[str(r[dim])] += 1
        out[dim] = dict(sorted(counts.items()))
    cross: dict[str, int] = defaultdict(int)
    for r in rows:
        cross[f"{r['block']}|{r['family']}|{r['season']}"] += 1
    out["block_family_season"] = dict(sorted(cross.items()))
    out["transition_fraction"] = (
        sum(1 for r in rows if r["is_transition"]) / len(rows)) if rows else 0.0
    return out


def _count_reasons(pairs) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for _crop_id, reason in pairs:
        counts[reason.split(":", 1)[0]] += 1
    return dict(sorted(counts.items()))


def split_manifest(split_result) -> dict:
    return {
        "counts": dict(split_result.counts),
        "eval_cap": split_result.eval_cap,
        "seed": split_result.seed,
        "buffer_m": BUFFER_M,
        "measured_min_inter_split_distance_m": split_result.min_inter_split_distance_m,
        "blocks_demoted_to_train": dict(sorted(split_result.demoted_blocks.items())),
        "discarded": {"total": len(split_result.discarded),
                      "by_reason": _count_reasons(split_result.discarded)},
        "balance_total_variation": {k: dict(v) for k, v in split_result.balance.items()},
        "max_balance_total_variation": MAX_BALANCE_TV,
    }


def shortfall_report(alloc, season_shortfalls, split_result, gaps,
                     *, min_transition_fraction: float = 0.30) -> dict:
    items = []
    for cell in alloc.shortfall_cells:
        items.append({
            "id": f"quota:{cell.block}:{cell.family}", "kind": "quota_cell",
            "target": cell.target, "actual": cell.filled, "deficit": cell.deficit,
            "binding": list(cell.binding_caps) or (
                ["eligible_pool_exhausted"] if cell.eligible_exhausted else []),
            "cap_rejections": {k: v for k, v in cell.rejections},
            "description": (f"block {cell.block} x family {cell.family} filled "
                            f"{cell.filled} of {cell.target}"),
        })
    for block in alloc.blocks:
        if block.deficit:
            items.append({
                "id": f"block:{block.block}", "kind": "block_total",
                "target": block.target, "actual": block.filled,
                "deficit": block.deficit, "binding": [],
                "description": (f"block {block.block} filled {block.filled} of "
                                f"{block.target}; parent §3's block share is "
                                f"UNMET for this block")})
    if alloc.transition_fraction < min_transition_fraction:
        items.append({
            "id": "transition_entropy", "kind": "transition_quota",
            "target": min_transition_fraction,
            "actual": alloc.transition_fraction,
            "deficit": min_transition_fraction - alloc.transition_fraction,
            "binding": ["no_high_entropy_alternates_in_cell"],
            "description": (f"parent §7 asks for >={min_transition_fraction:.0%} of "
                            f"crops above {TRANSITION_ENTROPY_BITS} bits of "
                            f"land-cover entropy; the corpus reaches "
                            f"{alloc.transition_fraction:.1%}")})
    for s in season_shortfalls:
        items.append({"id": f"season:{s.kind}:{s.block or 'all'}:{s.season}",
                      "kind": s.kind, "target": None, "actual": s.count,
                      "deficit": None, "binding": [],
                      "description": s.description})
    for s in split_result.shortfalls:
        items.append({"id": f"split:{s.kind}:{s.split}:{s.dimension or '-'}",
                      "kind": s.kind, "target": s.target, "actual": s.actual,
                      "deficit": None, "binding": [],
                      "description": s.description})
    for g in gaps:
        items.append({"id": f"ccr:{g.field}", "kind": "unmeasurable_field",
                      "target": None, "actual": 0, "deficit": g.count,
                      "binding": [g.reason], "description": g.description})
    return {"count": len(items), "items": items}


CARD_TEMPLATE = """# SD3.5L aerial adaptation corpus - {pilot_name}

Generated by `data/aerial/corpus/package.py`. Every number below is measured
from the shipped corpus, not asserted.

## What this is

{total} crops of {crop_px} px at {gsd} m, lossless PNG, packaged as
{shards} WebDataset shards of up to {shard_size} crops with one Parquet
metadata table. Authority: `Sd35l_aerial_dataset_v1.3.md` (parent) and
`docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md` §7 (the pilot).

## Composition

Block totals: {block_counts}

Scene families: {family_counts}

Seasons: {season_counts}

## Anti-dominance caps, and where they do not apply

Caps are hard upper bounds evaluated during allocation. Two calibrations are
deliberate and are stated here rather than left implicit:

* **The provider cap is not applied to the `naip` or `southern` blocks.**
  Parent §3 defines those blocks as single programmes (USDA NAIP; NZ LINZ and
  other verified-open southern sources), so a provider cap would make them
  infeasible by construction. Anti-dominance there is carried entirely by the
  survey, administrative-region, source-tile, spatial-cell and 2 km separation
  caps.
* **`si_neighbours` allows <= 30 crops per 10 km cell, not 12.** Parent §3
  draws that block at "~30% sampling density"; a 12-crop cap would contradict
  the parent spec rather than tighten it.

Cap rejections during allocation: {cap_rejections}

## Seasons: what this corpus does not claim

**The pilot does not claim winter coverage.** Season is derived only from
dates good enough to support it; year-precision dates, missing dates and
ranges crossing a season boundary all yield `unknown`, which is a first-class
label reported as its own category. No Wave A source can supply
northern-hemisphere winter at all: national mapping agencies fly to avoid
snow, cloud and low sun. Measured, per source:

* `ch_swisstopo` publishes a `YYYY-01-01` year-start sentinel as its STAC
  `datetime` - 600 of 600 items sampled - so it carries no usable day at all
  and **every swisstopo crop is season `unknown`**.
* `nz_linz` declares season-crossing collection date ranges, so most NZ crops
  are `unknown` rather than being pinned to whichever end of the range would
  flatter the distribution.
* `it_fvg` is dateless in band: its acquisition is declared as a 2017-2020
  survey range at catalogue level, so every `it_fvg` crop is `unknown`.
* `us_naip` is a growing-season programme: 61% of 525 items sampled across ten
  CONUS sites fall in June-August, and 12 of those 525 fall in December-
  February.

Parent §8's "all seasons represented" is UNMET, and is recorded in
`shortfalls.json` as a quantified shortfall. It is never satisfied by
relabelling an `unknown` date as winter.

## Labels

Land cover is measured from ESA WorldCover ({worldcover_version}, CC-BY-4.0)
by area. The transition quota uses Shannon entropy over those proportions with
a threshold of {entropy_bits} bits; the corpus reaches
{transition_fraction:.1%} against parent §7's 30%.

Scene family comes from two independent sources that must agree.
**RemoteCLIP is not ground truth** (parent §7): its argmax becomes the primary
family only where WorldCover's measured proportions do not contradict it, and
a crop whose sources disagree is `family_disputed` and is excluded from the
quota units. The predicates live in `scene_families.yaml` so they can be
audited without reading code. Labelling model: {scene_model_id} (licence
status: unverified - see `licences.json`).

## Splits

90/5/5 by 20 km geographic blocks, hashed deterministically. Validation and
test are capped at {eval_cap} crops each: parent §2 caps them at 3,000 for a
250,000-crop corpus (1.2%), and 1.2% of {total} is {eval_cap}. At this scale a
3,000 cap could never bind, since 5% of {total} is {five_percent}, so the
parent's "surplus goes to train" rule would stop meaning anything. Surplus is
returned to train at whole-block granularity, never per crop, so no training
crop is left inside an evaluation block.

Measured minimum distance between crops in different splits:
{min_distance} (buffer requirement: {buffer_m} m).

Accepted cost: distributional metrics needing >= 2,000 samples (FID and
relatives) are not reliably estimable on {eval_cap} crops. Any such number
reported on this pilot must carry its sample size.

## Other known limitations

Stated here rather than buried, because each one changes how a number in this
corpus should be read:

* **`ch_swisstopo` is read at its native 0.1 m and area-downsampled, never off
  its overviews.** Overview fidelity was measured, not assumed: 33.50 dB
  (alpine), 31.35 dB (urban) and 29.07 dB (arable) against a 2x area-average
  of full resolution, on windows snapped to the overview pixel grid. The worst
  window is below the 30 dB floor, so the route-level verdict is `unusable`
  and the 4x bandwidth saving is forfeited on evidence.
* **`it_fvg`'s licence binding is catalogue-level, not in-band.** The WMS
  itself declares no instrument; the regional catalogue that serves it
  declares IODL 2.0. The chain is archived, but it is one link longer than a
  layer that states its own licence.
* **{qc_gap_count} declared QC gaps.** `qc.QC_GAPS` names every parent §9
  check this pipeline cannot make discriminating - watermark/overlay detection
  above all, which has no reliable detector after three failed attempts, and
  is why only unrendered native routes are admitted. The full list ships in
  `qc_report.json` under `declared_qc_gaps`.
* **The corpus ships QC-passing crops only, but the rejection ledger is
  complete.** `qc_report.json` accounts for every candidate exactly once, so
  the attrition can be audited rather than inferred.

## Known shortfalls

{shortfall_summary}

The full machine-readable list is `shortfalls.json`.

## Attribution

{attributions}

### Per-source obligations

{obligations}
"""


def _obligation_lines(obligations: Sequence[Mapping]) -> str:
    lines = []
    for o in obligations:
        noun = "crop" if o["crops"] == 1 else "crops"
        head = (f"* **{o['source_id']}** ({o['crops']} {noun}) under "
                f"{o['instrument'] or 'an unrecorded instrument'}: ")
        head += (f"\"{o['attribution_string']}\"" if o["attribution_string"]
                 else "no attribution string recorded")
        lines.append(head)
        if o["condition"]:
            lines.append(f"  * Condition: {' '.join(str(o['condition']).split())}")
    return "\n".join(lines) or "* none recorded"


def _distribution_banner(stamp) -> str:
    """The first thing the card says, when the corpus may not be published.

    At the top rather than in a limitations section: someone skimming a card
    to decide whether they may share a dataset reads the first screen, and a
    caveat below the fold is a caveat that does not work.
    """
    if stamp is None or stamp.get("distributable"):
        return ""
    return (
        f"> **PRIVATE - not distributable.** This corpus was built under the "
        f"`{stamp['build_profile']}` profile, asserting only "
        f"{stamp['intended_uses']}. It is **not distributable**: it must not "
        f"be published, redistributed, or released, and the crops in it were "
        f"fetched through a gate that never asked for redistribution rights. "
        f"Obtaining those rights later does not make THIS build publishable - "
        f"it would have to be rebuilt under the release profile.\n\n")


def dataset_card(*, rows, alloc, split_result, shortfalls, licences,
                 shards, scene_model_id, pilot_name="pilot-50k",
                 registry=None, stamp=None) -> str:
    stats = distribution_stats(rows)
    attributions = []
    for entry in licences["corpus_licences"]:
        if entry["attribution_required"] and entry["attribution_string"]:
            attributions.append(f"* {entry['attribution_string']}")
    for entry in licences["stratification_sources"]:
        attributions.append(f"* {entry['attribution_string']}")
    if registry is not None:
        obligations = attribution_obligations(registry, rows)
    else:
        # No registry: fall back to what the licence manifest already carries,
        # so the conditional obligations are still rendered rather than lost.
        obligations = tuple(
            {"source_id": "(per licence) " + e["licence_ref"], "crops": 0,
             "instrument": e["instrument"],
             "attribution_string": e["attribution_string"],
             "condition": e.get("attribution_condition")}
            for e in licences["corpus_licences"])
    summary = "\n".join(
        f"* `{item['id']}` - {item['description']}"
        for item in shortfalls["items"]) or "* none"
    worldcover_versions = sorted({r["worldcover_version"] for r in rows})
    min_distance = split_result.min_inter_split_distance_m
    return _distribution_banner(stamp) + CARD_TEMPLATE.format(
        pilot_name=pilot_name, total=len(rows), crop_px="1024x1024",
        gsd=CANONICAL_GSD_M, shards=len(shards), shard_size=SHARD_SIZE,
        block_counts=json.dumps(stats["block"], sort_keys=True),
        family_counts=json.dumps(stats["family"], sort_keys=True),
        season_counts=json.dumps(stats["season"], sort_keys=True),
        cap_rejections=json.dumps(
            {name: sum(dict(c.rejections).get(name, 0) for c in alloc.cells)
             for name in CAP_NAMES}, sort_keys=True),
        worldcover_version=", ".join(worldcover_versions),
        entropy_bits=TRANSITION_ENTROPY_BITS,
        transition_fraction=stats["transition_fraction"],
        scene_model_id=scene_model_id,
        eval_cap=split_result.eval_cap,
        five_percent=int(len(rows) * 0.05),
        min_distance=("no cross-split pair within the search radius"
                      if min_distance is None else f"{min_distance:.0f} m"),
        buffer_m=int(BUFFER_M),
        qc_gap_count=len(QC_GAPS),
        shortfall_summary=summary,
        attributions="\n".join(sorted(set(attributions))) or "* none recorded",
        obligations=_obligation_lines(obligations),
    )


@dataclass(frozen=True)
class PackageResult:
    out_dir: Path
    rows: int
    shards: tuple[ShardRecord, ...]
    files: tuple[str, ...]


def package(candidates: Sequence, *, cover, scene, seasons, splits, ccr,
            alloc, split_result, season_shortfalls, registry, probe_store,
            licence_store, out_dir: Path, crops_root: Path,
            scene_model_id: str, uses: Sequence[str] = DEFAULT_USES,
            shard_size: int = SHARD_SIZE) -> PackageResult:
    out_dir = Path(out_dir)
    # Derived from `uses` BEFORE anything is written, so a build whose rights
    # cannot be named produces no directory at all.
    stamp = build_stamp(profile_for_uses(uses))

    # A directory called "release" is how a private corpus gets mistaken for a
    # published one months later, by someone who never saw this code. Refused
    # structurally rather than left to whoever wires the call.
    if not stamp["distributable"] and out_dir.name.lower() in _RELEASE_DIR_NAMES:
        raise PackagingRefused(
            f"refusing to write a {stamp['build_profile']!r} build into a "
            f"directory named {out_dir.name!r}: this package is not "
            "distributable and must not be named or described as a release. "
            "Use a neutral directory name such as 'private'.")

    out_dir.mkdir(parents=True, exist_ok=True)
    rows = build_rows(candidates, cover=cover, scene=scene, seasons=seasons,
                      splits=splits, ccr=ccr)
    gate = verify_release_ready(registry, probe_store, rows, uses=uses)
    gate["build"] = dict(stamp)

    shards = write_shards(rows, out_dir / "shards", crops_root=crops_root,
                          shard_size=shard_size)
    write_metadata_table(rows, out_dir / "metadata.parquet")

    licences = licence_manifest(registry, licence_store,
                                [r["licence_ref"] for r in rows], uses=uses,
                                scene_model_id=scene_model_id)
    gaps = ccr_gaps([ccr[r["crop_id"]] for r in rows])
    shortfalls = shortfall_report(alloc, season_shortfalls, split_result, gaps)

    documents = {
        "gate.json": gate,
        "licences.json": licences,
        "attribution.json": {"obligations": list(
            attribution_obligations(registry, rows))},
        "sources.json": source_route_manifest(registry, rows),
        "qc_report.json": qc_report(candidates, alloc, split_result, rows),
        "distribution.json": distribution_stats(rows),
        "splits.json": split_manifest(split_result),
        "shortfalls.json": shortfalls,
        # Its own manifest, not only a field inside gate.json: a reader
        # looking at an unfamiliar directory should be able to answer "may
        # this be published?" from one file.
        "build.json": dict(stamp),
        "shards.json": {"shard_size": shard_size,
                        "shards": [{"name": s.name, "sha256": s.sha256,
                                    "bytes": s.bytes, "crops": len(s.crop_ids)}
                                   for s in shards]},
    }
    for name, payload in documents.items():
        (out_dir / name).write_text(json.dumps(payload, indent=2, sort_keys=True,
                                               default=str) + "\n")
    (out_dir / "DATASET_CARD.md").write_text(dataset_card(
        rows=rows, alloc=alloc, split_result=split_result,
        shortfalls=shortfalls, licences=licences, shards=shards,
        scene_model_id=scene_model_id, registry=registry, stamp=stamp))

    files = tuple(sorted(list(documents) + ["metadata.parquet", "DATASET_CARD.md"]))
    return PackageResult(out_dir=out_dir, rows=len(rows), shards=shards,
                         files=files)
