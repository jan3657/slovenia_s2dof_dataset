"""The GDAL read budget must nest INSIDE the group budget.

Two timeouts guard a fetch and they were set in different files, by different
changes, without either knowing the other's arithmetic:

    GDAL   (drivers/transport/gdal_net)  per-request timeout x (1 + retries)
    group  (corpus/fetch)                DEFAULT_GROUP_TIMEOUT_S

Measured on the stalled 2026-08-11 run: GDAL's worst case was
4 x 300 s + 3 x 2 s = 1206 s against a 900 s group budget. So a wedged read
could never resolve itself inside its own group. It always ran until the group
gave up, and `one_group` then RETIRES that host's permit rather than releasing
it - `workers` of those retire a host's whole capacity. The run showed +18
crops in one ten-minute window and +0 in the next two while 56 threads queued
for permits that could not come back.

The ordering is what makes this a bug rather than a tuning choice. If GDAL
gives up first, the read fails, the permit is RELEASED, and the breaker sees a
real timeout it can act on. If the group gives up first, the permit is
retired and the failure is attributed to the group rather than the host. Same
wall-clock, opposite bookkeeping.
"""
from __future__ import annotations

from data.aerial.corpus.fetch import DEFAULT_GROUP_TIMEOUT_S
from data.aerial.drivers.transport import gdal_net


def gdal_worst_case_s() -> float:
    """Longest a single GDAL network read can take before it gives up."""
    attempts = 1 + gdal_net.GDAL_HTTP_MAX_RETRY
    return (attempts * gdal_net.GDAL_HTTP_TIMEOUT_S
            + gdal_net.GDAL_HTTP_MAX_RETRY * gdal_net.GDAL_HTTP_RETRY_DELAY_S)


def test_gdal_gives_up_before_the_group_does():
    assert gdal_worst_case_s() < DEFAULT_GROUP_TIMEOUT_S, (
        f"GDAL worst case {gdal_worst_case_s()}s >= group budget "
        f"{DEFAULT_GROUP_TIMEOUT_S}s: a wedged read can never fail inside its "
        "own group, so it always costs the full group budget AND retires the "
        "host permit instead of releasing it")


def test_the_margin_is_not_hairline():
    """A read that gives up one second before the group does still leaves no
    room to record the failure and release the permit."""
    assert DEFAULT_GROUP_TIMEOUT_S - gdal_worst_case_s() >= 120


def test_per_request_timeout_stays_generous():
    """The margin must not be bought by making single reads impatient.
    SWISSIMAGE at 0.1 m and NAIP quads are genuinely slow but healthy, which
    is why the per-request value is what it is - buy the margin from RETRIES
    instead."""
    assert gdal_net.GDAL_HTTP_TIMEOUT_S >= 300


def test_at_least_one_retry_survives():
    """Retries exist to ride out a single dropped connection to a public
    bucket. Cutting them to zero would turn every blip into a lost crop."""
    assert gdal_net.GDAL_HTTP_MAX_RETRY >= 1
