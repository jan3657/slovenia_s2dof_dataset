"""Pure logic for the §15 dataset integrity certification.

Consumed by scripts/build_dataset_report.py, which does the I/O. Everything
here is deterministic and unit-testable on the login node: the unified
seven-sidecar census, geometry alignment maths, gate evaluation, and the
human-readable report rendering.
"""
from __future__ import annotations

import math

import pandas as pd

from data.sidecars import contract

CORPUS_SIZE = 64626
HR_SIZE_PX = 1024
HR_GSD_M = 1.0
GEOMETRY_TOL_HR_PX = 0.5
S2_OK_TARGET = 0.90
S2_OK_FLOOR = 0.80

#: temporary build state before final classification (spec §1) — a settled
#: corpus has none of these left anywhere.
NON_FINAL_STATUSES = frozenset({"joined"})

#: per-sidecar census configuration. ``statuses`` is the allowed vocabulary
#: (spec §1: S2 uses ok/degraded/rejected), ``reason_col`` names the column
#: carrying the failure/missing reason.
SIDECARS: dict[str, dict] = {
    "dem_v1": {"statuses": contract.STATUSES, "reason_col": "reason"},
    "screen_v1": {"statuses": contract.STATUSES, "reason_col": "reason"},
    "s_core_v3": {"statuses": contract.STATUSES, "reason_col": "reason"},
    "s2stack_v1": {"statuses": ("ok", "degraded", "rejected", "missing"),
                   "reason_col": "reason"},
    "lr_synth_v2": {"statuses": contract.STATUSES, "reason_col": "reason"},
    "semantic_v1": {"statuses": contract.STATUSES,
                    "reason_col": "missing_reason"},
    "qc_hr_assisted_v1": {"statuses": contract.STATUSES,
                          "reason_col": "reason"},
}


# ---------------------------------------------------------------------------
# unified census

def unified_census(crop_ids, indexes: dict[str, pd.DataFrame | None]) -> dict:
    """Census across all sidecars; ``None`` marks a sidecar not built yet.

    ``all_accounted`` — every sidecar present, every crop_id explicitly
    accounted, no extraneous rows, no invalid statuses.
    ``all_final`` — additionally no temporary (joined) statuses remain.
    """
    corpus = set(crop_ids)
    present = {n: df for n, df in indexes.items() if df is not None}
    base = contract.census(crop_ids, present)
    out = {"n_crops": len(corpus), "sidecars": {}}
    accounted, final = True, True
    for name, spec in SIDECARS.items():
        if name not in indexes:
            continue
        df = indexes[name]
        if df is None:
            out["sidecars"][name] = {"present": False}
            accounted = final = False
            continue
        entry = dict(base["sidecars"][name], present=True)
        bad = sorted(set(df.status) - set(spec["statuses"]))
        entry["invalid_statuses"] = bad
        reasons = (df[df.status.isin(("rejected", "missing"))]
                   [spec["reason_col"]].fillna("").value_counts().to_dict())
        entry["reason_counts"] = reasons
        entry["n_non_final"] = int(df.status.isin(NON_FINAL_STATUSES).sum())
        entry["all_accounted"] = entry["all_accounted"] and not bad
        accounted = accounted and entry["all_accounted"]
        final = final and entry["all_accounted"] and not entry["n_non_final"]
        out["sidecars"][name] = entry
    out["all_accounted"] = accounted
    out["all_final"] = final
    return out


# ---------------------------------------------------------------------------
# geometry

def expected_transform(bbox: tuple[float, float, float, float],
                       gsd_m: float) -> tuple[float, ...]:
    """HR-anchored affine (rasterio order) for a grid covering the bbox."""
    west, _south, _east, north = bbox
    return (gsd_m, 0.0, west, 0.0, -gsd_m, north)


def hr_anchored_error_m(bbox, transform, shape: tuple[int, int],
                        gsd_m: float) -> float:
    """Worst-corner georeferencing error (metres) of an HR-anchored grid
    (lr_synth conditioning grid, s_core raster) against the HR footprint."""
    west, south, east, north = bbox
    a, b, c, d, e, f = transform
    rows, cols = shape
    corners_actual = [(c, f), (c + a * cols + b * rows,
                               f + d * cols + e * rows)]
    corners_expect = [(west, north), (east, south)]
    return max(max(abs(xa - xe), abs(ya - ye))
               for (xa, ya), (xe, ye) in zip(corners_actual, corners_expect))


