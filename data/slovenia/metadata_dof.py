"""
data/slovenia/metadata_dof.py  —  official GURS orthophoto (DOF) metadata ingestion (schema v5)
================================================================================================
Downloads and normalises the official GURS per-sheet acquisition-date spreadsheets, joins them to
the corpus tiles where possible, and emits the additive metadata fields the rest of the v5 pipeline
consumes (hr_acquisition_date, date_precision, source_sheet_id, hr_source_product, has_ir_or_nir).

WHAT IS OFFICIAL (verified 2026-06, GURS e-Prostor; see docs/plans/slovenia_synthetic_lr_v5.md):
  Products  — DOF025 (0.25 m RGB), DOF050 (0.50 m RGB), DOF050IR (0.50 m, 3-band false-colour,
              band order **IR, R, G** — NIR first, NO blue). All CC-BY 4.0, source = Cyclic Aerial
              Survey (CAS), orthorectified on lidar DMR since 2015.
  Dates     — published ONLY as static Excel "Vsi_datumi_DOF*_D96_*.xlsx" (per 1:5000 TTN5 sheet):
              columns DATOTEKA (sheet file, e.g. A024062C.tif), DAT_POSN (acquisition date — MIXED
              Excel-datetime + literal "dd.mm.yyyy" text), OPOMBE (note). NO cycle/year column.
  API       — NO public WMS/WFS/OGC service exposes per-sheet/per-location acquisition date. The
              DOF5 WMS used by the build has no time dimension. Per-tile dates therefore require an
              OFFLINE join of these spreadsheets to the TTN5 sheet grid.

JOIN (SOLVED, 2026-06): the TTN5 sheet-name → D96/TM footprint is a closed-form grid formula (Yugoslav
GURS Gauss-Krüger trigonometric-section nomenclature carried into D96/TM). It was VERIFIED end-to-end
against this repo's GURS national table — 3304/3304 sheets round-trip, city checks land on real sheets,
and 718/730 corpus tiles decode to existing dated sheets (the 12 that don't are genuine frontier tiles
that correctly keep the CAS-year fallback). So `--join` now upgrades per-tile dates to EXACT per-sheet
acquisition dates WITHOUT any geometry download (see decode_sheet_box / coord_key_for_point + TTN5).
A user-supplied official sheet-index polygon layer can still override the formula via --sheet-index.
Tiles outside DOF sheet coverage fall back to the CAS-cycle year (date_precision='year_fallback').

    source scripts/_env.sh
    python -m data.slovenia.metadata_dof --download                       # fetch+normalise 3 lists
    python -m data.slovenia.metadata_dof --join                           # EXACT dates (TTN5 formula)
    python -m data.slovenia.metadata_dof --join --sheet-index ttn5.gpkg   # exact via supplied geometry
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
import urllib.request
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("metadata_dof")

# Official GURS date lists (entry page: e-prostor.gov.si → Daljinsko zaznavanje). The `_D96_okt_2025`
# stamp changes on republish; override with --stamp if a newer one is live.
EPROSTOR_BASE = "https://www.e-prostor.gov.si/fileadmin/struktura/Ortofoto"
DEFAULT_STAMP = "D96_okt_2025"
PRODUCTS = {
    "DOF025": {"gsd_m": 0.25, "bands": "RGB", "has_nir": False, "code": "58"},
    "DOF050": {"gsd_m": 0.50, "bands": "RGB", "has_nir": False, "code": "62"},
    "DOF050IR": {"gsd_m": 0.50, "bands": "IR,R,G", "has_nir": True, "code": "59"},  # NIR first, no blue
}
SHEET_RE = re.compile(r"^([A-L])(\d{6})([A-Z]?)$")

# ── TTN5 / DOF sheet-name ↔ EPSG:3794 grid formula (VERIFIED 2026-06; see docs + memory) ─────────────
# The sheet name `[L][AA][BB][PC][rev?]` (e.g. D051062C) encodes a footprint via the Yugoslav/GURS
# Gauss-Krüger trigonometric-section nomenclature carried into D96/TM (EPSG:3794). PC = product code
# (62/58/59); the coordinate key is L+AA+BB. This was empirically VERIFIED against the GURS national
# date table: 3304/3304 sheets round-trip (centre→name→centre), all city checks land on real sheets,
# the generated grid reproduces Slovenia's exact bbox, and 718/730 corpus tiles decode to existing
# sheets (the 12 that don't are genuine frontier tiles — nearest real sheet ≥1.76 km — that correctly
# fall back to the CAS-year date). The decode arithmetic is NOT officially published; origin/orientation
# were fit + verified against this repo's GURS table (the source of truth). See docs/CONSUMPTION_CONTRACT.md
# and the v5 plan §11.
TTN5 = {
    "E0": 373000, "N0": 29000,            # parent (col1,row1) SW corner, EPSG:3794
    "parent_e": 22500, "parent_n": 15000,  # 1:50000 section size (10×5 sub-sheets)
    "sub_e": 2250, "sub_n": 3000,          # 1:5000 sub-sheet size (the TTN5/DOF sheet)
}


def decode_sheet_box(coord_key: str) -> tuple[float, float, float, float]:
    """5-char coord key 'L'+AA+BB (e.g. 'D0510') → (emin, nmin, emax, nmax) in EPSG:3794."""
    L = coord_key[0]; AA = int(coord_key[1:3]); BB = int(coord_key[3:5])
    col = ord(L) - ord("A")               # 0-based east column (A=0 west .. L=11 east)
    row = AA - 1                          # 0-based north row (1=south .. 12=north)
    pe = TTN5["E0"] + col * TTN5["parent_e"]
    pn = TTN5["N0"] + row * TTN5["parent_n"]
    b = BB - 1; bc = b % 10; br = b // 10  # BB row-major, NW=1: bc east 0..9, br south-from-top 0..4
    e_min = pe + bc * TTN5["sub_e"]
    n_max = pn + TTN5["parent_n"] - br * TTN5["sub_n"]
    return (float(e_min), float(n_max - TTN5["sub_n"]), float(e_min + TTN5["sub_e"]), float(n_max))


def coord_key_for_point(e: float, n: float) -> str | None:
    """(E,N) EPSG:3794 → 5-char coord key 'L'+AA+BB, or None if outside the [A..L]×[1..12]×[1..50] grid."""
    col = int(np.floor((e - TTN5["E0"]) / TTN5["parent_e"]))
    row = int(np.floor((n - TTN5["N0"]) / TTN5["parent_n"]))
    if not (0 <= col <= 11 and 0 <= row <= 11):
        return None
    pe = TTN5["E0"] + col * TTN5["parent_e"]
    pn = TTN5["N0"] + row * TTN5["parent_n"]
    bc = int(np.floor((e - pe) / TTN5["sub_e"]))
    br = int(np.floor((pn + TTN5["parent_n"] - n) / TTN5["sub_n"]))
    if not (0 <= bc <= 9 and 0 <= br <= 4):
        return None
    BB = br * 10 + bc + 1
    return f"{chr(ord('A') + col)}{row + 1:02d}{BB:02d}"


def sheet_base_for_point(e: float, n: float, product: str) -> str | None:
    """(E,N) → full sheet_base (coord key + product code, e.g. 'D051062'), or None if outside grid."""
    key = coord_key_for_point(e, n)
    return None if key is None else key + PRODUCTS[product]["code"]


def list_url(product: str, stamp: str) -> str:
    return f"{EPROSTOR_BASE}/Vsi_datumi_{product}_{stamp}.xlsx"


# ── download + parse one product's date list ─────────────────────────────────
def _http_get(url: str, timeout=120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (slovenia-s2dof)"})
    return urllib.request.urlopen(req, timeout=timeout).read()


def parse_dat_posn(v) -> tuple[str | None, str]:
    """Normalise one DAT_POSN cell → (ISO date or None, precision). Handles datetime + 'dd.mm.yyyy'."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None, "missing"
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d"), "exact_date"
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d"), "exact_date"
    s = str(v).strip()
    m = re.match(r"^(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})$", s)            # dd.mm.yyyy / d.m.yyyy
    if m:
        d, mo, y = (int(x) for x in m.groups())
        try:
            return date(y, mo, d).strftime("%Y-%m-%d"), "exact_date"
        except ValueError:
            return f"{y:04d}", "campaign_window"
    m = re.match(r"^(\d{4})$", s)                                        # bare year
    if m:
        return s, "campaign_window"
    return None, "unparsed"


