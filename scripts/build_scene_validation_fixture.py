#!/usr/bin/env python
"""Rebuild `data/aerial/tests/scene_validation_fixture.npz`.

    python scripts/build_scene_validation_fixture.py --crops data/aerial/corpus_smoke

The fixture is what lets `data/aerial/tests/test_corpus_scene_truth.py` score
the scene labeller against 100 hand labels with no model, no crops and no
network - it holds, for each hand-labelled crop, the RemoteCLIP image
embedding, the per-family text embeddings of the shipped prompt bank, and the
eleven MEASURED ESA WorldCover class proportions.

This script is the only thing that may write it, and it is deliberately not
part of any test: it downloads a 1.7 GB checkpoint and reads WorldCover over
the network. Run it after changing the prompt bank, the default architecture
or the crop set, then re-run the truth tests and read what the change cost.
The tests refuse a fixture built from any checkpoint but the pinned default,
so a fixture and a labeller cannot drift apart silently.

The crops themselves are not in git (`data/aerial/corpus_smoke`), so a
rebuild needs the smoke corpus on disk.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from data.aerial.corpus.candidate import read_parquet                # noqa: E402
from data.aerial.corpus.label_cover import (                         # noqa: E402
    WORLDCOVER_BUCKET, WORLDCOVER_CLASSES, cover_label, read_cover_window,
    worldcover_gdal_env,
)
from data.aerial.corpus.label_scene import (                         # noqa: E402
    DEFAULT_ARCH, REMOTECLIP_FILES, REMOTECLIP_REPO, image_embeddings,
    load_family_table, load_remoteclip, select_device, text_embeddings,
)

TRUTH_PATH = REPO_ROOT / "data/aerial/corpus/scene_validation.json"
FIXTURE_PATH = REPO_ROOT / "data/aerial/tests/scene_validation_fixture.npz"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--crops", type=Path, required=True,
                        help="smoke corpus root holding candidates.parquet "
                             "and crops/")
    parser.add_argument("--arch", default=DEFAULT_ARCH,
                        choices=sorted(REMOTECLIP_FILES))
    parser.add_argument("--out", type=Path, default=FIXTURE_PATH)
    parser.add_argument("--device", default=None,
                        help="cuda or cpu; default picks cuda when available")
    args = parser.parse_args(argv)

    import rasterio
    from huggingface_hub import hf_hub_download

    truth = json.loads(TRUTH_PATH.read_text())
    wanted = [row["crop_id"] for row in truth["crops"]]
    table = load_family_table()

    by_id = {c.crop_id: c for c in read_parquet(str(args.crops / "candidates.parquet"))
             if c.qc_status == "pass" and c.dedup_survivor}
    missing = [cid for cid in wanted if cid not in by_id]
    if missing:
        raise SystemExit(f"{len(missing)} hand-labelled crops are not in "
                         f"{args.crops}, e.g. {missing[:3]}")
    rows = [by_id[cid] for cid in wanted]

    # --- measured cover, one window per crop ---
    names = tuple(WORLDCOVER_CLASSES[k] for k in sorted(WORLDCOVER_CLASSES))
    proportions = []
    t0 = time.monotonic()
    # The stage's env, not a hand-rolled one: this is the third place that
    # opened /vsis3 with no timeouts in it, and the second cost a run 5 h 24 m.
    with rasterio.Env(**worldcover_gdal_env()):
        def opener(key: str):
            return rasterio.open(f"/vsis3/{WORLDCOVER_BUCKET}/{key}")

        for c in rows:
            codes, transform, keys = read_cover_window(c.bbox, c.crs,
                                                       open_dataset=opener)
            label = cover_label(c.crop_id, codes, transform, crop_crs=c.crs,
                                crop_bbox=c.bbox, keys=keys)
            if not label.usable:
                raise SystemExit(f"{c.crop_id} has an unusable cover window "
                                 f"({label.covered_fraction:.3f} covered); it "
                                 f"cannot be part of a scoring fixture")
            d = label.as_dict()
            proportions.append([d.get(n, 0.0) for n in names])
    print(f"cover: {len(proportions)} windows in {time.monotonic()-t0:.1f}s",
          flush=True)

    # --- the labelling model ---
    device = select_device(args.device)
    checkpoint = hf_hub_download(repo_id=REMOTECLIP_REPO,
                                 filename=REMOTECLIP_FILES[args.arch])
    clip = load_remoteclip(Path(checkpoint), arch=args.arch, device=device)
    print(f"model: {clip.model_id} ({clip.tensors_loaded} tensors) on {device}",
          flush=True)
    t1 = time.monotonic()
    text = text_embeddings(clip.model, clip.tokenizer, table, device=device)
    images = image_embeddings(clip.model, clip.preprocess,
                              [args.crops / c.png_path for c in rows],
                              device=device)
    encode_seconds = time.monotonic() - t1
    print(f"encode: {len(rows)} crops in {encode_seconds:.1f}s "
          f"({encode_seconds / len(rows):.3f} s/crop) on {device}", flush=True)

    np.savez_compressed(
        args.out,
        crop_ids=np.array(wanted),
        family_ids=np.array(list(table.family_ids)),
        family_text_embedding=np.asarray(text, dtype=np.float64),
        image_embedding=np.asarray(images, dtype=np.float32),
        cover_classes=np.array(names),
        cover_proportions=np.asarray(proportions, dtype=np.float64),
        model_id=np.array(clip.model_id),
        checkpoint_sha256=np.array(clip.checkpoint_sha256),
        worldcover_version=np.array("v200-2021"),
    )
    print(f"wrote {args.out} ({args.out.stat().st_size} bytes, "
          f"{len(wanted)} crops)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
