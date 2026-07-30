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
import tarfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from data.aerial.corpus.allocate import CAP_NAMES
from data.aerial.corpus.ccr import CANONICAL_GSD_M, ccr_gaps, ccr_to_json
from data.aerial.corpus.label_cover import (
    MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS,
)
from data.aerial.corpus.splits import BUFFER_M, MAX_BALANCE_TV
from data.aerial.gate import DEFAULT_USES, release_ready

SHARD_SIZE = 2_000
SHARD_NAME = "crops-{index:05d}.tar"
# Fixed tar member metadata: shards must be byte-reproducible, and mtime, uid
# and umask are exactly the things that would otherwise vary between runs.
_TAR_MODE = 0o644


class PackagingRefused(RuntimeError):
    """Packaging found a reason the corpus may not be written as a release."""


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
        with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tar:
            for row in chunk:
                # `.json` before `.png` so the whole member list is sorted:
                # WebDataset groups by basename and does not care, but a
                # sorted listing is one less thing that can differ per run.
                sidecar = json.dumps(dict(row), sort_keys=True).encode()
                _tar_add(tar, f"{row['crop_id']}.json", sidecar)
                png = (Path(crops_root) / row["png_path"]).read_bytes()
                _tar_add(tar, f"{row['crop_id']}.png", png)
        blob = path.read_bytes()
        shards.append(ShardRecord(name=name,
                                  crop_ids=tuple(r["crop_id"] for r in chunk),
                                  sha256=hashlib.sha256(blob).hexdigest(),
                                  bytes=len(blob)))
    return tuple(shards)


def write_metadata_table(rows: Sequence[Mapping], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["crop_id"])
    columns = list(ordered[0]) if ordered else []
    table = pa.table({c: [r[c] for r in ordered] for c in columns})
    pq.write_table(table, path)
    return path
