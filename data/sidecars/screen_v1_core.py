"""Pure logic for the screen_v1 sidecar index (spec v4 §8).

Flags-only QA sidecar derived from the post-export HR screening pass
(sd35_v1/screen_flags.parquet). It never alters the frozen HR image, the
split, or the original QC state; the payload is the flag record itself, so
every screened crop is ``usable`` regardless of what the flags say. The
``reasons`` payload column (flag reason codes) is distinct from the
contract's ``reason`` (sidecar status reason).
"""
from __future__ import annotations

import pandas as pd

from data.sidecars import contract

VERSION = "screen_v1.0"

FLAG_COLUMNS = ["f_decode_error", "f_near_blank", "f_saturated",
                "f_uniform_texture", "flagged"]
PAYLOAD_COLUMNS = FLAG_COLUMNS + ["reasons", "quality_score"]


def _row_checksum(rec: dict) -> str:
    return contract.sha256_bytes(contract.canonical_json(rec).encode())


def build_screen_index(crop_ids, screen_flags: pd.DataFrame,
                       config_hash: str) -> pd.DataFrame:
    """One explicit row per HR crop_id; crops absent from the screening
    table become ``missing``/``no_screen_record``."""
    flags = screen_flags.set_index("crop_id", verify_integrity=True)
    rows = []
    for crop_id in crop_ids:
        base = {"crop_id": crop_id, "version": VERSION,
                "build_config_hash": config_hash}
        if crop_id not in flags.index:
            rows.append({**base, "status": "missing",
                         "reason": "no_screen_record", "checksum": "",
                         **{c: None for c in PAYLOAD_COLUMNS}})
            continue
        rec = flags.loc[crop_id, PAYLOAD_COLUMNS].to_dict()
        payload = {c: bool(rec[c]) for c in FLAG_COLUMNS}
        payload["reasons"] = str(rec["reasons"])
        payload["quality_score"] = float(rec["quality_score"])
        rows.append({**base, "status": "usable", "reason": "",
                     "checksum": _row_checksum({"crop_id": crop_id,
                                                **payload}),
                     **payload})
    return pd.DataFrame(rows)
