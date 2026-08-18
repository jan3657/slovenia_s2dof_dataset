import pandas as pd

from data.sidecars import contract
from data.sidecars.screen_v1_core import build_screen_index


def _flags():
    return pd.DataFrame({
        "crop_id": ["a", "b"],
        "f_decode_error": [False, False],
        "f_near_blank": [False, True],
        "f_saturated": [False, False],
        "f_uniform_texture": [False, True],
        "flagged": [False, True],
        "reasons": ["", "near_blank,uniform_texture"],
        "quality_score": [0.98, 0.12],
        "luma_mean": [64.0, 250.0],  # metric column: must not leak through
    })


def test_every_crop_accounted_and_validates():
    out = build_screen_index(["a", "b", "c"], _flags(), config_hash="cd" * 32)
    contract.validate_index(out)
    by = out.set_index("crop_id")
    assert by.loc["a", "status"] == "usable"
    assert by.loc["b", "status"] == "usable"  # flagged crops still usable rows
    assert bool(by.loc["b", "flagged"]) is True
    assert by.loc["c", "status"] == "missing"
    assert by.loc["c", "reason"] == "no_screen_record"


def test_flags_only_no_metric_columns():
    out = build_screen_index(["a"], _flags(), config_hash="cd" * 32)
    assert "luma_mean" not in out.columns


def test_checksum_deterministic_and_content_bound():
    a = build_screen_index(["a"], _flags(), "cd" * 32)
    b = build_screen_index(["a"], _flags(), "cd" * 32)
    assert a.loc[0, "checksum"] == b.loc[0, "checksum"]
    mutated = _flags()
    mutated.loc[0, "flagged"] = True
    c = build_screen_index(["a"], mutated, "cd" * 32)
    assert c.loc[0, "checksum"] != a.loc[0, "checksum"]
