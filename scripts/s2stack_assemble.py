#!/usr/bin/env python
"""Write $VEGA_DATA/sidecars/s2stack_v1/{index.parquet,build_report.json}
from the per-crop result JSONs. Fails (non-zero) if the census does not
cover exactly the sd35_v1 crop set or the ok-rate is below the §15 floor.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.sidecars.contract import SIDECAR_ROOT, load_crops       # noqa: E402
from data.sidecars.s2stack_assemble import CensusError, assemble  # noqa: E402

OUT_ROOT = SIDECAR_ROOT / "s2stack_v1"


def main() -> int:
    crops = load_crops()
    try:
        index, report = assemble(OUT_ROOT, crops)
    except CensusError as error:
        print(f"CENSUS FAILED: {error}", file=sys.stderr)
        return 2
    index.to_parquet(OUT_ROOT / "index.parquet", index=False)
    (OUT_ROOT / "build_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({k: report[k] for k in
                      ("n_crops", "status_counts", "ok_rate", "build_passed",
                       "meets_target", "total_payload_bytes")}, indent=2))
    if not report["build_passed"]:
        print("BUILD FAILED: ok rate below the 0.80 floor", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
