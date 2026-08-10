"""One walk of the corpus, cached: crop_id -> sidecar path.

Every stage that takes a crop list was resolving ids with `rglob` per crop,
which is one directory traversal each and tens of thousands of metadata
round-trips on a network filesystem. Running two such stages at once is what
dropped enrichment from 30,000 crops an hour to 7,000 and stalled a GPU job's
imports behind it.

A single walk builds the whole map, and the map is cached next to the corpus
so later stages pay nothing. The cache is keyed on nothing - a corpus that
grows only ever gains crops, so a stale map misses new ids rather than
returning wrong ones, and `--refresh` rebuilds it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

INDEX_NAME = ".crop_index.json"


def build_index(corpus: Path) -> dict[str, str]:
    index: dict[str, str] = {}
    crops = corpus / "crops"
    for root, _dirs, files in os.walk(crops):
        for name in files:
            if not name.endswith(".json") or name.endswith(".reject.json"):
                continue
            index[name[:-5]] = os.path.join(root, name)
    return index


def load_index(corpus: Path, *, refresh: bool = False) -> dict[str, str]:
    cache = corpus / INDEX_NAME
    if not refresh and cache.exists():
        try:
            return json.loads(cache.read_text())
        except (OSError, ValueError):
            pass
    index = build_index(corpus)
    try:
        cache.write_text(json.dumps(index))
    except OSError:                                  # a read-only corpus
        pass
    return index
