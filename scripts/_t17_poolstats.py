import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.aerial.corpus.fetch import host_of                       # noqa: E402
from data.aerial.corpus.plan_pool import read_pool                 # noqa: E402
from data.aerial.corpus.tile_cache import crop_group_key           # noqa: E402

pool = read_pool(sys.argv[1])
groups = {}
for e in pool.entries:
    groups.setdefault(crop_group_key(e), []).append(e)
by_host = Counter()
crops_by_host = Counter()
tiles_by_host = Counter()
sizes = {}
for k, g in groups.items():
    h = host_of(g[0])
    by_host[h] += 1
    crops_by_host[h] += len(g)
    tiles_by_host[h] += len(g[0].tiles)
    sizes.setdefault(h, []).append(len(g))
print(f"{len(pool.entries)} crops, {len(groups)} groups")
for h in sorted(by_host):
    s = sorted(sizes[h])
    print(f"{h:34s} groups={by_host[h]:5d} crops={crops_by_host[h]:5d} "
          f"tiles={tiles_by_host[h]:5d} crops/group min={s[0]} med={s[len(s)//2]} max={s[-1]}")
print()
prod = Counter(f"{e.source_id}/{e.product_id}" for e in pool.entries)
for k, v in sorted(prod.items()):
    print(f"  {k:34s} {v}")
