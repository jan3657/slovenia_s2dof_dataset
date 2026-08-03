"""Which sampled work items never produced a single read - i.e. which ones
are wedged before their first `read_native` returns."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.aerial.corpus.fetch import host_of                       # noqa: E402
from data.aerial.corpus.plan_pool import read_pool                 # noqa: E402
from data.aerial.corpus.tile_cache import crop_group_key           # noqa: E402
from scripts.measure_fetch_concurrency import sample_groups        # noqa: E402

pool_path, probe_dir, gph = sys.argv[1], sys.argv[2], int(sys.argv[3])
pool = read_pool(pool_path)
entries, _ = sample_groups(pool.entries, groups_per_host=gph, hosts=None)
groups = {}
for e in entries:
    groups.setdefault(crop_group_key(e), []).append(e)

seen = set()
for line in open(Path(probe_dir) / "reads.jsonl"):
    seen.add(json.loads(line)["group"][len("fetch-group-"):])

crops = Path(probe_dir) / "crops"
done = {p.stem for p in crops.rglob("*.json")}

print(f"{len(groups)} sampled groups, {len(seen)} produced a read")
for key, g in sorted(groups.items()):
    if key in seen:
        continue
    finished = all(e.crop_id in done or f"{e.crop_id}.reject" in done for e in g)
    print(f"  NO READ  host={host_of(g[0]):45s} crops={len(g)} "
          f"tiles={len(g[0].tiles)} finished={finished}")
    print(f"           {g[0].href[:150]}")
