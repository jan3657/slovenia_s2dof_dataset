"""Home-quota headroom gate. The ceiling is the quota xattr, never df."""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path("/ceph/grid/home/jd3099")


def quota_free_bytes(path: Path = HOME) -> int:
    quota = int(os.getxattr(path, "ceph.quota.max_bytes"))
    used = int(os.getxattr(path, "ceph.dir.rbytes"))
    return quota - used


def require_headroom(min_bytes: int, path: Path = HOME) -> int:
    free = quota_free_bytes(path)
    if free < min_bytes:
        raise SystemExit(
            f"quota preflight FAILED: {free / 2**30:.1f} GiB free on {path}, "
            f"need {min_bytes / 2**30:.1f} GiB")
    return free
