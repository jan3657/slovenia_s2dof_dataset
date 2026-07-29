"""Probe records: computation of route_probed, and the on-disk store.

Probe output lives entirely here, never in registry.yaml (design §4). The
registry and the probe tree are joined by path convention:

    probes/<source>/<product>/<route>/<run_id>.json
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from data.aerial.probe.checks import GATING_CHECKS, CheckResult


@dataclass(frozen=True)
class ProbeRecord:
    run_id: str
    source_id: str
    product_id: str
    route_id: str
    started_utc: str
    checks: list[CheckResult] = field(default_factory=list)
    route_probed: bool = False


def compute_route_probed(checks: Sequence[CheckResult], *, verification: str) -> bool:
    """A route is probed only when every gating check passes.

    A route marked `verification: pending` can NEVER be probed, whatever the
    checks say. Recording an unverified route is legal; selecting it is not.
    """
    if verification == "pending":
        return False
    by_name = {c.name: c for c in checks}
    return all(by_name.get(name) is not None and by_name[name].status == "pass"
               for name in GATING_CHECKS)


def probe_path(root: Path, source_id: str, product_id: str, route_id: str,
               run_id: str) -> Path:
    return Path(root) / source_id / product_id / route_id / f"{run_id}.json"


class ProbeStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def write(self, record: ProbeRecord) -> Path:
        path = probe_path(self.root, record.source_id, record.product_id,
                          record.route_id, record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(record)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return path

    def _dir(self, source_id: str, product_id: str, route_id: str) -> Path:
        return self.root / source_id / product_id / route_id

    def history(self, source_id: str, product_id: str, route_id: str) -> list[ProbeRecord]:
        d = self._dir(source_id, product_id, route_id)
        if not d.exists():
            return []
        out = []
        for p in sorted(d.glob("*.json")):
            raw = json.loads(p.read_text())
            raw["checks"] = [CheckResult(**c) for c in raw.get("checks", [])]
            out.append(ProbeRecord(**raw))
        return out

    def latest(self, source_id: str, product_id: str, route_id: str) -> ProbeRecord | None:
        hist = self.history(source_id, product_id, route_id)
        return hist[-1] if hist else None
