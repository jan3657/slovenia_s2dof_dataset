"""Load registry.yaml and compute schema_valid (design §4).

schema_valid is the per-commit gate. It tolerates routes marked
verification: pending - recording an unverified route is legal, selecting it
is not (that is the release gate's job).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import yaml

from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, AccessRoute, Product, Registry, Source,
)
from data.aerial.sources.stores import (
    ChecksumMismatchError, EvidenceStore, LicenceStore, MissingSnapshotError,
)

DEFAULT_REGISTRY_PATH = Path("data/aerial/sources/registry.yaml")


@dataclass(frozen=True)
class ValidationIssue:
    level: str  # "error" | "warning"
    where: str
    message: str


# The parsed registry, keyed by the file it came from AND that file's identity
# on disk, so an edited registry is never served stale. Guarded by a lock
# because the fetch pool reaches this from up to `workers x hosts` threads.
_registry_cache: dict[Path, tuple[tuple[int, int], Registry]] = {}
_registry_lock = threading.Lock()


def load_registry(path: Path) -> Registry:
    """Parse ``registry.yaml``. Repeat loads of an unchanged file are free.

    The cache is not a micro-optimisation. ``load_registry`` sits on the
    fetch's PER-GROUP path - ``driver_for(entry)`` calls each product's
    ``raster_driver()``, which calls this - and it cost 80.6 ms per call warm:
    a 27,786-crop run spent over half an hour of GIL-held YAML parsing and
    pydantic validation, re-reading the same 68 KB file off a shared
    filesystem tens of thousands of times. Because the GIL serialises it,
    widening the pool did not help; the workers queued.

    That is not a theory about what it costs. A stack dump of the login-node
    run wedged on 2026-08-05 caught 26 threads: 22 were inside this function,
    six of those blocked in ``read_text`` on ceph, and NOT ONE was in a
    network call. The run was not fetching. It was parsing this file.

    Keyed on ``(st_mtime_ns, st_size)`` rather than path alone, because tests
    and the smoke run both rewrite registries in place and a cache that
    outlived its file would be a correctness bug rather than a speed-up.
    Sharing one instance is safe: every schema model is
    ``ConfigDict(frozen=True)``.
    """
    resolved = Path(path).resolve()
    st = resolved.stat()
    stamp = (st.st_mtime_ns, st.st_size)

    with _registry_lock:
        hit = _registry_cache.get(resolved)
        if hit is not None and hit[0] == stamp:
            return hit[1]

    # Parsed OUTSIDE the lock: it is the expensive part, and holding a global
    # lock across it would re-serialise exactly what this cache exists to stop.
    # A concurrent duplicate parse is harmless - both produce equal values and
    # the last writer wins.
    registry = Registry.model_validate(yaml.safe_load(resolved.read_text()))

    with _registry_lock:
        _registry_cache[resolved] = (stamp, registry)
    return registry


def iter_routes(registry: Registry) -> Iterator[tuple[Source, Product, AccessRoute]]:
    for src in registry.sources:
        for prod in src.products:
            for route in prod.access_routes:
                yield src, prod, route


def schema_valid(
    registry: Registry, *, licence_store: LicenceStore, evidence_store: EvidenceStore
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    for lic_id, lic in registry.licences.items():
        try:
            licence_store.verify(lic.snapshot_id)
        except ChecksumMismatchError as exc:
            issues.append(ValidationIssue("error", f"licence:{lic_id}", str(exc)))
        except MissingSnapshotError as exc:
            issues.append(ValidationIssue("error", f"licence:{lic_id}", str(exc)))
        for right_name, right in lic.rights.items():
            for ev_id in right.evidence:
                if not evidence_store.exists(ev_id):
                    issues.append(ValidationIssue(
                        "error", f"licence:{lic_id}.{right_name}",
                        f"evidence ref {ev_id} does not resolve"))

    known_snapshots = {lic.snapshot_id for lic in registry.licences.values()}
    for src, prod, route in iter_routes(registry):
        where = f"{src.id}/{prod.id}/{route.id}"
        if prod.licence not in known_snapshots:
            issues.append(ValidationIssue(
                "error", where, f"licence ref {prod.licence} does not resolve to a licence"))
        for axis, name in (("discovery", route.discovery.driver),
                           ("transport", route.transport.driver),
                           ("raster", route.raster.driver)):
            if name not in IMPLEMENTED_DRIVERS[axis]:
                issues.append(ValidationIssue(
                    "warning", where,
                    f"{axis} driver {name!r} is declared but not implemented in Phase 0"))
    return issues