def native_grid_alignment(hr_corners_xy, transform,
                          shape: tuple[int, int],
                          native_gsd_m: float = 10.0) -> dict:
    """Alignment of a native-lattice S2 window against the HR footprint.

    ``hr_corners_xy`` are the HR footprint corners reprojected into the
    payload CRS. Returns containment slack (min distance from any HR corner
    to the window edge; negative = footprint sticks out) and the offset of
    the window origin from the native pixel lattice (must be 0).
    """
    a, b, c, d, e, f = transform
    rows, cols = shape
    x0, x1 = c, c + a * cols + b * rows
    y1, y0 = f + d * cols + e * rows, f  # y0 = top (max), y1 = bottom
    xs = [p[0] for p in hr_corners_xy]
    ys = [p[1] for p in hr_corners_xy]
    slack = min(min(xs) - min(x0, x1), max(x0, x1) - max(xs),
                min(ys) - min(y0, y1), max(y0, y1) - max(ys))
    lattice = max(abs(c - round(c / native_gsd_m) * native_gsd_m),
                  abs(f - round(f / native_gsd_m) * native_gsd_m))
    return {"containment_slack_m": slack, "lattice_offset_m": lattice}


def geometry_pass(sample_results: list[dict],
                  tol_m: float = GEOMETRY_TOL_HR_PX * HR_GSD_M) -> dict:
    """Fold per-crop geometry measurements into a verdict.

    Each result: {"crop_id", "kind", and either "error_m" (HR-anchored) or
    "containment_slack_m" + "lattice_offset_m" (native grid), optional
    "error": str for unreadable payloads}.
    """
    errors = [r for r in sample_results if r.get("error")]
    anchored = [r for r in sample_results if "error_m" in r]
    native = [r for r in sample_results if "containment_slack_m" in r]
    worst_anchored = max((r["error_m"] for r in anchored), default=0.0)
    worst_slack = min((r["containment_slack_m"] for r in native),
                      default=math.inf)
    worst_lattice = max((r["lattice_offset_m"] for r in native), default=0.0)
    ok = (not errors
          and worst_anchored <= tol_m
          and worst_slack >= -tol_m
          and worst_lattice <= 1e-6)
    return {"n_checked": len(sample_results),
            "n_unreadable": len(errors),
            "unreadable_sample": [r["crop_id"] for r in errors][:10],
            "worst_hr_anchored_error_m": worst_anchored,
            "worst_containment_slack_m":
                None if math.isinf(worst_slack) else worst_slack,
            "worst_lattice_offset_m": worst_lattice,
            "tolerance_m": tol_m,
            "pass": bool(ok and sample_results)}


def stratified_crop_sample(meta: pd.DataFrame, n: int,
                           seed: int = 0) -> pd.DataFrame:
    """Deterministic sample of ~n crops covering every source_id."""
    take = []
    for _, grp in meta.groupby("source_id", sort=True):
        k = max(2, round(n * len(grp) / len(meta)))
        take.append(grp.sample(min(k, len(grp)), random_state=seed))
    out = pd.concat(take).drop_duplicates("crop_id")
    if len(out) > n:
        out = out.sample(n, random_state=seed)
    return out.sort_values("crop_id").reset_index(drop=True)


# ---------------------------------------------------------------------------
# gates

