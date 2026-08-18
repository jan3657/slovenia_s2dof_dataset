"""Pure logic for the dem_v1 sidecar index (spec v4 §7, Copernicus GLO-30).

Maps one enrichment record (corpus/enrichment_64k_dem/{crop_id}.json) to one
index row. Payload columns: elevation_m (record's elevation_p50_m), relief_m,
slope_p50_deg, terrain_class (spec §7 slope table), valid_fraction. The
record's own terrain_bin is carried as terrain_bin_source for cross-checking;
the spec table is authoritative.
"""
from __future__ import annotations

import math

VERSION = "dem_v1.0"

#: spec §7: flat < 2.5° ≤ rolling < 8.0° ≤ hilly < 14.5° ≤ steep
SLOPE_BINS = (2.5, 8.0, 14.5)
TERRAIN_CLASSES = ("flat", "rolling", "hilly", "steep")

PAYLOAD_COLUMNS = ["elevation_m", "relief_m", "slope_p50_deg",
                   "terrain_class", "valid_fraction", "terrain_bin_source"]

_METRIC_FIELDS = ("elevation_p50_m", "relief_m", "slope_p50_deg")


def terrain_class(slope_p50_deg: float) -> str:
    for cls, upper in zip(TERRAIN_CLASSES, SLOPE_BINS):
        if slope_p50_deg < upper:
            return cls
    return TERRAIN_CLASSES[-1]


def _empty_payload() -> dict:
    return {"elevation_m": math.nan, "relief_m": math.nan,
            "slope_p50_deg": math.nan, "terrain_class": "",
            "valid_fraction": math.nan, "terrain_bin_source": ""}


def record_to_row(crop_id: str, record: dict | None, checksum: str,
                  config_hash: str) -> dict:
    """Classify one enrichment record into a contract index row.

    ``record is None`` means the source JSON does not exist → ``missing``.
    Structural or measurement failures are terminal → ``rejected``.
    """
    row = {"crop_id": crop_id, "status": "usable", "reason": "",
           "version": VERSION, "checksum": checksum,
           "build_config_hash": config_hash, **_empty_payload()}

    def reject(reason: str) -> dict:
        row.update(status="rejected", reason=reason, checksum=checksum)
        return row

    if record is None:
        row.update(status="missing", reason="no_source_record", checksum="")
        return row
    slot = (record.get("slots") or {}).get("terrain")
    if not slot:
        return reject("no_terrain_slot")
    meas = slot.get("measurement")
    if not meas:
        return reject("no_measurement")
    vals = {f: meas.get(f) for f in _METRIC_FIELDS}
    if any(v is None or not math.isfinite(v) for v in vals.values()):
        return reject("invalid_measurement")
    vf = meas.get("valid_fraction")
    if not vf:  # None or 0.0: no valid DEM samples under the footprint
        return reject("no_valid_dem_samples")

    row.update(
        elevation_m=float(vals["elevation_p50_m"]),
        relief_m=float(vals["relief_m"]),
        slope_p50_deg=float(vals["slope_p50_deg"]),
        terrain_class=terrain_class(float(vals["slope_p50_deg"])),
        valid_fraction=float(vf),
        terrain_bin_source=(slot.get("interpretation") or {})
                           .get("terrain_bin") or "",
    )
    return row
