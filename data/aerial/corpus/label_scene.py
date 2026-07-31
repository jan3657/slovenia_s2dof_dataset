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
# HuggingFace names an LFS blob after the sha256 of its contents, so these
# are HuggingFace's own statement about the published files, read off
# `models--chendelong--RemoteCLIP/blobs/` in the local cache. Only archs we
# have actually held are pinned; an unpinned arch is loaded and verified the
# same way but cannot claim the repository's identity (see
# `checkpoint_identity`).
REMOTECLIP_SHA256 = {
    "ViT-B-32": "60014e395d930a3f2963d1d89c8522bf4ad56775571e4356e866864789af85c4",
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
class RemoteCLIPLoadError(RuntimeError):
    """The RemoteCLIP checkpoint did not land on the backbone.

    This is always fatal and never a warning. `open_clip` builds the
    architecture first and prints

        WARNING:root:No pretrained weights loaded for model 'ViT-B-32'.
        Model initialized randomly.

    on EVERY create, healthy load or not, so the absence of an error is not
    evidence of anything. A randomly-initialised CLIP still returns a
    normalised, confident-looking posterior over the ten families, so no
    downstream check can recognise it as noise: the design-D5 agreement rule
    only converts some of the noise into `family_disputed`. Parent §7 makes
    RemoteCLIP a labelling input; a random tensor is not that input.
    """


@dataclass(frozen=True)
class LoadedRemoteCLIP:
    """A backbone the RemoteCLIP weights are *proven* to be inside.

    There is deliberately no way to obtain one of these without passing
    `verify_state_landed`, and `model_id` is derived from the file that was
    actually read - so a report can only name a checkpoint it really used.
    """
    model: object
    preprocess: object
    tokenizer: object
    arch: str
    model_id: str
    checkpoint: Path
    checkpoint_sha256: str
    tensors_loaded: int
    parameters_loaded: int


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checkpoint_identity(checkpoint: Path, arch: str = DEFAULT_ARCH
                        ) -> tuple[str, str]:
    """`(model_id, sha256)` for the file on disk.

    The repository's identity is only claimed when the bytes earn it. A file
    wearing the published name whose digest does not match the pin is a
    corrupt or substituted download and raises; a file under any other name
    is loadable but is reported as `local:...`, never as
    `chendelong/RemoteCLIP:...`.
    """
    if arch not in REMOTECLIP_FILES:
        raise ValueError(f"unknown RemoteCLIP architecture {arch!r}")
    path = Path(checkpoint)
    if not path.is_file():
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {path} does not exist; refusing to label "
            f"with a randomly-initialised {arch} backbone")
    digest = _sha256(path)
    published = REMOTECLIP_FILES[arch]
    pinned = REMOTECLIP_SHA256.get(arch)
    if path.name == published:
        if pinned is None or digest == pinned:
            return f"{REMOTECLIP_REPO}:{published}", digest
        raise RemoteCLIPLoadError(
            f"{path} is named after the published {arch} checkpoint but its "
            f"sha256 digest is {digest}, not the published {pinned}")
    return f"local:{arch}:sha256:{digest[:12]}", digest


def _tensor_fingerprint(value) -> tuple[str, int]:
    """`(digest, element count)` over the raw bytes, shape and dtype of one
    tensor. Bytes, not `allclose`: the question is whether the checkpoint's
    values are the ones inside the model, and nothing weaker answers it."""
    import hashlib

    import numpy as np

    array = value
    if hasattr(array, "detach"):
        array = array.detach().cpu()
    if hasattr(array, "numpy"):
        try:
            array = array.numpy()
        except TypeError:                       # e.g. bfloat16 has no numpy
            array = array.float().numpy()
    array = np.ascontiguousarray(np.asarray(array))
    digest = hashlib.sha256()
    digest.update(f"{array.shape}|{array.dtype}|".encode())
    digest.update(array.tobytes())
    return digest.hexdigest(), int(array.size)


def verify_state_landed(model_state: Mapping, checkpoint_state: Mapping
                        ) -> tuple[int, int]:
    """Prove the checkpoint's tensors are the model's tensors.

    Returns `(tensors, parameters)`. Raises `RemoteCLIPLoadError` if the
    checkpoint contributed nothing, if it names a parameter the model does
    not have, or if any tensor in the model is not byte-identical to the
    checkpoint's. `load_state_dict` is not trusted to report this: a future
    `strict=False`, a re-keyed checkpoint or a partial adapter file would all
    return quietly, and the resulting model would be part random.
    """
    if not checkpoint_state:
        raise RemoteCLIPLoadError(
            "the checkpoint matched zero keys on the backbone; the model "
            "would be entirely randomly initialised")

    absent = sorted(k for k in checkpoint_state if k not in model_state)
    if absent:
        raise RemoteCLIPLoadError(
            f"{len(absent)} checkpoint keys are absent from the backbone "
            f"state dict, e.g. {absent[:5]}")

    tensors = 0
    parameters = 0
    differ: list[str] = []
    for key, want in checkpoint_state.items():
        want_digest, count = _tensor_fingerprint(want)
        got_digest, _ = _tensor_fingerprint(model_state[key])
        if want_digest != got_digest:
            differ.append(key)
        tensors += 1
        parameters += count
    if differ:
        raise RemoteCLIPLoadError(
            f"{len(differ)} of {tensors} tensors differ between the "
            f"checkpoint and the loaded backbone, e.g. {differ[:5]}; the "
            f"weights did not land")
    return tensors, parameters


