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

import numpy as np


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