def download_product(product: str, stamp: str, cache_dir: Path) -> pd.DataFrame:
    cache_dir.mkdir(parents=True, exist_ok=True)
    url = list_url(product, stamp)
    raw = cache_dir / f"Vsi_datumi_{product}_{stamp}.xlsx"
    if raw.exists():
        data = raw.read_bytes()
        log.info("  %s: using cached %s", product, raw.name)
    else:
        log.info("  %s: downloading %s", product, url)
        data = _http_get(url)
        raw.write_bytes(data)
    df = pd.read_excel(io.BytesIO(data), engine="openpyxl")
    # tolerate column-name drift
    cols = {c.upper().strip(): c for c in df.columns}
    fcol = cols.get("DATOTEKA") or df.columns[0]
    dcol = cols.get("DAT_POSN") or [c for c in df.columns if "DAT" in str(c).upper()][0]
    ncol = cols.get("OPOMBE") or cols.get("OPOMBA")
    rows = []
    for _, r in df.iterrows():
        fname = str(r[fcol]).strip()
        stem = fname[:-4] if fname.lower().endswith(".tif") else fname
        m = SHEET_RE.match(stem)
        iso, prec = parse_dat_posn(r[dcol])
        rows.append({
            "product": product, "sheet_file": fname, "sheet_id": stem,
            "sheet_base": (m.group(1) + m.group(2)) if m else None,
            "revision": (m.group(3) or "") if m else "",
            "acquisition_date": iso, "year": (int(iso[:4]) if iso and iso[:4].isdigit() else None),
            "date_precision": prec, "note": (str(r[ncol]) if ncol and pd.notna(r[ncol]) else ""),
            "source_url": url,
        })
    out = pd.DataFrame(rows)
    log.info("  %s: %d sheets, %d parsed dates, years %s–%s", product, len(out),
             out["acquisition_date"].notna().sum(),
             out["year"].dropna().min() if out["year"].notna().any() else "?",
             out["year"].dropna().max() if out["year"].notna().any() else "?")
    return out