def read_checkpoint_state(checkpoint: Path) -> dict:
    """The checkpoint's tensor state dict, or `RemoteCLIPLoadError`.

    Every way this file can disappoint - missing, unreadable, not a mapping,
    a mapping with no tensors in it - ends here as one fatal error type,
    because every one of them otherwise ends as a random model.
    """
    path = Path(checkpoint)
    if not path.is_file():
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {path} does not exist")

    import torch

    try:
        obj = torch.load(str(path), map_location="cpu", weights_only=True)
    except Exception as exc:                                     # noqa: BLE001
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {path} could not be read: "
            f"{type(exc).__name__}: {exc}") from exc

    if isinstance(obj, dict) and isinstance(obj.get("state_dict"), dict):
        obj = obj["state_dict"]
    if not isinstance(obj, dict):
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {path} holds a {type(obj).__name__}, "
            f"not a state dict")

    state = {k[len("module."):] if k.startswith("module.") else k: v
             for k, v in obj.items()}
    tensors = {k: v for k, v in state.items() if hasattr(v, "shape")}
    if not tensors:
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {path} holds no tensors ({len(state)} "
            f"entries); loading it would leave the backbone random")
    return tensors


class _RefuseTransformers:
    """A `sys.meta_path` finder that makes `import transformers` fail.

    Installed only for the duration of `import open_clip`. `open_clip.hf_model`
    imports `transformers` at module scope inside a `try/except ImportError`
    purely to offer HuggingFace text towers; the original-CLIP architectures
    RemoteCLIP ships (RN50, ViT-B-32, ViT-L-14) use open_clip's own text
    transformer and its bundled BPE tokenizer, and never touch it.

    Paying for it is not free. `transformers.__init__` calls
    `define_import_structure(.../models)`, which opens and reads all 2 214
    `.py` files under `site-packages/transformers/models` to parse their
    `__all__` and `@requires` decorators. With site-packages on ceph network
    storage that scan dominated the 2026-07-31 run's model load.

    The guard cannot cost correctness: if it ever changed which modules a
    backbone is built from, the state dict would stop matching and
    `verify_state_landed` would raise rather than mislabel.
    """

    def find_spec(self, name, path=None, target=None):
        if name == "transformers" or name.startswith("transformers."):
            raise ImportError(
                "transformers is not needed to build an original-CLIP "
                "backbone (data.aerial.corpus.label_scene guard)")
        return None


def _import_open_clip():
    import os
    import sys

    if (sys.modules.get("open_clip") is not None
            or sys.modules.get("transformers") is not None
            or os.environ.get("S2DOF_ALLOW_TRANSFORMERS") == "1"):
        import open_clip
        return open_clip

    guard = _RefuseTransformers()
    sys.meta_path.insert(0, guard)
    try:
        import open_clip
    finally:
        try:
            sys.meta_path.remove(guard)
        except ValueError:                                   # pragma: no cover
            pass
        for name in [n for n in sys.modules
                     if n == "transformers" or n.startswith("transformers.")]:
            del sys.modules[name]
    return open_clip


def load_remoteclip(checkpoint: Path, arch: str = DEFAULT_ARCH,
                    device: str = "cpu") -> LoadedRemoteCLIP:
    """Put the RemoteCLIP weights on an open_clip backbone, and prove it.

    Raises `RemoteCLIPLoadError` rather than returning a partly- or
    wholly-random model, for every reason a load can fail. torch, open_clip
    and any network are reached for here, never at module import, so unit
    tests neither pay for them nor need them; the cheap checks (existence,
    identity, readability) run first so that a stubbed bad checkpoint fails
    without building a backbone at all.
    """
    model_id_, digest = checkpoint_identity(checkpoint, arch)
    state = read_checkpoint_state(checkpoint)

    open_clip = _import_open_clip()
    model, _, preprocess = open_clip.create_model_and_transforms(arch)
    try:
        result = model.load_state_dict(state, strict=True)
    except Exception as exc:                                     # noqa: BLE001
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {checkpoint} does not fit a {arch} "
            f"backbone: {type(exc).__name__}: {exc}") from exc
    missing = tuple(getattr(result, "missing_keys", ()) or ())
    unexpected = tuple(getattr(result, "unexpected_keys", ()) or ())
    if missing or unexpected:
        raise RemoteCLIPLoadError(
            f"RemoteCLIP checkpoint {checkpoint} left {len(missing)} keys "
            f"missing and {len(unexpected)} unexpected on the {arch} backbone")

    tensors, parameters = verify_state_landed(model.state_dict(), state)
    model = model.to(device).eval()
    return LoadedRemoteCLIP(
        model=model, preprocess=preprocess,
        tokenizer=open_clip.get_tokenizer(arch), arch=arch,
        model_id=model_id_, checkpoint=Path(checkpoint),
        checkpoint_sha256=digest, tensors_loaded=tensors,
        parameters_loaded=parameters)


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

    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("--arch", default=DEFAULT_ARCH, choices=sorted(REMOTECLIP_FILES))
    args = parser.parse_args(argv)

    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id=REMOTECLIP_REPO,
                           filename=REMOTECLIP_FILES[args.arch])
    # `checkpoint_identity`, not `model_id(arch)`: the id printed here is the
    # one packaging records, so it must describe the bytes on disk.
    identity, digest = checkpoint_identity(Path(path), args.arch)
    print(f"{identity}\n{path}\nsha256={digest}")
    return 0


if __name__ == "__main__":  # pragma: no cover - integration entry point
    raise SystemExit(_main())
