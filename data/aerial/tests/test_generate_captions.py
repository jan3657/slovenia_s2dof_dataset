"""The production caption stage `scripts/generate_captions.py` (D-016).

    python -m pytest data/aerial/tests/test_generate_captions.py -v

Offline end to end, on the pattern of `test_continue_from_disk.py`: a
synthetic mini-corpus of real PNGs + sidecars in tmp_path, and a REAL (tiny)
WorldCover GeoTIFF mirror rather than a monkeypatched opener, because the
script labels cover inside worker processes where a parent-process
monkeypatch cannot reach. The four load-bearing properties:

  * failure isolation - a truncated PNG lands in failures.parquet with its
    stage, and the run still completes;
  * shard resume - a second run processes nothing and leaves every artifact
    byte-for-byte where the first run put it;
  * determinism - 1 worker and 4 workers produce byte-identical shards;
  * pinned sampling - a crop that appears AFTER the pin is invisible to the
    run, which is what makes sampling safe against a live fetch.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PIL import Image
from rasterio.transform import from_origin

import scripts.generate_captions as gc
from data.aerial.corpus.fetch import (
    CROP_PX, IngestRecord, valid_mask_path, write_ingest_record,
)
from data.aerial.types import Provenance

CRS = "EPSG:3794"
DEG = 1.0 / 12000.0


# ── the synthetic mini-corpus (test_continue_from_disk.py's pattern) ─────────
def _write_crop(out_root: Path, i: int) -> IngestRecord:
    """One fetched crop the way `fetch.py` leaves it: a real PNG, a full
    valid mask, and the `<crop_id>.json` sidecar. Month-precision dates so
    the season slot actually renders."""
    ix, iy = 450 + 3 * i, 98
    crop_id = f"dof050__epsg3794__{ix}_{iy}"
    bbox = (ix * 1024.0, iy * 1024.0, (ix + 1) * 1024.0, (iy + 1) * 1024.0)
    rel_png = f"crops/si_neighbours/sb/{crop_id}.png"

    y, x = np.mgrid[0:CROP_PX, 0:CROP_PX].astype(np.float64)
    base = (110.0 + 35.0 * np.sin((x + i) / 21.0)
            + 28.0 * np.cos((y + i) / 17.0) + 9.0 * np.sin((x + y) / 6.0))
    base = base + np.random.default_rng(300 + i).normal(
        0.0, 2.0, size=(CROP_PX, CROP_PX))
    rgb = np.stack([np.clip(base + 10.0, 0, 255), np.clip(base, 0, 255),
                    np.clip(base - 10.0, 0, 255)], axis=-1).astype(np.uint8)
    png_path = out_root / rel_png
    png_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb, mode="RGB").save(png_path)

    provenance = Provenance(
        source_id="si_dof", product_id="dof050", route_id="r",
        tile_id=f"t{i:03d}", native_window=(0, 0, CROP_PX, CROP_PX),
        level=None, transform=(1.0, 0.0, bbox[0], 0.0, -1.0, bbox[3]),
        crs=CRS, source_file_sha256=None, licence_ref="lic@2026-07-29",
        route_rendered=False, delivered_gsd_m=1.0)
    record = IngestRecord(
        crop_id=crop_id, source_id="si_dof", product_id="dof050",
        route_id="r", tile_id=provenance.tile_id, block="si_neighbours",
        provider="GURS", survey_id=f"s{i}", admin_region=f"SI-{i:02d}",
        crs=CRS, bbox=bbox, centroid_lonlat=(14.5 + i * 0.03, 46.05),
        spatial_cell_id=f"sc{i}", split_block_id="sb", geo_identity=f"g{i}",
        canonical_crop_hash=f"h{i}", native_gsd_m=1.0, delivered_gsd_m=1.0,
        acquired_start=date(2023, 6, 1), acquired_end=date(2023, 6, 28),
        acquired_precision="month", valid_fraction=1.0, png_path=rel_png,
        provenance=provenance, licence_ref="lic@2026-07-29",
        route_rendered=False, geometry="ortho", provenances=(provenance,))

    mask = np.full((CROP_PX, CROP_PX), 255, dtype=np.uint8)
    mask_path = out_root / valid_mask_path(record)
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(mask_path)
    write_ingest_record(record, png_path.with_suffix(".json"))
    return record


# ── a real, tiny WorldCover mirror ───────────────────────────────────────────
# The mini-corpus crops all fall inside tile N45E012 (lon 14.49-14.95, lat
# ~46.05). The mirror holds ONE small GeoTIFF under that tile's name whose
# transform covers the crops' envelopes; the single-tile read path windows off
# `ds.transform`, so a sub-tile raster with the right name is a faithful
# stand-in. Mixed classes (tree_cover with every third column grassland) so
# captions carry real cover content.
def _write_mirror(root: Path) -> Path:
    import rasterio

    root.mkdir(parents=True, exist_ok=True)
    width, height = 6600, 1320                  # lon 14.45-15.00, lat 45.99-46.10
    data = np.full((height, width), 10, dtype=np.uint8)   # tree_cover
    data[:, ::3] = 30                                     # grassland
    path = root / "ESA_WorldCover_10m_2021_v200_N45E012_Map.tif"
    with rasterio.open(
            path, "w", driver="GTiff", width=width, height=height, count=1,
            dtype="uint8", crs="EPSG:4326",
            transform=from_origin(14.45, 46.10, DEG, DEG),
            compress="deflate") as ds:
        ds.write(data, 1)
    return root


@pytest.fixture()
def corpus(tmp_path: Path) -> dict:
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    records = [_write_crop(corpus_root, i) for i in range(6)]
    mirror = _write_mirror(tmp_path / "mirror")
    return {"root": corpus_root, "mirror": mirror, "records": records,
            "tmp": tmp_path}


def _run(corpus: dict, out: Path, *extra: str) -> int:
    return gc.main(["--corpus", str(corpus["root"]),
                    "--mirror", str(corpus["mirror"]),
                    "--out", str(out), *extra])


def _signatures(out: Path) -> dict:
    return {p.name: (p.stat().st_mtime_ns, p.stat().st_size)
            for p in out.glob("captions-*.parquet")}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ── failure isolation ────────────────────────────────────────────────────────
def test_a_truncated_png_lands_in_the_ledger_and_the_run_completes(corpus):
    bad = corpus["records"][2]
    (corpus["root"] / bad.png_path).write_bytes(b"not a png at all")

    out = corpus["tmp"] / "out"
    assert _run(corpus, out, "--all", "--workers", "2") == 0

    failures = pd.read_parquet(out / "failures.parquet")
    assert list(failures.columns) == ["crop_id", "stage", "error"]
    assert failures["crop_id"].tolist() == [bad.crop_id]
    assert failures["stage"].tolist() == ["io"]
    assert failures["error"].iloc[0]

    rows = pd.read_parquet(out / "captions-00000.parquet")
    assert len(rows) == 5
    assert bad.crop_id not in set(rows["crop_id"])
    report = json.loads((out / "caption_run_report.json").read_text())
    assert report["contradictions"]["total"] == 0
    assert report["failures"]["total"] == 1


# ── shard resume ─────────────────────────────────────────────────────────────
def test_the_second_run_processes_nothing_and_the_manifest_is_stable(corpus):
    out = corpus["tmp"] / "out"
    argv = ("--all", "--workers", "2", "--shard-size", "2")
    assert _run(corpus, out, *argv) == 0

    manifest1 = (out / "manifest.json").read_text()
    assert len(json.loads(manifest1)["shards"]) == 3
    signatures = _signatures(out)
    assert len(signatures) == 3
    failures_sig = (out / "failures.parquet").stat().st_mtime_ns
    pinned_sig = (out / "pinned_crop_ids.txt").read_text()

    assert _run(corpus, out, *argv) == 0
    assert _signatures(out) == signatures
    assert (out / "manifest.json").read_text() == manifest1
    assert (out / "failures.parquet").stat().st_mtime_ns == failures_sig
    assert (out / "pinned_crop_ids.txt").read_text() == pinned_sig


def test_a_missing_shard_file_is_rebuilt_on_resume(corpus):
    out = corpus["tmp"] / "out"
    argv = ("--all", "--workers", "2", "--shard-size", "2")
    assert _run(corpus, out, *argv) == 0
    victim = out / "captions-00001.parquet"
    content = victim.read_bytes()
    survivor_sigs = {n: s for n, s in _signatures(out).items()
                     if n != victim.name}
    victim.unlink()

    assert _run(corpus, out, *argv) == 0
    assert victim.read_bytes() == content
    assert {n: s for n, s in _signatures(out).items()
            if n != victim.name} == survivor_sigs


# ── determinism across worker counts ─────────────────────────────────────────
def test_one_worker_and_four_workers_write_byte_identical_shards(tmp_path):
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    for i in range(12):
        _write_crop(corpus_root, i)
    mirror = _write_mirror(tmp_path / "mirror")
    corpus = {"root": corpus_root, "mirror": mirror, "tmp": tmp_path}

    out1, out4 = tmp_path / "w1", tmp_path / "w4"
    argv = ("--sample", "12", "--seed", "3", "--shard-size", "5")
    assert _run(corpus, out1, *argv, "--workers", "1") == 0
    assert _run(corpus, out4, *argv, "--workers", "4") == 0

    shards1 = sorted(p.name for p in out1.glob("captions-*.parquet"))
    assert shards1 == sorted(p.name for p in out4.glob("captions-*.parquet"))
    assert shards1 == ["captions-00000.parquet", "captions-00001.parquet",
                       "captions-00002.parquet"]
    for name in shards1:
        assert _sha(out1 / name) == _sha(out4 / name), name
    assert _sha(out1 / "failures.parquet") == _sha(out4 / "failures.parquet")

    # the run's own report agrees: fresh-subprocess re-render was identical
    for out in (out1, out4):
        report = json.loads((out / "caption_run_report.json").read_text())
        assert report["determinism"]["identical"] is True
        assert report["determinism"]["mismatches"] == 0
        assert report["contradictions"]["total"] == 0


# ── pinned sampling under a live fetch ───────────────────────────────────────
def test_a_crop_appearing_after_the_pin_is_invisible(corpus):
    out = corpus["tmp"] / "out"
    argv = ("--sample", "4", "--seed", "1", "--workers", "2")
    assert _run(corpus, out, *argv) == 0

    pinned = (out / "pinned_crop_ids.txt").read_text()
    assert len(pinned.split()) == 4
    signatures = _signatures(out)

    # the fetch appends a new crop mid-run; the resumed run must neither
    # re-draw the sample nor let the newcomer into any artifact
    newcomer = _write_crop(corpus["root"], 30)
    assert _run(corpus, out, *argv) == 0

    assert (out / "pinned_crop_ids.txt").read_text() == pinned
    assert _signatures(out) == signatures
    for shard in out.glob("captions-*.parquet"):
        assert newcomer.crop_id not in set(pd.read_parquet(shard)["crop_id"])


def test_a_changed_selection_on_an_existing_out_dir_is_refused(corpus):
    out = corpus["tmp"] / "out"
    assert _run(corpus, out, "--sample", "4", "--seed", "1",
                "--workers", "1") == 0
    with pytest.raises(SystemExit, match="selection"):
        _run(corpus, out, "--sample", "5", "--seed", "1", "--workers", "1")


# ── the rows themselves ──────────────────────────────────────────────────────
def test_rows_carry_the_full_contract(corpus):
    from data.aerial.corpus.captions_v2 import (
        CAPTION_POLICY_VERSION, canonical_atoms, caption_contradictions,
    )

    out = corpus["tmp"] / "out"
    assert _run(corpus, out, "--all", "--workers", "1") == 0
    rows = pd.read_parquet(out / "captions-00000.parquet")
    assert list(rows.columns) == list(gc.SHARD_COLUMNS)
    assert rows["crop_id"].is_monotonic_increasing
    assert set(rows["caption_policy_version"]) == {CAPTION_POLICY_VERSION}
    for _, row in rows.iterrows():
        record = json.loads(row["ccr_v2"])
        assert record["schema"] == "ccr_v2"
        for tier, caption in ((0, row["caption_tier0"]),
                              (1, row["caption_tier1"])):
            assert not caption_contradictions(caption, record)
        tuples = json.loads(row["canonical_tuple"])
        assert [tuple(a) for a in tuples["tier0"]] == \
            list(canonical_atoms(record, 0))
        assert [tuple(a) for a in tuples["tier1"]] == \
            list(canonical_atoms(record, 1))
        assert len(row["semantic_hash"]) == 64
        assert row["semantic_hash"] == gc.semantic_hash(
            record, json.loads((corpus["root"] / "crops/si_neighbours/sb" /
                                f"{row['crop_id']}.json").read_text()))
