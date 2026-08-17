"""Sustained direct-IPv6 soak against the dualstack COG endpoint — proxies
explicitly disabled. Confirms the 2026-08-17 single-stream measurements hold
at fleet concurrency before Phase 2 commits to this data plane.

    python scripts/sidecar_s2_soak.py --minutes 60 --streams 16
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT
from data.sidecars.soak_core import pick_range, summarize

OUT = SIDECAR_ROOT / "s2_census"
NO_PROXY = {"http": None, "https": None}


def worker(urls: list[str], deadline: float, seed: int,
           samples: list, lock: threading.Lock) -> None:
    rng = random.Random(seed)
    sess = requests.Session()
    sess.trust_env = False                    # ignore proxy env entirely
    while time.monotonic() < deadline:
        url = rng.choice(urls)
        a, b = pick_range(rng)
        t0 = time.monotonic()
        try:
            r = sess.get(url, headers={"Range": f"bytes={a}-{b}"},
                         proxies=NO_PROXY, timeout=60)
            ok = r.status_code in (200, 206)
            nbytes = len(r.content) if ok else 0
        except Exception:
            ok, nbytes = False, 0
        rec = {"bytes": nbytes, "secs": time.monotonic() - t0, "ok": ok}
        with lock:
            samples.append(rec)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--streams", type=int, default=16)
    args = ap.parse_args()
    urls = json.loads((OUT / "soak_urls.json").read_text())
    if not urls:
        raise SystemExit("no soak urls — run sidecar_s2_census.py first")
    samples: list = []
    lock = threading.Lock()
    t0 = time.monotonic()
    deadline = t0 + args.minutes * 60
    threads = [threading.Thread(target=worker,
                                args=(urls, deadline, i, samples, lock))
               for i in range(args.streams)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    report = summarize(samples, wall_secs=time.monotonic() - t0)
    report.update({"streams": args.streams, "minutes": args.minutes,
                   "n_urls": len(urls)})
    (OUT / "soak_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
