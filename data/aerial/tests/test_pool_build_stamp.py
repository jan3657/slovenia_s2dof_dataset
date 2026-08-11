"""The pool carries the profile it was built under, and a resume must honour it.

A pool is the record of which crops were selected through which gate. Resuming
one under a DIFFERENT profile would launder it: a pool discovered under
`private_research` (gated on research use alone) could be re-entered as a
`release` build and its crops packaged for publication, having never passed a
redistribution gate at any point.

So the stamp travels with the pool, and a resume whose profile disagrees is
refused. Upgrading is refused for the reason above. Downgrading is refused too
- a release pool resumed privately would silently produce a corpus stamped
undistributable from crops that were in fact cleared for release, which is not
harmful but IS a false record, and the two cases are not worth distinguishing
in code that exists to keep the record true.
"""
from __future__ import annotations

import json

import pytest

from data.aerial.corpus.plan_pool import PoolResult, read_pool_stamp, write_pool


def _pool() -> PoolResult:
    return PoolResult(entries=(), refusals=(), cap_binds={}, shortfalls={})


def test_stamp_round_trips(tmp_path):
    p = tmp_path / "pool.json"
    write_pool(_pool(), p, stamp={"build_profile": "private_research",
                                  "distributable": False,
                                  "intended_uses": ["train_research"]})
    got = read_pool_stamp(p)
    assert got["build_profile"] == "private_research"
    assert got["distributable"] is False


def test_pool_without_a_stamp_reads_as_none(tmp_path):
    """Pools written before this existed must still load - they are handled
    by the caller's compatibility rule, not by inventing a stamp here."""
    p = tmp_path / "pool.json"
    write_pool(_pool(), p)
    assert read_pool_stamp(p) is None


def test_stamp_does_not_disturb_the_pool_payload(tmp_path):
    """The stamp is additive; `read_pool` must be unaffected by it."""
    from data.aerial.corpus.plan_pool import read_pool
    p = tmp_path / "pool.json"
    write_pool(_pool(), p, stamp={"build_profile": "release",
                                  "distributable": True,
                                  "intended_uses": ["train_research",
                                                    "redistribute_pixels_crops"]})
    assert read_pool(p).entries == ()
    payload = json.loads(p.read_text())
    assert "entries" in payload and "build" in payload


def test_resume_under_a_different_profile_is_refused():
    from scripts.smoke_build import check_resumed_pool_profile

    private = {"build_profile": "private_research", "distributable": False,
               "intended_uses": ["train_research"]}
    with pytest.raises(SystemExit, match="private_research"):
        check_resumed_pool_profile(private, "release")


def test_resume_refuses_the_downgrade_too():
    from scripts.smoke_build import check_resumed_pool_profile

    release = {"build_profile": "release", "distributable": True,
               "intended_uses": ["train_research", "redistribute_pixels_crops"]}
    with pytest.raises(SystemExit, match="release"):
        check_resumed_pool_profile(release, "private_research")


def test_matching_profile_is_allowed():
    from scripts.smoke_build import check_resumed_pool_profile

    private = {"build_profile": "private_research", "distributable": False,
               "intended_uses": ["train_research"]}
    check_resumed_pool_profile(private, "private_research")


def test_unstamped_pool_may_only_be_resumed_privately():
    """An unstamped pool cannot be shown to have passed a redistribution gate,
    and absence of evidence is not permission - so it may be resumed for
    private work but never carried into a release build."""
    from scripts.smoke_build import check_resumed_pool_profile

    check_resumed_pool_profile(None, "private_research")
    with pytest.raises(SystemExit, match="(?i)unstamped|no build stamp"):
        check_resumed_pool_profile(None, "release")
