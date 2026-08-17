"""Phase 0 go/no-go gates (goal doc Phase 0; spec §3 census gate)."""
from __future__ import annotations

import datetime

MIN_FREE_BYTES = 250 * 2**30
MIN_OK_OVERALL = 0.90
MIN_OK_PER_SOURCE = 0.80
MAX_SOAK_ERR = 0.01
MIN_SOAK_MB_S = 20.0


def _gate(ok: bool, detail: str) -> dict:
    return {"pass": bool(ok), "detail": detail}


def evaluate_gates(osm_census: dict, snapshot: dict, s2_summary: dict,
                   soak: dict, free_bytes: int) -> dict:
    per_source = s2_summary.get("by_source_opt", {}).get("ok", {})
    worst = min(per_source.values()) if per_source else 0.0
    failed = snapshot.get("failed", [])
    gates = {
        "osm_coverage": _gate(osm_census["n_unassigned"] == 0,
                              f"{osm_census['n_unassigned']} unassigned"),
        "osm_snapshot": _gate(snapshot["same_date"]
                              and all(e["sha256"] for e in snapshot["extracts"])
                              and not failed,
                              f"date={snapshot['snapshot_date']}, "
                              f"failed={len(failed)}"),
        "s2_ok_rate": _gate(s2_summary["overall_ok_opt"] >= MIN_OK_OVERALL
                            and worst >= MIN_OK_PER_SOURCE,
                            f"overall={s2_summary['overall_ok_opt']:.3f}, "
                            f"worst_source={worst:.3f}"),
        "soak": _gate(soak["error_rate"] < MAX_SOAK_ERR
                      and soak["agg_mb_s"] >= MIN_SOAK_MB_S,
                      f"err={soak['error_rate']:.4f}, "
                      f"{soak['agg_mb_s']:.1f} MB/s"),
        "storage": _gate(free_bytes >= MIN_FREE_BYTES,
                         f"{free_bytes / 2**30:.0f} GiB free"),
    }
    gates["go"] = all(g["pass"] for g in gates.values())
    return gates


def assemble_report(osm_census: dict, snapshot: dict, s2_summary: dict,
                    soak: dict, free_bytes: int) -> tuple[int, dict | None]:
    """Build phase0 report and determine exit code.

    Returns (exit_code, report_dict):
    - (2, None) when soak minutes < 60 (smoke test running)
    - (0, report_dict) when all gates pass
    - (1, report_dict) when any gate fails
    """
    if soak.get("minutes", 0) < 60:
        return (2, None)

    gates = evaluate_gates(osm_census, snapshot, s2_summary, soak, free_bytes)
    report = {
        "generated_utc": datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        "spec": "docs/SIDECARS_V1_SPEC.md",
        "gates": gates,
    }
    exit_code = 0 if gates["go"] else 1
    return (exit_code, report)
