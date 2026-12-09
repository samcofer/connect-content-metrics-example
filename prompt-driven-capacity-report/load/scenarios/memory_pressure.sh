#!/usr/bin/env bash
# memory-pressure-incident scenario: push host MemAvailable below ~8% for ~2 min.
#   1. GET /hog on search-svc and geo-svc (content processes hold extra memory, so
#      the incident is attributable to specific content in Connect's job metrics).
#   2. A standalone allocator (not Connect content: shows up as "unattributed")
#      tops up until MemAvailable reaches PRESSURE_TARGET_PCT, holds, releases.
# The allocator sets oom_score_adj=1000 so, if the kernel has to OOM-kill
# anything, it picks the allocator first; it also frees memory itself whenever
# MemAvailable falls under PRESSURE_FLOOR_PCT.
#
# LAB VM ONLY. Invoked by loadgen.py --run-scenarios during the
# memory-pressure-incident phase. Refuses to run under WSL or on a host without
# Posit Connect installed.
#
# Env (TARGET_* and PHASE_SECONDS are set by loadgen; the rest optional):
#   TARGET_SEARCH_SVC_URL, TARGET_GEO_SVC_URL  content URLs; CONNECT_API_KEY for auth
#   PRESSURE_TARGET_PCT   MemAvailable target, % of MemTotal (default 6)
#   PRESSURE_FLOOR_PCT    allocator gives memory back below this (default 3)
#   HOLD_SECONDS          time at target (default min(120, PHASE_SECONDS-50))
#   HOG_SEARCH_MB         /hog size on search-svc (default 1500)
#   HOG_GEO_MB            /hog size on geo-svc (default 1000)
set -euo pipefail

guard() {
  if grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
    echo "refusing: WSL host detected; this scenario runs only on the lab VM" >&2
    exit 97
  fi
  if [[ ! -d /opt/rstudio-connect && "${LAB_VM:-}" != "1" ]]; then
    echo "refusing: /opt/rstudio-connect not found (set LAB_VM=1 on a non-Connect lab VM)" >&2
    exit 97
  fi
}
guard

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
meminfo() {
  awk -v t="$(ts)" -v tag="$1" '
    /^MemTotal:/ {tot=$2} /^MemAvailable:/ {av=$2} /^Cached:/ {ca=$2}
    END {printf "%s %s MemTotal=%dMiB MemAvailable=%dMiB (%.1f%%) Cached=%dMiB\n",
         t, tag, tot/1024, av/1024, 100*av/tot, ca/1024}' /proc/meminfo
}

PHASE_SECONDS=${PHASE_SECONDS:-180}
PHASE_SECONDS=${PHASE_SECONDS%.*}
TARGET_PCT=${PRESSURE_TARGET_PCT:-6}
FLOOR_PCT=${PRESSURE_FLOOR_PCT:-3}
HOLD_SECONDS=${HOLD_SECONDS:-$(( PHASE_SECONDS - 50 < 120 ? PHASE_SECONDS - 50 : 120 ))}
(( HOLD_SECONDS < 10 )) && HOLD_SECONDS=10
HOG_SEARCH_MB=${HOG_SEARCH_MB:-1500}
HOG_GEO_MB=${HOG_GEO_MB:-1000}
HOG_SECONDS=$(( HOLD_SECONDS + 40 ))

WORK=$(mktemp -d)
HDR="$WORK/auth.hdr"
( umask 077; printf 'Authorization: Key %s\n' "${CONNECT_API_KEY:-}" > "$HDR" )
pids=()
cleanup() {
  for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done
  wait 2>/dev/null || true
  rm -rf -- "$WORK"
  meminfo "after-cleanup"
}
trap cleanup EXIT
trap 'exit 143' TERM INT

hog() {  # $1 = label, $2 = base URL, $3 = MiB
  if [[ -z "$2" ]]; then echo "$(ts) no URL for $1; skipping its /hog"; return; fi
  echo "$(ts) /hog on $1: ${3} MiB for ${HOG_SECONDS}s"
  local res rc=0
  res=$(curl -sS -o "$WORK/hog-$1.out" -w 'HTTP %{http_code} in %{time_total}s' \
    -H @"$HDR" --max-time $(( HOG_SECONDS + 60 )) \
    "${2%/}/hog?mb=${3}&seconds=${HOG_SECONDS}") || rc=$?
  echo "$(ts) /hog $1 returned: ${res:-no response} (curl rc=$rc)"
}

meminfo "before"
hog search-svc "${TARGET_SEARCH_SVC_URL:-}" "$HOG_SEARCH_MB" & pids+=($!)
hog geo-svc "${TARGET_GEO_SVC_URL:-}" "$HOG_GEO_MB" & pids+=($!)
sleep 10   # let the content processes allocate first
meminfo "after-hog"

echo "$(ts) allocator: target MemAvailable ${TARGET_PCT}%, floor ${FLOOR_PCT}%, hold ${HOLD_SECONDS}s"
python3 - "$TARGET_PCT" "$FLOOR_PCT" "$HOLD_SECONDS" <<'PY' &
import sys, time

target_pct, floor_pct, hold = float(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
CHUNK = 128 * 1024 * 1024
try:
    with open("/proc/self/oom_score_adj", "w") as fh:
        fh.write("1000")  # be the first OOM victim, never Connect or its content
except OSError:
    pass

def mem():
    vals = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            k, v = line.split(":", 1)
            vals[k] = int(v.split()[0]) * 1024
    return vals["MemTotal"], vals["MemAvailable"]

total, _ = mem()
target, floor = total * target_pct / 100, total * floor_pct / 100
cap = int(total * 0.85)
chunks = []
reached = None
deadline = time.monotonic() + 60 + hold  # at most 60 s of ramp
last = 0.0
while time.monotonic() < deadline:
    _, avail = mem()
    if avail < floor and chunks:
        chunks.pop()
    elif avail > target + CHUNK and len(chunks) * CHUNK < cap:
        chunks.append(bytearray(b"\x01") * CHUNK)  # fully touched pages
        continue
    if reached is None and avail <= target + CHUNK:
        reached = time.monotonic()
        deadline = reached + hold
        print(f"allocator: reached target, holding {len(chunks) * CHUNK >> 20} MiB "
              f"(MemAvailable {100 * avail / total:.1f}%)", flush=True)
    now = time.monotonic()
    if now - last >= 10:
        last = now
        print(f"allocator: held {len(chunks) * CHUNK >> 20} MiB, "
              f"MemAvailable {avail >> 20} MiB ({100 * avail / total:.1f}%)", flush=True)
    time.sleep(1)
if reached is None:
    print("allocator: target not reached within ramp window", flush=True)
chunks.clear()
print("allocator: released", flush=True)
PY
alloc=$!
pids+=("$alloc")
wait "$alloc" || echo "$(ts) allocator exited rc=$? (137 = OOM-killed)"
meminfo "after-release"
echo "$(ts) waiting for /hog requests to return"
for p in "${pids[@]:0:2}"; do wait "$p" 2>/dev/null || true; done
echo "$(ts) done"
