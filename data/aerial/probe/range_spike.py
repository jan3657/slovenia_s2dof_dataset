"""Proxy / COG range-read diagnostic (design §13 question 6).

Answers whether this environment's proxy passes multi-MB HTTP range requests,
which is how NAIP, PNOA, LINZ and swisstopo all deliver. Run:

    python -m data.aerial.probe.range_spike
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence

import certifi
import requests

# Public Sentinel-2 L2A COG on AWS open data (sentinel-cogs bucket), read
# directly over HTTPS with no credentials, purely to exercise Range handling.
# Verified live 2026-07-29: HTTP HEAD -> 200, Content-Length=224010838,
# Accept-Ranges: bytes, Server: AmazonS3.
DEFAULT_URL = (
    "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/"
    "33/T/UM/2023/6/S2A_33TUM_20230602_0_L2A/B02.tif"
)

SIZES = [
    ("64K", 65_536),
    ("256K", 262_144),
    ("1M", 1_048_576),
    ("4M", 4_194_304),
    ("8M", 8_388_608),
    ("16M", 16_777_216),
    ("32M", 33_554_432),
]


@dataclass(frozen=True)
class RangeTrial:
    label: str
    url: str
    size_bytes: int
    status: int | None
    received: int
    elapsed_s: float
    verdict: str
    error: str | None


def classify_range_result(
    status: int | None, requested: int, received: int, error: str | None
) -> str:
    """Classify one range request. Pure — no I/O."""
    if status is None:
        return "network_error"
    if status >= 500:
        return "proxy_error"
    if status == 200 and received > requested:
        return "range_ignored"
    if status in (200, 206) and received < requested:
        return "truncated"
    if status in (200, 206):
        return "ok"
    return "proxy_error"


def _one(label: str, url: str, size: int, timeout: float = 60.0) -> RangeTrial:
    headers = {"Range": f"bytes=0-{size - 1}"}
    t0 = time.monotonic()
    try:
        r = requests.get(url, headers=headers, timeout=timeout,
                         verify=certifi.where(), stream=True)
        body = r.content
        elapsed = time.monotonic() - t0
        verdict = classify_range_result(r.status_code, size, len(body), None)
        return RangeTrial(label, url, size, r.status_code, len(body), elapsed, verdict, None)
    except Exception as exc:  # noqa: BLE001 - the spike must record every failure mode
        return RangeTrial(label, url, size, None, 0, time.monotonic() - t0,
                          classify_range_result(None, size, 0, str(exc)), str(exc))


def run_spike(trials: Sequence[tuple[str, str, int]]) -> list[RangeTrial]:
    return [_one(label, url, size) for label, url, size in trials]


def summarise(trials: Sequence[RangeTrial]) -> dict:
    ok = [t.size_bytes for t in trials if t.verdict == "ok"]
    bad = [t.size_bytes for t in trials if t.verdict != "ok"]
    verdicts: dict[str, int] = {}
    for t in trials:
        verdicts[t.verdict] = verdicts.get(t.verdict, 0) + 1
    return {
        "max_ok_bytes": max(ok) if ok else 0,
        "first_failure_bytes": min(bad) if bad else None,
        "verdicts": verdicts,
        "ranges_supported": bool(ok),
    }


def main() -> None:
    trials = run_spike([(lbl, DEFAULT_URL, n) for lbl, n in SIZES])
    out = {"url": DEFAULT_URL,
           "trials": [asdict(t) for t in trials],
           "summary": summarise(trials)}
    for t in trials:
        print(f"  {t.label:>5s} status={t.status} recv={t.received:>10d} "
              f"{t.elapsed_s:6.2f}s -> {t.verdict}")
    print(json.dumps(out["summary"], indent=2))
    dest = Path("data/aerial/sources/probes/_spikes")
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"range_read_{time.strftime('%Y-%m-%d', time.gmtime())}.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
