"""
data/slovenia/tests/test_metadata_dof.py — unit tests for the DOF date join (schema v5, Phase 1)
=================================================================================================
Covers the TTN5 sheet-name ↔ EPSG:3794 formula (decode/encode round-trip + worked city checks),
sheet-id normalisation, DAT_POSN date parsing, the formula join + CAS-year fallback, the optional
user-supplied sheet-index spatial join (tiny synthetic polygon fixture), and the QC summary.

    source scripts/_env.sh && python -m data.slovenia.tests.test_metadata_dof
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from data.slovenia.metadata_dof import (
    decode_sheet_box, coord_key_for_point, sheet_base_for_point, PRODUCTS, SHEET_RE,
    parse_dat_posn, formula_join, join_corpus, spatial_join, join_qc, TTN5,
)


# ── the TTN5 formula ───────────────────────────────────────────────────────────
def test_decode_box_dimensions():
    box = decode_sheet_box("D0510")                       # Ljubljana-ish sheet
    emin, nmin, emax, nmax = box
    assert abs((emax - emin) - TTN5["sub_e"]) < 1e-6, "sub-sheet must be 2250 m wide"
    assert abs((nmax - nmin) - TTN5["sub_n"]) < 1e-6, "sub-sheet must be 3000 m tall"


def test_encode_decode_roundtrip():
    # every (L,AA,BB) in the valid grid must round-trip centre→key→centre
    bad = 0
    for L in "ABCDEFGHIJKL":
        for AA in range(1, 13):
            for BB in range(1, 51):
                key = f"{L}{AA:02d}{BB:02d}"
                emin, nmin, emax, nmax = decode_sheet_box(key)
                rt = coord_key_for_point((emin + emax) / 2, (nmin + nmax) / 2)
                if rt != key:
                    bad += 1
    assert bad == 0, f"{bad} keys failed centre round-trip"


def test_city_sheets():
    # worked examples — these coord keys are real GURS sheets (verified against the national table)
    assert coord_key_for_point(546000, 85000) == "H0417"   # Brežice
    assert coord_key_for_point(549000, 156000) == "H0929"  # Maribor
    assert coord_key_for_point(402000, 46000) == "B0243"   # Koper
    assert coord_key_for_point(589000, 169000) == "J1037"  # Murska Sobota


def test_point_outside_grid():
    assert coord_key_for_point(0, 0) is None
    assert coord_key_for_point(1_000_000, 1_000_000) is None


def test_sheet_base_product_code():
    base = sheet_base_for_point(546000, 85000, "DOF050")
    assert base == "H041762", base                         # coord key + DOF050 code "62"
    assert sheet_base_for_point(546000, 85000, "DOF025").endswith("58")
    assert sheet_base_for_point(546000, 85000, "DOF050IR").endswith("59")


# ── sheet-id normalisation + date parsing ──────────────────────────────────────
def test_sheet_id_regex():
    m = SHEET_RE.match("A024062C")
    assert m and m.group(1) == "A" and m.group(2) == "024062" and m.group(3) == "C"
    assert SHEET_RE.match("A024062").group(3) == ""        # no revision letter
    assert SHEET_RE.match("ZZ9") is None


def test_parse_dat_posn():
    import datetime as dt
    assert parse_dat_posn(dt.date(2023, 6, 18)) == ("2023-06-18", "exact_date")
    assert parse_dat_posn(dt.datetime(2020, 4, 22)) == ("2020-04-22", "exact_date")
    assert parse_dat_posn("18.5.2017") == ("2017-05-18", "exact_date")
    assert parse_dat_posn("1. 7. 2024") == ("2024-07-01", "exact_date")
    assert parse_dat_posn("2019")[1] == "campaign_window"
    assert parse_dat_posn(None)[1] == "missing"
    assert parse_dat_posn("not a date")[1] == "unparsed"


# ── join + fallback ─────────────────────────────────────────────────────────────
def _cell(name, e, n, w=1280):
    return {"name": name, "center_e": e, "center_n": n,
            "bbox_core": [e - w / 2, n - w / 2, e + w / 2, n + w / 2],
            "cas_year": 2024, "ref_date": "2024-07-15", "ref_prec": "year_fallback"}


def test_formula_join_and_fallback():
    latest = {"H041762": {"acquisition_date": "2024-04-07", "year": 2024,
                          "date_precision": "exact_date", "n_revisions": 5, "revision": "D"}}
    cells = [_cell("hit", 546000, 85000),          # → H041762, dated
             _cell("frontier", 392738, 88991),      # Nova Gorica → sheet not in `latest`
             _cell("space", 0, 0)]                   # outside grid
    j = formula_join(cells, latest, "DOF050")
    assert j["hit"]["join_status"] == "ttn5_formula"
    assert j["hit"]["hr_acquisition_date"] == "2024-04-07"
    assert j["frontier"]["join_status"] == "no_sheet_in_coverage"
    assert j["space"]["join_status"] == "outside_grid"

    # join_corpus must keep exact where present and CAS-fallback otherwise (no fields dropped)
    import tempfile
    import pandas as pd
    meta_dir = Path(tempfile.mkdtemp())
    nat = pd.DataFrame([{"product": "DOF050", "sheet_base": "H041762", "revision": "D",
                         "acquisition_date": "2024-04-07", "year": 2024, "date_precision": "exact_date"}])
    nat.to_csv(meta_dir / "dof_dates_national.csv", index=False)
    recs = join_corpus(cells, meta_dir, None, "DOF050")
    assert recs["hit"]["date_precision"] == "exact_sheet_date"
    assert recs["hit"]["hr_acquisition_date"] == "2024-04-07"
    assert recs["frontier"]["date_precision"] == "year_fallback"
    assert recs["frontier"]["hr_acquisition_date"] == "2024-07-15"   # CAS fallback preserved
    # every record carries the full additive field set
    for r in recs.values():
        for k in ("hr_source_product", "hr_source_resolution_m", "source_sheet_id",
                  "reference_date", "date_precision", "join_status", "has_ir_or_nir", "cas_cycle_year"):
            assert k in r


def test_footprint_straddle_flag():
    # a tile centred ON a sheet boundary must be flagged as straddling >1 sheet
    box = decode_sheet_box("H0417")
    cell = {"name": "edge", "center_e": box[2], "center_n": (box[1] + box[3]) / 2,
            "bbox_core": [box[2] - 640, (box[1] + box[3]) / 2 - 640,
                          box[2] + 640, (box[1] + box[3]) / 2 + 640],
            "cas_year": 2024, "ref_date": "2024-07-15", "ref_prec": "year_fallback"}
    j = formula_join([cell], {}, "DOF050")
    assert j["edge"]["footprint_n_sheets"] >= 2 and j["edge"]["footprint_straddle"] is True


def test_spatial_join_synthetic_fixture():
    # optional user-supplied sheet-index path: tiny synthetic polygon layer
    try:
        import geopandas as gpd
        from shapely.geometry import box as shp_box
    except Exception:
        print("    (skip spatial_join: geopandas unavailable)"); return
    import tempfile
    b = decode_sheet_box("H0417")
    gdf = gpd.GeoDataFrame({"sheet_id": ["H0417"]},
                           geometry=[shp_box(b[0], b[1], b[2], b[3])], crs="EPSG:3794")
    p = Path(tempfile.mkdtemp()) / "ttn5.gpkg"
    gdf.to_file(p)
    latest = {"H041762": {"acquisition_date": "2024-04-07", "year": 2024,
                          "date_precision": "exact_date", "n_revisions": 1, "revision": ""}}
    cells = [_cell("inside", (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)]
    j = spatial_join(cells, latest, p, "DOF050")
    assert j["inside"]["join_status"] == "sheet_index"
    assert j["inside"]["source_sheet_id"] == "H041762"
    assert j["inside"]["hr_acquisition_date"] == "2024-04-07"


def test_join_qc():
    recs = {
        "a": {"name": "a", "date_precision": "exact_sheet_date", "hr_acquisition_date": "2024-04-07",
              "join_status": "ttn5_formula", "source_sheet_id": "H041762", "footprint_straddle": True},
        "b": {"name": "b", "date_precision": "year_fallback", "hr_acquisition_date": "2024-07-15",
              "join_status": "no_sheet_in_coverage", "source_sheet_id": "A040962",
              "footprint_straddle": False},
    }
    qc = join_qc(recs)
    assert qc["n_cells"] == 2 and qc["n_exact"] == 1 and qc["n_fallback"] == 1
    assert qc["per_year"] == {2024: 1}
    assert qc["footprint_straddle_count"] == 1
    assert "b" in qc["unmatched_sheet_cells"]
    assert qc["suspicious_dates"] == []


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}"); passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e!r}")
    print(f"\n{passed}/{len(tests)} tests passed")
    return passed == len(tests)


if __name__ == "__main__":
    raise SystemExit(0 if _run_all() else 1)
