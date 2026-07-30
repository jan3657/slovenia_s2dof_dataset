"""The ingest -> selection boundary record (design D7, parent §6).

One row per candidate crop, written as one Parquet table. Ingest fills every
field; the allocator reads them and decides what ships. The dataclass is
frozen and validates on construction, because a row that reaches the allocator
with a footprint that disagrees with its own id, or with no re-fetch record,
is a bug that must surface where it was made rather than in the shipped
corpus.

REJECTED rows are kept, not dropped: design §5 invariant 5 requires every
rejection to carry its reason, and a QC report that only counts survivors
cannot be audited.

Field notes for the two columns whose meaning is not self-evident:

  * `admin_region` is the FIRST-LEVEL SUB-NATIONAL unit the crop falls in -
    US state, CH canton, DE Landkreis, AT Bundesland, IT/ES provincia, NL
    provincie, NZ region, SI statistical region (NUTS-3) - written
    `"<country>-<unit>"`. It is NEVER the country. The allocator caps any one
    region at 20% of a block's target, so a country-level value would cap a
    single-country block at 20% of its own target and make it infeasible by
    construction. `corpus.attribution.admin_region_for` derives it from a
    tile-id decode where the source carries one and from the crop centroid
    against an admin boundary layer otherwise, and raises rather than
    falling back to the country.
  * `survey_id` is programme x admin_region x acquisition year, so one flight
    campaign cannot carry a block.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from data.aerial.corpus.lattice import LatticeError, cell_bbox, crop_cell_from_id
from data.aerial.grid.resample import MIN_VALID_FRACTION
from data.aerial.types import ACQUISITION_PRECISIONS, Provenance

BLOCKS = ("si_neighbours", "eu_rest", "naip", "southern")
QC_STATUSES = ("pass", "reject")

# Parent §4 (V1.3): admission binds on native GSD 1.0 m or finer.
MAX_NATIVE_GSD_M = 1.0
_LICENCE_REF_RE = re.compile(r"^[a-z0-9_]+@\d{4}-\d{2}-\d{2}$")
_BBOX_TOL_M = 1e-6


class CandidateError(ValueError):
    pass


class MissingRefetchRecordError(CandidateError):
    """Parent §4 / design §5 invariant 4: a crop with no re-fetch record is a
    bug, not a degraded crop. It is never downgraded to a rejection."""


@dataclass(frozen=True)
class CropCandidate:
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    geo_identity: str
    canonical_crop_hash: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    valid_fraction: float
    qc_status: str
    qc_reasons: tuple[str, ...]
    quality_score: float
    dedup_group: str
    dedup_survivor: bool
    png_path: str
    provenance: Provenance
    licence_ref: str
    route_rendered: bool

    def __post_init__(self) -> None:
        _validate_refetch_record(self.provenance)

        try:
            _, cell = crop_cell_from_id(self.crop_id)
        except LatticeError as exc:
            raise CandidateError(str(exc)) from exc
        if cell.crs != self.crs:
            raise CandidateError(
                f"crs {self.crs!r} disagrees with crop_id {self.crop_id!r} "
                f"({cell.crs!r}); the lattice is defined in the crop's own CRS")
        expected = cell_bbox(cell)
        if any(abs(a - b) > _BBOX_TOL_M for a, b in zip(self.bbox, expected)):
            raise CandidateError(
                f"bbox {self.bbox} disagrees with the footprint crop_id "
                f"{self.crop_id!r} encodes ({expected})")

        if self.block not in BLOCKS:
            raise CandidateError(f"block {self.block!r} not in {BLOCKS}")
        if self.qc_status not in QC_STATUSES:
            raise CandidateError(f"qc_status {self.qc_status!r} not in {QC_STATUSES}")
        if (self.qc_status == "pass") != (len(self.qc_reasons) == 0):
            raise CandidateError(
                f"qc_reasons must be empty iff qc_status == 'pass'; got status "
                f"{self.qc_status!r} with reasons {self.qc_reasons!r} (design §5 "
                f"invariant 5)")
        if self.acquired_precision not in ACQUISITION_PRECISIONS:
            raise CandidateError(
                f"acquired_precision {self.acquired_precision!r} not in "
                f"{ACQUISITION_PRECISIONS}")
        if not (MIN_VALID_FRACTION <= self.valid_fraction <= 1.0):
            raise CandidateError(
                f"valid_fraction {self.valid_fraction} is outside "
                f"[{MIN_VALID_FRACTION}, 1.0]; a crop below the minimum is rejected "
                f"during fetch and never becomes a candidate (design §5 invariant 3)")
        if not (0.0 < self.native_gsd_m <= MAX_NATIVE_GSD_M):
            raise CandidateError(
                f"native_gsd_m {self.native_gsd_m} must be >0 and <= "
                f"{MAX_NATIVE_GSD_M} m (parent §4)")
        if self.delivered_gsd_m <= 0.0:
            raise CandidateError(f"delivered_gsd_m {self.delivered_gsd_m} must be > 0")
        if (self.delivered_gsd_m < self.native_gsd_m
                and not self.native_gsd_m < MAX_NATIVE_GSD_M):
            raise CandidateError(
                f"delivered_gsd_m {self.delivered_gsd_m} is finer than native_gsd_m "
                f"{self.native_gsd_m}, which is not itself finer than the "
                f"{MAX_NATIVE_GSD_M} m admission floor - upsampling into the corpus "
                f"is not permitted (parent §4)")
        if not (0.0 <= self.quality_score <= 1.0):
            raise CandidateError(
                f"quality_score {self.quality_score} must be in [0.0, 1.0]")
        if not _LICENCE_REF_RE.fullmatch(self.licence_ref):
            raise CandidateError(
                f"licence_ref {self.licence_ref!r} must be "
                f"'<licence_id>@<snapshot YYYY-MM-DD>' (parent §6)")


def _validate_refetch_record(prov: Provenance) -> None:
    """Parent §4's re-fetch record, field by field. `source_file_sha256` is
    permitted to be None: a windowed range read never sees the whole file, and
    tile href + window + transform + level still reconstruct the window. Every
    other field is mandatory."""
    for name in ("source_id", "product_id", "route_id", "tile_id", "crs", "licence_ref"):
        if not getattr(prov, name):
            raise MissingRefetchRecordError(
                f"re-fetch record is missing {name}; a crop with no re-fetch record "
                f"is a bug, not a degraded crop (parent §4, design §5 invariant 4)")
    if len(prov.native_window) != 4:
        raise MissingRefetchRecordError(
            f"re-fetch record native_window must be (col_off, row_off, width, height), "
            f"got {prov.native_window!r}")
    if len(prov.transform) != 6:
        raise MissingRefetchRecordError(
            f"re-fetch record transform must have 6 coefficients, got {prov.transform!r}")


_PROVENANCE_TYPE = pa.struct([
    ("source_id", pa.string()), ("product_id", pa.string()), ("route_id", pa.string()),
    ("tile_id", pa.string()), ("native_window", pa.list_(pa.int64(), 4)),
    ("level", pa.int32()), ("transform", pa.list_(pa.float64(), 6)),
    ("crs", pa.string()), ("source_file_sha256", pa.string()),
    ("licence_ref", pa.string()), ("route_rendered", pa.bool_()),
    ("delivered_gsd_m", pa.float64()),
])

CANDIDATE_SCHEMA = pa.schema([
    ("crop_id", pa.string()), ("source_id", pa.string()), ("product_id", pa.string()),
    ("route_id", pa.string()), ("tile_id", pa.string()), ("block", pa.string()),
    ("provider", pa.string()), ("survey_id", pa.string()), ("admin_region", pa.string()),
    ("crs", pa.string()), ("bbox", pa.list_(pa.float64(), 4)),
    ("centroid_lonlat", pa.list_(pa.float64(), 2)),
    ("spatial_cell_id", pa.string()), ("split_block_id", pa.string()),
    ("geo_identity", pa.string()), ("canonical_crop_hash", pa.string()),
    ("native_gsd_m", pa.float64()), ("delivered_gsd_m", pa.float64()),
    ("acquired_start", pa.date32()), ("acquired_end", pa.date32()),
    ("acquired_precision", pa.string()), ("valid_fraction", pa.float64()),
    ("qc_status", pa.string()), ("qc_reasons", pa.list_(pa.string())),
    ("quality_score", pa.float64()), ("dedup_group", pa.string()),
    ("dedup_survivor", pa.bool_()), ("png_path", pa.string()),
    ("provenance", _PROVENANCE_TYPE), ("licence_ref", pa.string()),
    ("route_rendered", pa.bool_()),
])


def _row(c: CropCandidate) -> dict:
    d = {f.name: getattr(c, f.name) for f in dataclasses.fields(c)}
    d["bbox"] = list(c.bbox)
    d["centroid_lonlat"] = list(c.centroid_lonlat)
    d["qc_reasons"] = list(c.qc_reasons)
    prov = dataclasses.asdict(c.provenance)
    prov["native_window"] = list(c.provenance.native_window)
    prov["transform"] = list(c.provenance.transform)
    d["provenance"] = prov
    return d


def to_table(rows: Sequence[CropCandidate]) -> pa.Table:
    return pa.Table.from_pylist([_row(r) for r in rows], schema=CANDIDATE_SCHEMA)


def write_parquet(rows: Sequence[CropCandidate], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    pq.write_table(to_table(rows), tmp, compression="zstd")
    tmp.replace(path)
    return path


def read_parquet(path: Path) -> tuple[CropCandidate, ...]:
    out: list[CropCandidate] = []
    for row in pq.read_table(path).to_pylist():
        prov = dict(row["provenance"])
        prov["native_window"] = tuple(prov["native_window"])
        prov["transform"] = tuple(prov["transform"])
        out.append(CropCandidate(
            **{**row,
               "bbox": tuple(row["bbox"]),
               "centroid_lonlat": tuple(row["centroid_lonlat"]),
               "qc_reasons": tuple(row["qc_reasons"]),
               "provenance": Provenance(**prov)}))
    return tuple(out)
