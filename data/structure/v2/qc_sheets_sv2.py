"""
data/structure/v2/qc_sheets_sv2.py — G2 evidence: visual QC sheets for USER sign-off.
======================================================================================
For 12 tiles (6 fixed by the spec + 6 diverse picked across strata) renders
reports/sv2_qc/<tile>.png with columns [ HR hr_2.5 | v1 composite | v2 composite ] at native
512² resolution plus a header naming the columns. Composite = fixed-palette PRIORITY paint,
priority rail > road > service > building > wall > water > veg > bare (higher paints on top;
painted bottom-up). v1 has no service/wall channels — those slots simply don't occur.
An INDEX.md documents the palette and carries "Visual verdict: PENDING HUMAN REVIEW".

    source scripts/_env.sh
    python -m data.structure.v2.qc_sheets_sv2 [--tiles a,b,c]
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from data.structure.v2.build_sv2 import KEY, PAIRS, MANIFEST  # noqa: E402

log = logging.getLogger("sv2.qc")
OUT = Path("reports/sv2_qc")
FIXED = ["koper_00", "koper_01", "novomesto_07", "celje_00", "brezice_01", "tail_tree_00"]
# diverse-pick targets: (group, dom_class), first manifest match not already chosen;
# group None = any (grass tiles exist only in the urban group; suburb/grass is empty)
DIVERSE_TARGETS = [("urban", "built"), ("suburb", "crop"), ("tail", "water"),
                   (None, "grass"), ("suburb", "bare"), ("suburb", "tree")]

# fixed palette (RGB), painted bottom-up so later entries take priority
PALETTE = {
    "bare":     (200, 190, 170),
    "veg":      (70, 180, 90),
    "water":    (60, 130, 255),
    "wall":     (120, 20, 20),
    "building": (230, 70, 60),
    "service":  (255, 160, 40),
    "road":     (255, 220, 60),
    "rail":     (180, 60, 200),
}
PAINT_ORDER = ["bare", "veg", "water", "wall", "building", "service", "road", "rail"]
BG = (24, 24, 24)


def composite(masks: dict) -> np.ndarray:
    img = np.full((512, 512, 3), BG, np.uint8)
    for name in PAINT_ORDER:
        if name in masks:
            img[masks[name]] = PALETTE[name]
    return img


def v1_masks(S1):
    t = lambda i: S1[i] > 127
    return {"building": t(0), "road": t(2), "rail": t(4), "veg": t(5), "water": t(6), "bare": t(7)}


def v2_masks(S2):
    t = lambda i: S2[i] > 127
    return {"building": t(0), "wall": t(1), "road": t(3), "service": t(4), "rail": t(6),
            "water": t(7), "veg": t(8), "bare": t(9)}


def render_tile(nm, pairs) -> Path | None:
    src, sv2 = pairs / f"{nm}.npz", pairs / f"{nm}.sv2.npz"
    if not src.exists() or not sv2.exists():
        log.warning("skip %s (missing npz/sidecar)", nm)
        return None
    with np.load(src, allow_pickle=True) as z:
        hr = np.clip(z["hr_2.5"].astype(np.float32), 0, 1)
        S1 = np.asarray(z["S_oracle_core"])
    with np.load(sv2, allow_pickle=True) as z:
        S2 = np.asarray(z[KEY])
    vegc = S2[8].astype(np.float32) / 255.0            # raw veg channel, green ramp
    veg_img = np.stack([vegc * 0.2, vegc, vegc * 0.25], -1)
    cols = [(np.transpose(hr, (1, 2, 0)) * 255).astype(np.uint8),
            composite(v1_masks(S1)), composite(v2_masks(S2)),
            (veg_img * 255).astype(np.uint8)]
    pad, hdr = 8, 26
    W = 4 * 512 + 5 * pad
    sheet = Image.new("RGB", (W, 512 + hdr + 2 * pad), (16, 16, 16))
    d = ImageDraw.Draw(sheet)
    for i, (title, arr) in enumerate(zip([f"{nm}  HR hr_2.5", "v1 S_oracle_core",
                                          "v2 S_oracle_core_v2", "v2 veg channel (raw)"], cols)):
        x = pad + i * (512 + pad)
        sheet.paste(Image.fromarray(arr), (x, hdr + pad))
        d.text((x + 2, 6), title, fill=(235, 235, 235))
    out = OUT / f"{nm}.png"
    sheet.save(out)
    return out


def pick_tiles(manifest) -> list[tuple[str, str]]:
    with open(manifest) as f:
        man = list(csv.DictReader(f))
    strata = {r["name"]: f'{r["group"]}/{r["dom_class"]}' for r in man}
    chosen = [(nm, strata.get(nm, "?")) for nm in FIXED]
    have = {nm for nm, _ in chosen}
    for grp, dc in DIVERSE_TARGETS:
        for r in sorted(man, key=lambda r: r["name"]):
            if (grp is None or r["group"] == grp) and r["dom_class"] == dc and r["name"] not in have:
                chosen.append((r["name"], f"{grp}/{dc}"))
                have.add(r["name"])
                break
    return chosen


def write_index(rendered):
    lines = [
        "# S_struct v2 — QC sheets (G2 evidence)", "",
        f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by data/structure/v2/qc_sheets_sv2.py.",
        "",
        "**Visual verdict: PENDING HUMAN REVIEW**", "",
        "Columns: `HR hr_2.5` (2.5 m orthophoto) | `v1 composite` (S_oracle_core) | `v2 composite`",
        "(S_oracle_core_v2 sidecar, v2.1) | `v2 veg channel (raw)` (ch 8 values 0-255, green ramp).",
        "Composite = priority paint, threshold >127 per channel,",
        "priority **rail > road > service > building > wall > water > veg > bare** (higher on top).",
        "v1 has no service/wall channels.", "",
        "| class | RGB | note |", "|---|---|---|",
    ]
    notes = {"rail": "buffered 3.5 m (v2) / soft ridge (v1)", "road": "corridor excl. service (v2)",
             "service": "v2 only", "building": "per-instance shrunk occupancy (v2) / merged (v1)",
             "wall": "v2 only, 1-px rings", "water": "incl. open sea (v2)",
             "veg": "landuse ∪ ExG, de-speckled (v2) / ExG (v1)", "bare": "residual"}
    for name in reversed(PAINT_ORDER):
        lines.append(f"| {name} | {PALETTE[name]} | {notes[name]} |")
    lines += ["", "| tile | stratum | sheet |", "|---|---|---|"]
    for nm, stratum, p in rendered:
        lines.append(f"| {nm} | {stratum} | [{p.name}]({p.name}) |")
    (OUT / "INDEX.md").write_text("\n".join(lines) + "\n")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("logs/sv2_build.log")])
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiles", default=None, help="comma list; default = 6 fixed + 6 diverse")
    ap.add_argument("--pairs", default=str(PAIRS))
    ap.add_argument("--manifest", default=str(MANIFEST))
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    tiles = [(t, "?") for t in a.tiles.split(",")] if a.tiles else pick_tiles(a.manifest)
    log.info("QC sheets for: %s", [t for t, _ in tiles])
    rendered = []
    for nm, stratum in tiles:
        p = render_tile(nm, Path(a.pairs))
        if p:
            rendered.append((nm, stratum, p))
            log.info("  %s → %s", nm, p)
    write_index(rendered)
    log.info("INDEX → %s (verdict PENDING HUMAN REVIEW)", OUT / "INDEX.md")


if __name__ == "__main__":
    main()
