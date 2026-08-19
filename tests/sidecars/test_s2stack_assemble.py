import json

import pandas as pd
import pytest

from data.sidecars import s2stack_assemble as asm


def result(crop_id, status="ok", reason="", n_valid=10, suspect=False):
    return {
        "crop_id": crop_id, "status": status, "reason": reason,
        "version": "s2stack_v1.0", "n_valid_frames": n_valid,
        "n_burst_valid": min(n_valid, 6),
        "n_anchor_valid": max(0, n_valid - 6),
        "change_suspect": suspect, "s2_crs": "EPSG:32633",
        "mgrs_tile": "33TVM", "median_abs_days_from_reference": 5.0,
        "payload_path": f"npz/{crop_id}.npz",
        "payload_sha256": "ab" * 32, "payload_bytes": 1_500_000,
        "frames": [], "seconds": 40.0,
    }


@pytest.fixture()
def build_dir(tmp_path):
    rdir = tmp_path / "results"
    rdir.mkdir()
    for i in range(8):
        r = result(f"crop_{i:03d}")
        if i == 6:
            r.update(status="degraded", reason="partial_stack", n_valid=5)
        if i == 7:
            r.update(status="rejected", reason="pre_s2_epoch", n_valid=0)
        (rdir / f"crop_{i:03d}.json").write_text(json.dumps(r))
    return tmp_path


@pytest.fixture()
def crops():
    return pd.DataFrame({
        "crop_id": [f"crop_{i:03d}" for i in range(8)],
        "source_id": ["s"] * 8,
        "ref_date": ["2023-07-02"] * 8,
        "ref_date_source": ["acquisition_metadata"] * 8,
        "ref_date_precision": ["day"] * 8,
    })


class TestAssemble:
    def test_index_and_report(self, build_dir, crops):
        index, report = asm.assemble(build_dir, crops)
        assert len(index) == 8
        assert set(index.columns) >= {
            "crop_id", "status", "reason", "valid_frame_count",
            "change_suspect", "median_abs_days_from_reference", "ref_date",
            "ref_date_source", "ref_date_precision", "s2_crs", "mgrs_tile",
            "payload_path", "payload_sha256", "payload_bytes", "version"}
        assert report["version"] == "s2stack_v1.0"
        assert report["status_counts"] == {"ok": 6, "degraded": 1,
                                           "rejected": 1}
        assert report["ok_rate"] == pytest.approx(6 / 8)
        assert report["n_crops"] == 8
        assert report["reasons"] == {"partial_stack": 1, "pre_s2_epoch": 1}
        assert report["build_passed"] is False        # 75% < 80% hard floor
        assert report["meets_target"] is False
        # keys are SOURCES, values their ok rate — not statuses
        assert report["by_source_ok_rate"] == {"s": pytest.approx(0.75)}

    def test_gates(self, build_dir, crops):
        _, report = asm.assemble(build_dir, crops)
        assert report["ok_rate_floor"] == 0.80
        assert report["ok_rate_target"] == 0.90

    def test_census_failure_on_missing_crop(self, build_dir, crops):
        extra = crops.copy()
        extra.loc[len(extra)] = ["crop_extra", "s", "2023-07-02",
                                 "acquisition_metadata", "day"]
        with pytest.raises(asm.CensusError, match="crop_extra"):
            asm.assemble(build_dir, extra)

    def test_census_failure_on_unknown_result(self, build_dir, crops):
        with pytest.raises(asm.CensusError, match="crop_007"):
            asm.assemble(build_dir, crops.iloc[:7])

    def test_every_row_has_explicit_status(self, build_dir, crops):
        index, _ = asm.assemble(build_dir, crops)
        assert index.status.isin(["ok", "degraded", "rejected"]).all()
        rejected = index[index.status == "rejected"]
        assert (rejected.reason != "").all()
