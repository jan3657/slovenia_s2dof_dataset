"""Probe record store and route_probed computation.

    python -m pytest data/aerial/tests/test_probe_runner.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import (
    CorruptProbeRecordError,
    ProbeRecord,
    ProbeStore,
    compute_route_probed,
    probe_path,
)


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


# --- Fix round 1 (review findings) -----------------------------------------
#
# IMPORTANT 1: any verification value other than the literal "pending" was
# previously treated as eligible to pass, including "", None, "VERIFIED",
# malformed text, and whitespace-padded near-misses of "pending" itself.
# compute_route_probed must now fail closed: only "verified_YYYY-MM-DD"
# passes.

@pytest.mark.parametrize("verification", [
    "", None, "VERIFIED", "verified_not_a_date", "pending ", " pending",
])
def test_non_verified_format_blocks_route_probed_even_with_all_checks_passing(verification):
    assert compute_route_probed(_all_gating(), verification=verification) is False


def test_properly_formed_verified_date_still_passes():
    """Regression guard: the fail-closed rule must not also reject the one
    value that is supposed to be eligible."""
    assert compute_route_probed(_all_gating(), verification="verified_2026-07-29") is True


# IMPORTANT 2: duplicate CheckResult entries for the same gating check name
# used to resolve last-wins via a dict comprehension, so a failing entry
# could be silently shadowed by a later passing one for the same name.

def test_duplicate_gating_check_fail_then_pass_still_blocks_route_probed():
    name = GATING_CHECKS[0]
    checks = [CheckResult(name=name, status="fail")] + _all_gating()
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


def test_duplicate_gating_check_pass_then_fail_still_blocks_route_probed():
    name = GATING_CHECKS[0]
    checks = _all_gating() + [CheckResult(name=name, status="fail")]
    assert compute_route_probed(checks, verification="verified_2026-07-29") is False


# IMPORTANT 3: writes were not atomic, and a corrupt record on disk raised a
# bare, unhandled JSONDecodeError out of .history()/.latest() instead of a
# named, identifiable error.

def test_corrupt_record_raises_named_error_naming_the_file(tmp_path):
    store = ProbeStore(tmp_path)
    path = store.write(_record())
    path.write_text("{not valid json")

    with pytest.raises(CorruptProbeRecordError) as exc_info:
        store.history("us_naip", "naip_visualization", "s3_cog")
    assert str(path) in str(exc_info.value)

    with pytest.raises(CorruptProbeRecordError):
        store.latest("us_naip", "naip_visualization", "s3_cog")


def test_atomic_write_leaves_no_partial_file_on_failure(tmp_path, monkeypatch):
    store = ProbeStore(tmp_path)

    def boom(*_args, **_kwargs):
        raise OSError("simulated crash during rename")

    monkeypatch.setattr("data.aerial.probe.runner.os.replace", boom)

    with pytest.raises(OSError):
        store.write(_record())

    final_path = probe_path(tmp_path, "us_naip", "naip_visualization", "s3_cog",
                            "run_2026-07-29T00-00-00Z")
    assert not final_path.exists()
    # No temp file left behind in the target directory either.
    assert list(final_path.parent.glob("*")) == []


# MINOR: probe_path did no id sanitization, so a source_id like "../../etc"
# could escape the probes root, and a leading-slash id made Path.__truediv__
# discard root entirely.

def test_probe_path_rejects_path_traversal_in_id():
    with pytest.raises(ValueError):
        probe_path(Path("/tmp/probes"), "../../etc", "naip_visualization",
                  "s3_cog", "run_2026-07-29T00-00-00Z")


def test_probe_path_rejects_absolute_id():
    with pytest.raises(ValueError):
        probe_path(Path("/tmp/probes"), "/etc/passwd", "naip_visualization",
                  "s3_cog", "run_2026-07-29T00-00-00Z")


def test_store_write_rejects_traversal_route_id(tmp_path):
    record = _record()
    escaping = ProbeRecord(run_id=record.run_id, source_id=record.source_id,
                           product_id=record.product_id, route_id="../../escape",
                           started_utc=record.started_utc, checks=record.checks,
                           route_probed=record.route_probed)
    with pytest.raises(ValueError):
        ProbeStore(tmp_path).write(escaping)
