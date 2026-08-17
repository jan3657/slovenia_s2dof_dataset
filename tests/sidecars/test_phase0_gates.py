"""Phase 0 go/no-go gates tests."""
from data.sidecars.phase0_gates import evaluate_gates

GOOD = dict(
    osm_census={"n_unassigned": 0, "n_crops": 64626,
                "regions": [{"region_id": "europe/slovenia"}]},
    snapshot={"same_date": True, "snapshot_date": "2026-08-17",
              "extracts": [{"sha256": "ab" * 32}]},
    s2_summary={"overall_ok_opt": 0.95, "n_errors": 2,
                "by_source_opt": {"ok": {"us_naip": 0.96, "nz_linz": 0.85}}},
    soak={"error_rate": 0.002, "agg_mb_s": 55.0},
    free_bytes=400 * 2**30,
)


def test_all_pass():
    out = evaluate_gates(**GOOD)
    assert out["go"] is True
    assert all(g["pass"] for k, g in out.items() if k != "go")


def test_source_below_floor_fails():
    bad = dict(GOOD, s2_summary={**GOOD["s2_summary"],
               "by_source_opt": {"ok": {"us_naip": 0.96, "nz_linz": 0.70}}})
    out = evaluate_gates(**bad)
    assert out["go"] is False and out["s2_ok_rate"]["pass"] is False


def test_storage_gate():
    out = evaluate_gates(**dict(GOOD, free_bytes=200 * 2**30))
    assert out["storage"]["pass"] is False and out["go"] is False
