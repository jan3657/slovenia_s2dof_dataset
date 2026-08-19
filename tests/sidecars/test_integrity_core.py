import math

import pandas as pd
import pytest

from data.sidecars import integrity_core as ic


def _idx(crop_ids, statuses, reason_col="reason", **extra):
    df = pd.DataFrame({"crop_id": crop_ids, "status": statuses})
    df[reason_col] = ["x" if s in ("rejected", "missing") else ""
                      for s in statuses]
    for k, v in extra.items():
        df[k] = v
    return df


def test_unified_census_all_final():
    ids = ["a", "b", "c"]
    rep = ic.unified_census(ids, {
        "dem_v1": _idx(ids, ["usable", "usable", "rejected"]),
        "s2stack_v1": _idx(ids, ["ok", "degraded", "rejected"]),
    })
    assert rep["all_accounted"] is True
    assert rep["all_final"] is True
    assert rep["sidecars"]["s2stack_v1"]["invalid_statuses"] == []
    assert rep["sidecars"]["dem_v1"]["reason_counts"] == {"x": 1}


def test_unified_census_joined_blocks_final_but_not_accounting():
    ids = ["a", "b"]
    rep = ic.unified_census(ids, {
        "semantic_v1": _idx(ids, ["usable", "joined"],
                            reason_col="missing_reason"),
    })
    assert rep["all_accounted"] is True
    assert rep["all_final"] is False
    assert rep["sidecars"]["semantic_v1"]["n_non_final"] == 1


def test_unified_census_missing_sidecar_and_bad_status():
    ids = ["a"]
    rep = ic.unified_census(ids, {
        "s_core_v3": None,
        "dem_v1": _idx(ids, ["bogus"]),
    })
    assert rep["sidecars"]["s_core_v3"] == {"present": False}
    assert rep["sidecars"]["dem_v1"]["invalid_statuses"] == ["bogus"]
    assert rep["all_accounted"] is False


BBOX = (380928.0, 121856.0, 381952.0, 122880.0)


def test_hr_anchored_error_exact_grid():
    t = (8.0, 0.0, 380928.0, 0.0, -8.0, 122880.0)
    assert ic.hr_anchored_error_m(BBOX, t, (128, 128), 8.0) == 0.0


def test_hr_anchored_error_shifted_grid():
    t = (8.0, 0.0, 380928.7, 0.0, -8.0, 122880.0)
    assert ic.hr_anchored_error_m(BBOX, t, (128, 128), 8.0) == pytest.approx(0.7)


def test_native_grid_alignment_contained():
    # 128 px @10m window at (380820, 5121480) fully containing a 1024 m box
    t = (10.0, 0.0, 380820.0, 0.0, -10.0, 5121480.0)
    corners = [(380940.0, 5121370.0), (381964.0, 5121370.0),
               (380940.0, 5120346.0), (381964.0, 5120346.0)]
    out = ic.native_grid_alignment(corners, t, (128, 128))
    assert out["containment_slack_m"] >= 100.0
    assert out["lattice_offset_m"] == 0.0


def test_native_grid_alignment_protrudes():
    t = (10.0, 0.0, 380820.0, 0.0, -10.0, 5121480.0)
    corners = [(380810.0, 5121370.0)]  # 10 m west of the window
    out = ic.native_grid_alignment(corners, t, (128, 128))
    assert out["containment_slack_m"] == pytest.approx(-10.0)


def test_geometry_pass_folds_verdict():
    results = [
        {"crop_id": "a", "kind": "lr_synth", "error_m": 0.0},
        {"crop_id": "b", "kind": "s2stack", "containment_slack_m": 50.0,
         "lattice_offset_m": 0.0},
    ]
    out = ic.geometry_pass(results)
    assert out["pass"] is True
    bad = results + [{"crop_id": "c", "kind": "lr_synth", "error_m": 0.7}]
    assert ic.geometry_pass(bad)["pass"] is False
    unread = results + [{"crop_id": "d", "kind": "s2stack",
                         "error": "corrupt"}]
    assert ic.geometry_pass(unread)["pass"] is False
    assert ic.geometry_pass([])["pass"] is False


def test_stratified_sample_covers_sources():
    meta = pd.DataFrame({
        "crop_id": [f"c{i}" for i in range(1000)],
        "source_id": ["us_naip"] * 900 + ["nz_linz"] * 60 + ["si_dof"] * 40,
    })
    s = ic.stratified_crop_sample(meta, 100)
    assert set(s.source_id) == {"us_naip", "nz_linz", "si_dof"}
    assert len(s) <= 100
    s2 = ic.stratified_crop_sample(meta, 100)
    assert list(s.crop_id) == list(s2.crop_id)


def _good_sections():
    census = {"n_crops": 2, "all_accounted": True, "all_final": True,
              "sidecars": {"dem_v1": {"present": True, "n_non_final": 0}}}
    geometry = {"pass": True, "n_checked": 100, "tolerance_m": 0.5,
                "worst_hr_anchored_error_m": 0.0,
                "worst_containment_slack_m": 50.0,
                "worst_lattice_offset_m": 0.0}
    determinism = {"pass": True,
                   "lr_synth": {"n_checked": 20, "n_match": 20},
                   "semantic": {"n_checked": 20, "n_match": 20}}
    nonmutation = {"pass": True, "detail": "64626 PNGs byte-identical"}
    stats = {"s2_ok_rate": 0.9987,
             "captions": {"n_over_budget": 0, "n_rule_violations": 0}}
    return census, geometry, determinism, nonmutation, stats


def test_gates_all_pass():
    gates = ic.evaluate_gates(*_good_sections())
    assert gates["certified"] is True


@pytest.mark.parametrize("mutate,failed_gate", [
    (lambda s: s[0].update(all_final=False), "census_final"),
    (lambda s: s[1].update({"pass": False}), "geometry"),
    (lambda s: s[4].update(s2_ok_rate=0.85), "s2_coverage"),
    (lambda s: s[4]["captions"].update(n_over_budget=3), "caption_budget"),
])
def test_gates_fail_paths(mutate, failed_gate):
    sections = _good_sections()
    mutate(sections)
    gates = ic.evaluate_gates(*sections)
    assert gates[failed_gate]["pass"] is False
    assert gates["certified"] is False


def test_render_markdown_smoke():
    census, geometry, determinism, nonmutation, stats = _good_sections()
    census["sidecars"]["dem_v1"].update(
        n_rows=2, status_counts={"usable": 2}, n_unaccounted=0)
    census["sidecars"]["s_core_v3"] = {"present": False}
    report = {"generated_utc": "2026-08-19T17:00:00+00:00",
              "census": census, "geometry": geometry,
              "determinism": determinism, "nonmutation": nonmutation,
              "stats": stats,
              "gates": ic.evaluate_gates(census, geometry, determinism,
                                         nonmutation, stats)}
    md = ic.render_markdown(report)
    assert "Certification: PASS" in md
    assert "| dem_v1 | 2 |" in md
    assert "NOT BUILT" in md
