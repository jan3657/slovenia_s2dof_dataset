import json
import sys
from pathlib import Path

rows = []
for d in sys.argv[1:]:
    p = Path(d) / "summary.json"
    if not p.exists():
        print(f"(pending) {d}")
        continue
    rows.append(json.loads(p.read_text()))

print(f"{'label':8s} {'w':>3s} {'mif':>4s} {'wall_s':>8s} {'writ':>5s} "
      f"{'rej':>4s} {'crops/h':>9s} {'trips':>6s} {'rd_ok':>6s} {'rd_bad':>6s} "
      f"{'med_s':>7s} {'p90_s':>7s} {'max_s':>8s}")
for r in rows:
    ok = sum(h["reads_ok"] for h in r["read_summary"].values())
    bad = sum(h["reads_failed"] for h in r["read_summary"].values())
    meds = [h["median_s"] for h in r["read_summary"].values() if h["median_s"]]
    p90s = [h["p90_s"] for h in r["read_summary"].values() if h["p90_s"]]
    mx = [h["max_s"] for h in r["read_summary"].values() if h["max_s"]]
    print(f"{r['label']:8s} {r['workers']:3d} {str(r['max_in_flight']):>4s} "
          f"{r['wall_s']:8.1f} {r['written']:5d} {r['rejected']:4d} "
          f"{r['crops_per_hour']:9.1f} {len(r['breaker_trips']):6d} "
          f"{ok:6d} {bad:6d} "
          f"{sum(meds)/len(meds) if meds else 0:7.2f} "
          f"{sum(p90s)/len(p90s) if p90s else 0:7.2f} "
          f"{max(mx) if mx else 0:8.2f}")

print()
hosts = sorted({h for r in rows for h in r["read_summary"]})
for host in hosts:
    line = f"{host[:38]:38s}"
    for r in rows:
        h = r["read_summary"].get(host)
        if not h:
            line += "        -"
            continue
        line += f"  {h['median_s'] or 0:6.1f}/{h['reads_failed']:<2d}"
    print(line)
print("  (per width: median healthy read seconds / failed reads)")
print("  widths:", " ".join(r["label"] for r in rows))
print()
for r in rows:
    if r["rejections"]:
        print(f"{r['label']}: {r['rejections']}  trips={r['breaker_trips']}")
