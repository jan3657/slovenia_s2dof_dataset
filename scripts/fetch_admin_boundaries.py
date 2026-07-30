"""Download, verify and normalise the admin boundary layers (corpus Task 14).

Run from the repository root:

    python scripts/fetch_admin_boundaries.py           # build
    python scripts/fetch_admin_boundaries.py --check   # verify only, exit 1 on drift

Writes, under data/aerial/corpus/boundaries/:

    admin_ne10m.geojson      unit + iso_a2, one feature per admin-1 polygon
    admin_de_kreise.geojson  unit, one feature per German Kreis
    SOURCES.lock.json        url, sha256 and feature count of each download

and, under data/aerial/sources/licences/, the two archived licence texts with
their sha256 sidecars, in the same shape LicenceStore already expects.

The German zip is published at a rolling "aktuell" URL, so its checksum
changes when BKG republishes. The lockfile makes that visible in git rather
than silent; the Natural Earth zip is version-pinned and its sha256 is
asserted.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import certifi
import geopandas as gpd
import requests

# Run as `python scripts/fetch_admin_boundaries.py`, so sys.path[0] is scripts/
# and the repo root is not importable. Every output path below is relative to
# the repo root as well, which is why the cwd is checked rather than guessed.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from data.aerial.corpus.boundaries import (  # noqa: E402
    BOUNDARIES_ROOT, DE_KREISE_LAYER_FILENAME, LOCKFILE_NAME, NE_LAYER_FILENAME,
    NE_UNIT_PROPERTY_BY_COUNTRY,
)

LICENCE_ROOT = Path("data/aerial/sources/licences")
EVIDENCE_ROOT = Path("data/aerial/sources/evidence")
RETRIEVED_ON = "2026-07-30"

NE_URL = ("https://naciscdn.org/naturalearth/10m/cultural/"
          "ne_10m_admin_1_states_provinces.zip")
NE_SHA256 = "efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05"
NE_TERMS_URL = "https://www.naturalearthdata.com/about/terms-of-use/"

BKG_URL = ("https://daten.gdz.bkg.bund.de/produkte/vg/vg250_ebenen_0101/aktuell/"
           "vg250_01-01.utm32s.shape.ebenen.zip")
BKG_MD5_URL = BKG_URL + ".md5"
BKG_PRODUCT_URL = ("https://gdz.bkg.bund.de/index.php/default/digitale-geodaten/"
                   "verwaltungsgebiete/verwaltungsgebiete-1-250-000-stand-01-01-"
                   "vg250-01-01.html")
DLDE_URL = "https://www.govdata.de/dl-de/by-2-0"

# naturalearthdata.com answers 406 to the python-requests default agent, and
# the BKG portal is behind the same kind of filter. Measured 2026-07-30: with
# this header both return 200. Not an attempt to disguise anything - the
# licence pages are public documents and this is the only way to archive them
# non-interactively.
HEADERS = {"User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")}


def _get(url: str) -> bytes:
    resp = requests.get(url, timeout=600, verify=certifi.where(), headers=HEADERS)
    resp.raise_for_status()
    return resp.content


def page_text(raw: bytes) -> str:
    """Tag-stripped, whitespace-collapsed page text.

    The evidence quotes are literal substrings of THIS output, so the
    normalisation must stay byte-stable - do not 'improve' it.
    """
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", t, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", t).strip()


def archive_licence(snapshot_id: str, url: str, text: str) -> str:
    LICENCE_ROOT.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (LICENCE_ROOT / f"{snapshot_id}.txt").write_text(text, encoding="utf-8")
    (LICENCE_ROOT / f"{snapshot_id}.json").write_text(
        json.dumps({"snapshot_id": snapshot_id, "source_url": url,
                    "retrieved_on": RETRIEVED_ON, "sha256": digest},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


def _write_geojson(gdf: gpd.GeoDataFrame, path: Path) -> None:
    # GDAL's GeoJSON writer refuses to clobber, so an existing layer would
    # otherwise be silently kept and the rebuild would be a no-op.
    path.unlink(missing_ok=True)
    gdf.to_file(path, driver="GeoJSON")


def build_natural_earth(raw: bytes) -> int:
    target = BOUNDARIES_ROOT / "_ne_src"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = [n for n in zf.namelist() if n.endswith(".shp")]
        zf.extractall(target)
    gdf = gpd.read_file(target / Path(names[0]).name).to_crs("EPSG:4326")
    # Germany is excluded on purpose: NE admin-1 gives it only its 16
    # Bundeslaender, and normalising one of those into `unit` would leave a
    # forbidden coarse value one lookup away. Germany comes from VG250.
    keep = gdf[gdf["iso_a2"].isin(NE_UNIT_PROPERTY_BY_COUNTRY)].copy()
    keep["unit"] = [row[NE_UNIT_PROPERTY_BY_COUNTRY[row["iso_a2"]]]
                    for _, row in keep.iterrows()]
    missing = keep["unit"].isna().sum()
    if missing:
        raise SystemExit(f"{missing} Natural Earth features have no unit value; "
                         f"a null unit would silently become an unresolved region")
    out = keep[["unit", "iso_a2", "geometry"]]
    _write_geojson(out, BOUNDARIES_ROOT / NE_LAYER_FILENAME)
    return len(out)


def build_bkg_kreise(raw: bytes) -> int:
    target = BOUNDARIES_ROOT / "_de_src"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = [n for n in zf.namelist() if n.upper().endswith("VG250_KRS.SHP")]
        if not names:
            raise SystemExit("VG250_KRS.shp not found in the BKG archive")
        zf.extractall(target)
    shp = next(p for p in target.rglob("*") if p.name.upper() == "VG250_KRS.SHP")
    gdf = gpd.read_file(shp).to_crs("EPSG:4326")
    # AGS is the 5-digit official Kreis key; GEN (the name) alone is not
    # unique - two "Muenchen" Kreise exist. Both, so the dataset card stays
    # readable. A Kreis may appear as more than one polygon (VG250 splits the
    # land part, GF 4, from the coastal water part, GF 2); they share one AGS
    # and therefore one unit string, which is the behaviour we want.
    gdf["unit"] = gdf["AGS"].astype(str) + "-" + gdf["GEN"].astype(str)
    out = gdf[["unit", "geometry"]]
    _write_geojson(out, BOUNDARIES_ROOT / DE_KREISE_LAYER_FILENAME)
    return len(out)


def _check(lock_path: Path) -> int:
    if not lock_path.exists():
        print("no SOURCES.lock.json; run without --check first", file=sys.stderr)
        return 1
    lock = json.loads(lock_path.read_text())
    drift = 0
    for name in (NE_LAYER_FILENAME, DE_KREISE_LAYER_FILENAME):
        if not (BOUNDARIES_ROOT / name).exists():
            print(f"missing normalised layer {name}; run without --check",
                  file=sys.stderr)
            drift = 1
    actual = hashlib.sha256(_get(NE_URL)).hexdigest()
    if actual != lock["natural_earth_admin1"]["sha256"]:
        print(f"Natural Earth zip changed: {actual} != "
              f"{lock['natural_earth_admin1']['sha256']}", file=sys.stderr)
        drift = 1
    # The BKG zip is 67 MB and publishes its own md5 sidecar, so drift on the
    # rolling `aktuell` URL is detectable without re-downloading the archive.
    published_md5 = _get(BKG_MD5_URL).decode().split()[0]
    if published_md5 != lock["de_bkg_vg250_kreise"]["md5"]:
        print(f"BKG VG250 republished: md5 {published_md5} != "
              f"{lock['de_bkg_vg250_kreise']['md5']}", file=sys.stderr)
        drift = 1
    if drift:
        return 1
    print("boundary sources unchanged")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="verify checksums and layer presence only")
    args = parser.parse_args()
    if Path.cwd().resolve() != _REPO_ROOT:
        raise SystemExit(f"run from the repository root ({_REPO_ROOT}); the "
                         f"output paths are relative to it")
    BOUNDARIES_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = BOUNDARIES_ROOT / LOCKFILE_NAME

    if args.check:
        return _check(lock_path)

    ne_raw = _get(NE_URL)
    ne_sha = hashlib.sha256(ne_raw).hexdigest()
    if ne_sha != NE_SHA256:
        raise SystemExit(
            f"Natural Earth zip sha256 {ne_sha} != pinned {NE_SHA256}; the "
            f"licence and the per-country unit table were verified against the "
            f"pinned build, so refuse rather than silently use a different one")
    ne_count = build_natural_earth(ne_raw)

    bkg_raw = _get(BKG_URL)
    published_md5 = _get(BKG_MD5_URL).decode().split()[0]
    actual_md5 = hashlib.md5(bkg_raw).hexdigest()
    if actual_md5 != published_md5:
        raise SystemExit(f"BKG zip md5 {actual_md5} != published {published_md5}")
    bkg_sha = hashlib.sha256(bkg_raw).hexdigest()
    de_count = build_bkg_kreise(bkg_raw)

    ne_licence_sha = archive_licence("natural_earth_pd@2026-07-30", NE_TERMS_URL,
                                     page_text(_get(NE_TERMS_URL)))
    bkg_licence_sha = archive_licence("de_bkg_dlde_by20@2026-07-30", DLDE_URL,
                                      page_text(_get(DLDE_URL)))
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    vg250_page = page_text(_get(BKG_PRODUCT_URL))
    (EVIDENCE_ROOT / "ev_bkg_vg250_free_01.txt").write_text(
        vg250_page, encoding="utf-8")
    vg250_page_sha = hashlib.sha256(vg250_page.encode("utf-8")).hexdigest()

    lock_path.write_text(json.dumps({
        "natural_earth_admin1": {"url": NE_URL, "sha256": ne_sha,
                                 "features": ne_count, "version": "5.1.1"},
        "de_bkg_vg250_kreise": {"url": BKG_URL, "sha256": bkg_sha,
                                "md5": actual_md5, "features": de_count},
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(f"natural_earth_admin1: {ne_count} features")
    print(f"de_bkg_vg250_kreise:  {de_count} features")
    print("paste into registry.yaml:")
    print(f"  natural_earth_pd.text_sha256:   {ne_licence_sha}")
    print(f"  de_bkg_dlde_by20.text_sha256:   {bkg_licence_sha}")
    print("paste into ev_bkg_vg250_free_01.json:")
    print(f"  sha256:                         {vg250_page_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
