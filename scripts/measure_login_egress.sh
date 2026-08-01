#!/usr/bin/env bash
# Does a login node's direct egress actually beat the proxy?
#
# Run this ON A LOGIN NODE. It measures the same thing, the same way, as the
# ladder already run on compute node nsc-vfp002, so the numbers are comparable.
#
# Target is NAIP on Azure Blob deliberately: it is the largest single block of
# the corpus AND it is IPv4-only, so on a compute node it is exactly the traffic
# that has no choice but to use the proxy. If direct egress does not beat the
# proxy here, the login-node split buys nothing.
#
# Reads are 4 MiB ranges, which approximate a real COG tile read. Total transfer
# is about 1 GB per mode. Takes a couple of minutes.
set -u

BYTES=4194303          # 4 MiB - 1
MAXTIME=90
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

echo "host: $(hostname)"
echo "proxy env: ${https_proxy:-<unset>}"
echo

echo "fetching a list of real NAIP COG urls..."
curl -s -X POST "https://planetarycomputer.microsoft.com/api/stac/v1/search" \
     -H "Content-Type: application/json" \
     -d '{"collections":["naip"],"limit":60,"bbox":[-104.0,39.0,-103.0,40.0]}' \
     -o search.json
python3 -c "
import json
d=json.load(open('search.json'))
h=[f['assets']['image']['href'] for f in d['features']]
open('urls.txt','w').write('\n'.join(h))
print(f'  got {len(h)} urls')
" || { echo "could not reach the STAC api; is this node online?"; exit 1; }

ladder () {                       # $1 = label, rest = env prefix
  local label="$1"; shift
  echo
  echo "=== $label ==="
  printf '%-12s %8s %8s %10s %10s\n' concurrency ok fail wall_s MB_per_s
  for C in 1 4 8 16 32 64; do
    : > out.tsv
    local start end
    start=$(date +%s.%N)
    head -n "$C" urls.txt | "$@" xargs -P "$C" -I{} \
      curl -s -o /dev/null --max-time "$MAXTIME" -r 0-$BYTES \
           -w '%{http_code}\t%{size_download}\n' {} >> out.tsv 2>/dev/null
    end=$(date +%s.%N)
    python3 - "$C" "$start" "$end" <<'PY'
import sys
C, start, end = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
rows=[l.split('\t') for l in open('out.tsv').read().splitlines() if l.strip()]
ok=[r for r in rows if r[0] in ('200','206')]
mb=sum(int(r[1]) for r in ok)/1e6
wall=end-start
print(f'{C:<12} {len(ok):8d} {len(rows)-len(ok):8d} {wall:10.1f} {mb/wall if wall else 0:10.1f}')
PY
  done
}

# urls.txt has 60 entries; the ladder asks for C of them, one request per slot.
ladder "DIRECT (proxy unset)" env -u http_proxy -u https_proxy -u HTTP_PROXY \
                                 -u HTTPS_PROXY -u ALL_PROXY -u all_proxy
ladder "VIA PROXY" env

cat <<'EOF'

--- for comparison, measured on compute node nsc-vfp002 through the proxy ---
concurrency        ok     fail     wall_s   MB_per_s
1                   1        0        0.5        7.8
4                   4        0        0.7       23.2
8                   8        0        1.5       22.9
16                 16        0        2.1       31.7
32                 32        0        3.1       43.8
64                 64        0        4.3       62.7

Read it this way: the corpus is about 3 TB. 62.7 MB/s is ~226 GB/hour, so the
proxy alone could carry the whole thing in roughly 13 hours. The split to a login
node is worth its operational cost only if DIRECT here is meaningfully faster
than that - or if the proxy shows failures at concurrency the compute run needs.
EOF
