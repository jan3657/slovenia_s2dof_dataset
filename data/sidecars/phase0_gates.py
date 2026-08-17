"""Phase 0 go/no-go gates (goal doc Phase 0; spec §3 census gate)."""
from __future__ import annotations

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
    gates = {
        "osm_coverage": _gate(osm_census["n_unassigned"] == 0,
                              f"{osm_census['n_unassigned']} unassigned"),
        "osm_snapshot": _gate(snapshot["same_date"]
                              and all(e["sha256"] for e in snapshot["extracts"]),
                              f"date={snapshot['snapshot_date']}"),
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
