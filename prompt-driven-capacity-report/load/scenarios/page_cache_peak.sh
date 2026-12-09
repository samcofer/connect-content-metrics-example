#!/usr/bin/env bash
# page-cache-peak scenario: write and repeatedly re-read a large file so the
# kernel page cache ("Cached") climbs by several GB while MemAvailable stays
# high, because clean page cache is reclaimable. Shows the difference between
# "memory used" and "memory pressure". The file is deleted on exit (which also
# drops its cached pages).
#
# LAB VM ONLY. Invoked by loadgen.py --run-scenarios during the page-cache-peak
# phase. Refuses to run under WSL or on a host without Posit Connect installed.
#
# Env (all optional):
#   PAGE_CACHE_GB    file size in GiB (default 8; shrunk to fit free disk)
#   PAGE_CACHE_DIR   disk-backed directory for the file (default /var/tmp; not tmpfs)
#   PHASE_SECONDS    phase length from loadgen (default 180)
#   HOLD_SECONDS     how long to keep re-reading after the write (default PHASE_SECONDS-30-write time)
#   REREAD_INTERVAL  seconds between re-reads (default 15)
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
    /^MemTotal:/ {tot=$2} /^MemAvailable:/ {av=$2} /^Cached:/ {ca=$2} /^Dirty:/ {di=$2}
    END {printf "%s %s MemTotal=%dMiB MemAvailable=%dMiB (%.1f%%) Cached=%dMiB Dirty=%dMiB\n",
         t, tag, tot/1024, av/1024, 100*av/tot, ca/1024, di/1024}' /proc/meminfo
}

SIZE_GB=${PAGE_CACHE_GB:-8}
DIR=${PAGE_CACHE_DIR:-/var/tmp}
PHASE_SECONDS=${PHASE_SECONDS:-180}
PHASE_SECONDS=${PHASE_SECONDS%.*}
REREAD_INTERVAL=${REREAD_INTERVAL:-15}
START=$(date +%s)

if [[ "$(stat -f -c %T "$DIR")" == "tmpfs" ]]; then
  echo "$(ts) refusing: $DIR is tmpfs (would be shmem, not reclaimable page cache)" >&2
  exit 2
fi
avail_gb=$(( $(df -Pk "$DIR" | awk 'NR==2 {print $4}') / 1024 / 1024 ))
max_gb=$(( avail_gb - 3 ))   # keep >= 3 GiB free on that filesystem
if (( SIZE_GB > max_gb )); then
  echo "$(ts) only ${avail_gb} GiB free on $DIR; shrinking file from ${SIZE_GB} to ${max_gb} GiB"
  SIZE_GB=$max_gb
fi
if (( SIZE_GB < 1 )); then
  echo "$(ts) not enough free disk on $DIR for a page-cache test; skipping"
  exit 0
fi

FILE=$(mktemp -p "$DIR" page-cache-peak.XXXXXX)
cleanup() {
  rm -f -- "$FILE"
  meminfo "after-cleanup"
}
trap cleanup EXIT
trap 'exit 143' TERM INT

meminfo "before"
echo "$(ts) writing ${SIZE_GB} GiB to $FILE (buffered, lands in page cache)"
dd if=/dev/zero of="$FILE" bs=16M count=$(( SIZE_GB * 64 )) status=none
meminfo "after-write"

elapsed=$(( $(date +%s) - START ))
HOLD_SECONDS=${HOLD_SECONDS:-$(( PHASE_SECONDS - 30 - elapsed ))}
(( HOLD_SECONDS < 10 )) && HOLD_SECONDS=10
end=$(( $(date +%s) + HOLD_SECONDS ))
echo "$(ts) re-reading every ${REREAD_INTERVAL}s for ${HOLD_SECONDS}s to keep it hot"
while (( $(date +%s) < end )); do
  cat -- "$FILE" > /dev/null
  meminfo "reread"
  sleep "$REREAD_INTERVAL" &
  wait $!
done
echo "$(ts) done; deleting file"
