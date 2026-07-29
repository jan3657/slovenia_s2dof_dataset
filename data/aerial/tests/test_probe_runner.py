"""Probe record store and route_probed computation.

    python -m pytest data/aerial/tests/test_probe_runner.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed


def _all_gating(status="pass"):
    return [CheckResult(name=n, status=status) for n in GATING_CHECKS]


def _record(run_id="run_2026-07-29T00-00-00Z", checks=None, probed=True):
    return ProbeRecord(run_id=run_id, source_id="us_naip", product_id="naip_visualization",
                       route_id="s3_cog", started_utc="2026-07-29T00:00:00Z",
                       checks=checks if checks is not None else _all_gating(),
                       route_probed=probed)


def test_all_gating_checks_passing_yields_route_probed():
    assert compute_route_probed(_all_gating(), verification="verified_2026-07-29") is True


def test_one_failing_gating_check_blocks_route_probed():
    checks = _all_gating()
    checks[2] = CheckResult(name=GATING_CHECKS[2], status="fail", detail="bad bands")
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


def test_a_missing_gating_check_blocks_route_probed():
    assert compute_route_probed(_all_gating()[:-1], verification="verified_2026-07-29") is False


def test_skipped_gating_check_blocks_route_probed():
    checks = _all_gating()
    checks[0] = CheckResult(name=GATING_CHECKS[0], status="skip")
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


def test_pending_route_can_never_be_probed_even_with_all_checks_passing():
    """The plan's hard guarantee, enforced in code (design §4)."""
    assert compute_route_probed(_all_gating(), verification="pending") is False


def test_non_gating_failure_does_not_block_route_probed():
    """overview_fidelity may fail without disqualifying the route; it demotes
    quality instead (design §8.2, §8.5)."""
    checks = _all_gating() + [CheckResult(name="overview_fidelity", status="fail")]
    assert compute_route_probed(checks, verification="verified_2026-07-29") is True


def test_store_writes_and_reads_back_a_record(tmp_path):
    store = ProbeStore(tmp_path)
    path = store.write(_record())
    assert path.exists()
    got = store.latest("us_naip", "naip_visualization", "s3_cog")
    assert got is not None and got.run_id == "run_2026-07-29T00-00-00Z"
    assert got.route_probed is True


def test_latest_returns_the_most_recent_run(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(_record(run_id="run_2026-07-01T00-00-00Z"))
    store.write(_record(run_id="run_2026-07-29T00-00-00Z"))
    assert store.latest("us_naip", "naip_visualization", "s3_cog").run_id == \
        "run_2026-07-29T00-00-00Z"


def test_history_is_ordered_oldest_first(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(_record(run_id="run_2026-07-29T00-00-00Z"))
    store.write(_record(run_id="run_2026-07-01T00-00-00Z"))
    assert [r.run_id for r in store.history("us_naip", "naip_visualization", "s3_cog")] == [
        "run_2026-07-01T00-00-00Z", "run_2026-07-29T00-00-00Z"]


def test_latest_is_none_when_no_record_exists(tmp_path):
    assert ProbeStore(tmp_path).latest("x", "y", "z") is None


def test_records_are_written_under_source_product_route(tmp_path):
    store = ProbeStore(tmp_path)
    path = store.write(_record())
    rel = path.relative_to(tmp_path)
    assert rel.parts[:3] == ("us_naip", "naip_visualization", "s3_cog")


def test_check_metrics_survive_a_round_trip(tmp_path):
    store = ProbeStore(tmp_path)
    checks = _all_gating() + [
        CheckResult(name="overview_fidelity", status="pass",
                    metrics={"psnr_db": 51.2, "classification": "safe"})]
    store.write(_record(checks=checks))
    got = store.latest("us_naip", "naip_visualization", "s3_cog")
    fid = next(c for c in got.checks if c.name == "overview_fidelity")
    assert fid.metrics["classification"] == "safe"
    assert fid.metrics["psnr_db"] == pytest.approx(51.2)
