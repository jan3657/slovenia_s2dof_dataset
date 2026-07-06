# S_struct v2 — QC sheets (G2 evidence)

Generated 2026-07-06T10:10:32+00:00 by data/structure/v2/qc_sheets_sv2.py.

**Visual verdict: APPROVED (USER, 2026-07-06)** — `S_core_v2.1` (builder module hash
`5d7164c969212f5d`) is the **frozen conditioning reference** for collapse-v2, the G1 swap probe,
and the G3 warm-start arm. The koper_01 wetland exception stands as documented in
DATASET_CARD_SV2.md / reports/sv2_gates.json. Any further change to S requires a new plan and
sign-off.

Columns: `HR hr_2.5` (2.5 m orthophoto) | `v1 composite` (S_oracle_core) | `v2 composite`
(S_oracle_core_v2 sidecar, v2.1) | `v2 veg channel (raw)` (ch 8 values 0-255, green ramp).
Composite = priority paint, threshold >127 per channel,
priority **rail > road > service > building > wall > water > veg > bare** (higher on top).
v1 has no service/wall channels.

| class | RGB | note |
|---|---|---|
| rail | (180, 60, 200) | buffered 3.5 m (v2) / soft ridge (v1) |
| road | (255, 220, 60) | corridor excl. service (v2) |
| service | (255, 160, 40) | v2 only |
| building | (230, 70, 60) | per-instance shrunk occupancy (v2) / merged (v1) |
| wall | (120, 20, 20) | v2 only, 1-px rings |
| water | (60, 130, 255) | incl. open sea (v2) |
| veg | (70, 180, 90) | landuse ∪ ExG, de-speckled (v2) / ExG (v1) |
| bare | (200, 190, 170) | residual |

| tile | stratum | sheet |
|---|---|---|
| koper_00 | urban/built | [koper_00.png](koper_00.png) |
| koper_01 | urban/built | [koper_01.png](koper_01.png) |
| novomesto_07 | urban/tree | [novomesto_07.png](novomesto_07.png) |
| celje_00 | urban/built | [celje_00.png](celje_00.png) |
| brezice_01 | urban/grass | [brezice_01.png](brezice_01.png) |
| tail_tree_00 | tail/tree | [tail_tree_00.png](tail_tree_00.png) |
| brezice_00 | urban/built | [brezice_00.png](brezice_00.png) |
| nat_s_061_056 | suburb/crop | [nat_s_061_056.png](nat_s_061_056.png) |
| tail_water_00 | tail/water | [tail_water_00.png](tail_water_00.png) |
| koper_02 | None/grass | [koper_02.png](koper_02.png) |
| nat_s_012_078 | suburb/bare | [nat_s_012_078.png](nat_s_012_078.png) |
| nat_s_016_057 | suburb/tree | [nat_s_016_057.png](nat_s_016_057.png) |
