"""
data/slovenia/npz_io.py  —  centralized, fast, crash-safe npz writer for the pipeline
=====================================================================================
The corpus npz is ~265 MB raw, ~262 MB of which is the float32 HR pyramid. np.savez_COMPRESSED of
that costs ~20 s/cell of single-threaded zlib, while np.load reads it back in ~1.3 s — and every
enrichment stage (coreg, temporal, osm) reloads the cell and re-compresses the *unchanged* HR. That
recompression was the dominant cost of corpus generation.

Default here is UNCOMPRESSED (np.savez): ~59× faster to write, ~3.5× larger on disk (~265 MB vs
~76 MB), and faster to load at train time too. Storage budget is ample (≈160 GB for the new cells
uncompressed, vs ~1.3 TB free). Set env SLOVENIA_NPZ_COMPRESS=1 to force the legacy compressed format.

Writes go to a temp file in the SAME directory then os.replace() — atomic, so a killed/timed-out
process can never leave a truncated/corrupt npz (also fixes the SIGKILL-mid-write hazard of the
hard-timeout drivers).
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import numpy as np

# ── pair discovery ───────────────────────────────────────────────────────────────────────────────
# pairs/ holds several npz SPECIES, not just pairs: the additive v5.1 sidecars (<cell>.sv2.npz with
# only S_oracle_core_v2/channels/meta_v2, <cell>.synth.npz with only lr_synth/meta) and the legacy
# <cell>__S_core_v0.npz. A naive `*.npz` (or `nat_*.npz`) glob matches all of them, which has now bitten
# four call sites — coregister_pairs (KeyError on missing 'lr'), run_mopup (pending inflated 730→1255 and
# bogus cell names fed to enrich_temporal), pack_S, and finalize_expansion. Discover pairs through
# pair_paths()/pair_cells() instead of globbing, so the rule lives in exactly one place.
SIDECAR_SUFFIXES = (".sv2.npz", ".synth.npz", "__S_core_v0.npz")


def is_pair_npz(path) -> bool:
    """True iff `path` is a main pair npz (not a sidecar species, not a temp file)."""
    n = os.path.basename(str(path))
    return n.endswith(".npz") and not n.endswith(SIDECAR_SUFFIXES) and ".tmp" not in n


def pair_paths(pairs_dir, cells: str | list[str] | None = None) -> list[Path]:
    """Main pair npz paths under `pairs_dir`, sorted. `cells` (comma-str or list) restricts + orders."""
    pairs_dir = Path(pairs_dir)
    if cells:
        names = cells.split(",") if isinstance(cells, str) else list(cells)
        return [pairs_dir / f"{n.strip()}.npz" for n in names if n.strip()]
    return sorted(p for p in pairs_dir.glob("*.npz") if is_pair_npz(p))


def pair_cells(pairs_dir) -> list[str]:
    """Cell names of every main pair npz under `pairs_dir`, sorted."""
    return [p.name[:-4] for p in pair_paths(pairs_dir)]


def compress_default() -> bool:
    return os.environ.get("SLOVENIA_NPZ_COMPRESS", "0").lower() not in ("0", "", "false", "no")


def save_npz(path, _compress: bool | None = None, **arrays) -> None:
    """Atomically write **arrays to `path`.npz. Uncompressed unless _compress (or env) says otherwise."""
    path = str(path)
    if not path.endswith(".npz"):
        path += ".npz"
    comp = compress_default() if _compress is None else _compress
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(suffix=".npz", dir=d)   # same dir → os.replace is atomic (no cross-fs)
    os.close(fd)
    try:
        (np.savez_compressed if comp else np.savez)(tmp, **arrays)  # tmp ends .npz → written verbatim
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.remove(tmp)
