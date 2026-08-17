"""Assemble PHASE0_REPORT.json from the census artifacts. A failed gate is
a finding to report, not a constant to edit (goal doc)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT
from data.sidecars.phase0_gates import assemble_report
from data.sidecars.preflight import quota_free_bytes


def main() -> None:
    load = lambda p: json.loads((SIDECAR_ROOT / p).read_text())

    code, report = assemble_report(
        osm_census=load("osm/osm_census.json"),
        snapshot=load("osm/osm_snapshot.json"),
        s2_summary=load("s2_census/s2_census_summary.json"),
        soak=load("s2_census/soak_report.json"),
        free_bytes=quota_free_bytes(),
    )

    if report is not None:
        (SIDECAR_ROOT / "PHASE0_REPORT.json").write_text(
            json.dumps(report, indent=2))
        print(json.dumps(report["gates"], indent=2))
    else:
        soak_minutes = load("s2_census/soak_report.json").get("minutes", 0)
        print(f"Smoke report present (minutes={soak_minutes:.1f}), "
              f"60-minute soak still running. Re-run when soak completes.")

    sys.exit(code)


if __name__ == "__main__":
    main()
