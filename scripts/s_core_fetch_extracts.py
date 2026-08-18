#!/usr/bin/env python
"""Fetch the dated Geofabrik snapshot set for the osm_store_v2 rebuild.

    python scripts/s_core_fetch_extracts.py [--dest $VEGA_DATA/corpus/osm_pbf]

Same-date snapshots of every extract the corpus touches, with sha256,
Last-Modified and the pbf header's replication timestamp recorded — the
provenance §6 requires and the first store build discarded. Resume-safe:
a complete file at dest is re-hashed, not re-downloaded (downloads land
at .part and rename only when whole).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import requests

EXTRACTS = [
    ("europe/slovenia", "slovenia"),
    ("europe/austria", "austria"),
    ("europe/croatia", "croatia"),
    ("europe/germany", "germany"),
    ("europe/italy", "italy"),
    ("europe/netherlands", "netherlands"),
    ("europe/spain", "spain"),
    ("europe/switzerland", "switzerland"),
    ("australia-oceania/new-zealand", "new-zealand"),
    ("north-america/us", "us"),
]
BASE = "https://download.geofabrik.de"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def header_timestamp(path: Path) -> str:
    """The extract's data vintage from the pbf header (empty if absent)."""
    import osmium
    header = osmium.io.Reader(str(path)).header()
    ts = header.get("osmosis_replication_timestamp", "")
    return ts


def fetch_one(region_path: str, name: str, dest_dir: Path) -> dict:
    url = f"{BASE}/{region_path}-latest.osm.pbf"
    dest = dest_dir / f"{name}-latest.osm.pbf"
    if dest.exists() and dest.stat().st_size > 0:
        digest, last_mod = sha256_of(dest), ""
    else:
        part = dest.with_suffix(".part")
        h = hashlib.sha256()
        started = time.time()
        with requests.get(url, stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
            last_mod = r.headers.get("Last-Modified", "")
        part.rename(dest)
        print(f"  {name}: {dest.stat().st_size / 2**30:.2f} GiB in "
              f"{time.time() - started:.0f}s", flush=True)
        digest = h.hexdigest()
    return {"region": region_path, "url": url, "path": str(dest),
            "bytes": dest.stat().st_size, "sha256": digest,
            "last_modified": last_mod,
            "header_timestamp": header_timestamp(dest),
            "downloaded_utc": datetime.datetime.now(
                datetime.timezone.utc).isoformat()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", type=Path, default=Path(
        os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
        / "corpus" / "osm_pbf")
    args = ap.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)

    records, failed = [], []
    for region_path, name in EXTRACTS:
        print(f"fetch {name}", flush=True)
        try:
            records.append(fetch_one(region_path, name, args.dest))
        except Exception as e:
            failed.append({"region": region_path, "error": repr(e)})
            print(f"  FAILED {name}: {e}", file=sys.stderr, flush=True)

    vintages = sorted({r["header_timestamp"][:10] for r in records
                       if r["header_timestamp"]})
    out = {"snapshot_dates": vintages,
           "same_date": len(vintages) == 1,
           "failed": failed, "extracts": records}
    (args.dest / "extracts_manifest.json").write_text(
        json.dumps(out, indent=2))
    print(f"{len(records)} extracts, vintages {vintages} "
          f"-> {args.dest / 'extracts_manifest.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