def evaluate_gates(census: dict, geometry: dict, determinism: dict,
                   nonmutation: dict, stats: dict) -> dict:
    """§15 go/no-go. A failed gate is a finding, never a constant to edit."""
    def gate(ok: bool, detail: str) -> dict:
        return {"pass": bool(ok), "detail": detail}

    s2_ok = stats.get("s2_ok_rate", 0.0)
    gates = {
        "census_accounted": gate(
            census.get("all_accounted", False),
            f"{len([s for s in census.get('sidecars', {}).values() if s.get('present')])}"
            f"/{len(census.get('sidecars', {}))} sidecars present, "
            f"all_accounted={census.get('all_accounted')}"),
        "census_final": gate(
            census.get("all_final", False),
            "no temporary (joined) statuses remain"
            if census.get("all_final")
            else "non-final statuses remain: " + str({
                n: e.get("n_non_final") for n, e in
                census.get("sidecars", {}).items()
                if e.get("present") and e.get("n_non_final")})),
        "geometry": gate(
            geometry.get("pass", False),
            f"worst anchored err {geometry.get('worst_hr_anchored_error_m')} m, "
            f"worst slack {geometry.get('worst_containment_slack_m')} m "
            f"on {geometry.get('n_checked')} payloads"),
        "determinism": gate(
            determinism.get("pass", False),
            f"lr_synth {determinism.get('lr_synth', {}).get('n_match', 0)}"
            f"/{determinism.get('lr_synth', {}).get('n_checked', 0)}, "
            f"semantic {determinism.get('semantic', {}).get('n_match', 0)}"
            f"/{determinism.get('semantic', {}).get('n_checked', 0)} reproduced"),
        "non_mutation": gate(
            nonmutation.get("pass", False),
            nonmutation.get("detail", "")),
        "s2_coverage": gate(
            s2_ok >= S2_OK_TARGET,
            f"ok-rate {s2_ok:.4f} vs target {S2_OK_TARGET}"
            + ("" if s2_ok >= S2_OK_FLOOR else " — BELOW HARD FLOOR")),
        "caption_budget": gate(
            stats.get("captions", {}).get("n_over_budget", 1) == 0
            and stats.get("captions", {}).get("n_rule_violations", 1) == 0,
            f"{stats.get('captions', {}).get('n_over_budget')} over budget, "
            f"{stats.get('captions', {}).get('n_rule_violations')} rule violations"),
    }
    gates["certified"] = all(g["pass"] for g in gates.values())
    return gates


# ---------------------------------------------------------------------------
# markdown rendering

def render_markdown(report: dict) -> str:
    g = report["gates"]
    c = report["census"]
    lines = [
        "# Dataset Integrity Report — spec v4 §15",
        "",
        f"Generated: {report['generated_utc']}  ",
        f"Corpus: {c['n_crops']} crops (`sd35_v1`)  ",
        f"**Certification: {'PASS' if g['certified'] else 'NOT CERTIFIED'}**",
        "",
        "## Gates",
        "",
        "| Gate | Pass | Detail |",
        "| --- | --- | --- |",
    ]
    for name, entry in g.items():
        if name == "certified":
            continue
        mark = "✅" if entry["pass"] else "❌"
        lines.append(f"| {name} | {mark} | {entry['detail']} |")
    lines += ["", "## Census", "",
              "| Sidecar | Rows | Statuses | Unaccounted | Non-final |",
              "| --- | --- | --- | --- | --- |"]
    for name, e in c["sidecars"].items():
        if not e.get("present"):
            lines.append(f"| {name} | — | NOT BUILT | — | — |")
            continue
        st = ", ".join(f"{k}: {v}" for k, v in
                       sorted(e["status_counts"].items()))
        lines.append(f"| {name} | {e['n_rows']} | {st} | "
                     f"{e['n_unaccounted']} | {e['n_non_final']} |")
    geo = report["geometry"]
    det = report["determinism"]
    nm = report["nonmutation"]
    lines += [
        "", "## Geometry validation", "",
        f"- payloads checked: {geo.get('n_checked')} "
        f"(tolerance {geo.get('tolerance_m')} m = 0.5 HR px)",
        f"- worst HR-anchored error: {geo.get('worst_hr_anchored_error_m')} m",
        f"- worst native-grid containment slack: "
        f"{geo.get('worst_containment_slack_m')} m "
        f"(negative would mean the HR footprint leaves the S2 window)",
        f"- worst native-lattice offset: {geo.get('worst_lattice_offset_m')} m",
        "", "## Determinism", "",
        f"- lr_synth_v2: {det.get('lr_synth', {}).get('n_match')}"
        f"/{det.get('lr_synth', {}).get('n_checked')} payload checksums "
        "reproduced from recorded inputs",
        f"- semantic_v1: {det.get('semantic', {}).get('n_match')}"
        f"/{det.get('semantic', {}).get('n_checked')} record hashes + "
        "captions reproduced from recorded inputs",
        "", "## Non-mutation", "",
        f"- {nm.get('detail')}",
        "", "## Realised statistics", "",
        "```json",
    ]
    import json as _json
    lines.append(_json.dumps(report["stats"], indent=2, default=str))
    lines += ["```", ""]
    return "\n".join(lines)
