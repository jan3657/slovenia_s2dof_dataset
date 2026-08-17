"""Phase 0 OSM census: `plan` assigns Geofabrik regions, `fetch` downloads
the dated snapshot set and records sha256 provenance. Spec §1 (S_core_v3.0).

    python scripts/sidecar_osm_census.py plan
    python scripts/sidecar_osm_census.py fetch
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT, load_crops
from data.sidecars.osm_regions import assign_regions

INDEX_URL = "https://download.geofabrik.de/index-v1.json"
OSM_DIR = SIDECAR_ROOT / "osm"

_RETRY_ATTEMPTS = 3
_RETRY_PAUSE_S = 5.0


def _with_retries(fn, label: str, attempts: int = _RETRY_ATTEMPTS,
                   pause: float = _RETRY_PAUSE_S):
    """Call fn() up to `attempts` times, retrying only on
    requests.RequestException. Returns fn()'s result, or None once
    attempts are exhausted (caller decides how to handle that)."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except requests.RequestException as e:
            print(f"{label}: attempt {attempt}/{attempts} failed: {e}",
                  file=sys.stderr)
            if attempt < attempts:
                time.sleep(pause)
    return None


def cmd_plan() -> None:
    crops = load_crops()

    def _get_index():
        r = requests.get(INDEX_URL, timeout=120)
        r.raise_for_status()
        return r.json()

    index = _with_retries(_get_index, "index fetch")
    if index is None:
        print(f"ERROR: failed to fetch {INDEX_URL} after "
              f"{_RETRY_ATTEMPTS} attempts", file=sys.stderr)
        sys.exit(1)
    assigned = assign_regions(crops, index)
    merged = assigned.merge(crops[["crop_id", "source_id"]], on="crop_id")
    unassigned = merged[merged.region_id == ""]
    regions = (merged[merged.region_id != ""]
               .groupby(["region_id", "pbf_url"])
               .agg(n_crops=("crop_id", "size"),
                    sources=("source_id", lambda s: sorted(set(s))))
               .reset_index())
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    out = {"generated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "index_url": INDEX_URL,
           "n_crops": int(len(crops)),
           "n_unassigned": int(len(unassigned)),
           "unassigned_crop_ids": unassigned.crop_id.tolist(),
           "regions": regions.to_dict("records")}
    (OSM_DIR / "osm_census.json").write_text(json.dumps(out, indent=2))
    print(f"{len(regions)} regions, {len(unassigned)} unassigned "
          f"-> {OSM_DIR / 'osm_census.json'}")


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_one(reg: dict, dest: Path) -> dict:
    # Resume path: a non-empty file already at dest is treated as complete
    # (a truncated/partial download never lands at dest — see .part below)
    # so it's safe to skip re-downloading and just re-hash from disk.
    if dest.exists() and dest.stat().st_size > 0:
        return {"region_id": reg["region_id"], "url": reg["pbf_url"],
                "path": str(dest), "sha256": _sha256_of(dest),
                "bytes": dest.stat().st_size, "last_modified": "",
                "downloaded_utc": datetime.datetime.now(
                    datetime.timezone.utc).isoformat()}
    part = dest.with_suffix(".part")
    h = hashlib.sha256()
    with requests.get(reg["pbf_url"], stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(part, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                h.update(chunk)
        last_mod = r.headers.get("Last-Modified", "")
    part.rename(dest)  # atomic: a .pbf at dest is always a complete download
    return {"region_id": reg["region_id"], "url": reg["pbf_url"],
            "path": str(dest), "sha256": h.hexdigest(),
            "bytes": dest.stat().st_size, "last_modified": last_mod,
            "downloaded_utc": datetime.datetime.now(
                datetime.timezone.utc).isoformat()}


def cmd_fetch() -> None:
    census = json.loads((OSM_DIR / "osm_census.json").read_text())
    pbf_dir = OSM_DIR / "pbf"
    pbf_dir.mkdir(exist_ok=True)
    records = []
    failed = []
    for reg in census["regions"]:
        dest = pbf_dir / (reg["region_id"].replace("/", "_") + ".osm.pbf")
        rec = _with_retries(lambda reg=reg, dest=dest: _fetch_one(reg, dest),
                             reg["region_id"])
        if rec is None:
            failed.append(reg["region_id"])
            print(f"FAILED {reg['region_id']} after {_RETRY_ATTEMPTS} "
                  "attempts", file=sys.stderr)
            continue
        records.append(rec)
        print(f"fetched {reg['region_id']}: {rec['bytes'] / 2**20:.0f} MiB")
    dates = {r["downloaded_utc"][:10] for r in records}
    out = {"snapshot_date": max(dates) if dates else "",
           "same_date": len(dates) == 1,
           "failed": failed,
           "extracts": records}
    (OSM_DIR / "osm_snapshot.json").write_text(json.dumps(out, indent=2))
    if len(dates) > 1:
        print(f"WARNING: downloads span {sorted(dates)} — re-fetch stragglers "
              "so the snapshot set is same-date", file=sys.stderr)
    if failed:
        print(f"WARNING: {len(failed)} region(s) failed after "
              f"{_RETRY_ATTEMPTS} attempts each: {failed}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "fetch"])
    args = ap.parse_args()
    {"plan": cmd_plan, "fetch": cmd_fetch}[args.cmd]()
