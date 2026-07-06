"""
data/slovenia/temporal_config.py
================================
Central, extensible configuration for the multi-temporal Sentinel-2 stack (schema v4).
See docs/plans/slovenia_multitemporal_s2_plan.md. NOTHING about the temporal build is hardcoded in
the stage scripts — windows, bands, SCL semantics, ranking, medoid features, padding, the ablation
mode (A–E) and the method-code enum all live here.

v0 scope (current implementation target): bands B02,B03,B04,B08 + SCL only. The 6 extra 20 m bands
(B05,B06,B07,B8A,B11,B12) are wired into BANDS_V1 / the asset map so v1 is a one-line switch, but they
are NOT the first implementation target — do not enable until v0 smoke tests pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

# ── Sentinel-2 band → Earth Search (element84 v1) asset key ──────────────────
# NOTE: the asset keys below are the EXPECTED mapping; they are VERIFIED against a live STAC item by
# the asset-key smoke test (next phase, before any band read). Centralised here so band mapping has a
# single source of truth.
S2_ASSET_KEY = {
    "B02": "blue", "B03": "green", "B04": "red", "B08": "nir",     # 10 m
    "B05": "rededge1", "B06": "rededge2", "B07": "rededge3",       # 20 m
    "B8A": "nir08", "B11": "swir16", "B12": "swir22",              # 20 m
    "SCL": "scl",                                                   # 20 m scene classification
}
BANDS_V0 = ["B02", "B03", "B04", "B08"]                            # ← current target
BANDS_V1 = BANDS_V0 + ["B05", "B06", "B07", "B8A", "B11", "B12"]   # extensible, NOT yet enabled

# ── SCL (Scene Classification) class semantics (change #4) ───────────────────
# 0 NO_DATA · 1 SATURATED/DEFECT · 2 DARK_AREA(topographic shadow) · 3 CLOUD_SHADOW · 4 VEGETATION ·
# 5 NOT_VEGETATED(bare) · 6 WATER · 7 UNCLASSIFIED · 8 CLOUD_MED · 9 CLOUD_HIGH · 10 THIN_CIRRUS · 11 SNOW/ICE
SCL_CLEAR = frozenset({4, 5, 6})        # strict clear/valid
SCL_MAYBE = frozenset({7})              # low-confidence: NOT counted as clean clear; fraction stored
SCL_REJECT = frozenset({3, 8, 9, 10, 11})
SCL_NODATA = frozenset({0, 1, 2})       # 0/1 junk, 2 dark/topographic-shadow → invalid unless moved to MAYBE

# Slovenia is mountainous: SCL 2 (dark area) flags legitimate shadowed valley/terrain, not only junk.
# Hard-rejecting it is acceptable IF the seasonal design covers a winter-shadowed pixel with a summer-lit
# one — but the smoke test must check for large permanently-invalid valley regions. If they appear, set
# `scl2_is_maybe=True` to move class 2 into the MAYBE bucket instead of hard-reject.

# ── per-frame registration method codes (change #6: integer enum, no object strings) ─────────────────
METHOD_CODES = {"padded": 0, "unshifted": 1, "per_frame_refine": 2, "anchor_fallback": 3}
METHOD_NAMES = {v: k for k, v in METHOD_CODES.items()}

# ── lr_quality column order (stored in meta as lr_quality_cols) ──────────────
QUALITY_COLS = ["clear_frac", "maybe_frac", "cloud_frac", "shadow_frac", "snow_frac", "scl2_frac",
                "scl7_frac", "nodata_frac", "valid_frac_postcoreg", "selection_score", "ncc_score",
                "psr", "shift_dy_s2px", "shift_dx_s2px", "shift_dy_hrpx", "shift_dx_hrpx"]

# ── frame role codes ─────────────────────────────────────────────────────────
ROLE_BURST = list(range(6))                          # 0..5 burst
ROLE_WINTER, ROLE_SPRING, ROLE_SUMMER, ROLE_AUTUMN = 6, 7, 8, 9
SEASONS = [                                          # (role_code, name, (start_month, end_month))
    (ROLE_WINTER, "winter", (1, 3)),                 # leaf-off
    (ROLE_SPRING, "spring", (4, 5)),
    (ROLE_SUMMER, "summer", (6, 8)),
    (ROLE_AUTUMN, "autumn", (9, 11)),
]

# Fixed-width unicode dtype for scene ids in the npz (change #6: avoid object arrays).
SCENE_ID_DTYPE = "U160"
REFLECTANCE_SCALE = 10000                            # uint16 DN → reflectance: DN / scale

# ── ablation presets (config-only; same schema) ─────────────────────────────
# Each preset declares which roles are filled and T. Unused slots are padded + masked.
ABLATIONS = {
    "A": {"desc": "single nearest-clear main only", "burst_n": 1, "seasonal": False, "T": 1},
    "B": {"desc": "6-frame near-date burst only",   "burst_n": 6, "seasonal": False, "T": 6},
    "C": {"desc": "4 seasonal medoids only",        "burst_n": 0, "seasonal": True,  "T": 4},
    "D": {"desc": "6 burst + 4 seasonal (default)", "burst_n": 6, "seasonal": True,  "T": 10},
    "E": {"desc": "dense 12-month medoids",         "burst_n": 0, "seasonal": "monthly", "T": 12},
}


@dataclass
class TemporalConfig:
    # ── stack shape ──
    ablation: str = "D"                     # A–E (see ABLATIONS); D = default 6 burst + 4 seasonal
    bands: list = field(default_factory=lambda: list(BANDS_V0))   # active bands (v0)
    H: int = 128
    W: int = 128

    # ── burst selection (change #7 ranking) ──
    burst_window_days: int = 60             # ±60 d around reference_date ...
    burst_expand_days: int = 90             # ... expand to ±90 d if < burst_n clear candidates found
    burst_min_valid_frac: float = 0.55      # hard filter: drop candidates below this clear fraction
    #   (per-pixel SCL masks cover partial cloud, so a moderate threshold + more candidates fills bursts
    #    on cloudy urban tiles; genuinely-absent clear frames just stay padded with frame_valid=0)
    # ranking after the min-valid filter: (|days_from_ref| asc, valid_frac desc, cloud asc, scene_id)
    revisit_days: int = 5                   # |Δdays| ≤ this ⇒ "adjacent acquisition" in re-pick compare

    # ── seasonal medoids (change #8) ──
    seasonal_min_valid_frac: float = 0.60   # min clear fraction for a candidate to enter the medoid pool
    medoid_features: list = field(default_factory=lambda: ["B04", "B08", "NDVI", "NDWI"])  # reduced set

    # ── SCL handling (change #4) ──
    scl2_is_maybe: bool = False             # flip True if smoke test shows large permanently-dark valleys
    store_loose_mask: bool = True           # also store a loose (clear∪maybe) mask alongside strict valid

    # ── DOF/CAS reference-date recovery (Q2) ──
    default_dof_year: int = 2024            # year_fallback floor (matches existing cas_fallback_2024)
    campaign_center_md: tuple = (7, 15)     # CAS is a summer campaign → center ~mid-July
    campaign_window_md: tuple = ("05-01", "09-30")
    cas_table_path: str | None = None       # optional local CAS cycle table (cells/regions → year/date)
    repick_cloud_lt: float = 20.0           # scene-level cloud filter for the metadata-only re-pick

    # ── candidate-read caps (bound COG reads; SCL-first ranking is a later optimisation) ──
    burst_max_candidates: int = 8           # read at most this many burst candidates (nearest by date)
    seasonal_max_candidates: int = 3        # read at most this many per season (lowest cloud)
    read_workers: int = 4                   # concurrent FRAMES (×5 assets each ⇒ ~20 parallel reads)

    # ── per-frame registration QC (change #3 / change #10) ──
    working_gsd: float = 10.0
    diag_range_m: float = 60.0              # PSR sidelobe range (mirrors coregister_pairs default)
    reg_ncc_min: float = 0.20               # below ⇒ reject per-frame estimate → anchor fallback
    reg_psr_min: float = 1.30               # PSR lock threshold (mirrors coregister_pairs PSR_LOCK)
    reg_max_shift_px: float = 4.0           # |shift| beyond margin (margin_s2px=4) ⇒ reject
    reg_neighbor_disagree_m: float = 12.0   # disagreement with granule prior ⇒ suspect → fallback

    # ── provenance ──
    reflectance_scale: int = REFLECTANCE_SCALE
    schema_version: int = 4
    temporal_schema: str = "v4_temporal_fixed"

    # —— derived helpers ——
    @property
    def T(self) -> int:
        return int(ABLATIONS[self.ablation]["T"])

    @property
    def burst_n(self) -> int:
        return int(ABLATIONS[self.ablation]["burst_n"])

    @property
    def use_seasonal(self):
        return ABLATIONS[self.ablation]["seasonal"]

    @property
    def C(self) -> int:
        return len(self.bands)

    def asset_keys(self) -> dict:
        """{band: earth-search asset key} for the active bands plus SCL."""
        return {b: S2_ASSET_KEY[b] for b in self.bands + ["SCL"]}

    def reject_set(self) -> frozenset:
        """SCL classes that are hard-invalid given scl2_is_maybe."""
        return SCL_REJECT | (SCL_NODATA - {2} if self.scl2_is_maybe else SCL_NODATA)

    def maybe_set(self) -> frozenset:
        return SCL_MAYBE | ({2} if self.scl2_is_maybe else frozenset())

    def provenance(self) -> dict:
        """Compact dict to embed in meta for reproducibility."""
        d = asdict(self)
        d.update({"T": self.T, "C": self.C, "burst_n": self.burst_n,
                  "use_seasonal": self.use_seasonal, "method_codes": METHOD_CODES,
                  "scl_clear": sorted(SCL_CLEAR), "scl_maybe": sorted(self.maybe_set()),
                  "scl_reject": sorted(self.reject_set())})
        return d


def classify_scl(scl, cfg: TemporalConfig):
    """SCL int array → dict of boolean masks + tile fractions (change #4 semantics).
    Returns strict `valid` (clear), `maybe` (low-confidence), `loose` (clear∪maybe), and per-tile
    fractions for clear/maybe/cloud/shadow/snow/scl2/nodata. Pure-numpy; no I/O."""
    import numpy as np
    scl = np.asarray(scl)
    in_set = lambda s: np.isin(scl, list(s))
    valid = in_set(SCL_CLEAR)
    maybe = in_set(cfg.maybe_set())
    n = float(scl.size)
    frac = lambda m: float(m.sum()) / n
    return {
        "valid": valid, "maybe": maybe, "loose": (valid | maybe),
        "clear_frac": frac(valid), "maybe_frac": frac(maybe),
        "cloud_frac": frac(in_set({8, 9, 10})), "shadow_frac": frac(in_set({3})),
        "snow_frac": frac(in_set({11})), "scl2_frac": frac(in_set({2})),
        "scl7_frac": frac(in_set({7})), "nodata_frac": frac(in_set({0, 1})),
    }
