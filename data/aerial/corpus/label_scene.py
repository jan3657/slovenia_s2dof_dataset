"""Scene family per crop, from two independent sources that must agree
(design D5, parent §7).

Parent §7 is explicit that RemoteCLIP is not ground truth. The rule this
module implements is therefore:

    primary family = RemoteCLIP argmax, IF ESA WorldCover's measured
    proportions do not contradict it; otherwise `family_disputed`.

A disputed crop keeps its secondary labels and stays in the candidate table;
it is simply not counted towards any quota cell (decision S6).

Everything a reviewer needs to audit that rule - the families, their parent
§7 shares, the prompt bank and the WorldCover predicates - is data, in
`scene_families.yaml`, not code. This module only loads and validates it.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Mapping, Sequence

import yaml

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES

DEFAULT_FAMILY_TABLE = Path(__file__).with_name("scene_families.yaml")


@dataclass(frozen=True)
class Predicate:
    """One necessary condition on measured WorldCover proportions. `min` and
    `max` are inclusive bounds on the summed proportion of a named group."""
    group: str
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class FamilySpec:
    id: str
    share: Fraction
    prompts: tuple[str, ...]
    requires: tuple[Predicate, ...]


@dataclass(frozen=True)
class FamilyTable:
    version: str
    min_top1_posterior: float
    min_top1_top2_margin: float
    secondary_min_posterior: float
    groups: Mapping[str, tuple[str, ...]]
    families: tuple[FamilySpec, ...]

    @property
    def family_ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.families)

    @property
    def shares(self) -> dict[str, Fraction]:
        return {f.id: f.share for f in self.families}

    def spec(self, family_id: str) -> FamilySpec:
        for f in self.families:
            if f.id == family_id:
                return f
        raise KeyError(family_id)

    def members(self, group: str) -> tuple[str, ...]:
        return self.groups[group]


def load_family_table(path: Path = DEFAULT_FAMILY_TABLE) -> FamilyTable:
    """Load and validate the scene-family table.

    Every check here exists because the failure it prevents is silent: a
    group naming a cover class that does not exist would make a veto
    unreachable; a family with no predicate would make RemoteCLIP ground
    truth; shares that do not sum to one would make the 40-cell quota table
    miss the pilot total.
    """
    raw = yaml.safe_load(Path(path).read_text())
    version = raw["version"]
    thresholds = raw["thresholds"]

    cover_names = set(WORLDCOVER_CLASSES.values())
    groups: dict[str, tuple[str, ...]] = {}
    for name, members in raw["groups"].items():
        for m in members:
            if m not in cover_names:
                raise ValueError(
                    f"group {name!r} member {m!r} is not a WorldCover class")
        groups[name] = tuple(members)

    families: list[FamilySpec] = []
    seen: set[str] = set()
    for spec in raw["families"]:
        fid = spec["id"]
        if fid in seen:
            raise ValueError(f"duplicate family id {fid!r}")
        seen.add(fid)
        prompts = tuple(spec.get("prompts") or ())
        if not prompts:
            raise ValueError(f"family {fid!r} needs at least one prompt")
        preds: list[Predicate] = []
        for p in spec.get("requires") or ():
            group = p["group"]
            if group not in groups:
                raise ValueError(f"family {fid!r} names unknown group {group!r}")
            lo, hi = p.get("min"), p.get("max")
            if lo is None and hi is None:
                raise ValueError(
                    f"family {fid!r} predicate on group {group!r} bounds nothing")
            for bound in (lo, hi):
                if bound is not None and not (0.0 <= float(bound) <= 1.0):
                    raise ValueError(
                        f"family {fid!r} predicate bound {bound} is outside [0, 1]")
            if lo is not None and hi is not None and float(lo) > float(hi):
                raise ValueError(
                    f"family {fid!r} predicate min {lo} exceeds max {hi}")
            preds.append(Predicate(group=group,
                                   min=None if lo is None else float(lo),
                                   max=None if hi is None else float(hi)))
        if not preds:
            raise ValueError(f"family {fid!r} needs at least one predicate: an "
                             f"unvetoable family would make RemoteCLIP ground truth")
        families.append(FamilySpec(id=fid, share=Fraction(str(spec["share"])),
                                   prompts=prompts, requires=tuple(preds)))

    if not families:
        raise ValueError("the family table declares no families")
    total = sum(f.share for f in families)
    if total != Fraction(1):
        raise ValueError(f"family shares must sum to exactly 1, got {total}")

    return FamilyTable(
        version=version,
        min_top1_posterior=float(thresholds["min_top1_posterior"]),
        min_top1_top2_margin=float(thresholds["min_top1_top2_margin"]),
        secondary_min_posterior=float(thresholds["secondary_min_posterior"]),
        groups=groups, families=tuple(families))


# --- RemoteCLIP -------------------------------------------------------------
# Verified 2026-07-30 against https://huggingface.co/api/models/chendelong/RemoteCLIP:
# ungated, and its file list is exactly these three checkpoints.
REMOTECLIP_REPO = "chendelong/RemoteCLIP"
REMOTECLIP_FILES = {
    "RN50": "RemoteCLIP-RN50.pt",
    "ViT-B-32": "RemoteCLIP-ViT-B-32.pt",
    "ViT-L-14": "RemoteCLIP-ViT-L-14.pt",
}
DEFAULT_ARCH = "ViT-B-32"
# CLIP's learned logit scale, exp(t) ~ 100. Zero-shot scoring convention.
DEFAULT_LOGIT_SCALE = 100.0


def model_id(arch: str = DEFAULT_ARCH) -> str:
    if arch not in REMOTECLIP_FILES:
        raise ValueError(f"unknown RemoteCLIP architecture {arch!r}")
    return f"{REMOTECLIP_REPO}:{REMOTECLIP_FILES[arch]}"


@dataclass(frozen=True)
class SceneLabel:
    crop_id: str
    primary_family: str | None
    disputed: bool
    dispute_reason: str | None
    top1_family: str
    top1_posterior: float
    posterior: tuple[tuple[str, float], ...]
    secondary_families: tuple[str, ...]
    model_id: str
    table_version: str


def family_posterior(image_emb, text_emb, *, logit_scale: float = DEFAULT_LOGIT_SCALE):
    """Softmax over cosine similarity between one image embedding and the
    per-family text embeddings, in `table.family_ids` order."""
    import numpy as np

    image = np.asarray(image_emb, dtype=np.float64).reshape(-1)
    text = np.asarray(text_emb, dtype=np.float64)
    if text.ndim != 2 or text.shape[1] != image.shape[0]:
        raise ValueError(f"text_emb {text.shape} does not match image {image.shape}")
    inorm = np.linalg.norm(image)
    tnorm = np.linalg.norm(text, axis=1)
    sims = np.zeros(text.shape[0], dtype=np.float64)
    if inorm > 0:
        safe = tnorm > 0
        sims[safe] = (text[safe] @ image) / (tnorm[safe] * inorm)
    logits = logit_scale * sims
    logits -= logits.max()
    exp = np.exp(logits)
    return exp / exp.sum()


def consistency_reasons(spec: FamilySpec, cover, table: FamilyTable
                        ) -> tuple[str, ...]:
    """Every way `cover` contradicts `spec`. Empty means "not contradicted",
    which is the only thing WorldCover is asked to certify."""
    out: list[str] = []
    for pred in spec.requires:
        value = cover.group_proportion(table.members(pred.group))
        if pred.min is not None and value < pred.min:
            out.append(f"{pred.group}={value:.3f} < min {pred.min}")
        if pred.max is not None and value > pred.max:
            out.append(f"{pred.group}={value:.3f} > max {pred.max}")
    return tuple(out)


def scene_label(crop_id: str, posterior, cover, table: FamilyTable, *,
                model_id: str) -> SceneLabel:
    import numpy as np

    probs = np.asarray(posterior, dtype=np.float64).reshape(-1)
    if probs.shape[0] != len(table.family_ids):
        raise ValueError(
            f"posterior has {probs.shape[0]} entries, table has "
            f"{len(table.family_ids)} families")
    order = sorted(range(len(probs)), key=lambda i: (-probs[i], table.family_ids[i]))
    ranked = tuple((table.family_ids[i], float(probs[i])) for i in order)
    top1, p1 = ranked[0]
    p2 = ranked[1][1] if len(ranked) > 1 else 0.0
    secondary = tuple(name for name, p in ranked[1:]
                      if p >= table.secondary_min_posterior)

    reason: str | None = None
    if not cover.usable:
        reason = "cover_incomplete"
    elif p1 < table.min_top1_posterior:
        reason = f"low_confidence:{p1:.3f}"
    elif (p1 - p2) < table.min_top1_top2_margin:
        reason = f"low_margin:{p1 - p2:.3f}"
    else:
        contradictions = consistency_reasons(table.spec(top1), cover, table)
        if contradictions:
            reason = "worldcover_inconsistent:" + ";".join(contradictions)

    return SceneLabel(
        crop_id=crop_id, primary_family=None if reason else top1,
        disputed=reason is not None, dispute_reason=reason,
        top1_family=top1, top1_posterior=p1, posterior=ranked,
        secondary_families=secondary, model_id=model_id,
        table_version=table.version)


# --- model paths (integration only) -----------------------------------------
def load_remoteclip(checkpoint: Path, arch: str = DEFAULT_ARCH, device: str = "cpu"):
    """Open the RemoteCLIP weights on top of an open_clip backbone. Network
    and torch are imported here, never at module import, so unit tests never
    pay for them or reach for them."""
    import open_clip
    import torch

    model, _, preprocess = open_clip.create_model_and_transforms(arch)
    state = torch.load(str(checkpoint), map_location="cpu")
    model.load_state_dict(state)
    model = model.to(device).eval()
    return model, preprocess, open_clip.get_tokenizer(arch)


def text_embeddings(model, tokenizer, table: FamilyTable, device: str = "cpu"):
    """One L2-normalised embedding per family: the mean of its prompt
    embeddings, which is the standard zero-shot prompt-ensembling recipe."""
    import numpy as np
    import torch

    rows = []
    with torch.no_grad():
        for spec in table.families:
            tokens = tokenizer(list(spec.prompts)).to(device)
            emb = model.encode_text(tokens).float()
            emb = emb / emb.norm(dim=-1, keepdim=True)
            mean = emb.mean(dim=0)
            rows.append((mean / mean.norm()).cpu().numpy())
    return np.stack(rows).astype(np.float64)


def image_embeddings(model, preprocess, png_paths: Sequence[Path],
                     device: str = "cpu", batch_size: int = 32):
    import numpy as np
    import torch
    from PIL import Image

    out = []
    with torch.no_grad():
        for start in range(0, len(png_paths), batch_size):
            batch = png_paths[start:start + batch_size]
            tensors = [preprocess(Image.open(p).convert("RGB")) for p in batch]
            stacked = torch.stack(tensors).to(device)
            emb = model.encode_image(stacked).float()
            emb = emb / emb.norm(dim=-1, keepdim=True)
            out.append(emb.cpu().numpy())
    return np.concatenate(out).astype(np.float64)


def _main(argv: Sequence[str] | None = None) -> int:
    """Explicitly-marked integration path: download the checkpoint and print
    its sha256, which packaging records as the labelling model's identity.

        python -m data.aerial.corpus.label_scene --download --arch ViT-B-32

    The checkpoint's own licence is NOT established. `package.py` records the
    model id and digest and the dataset card reports the labelling model's
    licence status as unverified - a shortfall, not a claim.
    """
    import argparse
    import hashlib

    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("--arch", default=DEFAULT_ARCH, choices=sorted(REMOTECLIP_FILES))
    args = parser.parse_args(argv)

    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id=REMOTECLIP_REPO,
                           filename=REMOTECLIP_FILES[args.arch])
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    print(f"{model_id(args.arch)}\n{path}\nsha256={digest}")
    return 0


if __name__ == "__main__":  # pragma: no cover - integration entry point
    raise SystemExit(_main())
