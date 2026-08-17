"""Assemble PHASE0_REPORT.json from the census artifacts. A failed gate is
a finding to report, not a constant to edit (goal doc)."""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import SIDECAR_ROOT
from data.sidecars.phase0_gates import evaluate_gates
from data.sidecars.preflight import quota_free_bytes


def main() -> None:
    load = lambda p: json.loads((SIDECAR_ROOT / p).read_text())

    # Check soak report minutes — amendment logic
    soak_report = load("s2_census/soak_report.json")
    if soak_report.get("minutes", 0) < 60:
        print(f"Smoke report present (minutes={soak_report['minutes']:.1f}), "
              f"60-minute soak still running. Re-run when soak completes.")
        sys.exit(2)

    gates = evaluate_gates(
        osm_census=load("osm/osm_census.json"),
        snapshot=load("osm/osm_snapshot.json"),
        s2_summary=load("s2_census/s2_census_summary.json"),
        soak=soak_report,
        free_bytes=quota_free_bytes(),
    )
    report = {"generated_utc":
              datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "spec": "docs/SIDECARS_V1_SPEC.md", "gates": gates}
    (SIDECAR_ROOT / "PHASE0_REPORT.json").write_text(
        json.dumps(report, indent=2))
    print(json.dumps(gates, indent=2))
    sys.exit(0 if gates["go"] else 1)


if __name__ == "__main__":
    main()