def download_all(stamp: str, out_dir: Path, cache_dir: Path) -> pd.DataFrame:
    frames = []
    for product in PRODUCTS:
        try:
            frames.append(download_product(product, stamp, cache_dir))
        except Exception as e:
            log.warning("  %s: FAILED (%s) — skipping", product, repr(e)[:160])
    if not frames:
        raise RuntimeError("no DOF date lists could be downloaded (proxy/URL stamp?)")
    nat = pd.concat(frames, ignore_index=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    nat.to_csv(out_dir / "dof_dates_national.csv", index=False)
    try:
        nat.to_parquet(out_dir / "dof_dates_national.parquet", index=False)
    except Exception as e:
        log.info("  parquet skipped (%s)", repr(e)[:80])
    # keep latest revision per (product, sheet_base) for the per-tile join
    latest = (nat.sort_values(["product", "sheet_base", "revision"])
                 .groupby(["product", "sheet_base"], as_index=False).last())
    latest.to_csv(out_dir / "dof_dates_latest.csv", index=False)
    log.info("wrote national table: %d rows → %s", len(nat), out_dir / "dof_dates_national.csv")
    return nat


# ── corpus tiles ─────────────────────────────────────────────────────────────
def load_corpus_cells(pairs_dir: Path):
    cells = []
    for jp in sorted(pairs_dir.glob("*.json")):
        if jp.stem.startswith("anchor_") or jp.stem.endswith("__S_core_v0"):
            continue
        try:
            m = json.loads(jp.read_text())
        except Exception:
            continue
        if "bbox_core" not in m:
            continue
        bc = m["bbox_core"]
        cells.append({"name": m["name"], "center_e": (bc[0] + bc[2]) / 2.0,
                      "center_n": (bc[1] + bc[3]) / 2.0, "bbox_core": bc,
                      "cas_year": m.get("cas_cycle_year") or m.get("default_dof_year") or 2024,
                      "ref_date": m.get("reference_date"),
                      "ref_prec": m.get("reference_date_precision")})
    return cells


def latest_dates(meta_dir: Path, product: str) -> dict:
    """Map full sheet_base (e.g. 'D051062') → newest revision's record for `product`.
    'Newest' = max acquisition_date (the GURS DOF5 WMS the corpus HR was pulled from serves the latest
    cycle), tie-broken by revision letter. Returns {sheet_base: {date, year, precision, n_rev, revision}}.
    """
    nat_csv = meta_dir / "dof_dates_national.csv"
    if not nat_csv.exists():
        return {}
    df = pd.read_csv(nat_csv)
    df = df[df["product"] == product].copy()
    df = df.dropna(subset=["sheet_base"])
    # sort so the LAST row per sheet_base is the newest dated (NaT dates sort first), then revision
    df["_d"] = pd.to_datetime(df["acquisition_date"], errors="coerce")
    df = df.sort_values(["sheet_base", "_d", "revision"], na_position="first")
    out = {}
    for base, g in df.groupby("sheet_base", sort=False):
        last = g.iloc[-1]
        out[str(base)] = {
            "acquisition_date": (None if pd.isna(last["acquisition_date"]) else str(last["acquisition_date"])),
            "year": (int(last["year"]) if pd.notna(last["year"]) else None),
            "date_precision": str(last["date_precision"]),
            "n_revisions": int(len(g)), "revision": str(last.get("revision") or ""),
        }
    return out


def _footprint_keys(bbox_core) -> set:
    """Coord keys touched by a tile footprint (4 corners + centre) — to detect sheet-boundary straddle."""
    if not bbox_core or len(bbox_core) != 4:
        return set()
    e0, n0, e1, n1 = bbox_core
    pts = [(e0, n0), (e1, n0), (e0, n1), (e1, n1), ((e0 + e1) / 2, (n0 + n1) / 2)]
    return {k for k in (coord_key_for_point(e, n) for e, n in pts) if k}


def formula_join(cells, latest: dict, product="DOF050"):
    """Default exact join: decode each tile CENTRE via the TTN5 formula → sheet_base → latest date.
    No geometry file needed. Also flags tiles whose footprint straddles >1 sheet."""
    code = PRODUCTS[product]["code"]
    out = {}
    for c in cells:
        key = coord_key_for_point(c["center_e"], c["center_n"])
        if key is None:
            out[c["name"]] = {"join_status": "outside_grid"}
            continue
        base = key + code
        rec = latest.get(base)
        fp = _footprint_keys(c.get("bbox_core"))
        straddle = len(fp) > 1
        if rec is None:
            out[c["name"]] = {"source_sheet_id": base, "join_status": "no_sheet_in_coverage",
                              "footprint_n_sheets": len(fp), "footprint_straddle": straddle}
            continue
        out[c["name"]] = {
            "source_sheet_id": base,
            "hr_acquisition_date": rec["acquisition_date"],
            "date_precision": "exact_sheet_date" if rec["acquisition_date"] else "sheet_no_date",
            "sheet_n_revisions": rec["n_revisions"], "sheet_revision": rec["revision"],
            "join_status": "ttn5_formula",
            "footprint_n_sheets": len(fp), "footprint_straddle": straddle,
        }
    return out


def spatial_join(cells, latest: dict, sheet_index_path: Path, product="DOF050"):
    """Exact per-tile date via a USER-SUPPLIED TTN5 sheet-index polygon layer (sheet_id→geometry).
    Optional override of the built-in formula (e.g. if GURS publishes an official geometry)."""
    import geopandas as gpd
    from shapely.geometry import Point
    gdf = gpd.read_file(sheet_index_path)
    id_col = next((c for c in gdf.columns
                   if c.lower() in ("sheet_id", "list", "ime", "name", "datoteka", "oznaka")), None)
    if id_col is None:
        raise RuntimeError(f"sheet-index {sheet_index_path} has no recognisable sheet-id column")
    if gdf.crs is None or gdf.crs.to_epsg() != 3794:
        gdf = gdf.to_crs(3794)
    code = PRODUCTS[product]["code"]
    out = {}
    for c in cells:
        pt = Point(c["center_e"], c["center_n"])
        hit = gdf[gdf.contains(pt)]
        if len(hit) == 0:
            out[c["name"]] = {"join_status": "no_sheet_hit"}
            continue
        sid = str(hit.iloc[0][id_col]).strip()
        m = SHEET_RE.match(sid)
        base = (m.group(1) + m.group(2)) if m else sid           # normalise to letter+6 digits
        if len(base) == 5:                                       # bare coord key → add product code
            base = base + code
        rec = latest.get(base)
        out[c["name"]] = {"source_sheet_id": base,
                          "hr_acquisition_date": (rec["acquisition_date"] if rec else None),
                          "date_precision": ("exact_sheet_date" if rec and rec["acquisition_date"]
                                             else "sheet_no_date"),
                          "join_status": "sheet_index"}
    return out


def join_corpus(cells, meta_dir: Path, sheet_index_path: Path | None, product="DOF050"):
    latest = latest_dates(meta_dir, product)
    dof050ir_published = bool(latest_dates(meta_dir, "DOF050IR"))
    if sheet_index_path and Path(sheet_index_path).exists():
        log.info("exact join via USER sheet index %s (%d sheets dated)", sheet_index_path, len(latest))
        joined = spatial_join(cells, latest, Path(sheet_index_path), product)
    elif latest:
        if sheet_index_path:
            log.warning("sheet index not found (%s) → built-in TTN5 formula", sheet_index_path)
        log.info("exact join via built-in TTN5 formula (%d %s sheets dated)", len(latest), product)
        joined = formula_join(cells, latest, product)
    else:
        log.warning("national date table missing → CAS-year fallback for all cells")
        joined = {}
    # build per-cell records; fall back to the CAS-year reference date where the join didn't resolve one
    recs = {}
    for c in cells:
        j = joined.get(c["name"], {})
        exact = j.get("hr_acquisition_date")
        if exact:
            adate, prec = exact, "exact_sheet_date"
        else:
            adate, prec = c.get("ref_date"), (c.get("ref_prec") or "year_fallback")
            if not adate:                          # CAS-year floor: every in-country tile gets ≥ a year
                yr = c.get("cas_year") or 2024
                adate, prec = f"{int(yr):04d}-07-15", "year_fallback"
        recs[c["name"]] = {
            "name": c["name"], "hr_source_product": product,
            "hr_source_resolution_m": PRODUCTS[product]["gsd_m"],
            "source_sheet_id": j.get("source_sheet_id"),
            "reference_date": adate, "hr_acquisition_date": adate,
            "reference_date_precision": prec, "date_precision": prec,
            "join_status": j.get("join_status", "cas_year_fallback"),
            "sheet_n_revisions": j.get("sheet_n_revisions"),
            "sheet_revision": j.get("sheet_revision"),
            "footprint_n_sheets": j.get("footprint_n_sheets"),
            "footprint_straddle": j.get("footprint_straddle"),
            "has_ir_or_nir": False,                # our HR is RGB DOF050; DOF050IR is opt-in (Phase 2)
            "dof050ir_published_nationally": dof050ir_published,
            "cas_cycle_year": c.get("cas_year"),
        }
    return recs


def join_qc(recs: dict) -> dict:
    """QC summary of a per-cell join: exact vs fallback counts, date range, per-year histogram,
    straddles, suspicious dates, examples."""
    import collections
    prec = collections.Counter(r["date_precision"] for r in recs.values())
    status = collections.Counter(r["join_status"] for r in recs.values())
    exact = [r for r in recs.values() if r["date_precision"] == "exact_sheet_date" and r["hr_acquisition_date"]]
    years = collections.Counter(int(r["hr_acquisition_date"][:4]) for r in exact)
    straddle = sum(1 for r in recs.values() if r.get("footprint_straddle"))
    suspicious = [r["name"] for r in exact
                  if not (2009 <= int(r["hr_acquisition_date"][:4]) <= 2026)]
    dates = sorted(r["hr_acquisition_date"] for r in exact)
    unmatched = [r["name"] for r in recs.values()
                 if r["join_status"] in ("no_sheet_in_coverage", "outside_grid", "no_sheet_hit")]
    return {
        "n_cells": len(recs), "precision": dict(prec), "join_status": dict(status),
        "n_exact": len(exact), "n_fallback": len(recs) - len(exact),
        "date_min": dates[0] if dates else None, "date_max": dates[-1] if dates else None,
        "per_year": dict(sorted(years.items())),
        "footprint_straddle_count": straddle,
        "suspicious_dates": suspicious,
        "unmatched_sheet_cells": unmatched,
        "examples": [{"name": r["name"], "sheet": r["source_sheet_id"],
                      "date": r["hr_acquisition_date"], "precision": r["date_precision"]}
                     for r in list(exact)[:5]],
    }


# ── CLI ───────────────────────────────────────────────────────────────────────
def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    corpus = Path(args.corpus)
    meta_dir = Path(args.meta_dir or corpus / "metadata")
    cache_dir = meta_dir / "cache"

    if args.download:
        download_all(args.stamp, meta_dir, cache_dir)

    if args.join:
        cells = load_corpus_cells(corpus / "pairs")
        log.info("joining DOF dates to %d corpus cells", len(cells))
        recs = join_corpus(cells, meta_dir, args.sheet_index, product=args.product)
        method = ("sheet_index" if args.sheet_index else
                  "ttn5_formula" if latest_dates(meta_dir, args.product) else "cas_year_fallback")
        out = meta_dir / "dof_metadata_percell.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        qc = join_qc(recs)
        # shape compatible with overnight/dof_dates.json so gen_synth_lr can read either
        payload = {"product": args.product, "join": method,
                   "sheet_index": args.sheet_index, "ttn5_formula": TTN5, "qc": qc, "cells": recs}
        out.write_text(json.dumps(payload, indent=2))
        pd.DataFrame(recs.values()).to_csv(meta_dir / "dof_metadata_percell.csv", index=False)
        (meta_dir / "dof_join_qc.json").write_text(json.dumps(qc, indent=2))
        print("\n================ DOF date join QC ================")
        print(f"  method            : {method}  (product {args.product})")
        print(f"  cells             : {qc['n_cells']}")
        print(f"  exact sheet dates : {qc['n_exact']}  ({100*qc['n_exact']/max(qc['n_cells'],1):.1f}%)")
        print(f"  CAS-year fallback : {qc['n_fallback']}")
        print(f"  date range        : {qc['date_min']} … {qc['date_max']}")
        print(f"  per-year (exact)  : {qc['per_year']}")
        print(f"  footprint straddle: {qc['footprint_straddle_count']} tiles span >1 sheet (centre used)")
        print(f"  suspicious dates  : {len(qc['suspicious_dates'])}  {qc['suspicious_dates'][:5]}")
        print(f"  unmatched (frontier/outside): {len(qc['unmatched_sheet_cells'])} "
              f"{qc['unmatched_sheet_cells'][:6]}")
        print(f"\nwrote {out}\n  + {meta_dir/'dof_join_qc.json'}")
        if method == "cas_year_fallback":
            print("NOTE: national date table missing → run --download first to enable exact dates.")

    if not args.download and not args.join:
        print("nothing to do; pass --download and/or --join")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--meta-dir", dest="meta_dir", default=None)
    p.add_argument("--stamp", default=DEFAULT_STAMP, help="date-list filename stamp (e.g. D96_okt_2025)")
    p.add_argument("--download", action="store_true", help="fetch+normalise the 3 national date lists")
    p.add_argument("--join", action="store_true", help="join dates to corpus tiles (writes per-cell)")
    p.add_argument("--product", default="DOF050", choices=list(PRODUCTS), help="HR product for the join")
    p.add_argument("--sheet-index", dest="sheet_index", default=None,
                   help="TTN5 sheet polygons (sheet_id→geometry) for an exact spatial join")
    main(p.parse_args())
