"""Offline tests for the range-read spike's classification logic.

The spike itself touches the network; only its pure logic is unit-tested.
    python -m pytest data/aerial/tests/test_range_spike.py -v
"""
from __future__ import annotations

from data.aerial.probe.range_spike import RangeTrial, classify_range_result, summarise


def test_full_partial_content_is_ok():
    assert classify_range_result(206, 1_048_576, 1_048_576, None) == "ok"


def test_short_read_is_truncated():
    assert classify_range_result(206, 8_388_608, 4_096, None) == "truncated"


def test_proxy_5xx_is_proxy_error():
    assert classify_range_result(503, 1_048_576, 0, "503 from proxy") == "proxy_error"


def test_200_with_whole_object_means_range_ignored():
    # Server answered 200 and sent more than asked: it ignored the Range header.
    assert classify_range_result(200, 65_536, 5_000_000, None) == "range_ignored"


def test_no_status_is_network_error():
    assert classify_range_result(None, 65_536, 0, "connection reset") == "network_error"


def _trial(label, size, verdict):
    return RangeTrial(label=label, url="https://x/y.tif", size_bytes=size,
                      status=206, received=size, elapsed_s=0.1, verdict=verdict, error=None)


def test_summarise_reports_largest_success_and_first_failure():
    trials = [
        _trial("64K", 65_536, "ok"),
        _trial("1M", 1_048_576, "ok"),
        _trial("8M", 8_388_608, "truncated"),
        _trial("32M", 33_554_432, "proxy_error"),
    ]
    s = summarise(trials)
    assert s["max_ok_bytes"] == 1_048_576
    assert s["first_failure_bytes"] == 8_388_608
    assert s["ranges_supported"] is True
    assert s["verdicts"]["ok"] == 2


def test_summarise_when_nothing_succeeds():
    trials = [_trial("64K", 65_536, "proxy_error")]
    s = summarise(trials)
    assert s["max_ok_bytes"] == 0
    assert s["first_failure_bytes"] == 65_536
    assert s["ranges_supported"] is False
