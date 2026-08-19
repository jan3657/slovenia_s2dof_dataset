"""Tests for the lr_synth_v2 shard builder + index merge (tmp corpus of 2 crops)."""
import json

import numpy as np
import pandas as pd
import pytest
from PIL import Image

from data.sidecars import contract, lr_synth, lr_synth_build


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    root = tmp_path_factory.mktemp("corpus")
    export = root / "sd35_v1"
    rows = []
    rng = np.random.default_rng(3)
    fixtures = [
        ("dof050__epsg3794__372_119", "si_dof", "EPSG:3794",
         (380928.0, 121856.0, 381952.0, 122880.0), "si_neighbours", "sb1"),
        ("swissimage__epsg2056__2547_1187", "ch_swisstopo", "EPSG:2056",
         (2547000.0, 1187000.0, 2548024.0, 1188024.0), "si_neighbours", "sb2"),
    ]
    for crop_id, sid, crs, bbox, block, sbid in fixtures:
        d = export / "crops" / block / sbid
        d.mkdir(parents=True, exist_ok=True)
        img = (rng.random((1024, 1024, 3)) * 255).astype(np.uint8)
        Image.fromarray(img).save(d / f"{crop_id}.png")
        rows.append({"crop_id": crop_id, "source_id": sid, "crs": crs,
                     "bbox_west": bbox[0], "bbox_south": bbox[1],
                     "bbox_east": bbox[2], "bbox_north": bbox[3],
                     "block": block, "split_block_id": sbid, "split": "train"})
    # one crop with a missing PNG
    rows.append({"crop_id": "ghost__missing__0_0", "source_id": "si_dof",
                 "crs": "EPSG:3794", "bbox_west": 0.0, "bbox_south": 0.0,
                 "bbox_east": 1024.0, "bbox_north": 1024.0,
                 "block": "si_neighbours", "split_block_id": "sb1",
                 "split": "train"})
    meta = export / "metadata.parquet"
    pd.DataFrame(rows).to_parquet(meta)
    out = root / "sidecars" / "lr_synth_v2"
    params = lr_synth.make_params(harmonisation_mode="none", noise_mode="none",
                                  exposure_mode="none")  # hermetic: no s2 anchors
    out.mkdir(parents=True)
    (out / "degrade_params.json").write_text(json.dumps(params, indent=1))
    return {"export": export, "meta": meta, "out": out, "params": params}


def test_shard_build_and_merge(corpus):
    n = lr_synth_build.build_shard(corpus["meta"], corpus["export"],
                                   corpus["out"], shard=0, num_shards=1)
    assert n == 3
    idx = lr_synth_build.merge_index(corpus["meta"], corpus["out"])
    assert len(idx) == 3
    assert set(idx.status) == {"usable", "missing"}
    missing = idx[idx.status == "missing"].iloc[0]
    assert missing.crop_id == "ghost__missing__0_0"
    assert missing.reason == "hr_png_missing"
    usable = idx[idx.status == "usable"]
    assert len(usable) == 2
    for _, r in usable.iterrows():
        p = corpus["out"] / "npz" / f"{r.crop_id}.npz"
        assert contract.sha256_file(p) == r.checksum
        with np.load(p) as z:
            assert z["lr"].shape == (3, 128, 128) and z["lr"].dtype == np.float32
            m = json.loads(str(z["meta"]))
            assert m["version"] == "lr_synth_v3.0"
            assert m["params_hash"] == lr_synth.params_hash(corpus["params"])
    # census over the fixture corpus
    report = contract.census(pd.read_parquet(corpus["meta"]).crop_id,
                             {"lr_synth_v2": idx})
    assert report["all_accounted"]


def test_rebuild_is_byte_identical(corpus):
    p = corpus["out"] / "npz"
    before = {f.name: contract.sha256_file(f) for f in p.glob("*.npz")}
    assert before
    for f in p.glob("*.npz"):
        f.unlink()
    lr_synth_build.build_shard(corpus["meta"], corpus["export"],
                               corpus["out"], shard=0, num_shards=1)
    after = {f.name: contract.sha256_file(f) for f in p.glob("*.npz")}
    assert before == after


def test_resume_skips_existing(corpus):
    # a second run must not rewrite payloads (mtimes unchanged)
    p = corpus["out"] / "npz"
    mtimes = {f.name: f.stat().st_mtime_ns for f in p.glob("*.npz")}
    lr_synth_build.build_shard(corpus["meta"], corpus["export"],
                               corpus["out"], shard=0, num_shards=1)
    assert mtimes == {f.name: f.stat().st_mtime_ns for f in p.glob("*.npz")}


def test_sharding_partitions_all_crops(corpus):
    meta = pd.read_parquet(corpus["meta"])
    seen = []
    for s in range(3):
        seen += list(lr_synth_build.shard_rows(meta, s, 3).crop_id)
    assert sorted(seen) == sorted(meta.crop_id)


def test_unfitted_harmonisation_refused(corpus, tmp_path):
    params = lr_synth.make_params()  # per_provider_quantile, maps=None
    out = tmp_path / "lr_synth_v2"
    out.mkdir()
    (out / "degrade_params.json").write_text(json.dumps(params))
    with pytest.raises(RuntimeError, match="not fitted"):
        lr_synth_build.build_shard(corpus["meta"], corpus["export"], out,
                                   shard=0, num_shards=1)
