"""The export's own logic: split inheritance, schema refusal, hardlinking.

The labelling stages it orchestrates are the real pipeline modules with their
own suites; what is new here is only how the two halves of the table meet.
"""
from dataclasses import dataclass

import pandas as pd
import pytest

from scripts.export_sd35_v1 import (
    align_columns, hardlink_images, inherit_splits,
)


@dataclass
class _Crop:
    crop_id: str
    split_block_id: str


def _m1(rows):
    return pd.DataFrame(rows, columns=["crop_id", "split_block_id", "split"])


def test_inherit_splits_takes_m1_block_split_and_defaults_new_blocks_to_train():
    m1 = _m1([("a", "blk1", "val"), ("b", "blk1", "val"), ("c", "blk2", "test")])
    pool = [_Crop("x", "blk1"), _Crop("y", "blk2"), _Crop("z", "blk9")]
    assert inherit_splits(pool, m1) == {"x": "val", "y": "test", "z": "train"}


def test_align_columns_reorders_to_m1_and_refuses_drift():
    m1 = pd.DataFrame({"a": [1], "b": [2]})
    assert list(align_columns(pd.DataFrame({"b": [3], "a": [4]}), m1).columns) \
        == ["a", "b"]
    with pytest.raises(SystemExit, match="schema drift"):
        align_columns(pd.DataFrame({"a": [1], "c": [2]}), m1)


def test_hardlink_images_links_once_and_counts_reruns(tmp_path):
    store, out = tmp_path / "store", tmp_path / "out"
    (store / "crops").mkdir(parents=True)
    (store / "crops/one.png").write_bytes(b"png")
    stats = hardlink_images(["crops/one.png"], store, out)
    assert stats == {"linked": 1, "already_present": 0}
    assert (out / "crops/one.png").stat().st_ino \
        == (store / "crops/one.png").stat().st_ino
    assert hardlink_images(["crops/one.png"], store, out) \
        == {"linked": 0, "already_present": 1}
