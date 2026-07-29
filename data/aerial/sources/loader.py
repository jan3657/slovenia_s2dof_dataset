"""Load registry.yaml and compute schema_valid (design §4).

schema_valid is the per-commit gate. It tolerates routes marked
verification: pending - recording an unverified route is legal, selecting it
is not (that is the release gate's job).
"""
from __future__ import annotations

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


def load_registry(path: Path) -> Registry:
    return Registry.model_validate(yaml.safe_load(Path(path).read_text()))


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
