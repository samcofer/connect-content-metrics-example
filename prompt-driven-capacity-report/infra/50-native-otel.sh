#!/usr/bin/env bash
# Cut the running lab over to OTel/Connect-native per-app telemetry, in place:
# every app's CPU and RAM then reaches Prometheus only as content spans that Connect
# forwards through its [OTLPEndpoint] (is_public=true), plus Connect's own metrics.
#
#   a  collector  validate infra/obs/otelcol.yaml with the running collector image, back up
#                 the live file, write it in place (same inode: single-file bind mount),
#                 restart otelcol, health-check (restores the backup itself on failure)
#   b  apps       redeploy the deploy.py apps recorded in apps/out/deployed.json (the five,
#                 plus resource-burner if recorded), one at a time, same GUIDs, so each
#                 runs the current labcommon with CONTENT_NAME / WORKLOAD in its env
#   c  load app   redeploy fastapi-load-app in place from $LOAD_APP_DIR with the same env,
#                 keep one process, make sure its keep-burn loop runs
#   d  verify     infra/native_coverage.py --wait $VERIFY_WAIT
#
# Usage (lab host only):
#   bash ~/capacity-report/infra/50-native-otel.sh [--dry-run] [--force] [--steps a,b,c,d] [--only APP[,APP]]
#   bash ~/capacity-report/infra/50-native-otel.sh --rollback [--steps c,b,a]
#
# Idempotent: a step whose target already matches the repo is skipped (collector file
# identical; app bundle files identical and CONTENT_NAME/WORKLOAD set). --force redoes it.
# The first run records the pre-cutover state in $STATE_DIR (otelcol.yaml.pre-native,
# pre-native.tsv with each item's bundle id); --rollback restores exactly that.
#
# Guards before every redeploy (one item at a time): MemAvailable >= MIN_AVAIL_MB
# (+ BATCH_EXTRA_MB for a notebook, whose redeploy renders it), and no running render of
# $BATCH_APP or of the item itself. Polls every GUARD_POLL s, gives up after GUARD_TIMEOUT s
# (exit 3, nothing changed for that item; a re-run skips the finished ones). After each
# FastAPI redeploy it waits until exactly one app process runs and it started after the
# deploy, stopping older ones, before moving on.
#
# Environment (defaults): CONNECT_SERVER (http://127.0.0.1:3939), CONNECT_API_KEY
# (~/.connect_api_key), OBS_DIR (/opt/capacity-lab/obs), OTELCOL_SERVICE (otelcol),
# COLLECTOR_HTTP (http://127.0.0.1:4318), STATE_DIR (~/native-otel-state),
# LOAD_APP_NAME (fastapi-load-app), LOAD_APP_DIR (~/fastapi-load-app),
# TELEMETRY_DB (/srv/capacity-lab-telemetry/telemetry.sqlite), MIN_AVAIL_MB (2560),
# BATCH_EXTRA_MB (2560), BATCH_APP (nightly-batch), GUARD_POLL (10), GUARD_TIMEOUT (300),
# KEEPBURN_PIDFILE (~/keepburn.pid), KEEPBURN_LOG (~/keepburn.log), KEEPBURN_SECONDS (50),
# VERIFY_WAIT (300), NATIVE_INCLUDE / NATIVE_EXCLUDE (regex for the verifier).
set -euo pipefail

if grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
  echo "refusing: WSL host detected; run this only on the lab host" >&2; exit 97
fi
if [[ ! -d /opt/rstudio-connect && "${LAB_VM:-}" != "1" ]]; then
  echo "refusing: /opt/rstudio-connect not found (set LAB_VM=1 to override)" >&2; exit 97
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
APPS_DIR="$ROOT/apps"
STATE_JSON="$APPS_DIR/out/deployed.json"

CONNECT_SERVER="${CONNECT_SERVER:-http://127.0.0.1:3939}"
CONNECT_SERVER="${CONNECT_SERVER%/}"
CONNECT_API_KEY="${CONNECT_API_KEY:-$(cat "$HOME/.connect_api_key")}"
export CONNECT_SERVER CONNECT_API_KEY
S="$CONNECT_SERVER/__api__"
OBS_DIR="${OBS_DIR:-/opt/capacity-lab/obs}"
OTELCOL_SERVICE="${OTELCOL_SERVICE:-otelcol}"
COLLECTOR_HTTP="${COLLECTOR_HTTP:-http://127.0.0.1:4318}"
STATE_DIR="${STATE_DIR:-$HOME/native-otel-state}"
LOAD_APP_NAME="${LOAD_APP_NAME:-fastapi-load-app}"
LOAD_APP_DIR="${LOAD_APP_DIR:-$HOME/fastapi-load-app}"
LOAD_APP_DEFAULT_WORKLOAD=load-test
TELEMETRY_DB="${TELEMETRY_DB:-/srv/capacity-lab-telemetry/telemetry.sqlite}"
LAB_PYTHON="${LAB_PYTHON:-/opt/python/3.12.11/bin/python3}"
RSCONNECT="${RSCONNECT:-/opt/connect-tools/bin/rsconnect}"
MIN_AVAIL_MB="${MIN_AVAIL_MB:-2560}"
BATCH_EXTRA_MB="${BATCH_EXTRA_MB:-2560}"
BATCH_APP="${BATCH_APP:-nightly-batch}"
GUARD_POLL="${GUARD_POLL:-10}"
GUARD_TIMEOUT="${GUARD_TIMEOUT:-300}"
KEEPBURN_PIDFILE="${KEEPBURN_PIDFILE:-$HOME/keepburn.pid}"
KEEPBURN_LOG="${KEEPBURN_LOG:-$HOME/keepburn.log}"
KEEPBURN_SECONDS="${KEEPBURN_SECONDS:-50}"
VERIFY_WAIT="${VERIFY_WAIT:-300}"

STEPS="" DRY=0 FORCE=0 ROLLBACK=0 ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --steps) STEPS="$2"; shift 2 ;;
    --only) ONLY=",$2,"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --force) FORCE=1; shift ;;
    --rollback) ROLLBACK=1; shift ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
[ -n "$STEPS" ] || { [ "$ROLLBACK" = 1 ] && STEPS=c,b,a || STEPS=a,b,c,d; }
has_step() { [[ ",$STEPS," == *",$1,"* ]]; }
in_only() { [ -z "$ONLY" ] || [[ "$ONLY" == *",$1,"* ]]; }

# The key goes to curl as a config on stdin (builtin printf), never on argv.
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - -H 'Content-Type: application/json' "$@"; }
die() { echo "FAILED: $*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo
mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"
PRE="$STATE_DIR/pre-native.tsv"; touch "$PRE"

# ---------------------------------------------------------------- Connect helpers

guid_by_name() {  # <content name> -> guid ("" if none; dies if ambiguous)
  local out n
  out=$(api -fG "$S/v1/content" --data-urlencode "name=$1" | jq -r '.[].guid')
  n=$(printf '%s' "$out" | grep -c . || true)
  [ "$n" -le 1 ] || die "$n content items are named $1"
  printf '%s' "$out"
}
content_field() { api -f "$S/v1/content/$1" | jq -r --arg f "$2" '.[$f] // empty'; }
env_names() { api -f "$S/v1/content/$1/environment" | jq -r '.[]'; }
has_identity_env() { local e; e=$(env_names "$1"); grep -qx CONTENT_NAME <<<"$e" && grep -qx WORKLOAD <<<"$e"; }
running_jobs() {  # <guid> [all] -> keys of running jobs (app processes only unless "all"), oldest first
  api -f "$S/v1/content/$1/jobs" | jq -r --arg all "${2:-}" \
    '[.[] | select(.status == 0 and ($all == "all" or (.tag | startswith("run_"))))] | sort_by(.start_time) | .[].key'
}
workload_of() {  # <guid> -> its tag under the "workload" category
  local cat
  cat=$(api -f "$S/v1/tags" | jq -r '[.[] | select(.name == "workload" and .parent_id == null)][0].id // empty')
  [ -n "$cat" ] || return 0
  api -f "$S/v1/content/$1/tags" | jq -r --arg c "$cat" '[.[] | select(.parent_id == $c)][0].name // empty'
}
schedule_count() {  # <guid> (unversioned internal endpoints, as in INTEGRATION.md step 5)
  local v
  v=$(api -f "$S/applications/$1/variants" | jq -r '.[0].id // empty')
  [ -n "$v" ] || { echo 0; return; }
  api -f "$S/variants/$v/schedules" | jq 'length'
}
bundle_matches() {  # <guid> <dir> <file>... : the active bundle holds these exact files
  local g=$1 d=$2 b tmp f rc=0; shift 2
  b=$(content_field "$g" bundle_id); [ -n "$b" ] || return 1
  tmp=$(mktemp -d)
  if ! api -f -o "$tmp/b.tgz" "$S/v1/content/$g/bundles/$b/download" 2>/dev/null; then rm -rf "$tmp"; return 1; fi
  mkdir "$tmp/x"; tar -xzf "$tmp/b.tgz" -C "$tmp/x" 2>/dev/null || rc=1
  for f in "$@"; do cmp -s "$d/$f" "$tmp/x/$f" || rc=1; done
  rm -rf "$tmp"; return $rc
}
record_pre() {  # <kind> <label> <guid> : first record wins (the pre-cutover state)
  local kind=$1 label=$2 g=$3 b cn=0
  cut -f3 "$PRE" | grep -qx "$g" && return 0
  b=$(content_field "$g" bundle_id)
  has_identity_env "$g" && cn=1
  printf '%s\t%s\t%s\t%s\t%s\n' "$kind" "$label" "$g" "$b" "$cn" >>"$PRE"
  say "  [$label] recorded pre-cutover bundle for rollback"
}

mem_avail_mb() { awk '/^MemAvailable:/ {print int($2 / 1024)}' /proc/meminfo; }
BATCH_GUID=$(guid_by_name "$BATCH_APP")
wait_safe() {  # <label> <need MiB> [own guid] [notebook] : memory and render guards, one item at a time
  local label=$1 need=$2 own=${3:-} nb=${4:-} t0=$SECONDS avail rb ro
  while :; do
    avail=$(mem_avail_mb)
    rb=0; [ -n "$BATCH_GUID" ] && rb=$(running_jobs "$BATCH_GUID" all | grep -c . || true)
    ro=0  # a notebook other than $BATCH_APP: wait for its own render too
    if [ -n "$own" ] && [ "$own" != "$BATCH_GUID" ] && [ "$nb" = notebook ]; then
      ro=$(running_jobs "$own" all | grep -c . || true)
    fi
    if [ "$avail" -ge "$need" ] && [ "$rb" = 0 ] && [ "$ro" = 0 ]; then
      say "  [$label] guard ok: MemAvailable ${avail} MiB >= ${need} MiB, no render running"; return 0
    fi
    if [ $((SECONDS - t0)) -ge "$GUARD_TIMEOUT" ]; then
      echo "GIVING UP before $label after ${GUARD_TIMEOUT}s: MemAvailable ${avail} MiB (need ${need}), " \
           "$BATCH_APP running jobs ${rb}, own render jobs ${ro}. Nothing was changed for $label." \
           "Free memory or wait, then re-run the same command (finished items are skipped)." >&2
      exit 3
    fi
    say "  [$label] waiting ${GUARD_POLL}s: MemAvailable ${avail} MiB (need ${need}), $BATCH_APP rendering: ${rb}, own render: ${ro}"
    sleep "$GUARD_POLL"
  done
}
settle_one_job() {  # <guid> <label> <pre-deploy keys> : exactly one app process, started after the deploy
  # A job DELETE takes a few seconds, so stop each older job once and wait until it has
  # actually exited: old and new must not overlap for long, and the next item waits.
  local g=$1 label=$2 old=" ${3//$'\n'/ } " t0=$SECONDS keys n k last stopping=" "
  while :; do
    mapfile -t keys < <(running_jobs "$g")
    n=${#keys[@]}; last=""; [ "$n" -gt 0 ] && last=${keys[n-1]}
    if [ "$n" = 1 ] && [[ "$old$stopping" != *" $last "* ]]; then
      say "  [$label] one app process running, started after the deploy; older ones gone"; return 0
    fi
    if [ "$n" -gt 1 ]; then
      for k in "${keys[@]:0:n-1}"; do  # everything but the newest
        [[ "$stopping" == *" $k "* ]] && continue
        api -o /dev/null -X DELETE "$S/v1/content/$g/jobs/$k" || true
        stopping+="$k "
        say "  [$label] stopping an older app process (old and new must not overlap)"
      done
    elif [ "$n" = 1 ] && [[ "$old" == *" $last "* ]] && [[ "$stopping" != *" $last "* ]] \
       && [ $((SECONDS - t0)) -ge 20 ]; then
      api -o /dev/null -X DELETE "$S/v1/content/$g/jobs/$last" || true
      stopping+="$last "
      say "  [$label] only the pre-deploy process was running: stopping it so min_processes starts a new one"
    elif [ "$n" = 0 ]; then
      api -o /dev/null -m 30 "$CONNECT_SERVER/content/$g/" || true   # a request starts one if needed
    fi
    [ $((SECONDS - t0)) -lt 180 ] || die "[$label] no single new app process after 180 s (running: $n)"
    sleep 3
  done
}
wait_task() {  # <task id> <label>
  local id=$1 label=$2 t0=$SECONDS r
  while :; do
    r=$(api -f "$S/v1/tasks/$id?wait=5")
    if [ "$(jq -r .finished <<<"$r")" = true ]; then
      [ "$(jq -r '.code // 0' <<<"$r")" = 0 ] && [ -z "$(jq -r '.error // empty' <<<"$r")" ] \
        || die "[$label] deploy task failed: $(jq -r '.error // .code' <<<"$r")"
      return 0
    fi
    [ $((SECONDS - t0)) -lt 900 ] || die "[$label] deploy task did not finish in 900 s"
  done
}

# ---------------------------------------------------------------- step a: collector

collector_cid() { (cd "$OBS_DIR" && $SUDO docker compose ps -q "$OTELCOL_SERVICE"); }
collector_healthy() {  # OTLP/HTTP accepts an empty export request
  local i c
  for i in $(seq 30); do
    c=$(curl -s -o /dev/null -w '%{http_code}' -m 3 -X POST -H 'Content-Type: application/json' -d '{}' \
        "$COLLECTOR_HTTP/v1/traces" || true)
    [ "$c" = 200 ] && return 0
    sleep 2
  done
  return 1
}
write_in_place() {  # <src> <dest> : truncate + write, same inode
  local i0 i1
  i0=$(stat -c %i "$2"); $SUDO tee "$2" <"$1" >/dev/null; i1=$(stat -c %i "$2")
  [ "$i0" = "$i1" ] || die "inode of $2 changed ($i0 -> $i1): the bind mount would keep the old file"
}
restart_collector() {  # a fresh container re-reads the bind-mounted file
  (cd "$OBS_DIR" && $SUDO docker compose up -d --force-recreate "$OTELCOL_SERVICE" >/dev/null 2>&1)
  collector_healthy
}
step_a() {
  local src="$HERE/obs/otelcol.yaml" dest="$OBS_DIR/otelcol.yaml" cid img mnt incfg ts bak
  say "== a. collector config"
  [ -f "$src" ] && [ -f "$dest" ] || die "missing $src or $dest"
  cid=$(collector_cid); [ -n "$cid" ] || die "no running $OTELCOL_SERVICE container in $OBS_DIR"
  img=$($SUDO docker inspect -f '{{.Config.Image}}' "$cid")
  mnt=$($SUDO docker inspect "$cid" | jq -r --arg s "$dest" '.[0].Mounts[] | select(.Source == $s) | "\(.Type) \(.Destination)"')
  [ "${mnt%% *}" = bind ] || die "$dest is not bind-mounted into $OTELCOL_SERVICE"
  incfg=${mnt#* }
  if cmp -s "$src" "$dest" && [ "$FORCE" = 0 ]; then
    say "  already applied (live file identical to the repo); skipped"; return 0
  fi
  say "  validating with $img"
  $SUDO docker run --rm -v "$src:/c.yaml:ro" "$img" validate --config=/c.yaml >/dev/null \
    || die "collector validate rejected $src; live config untouched"
  if [ "$DRY" = 1 ]; then
    say "  dry-run: would apply this change:"; diff -u "$dest" "$src" | sed 's/^/    /' || true; return 0
  fi
  ts=$(date -u +%Y%m%dT%H%M%SZ); bak="$STATE_DIR/otelcol.yaml.$ts"
  cp -p "$dest" "$bak"
  [ -e "$STATE_DIR/otelcol.yaml.pre-native" ] || cp -p "$dest" "$STATE_DIR/otelcol.yaml.pre-native"
  write_in_place "$src" "$dest"
  if ! restart_collector; then
    echo "  collector unhealthy after restart: restoring $bak" >&2
    write_in_place "$bak" "$dest"; restart_collector || true
    die "collector rejected the new config at runtime; previous config restored"
  fi
  if $SUDO docker cp "$(collector_cid):$incfg" - 2>/dev/null | tar -xO | cmp -s - "$src"; then
    say "  container reads the new config ($incfg)"
  else say "  WARNING: could not confirm the container's copy of $incfg"; fi
  say "  applied; backup $bak"
  say "  rollback: bash $0 --rollback --steps a"
}
rollback_a() {
  local dest="$OBS_DIR/otelcol.yaml" pre="$STATE_DIR/otelcol.yaml.pre-native"
  say "== rollback a. collector config"
  [ -f "$pre" ] || { say "  no pre-cutover backup in $STATE_DIR; nothing to roll back"; return 0; }
  if cmp -s "$pre" "$dest"; then say "  live file already the pre-cutover one"; return 0; fi
  [ "$DRY" = 1 ] && { say "  dry-run: would restore $pre and restart $OTELCOL_SERVICE"; return 0; }
  write_in_place "$pre" "$dest"
  restart_collector || die "collector unhealthy after restoring $pre"
  say "  restored the pre-cutover config and restarted $OTELCOL_SERVICE"
}

# ---------------------------------------------------------------- step b: deploy.py apps

app_files() {  # <app dir> <kind>
  if [ "$2" = notebook ]; then (cd "$1" && ls ./*.ipynb labcommon.py requirements.txt | sed 's|^\./||')
  else (cd "$1" && ls ./*.py requirements.txt | sed 's|^\./||'); fi
}
deploy_target() {  # <title prefix + app> <owner guid> : what deploy.py's find_or_create resolves to
  local name
  name=$(python3 -c 'import re,sys; print(re.sub(r"[^A-Za-z0-9_-]+", "-", sys.argv[1]).strip("-")[:64])' "$1")
  api -fG "$S/v1/content" --data-urlencode "name=$name" --data-urlencode "owner_guid=$2" | jq -r '[.[].guid] | join(" ")'
}
step_b() {
  local app g kind tdb label need old args nsched files prefix me hit log
  say "== b. deploy.py apps (one at a time)"
  [ -f "$STATE_JSON" ] || die "$STATE_JSON missing: nothing recorded by deploy.py"
  [ "$(jq -r .server "$STATE_JSON")" = "$CONNECT_SERVER" ] \
    || die "deployed.json was written for another server URL; deploy.py would reset it"
  prefix=$(jq -r '.title_prefix // ""' "$STATE_JSON")
  me=$(api -f "$S/v1/user" | jq -r .guid)
  [ "$DRY" = 1 ] || (cd "$APPS_DIR" && python3 sync_shared.py | sed 's/^/  /')
  while IFS=$'\t' read -r app g kind tdb <&3; do
    in_only "$app" || continue
    label=$app
    if [ "$(api -o /dev/null -w '%{http_code}' "$S/v1/content/$g")" != 200 ]; then
      say "  [$label] recorded item not found; skipped (deploy.py would create a new GUID)"; continue
    fi
    # deploy.py picks its target by name (title prefix + app) and owner, not by the
    # recorded GUID: refuse unless that lookup returns exactly the recorded item.
    hit=$(deploy_target "$prefix$app" "$me")
    [ "$hit" = "$g" ] || die "[$label] deploy.py --title-prefix '$prefix' would resolve to [${hit:-a new item}]," \
      "not the recorded item; nothing changed"
    mapfile -t files < <(app_files "$APPS_DIR/$app" "$kind")
    if [ "$FORCE" = 0 ] && has_identity_env "$g" && bundle_matches "$g" "$APPS_DIR/$app" "${files[@]}"; then
      say "  [$label] already native (bundle matches the repo, CONTENT_NAME/WORKLOAD set); skipped"; continue
    fi
    if [ "$DRY" = 1 ]; then say "  [$label] dry-run: would redeploy in place (${files[*]})"; continue; fi
    record_pre app "$label" "$g"
    need=$MIN_AVAIL_MB; [ "$kind" = notebook ] && need=$((MIN_AVAIL_MB + BATCH_EXTRA_MB))
    wait_safe "$label" "$need" "$g" "$kind"
    [ "$(deploy_target "$prefix$app" "$me")" = "$g" ] || die "[$label] deploy target changed while waiting; nothing changed"
    old=$(running_jobs "$g")
    args=(--apps "$app" --title-prefix "$prefix")
    [ "$tdb" = true ] && args+=(--app-env "$app:TELEMETRY_DB=$TELEMETRY_DB")
    nsched=""
    if [ "$kind" = notebook ]; then
      nsched=$(schedule_count "$g"); [ "$nsched" -ge 1 ] && args+=(--no-schedule)
    fi
    log="$STATE_DIR/deploy-$app.log"
    say "  [$label] deploy.py ${args[*]} (log $log)"
    if ! (cd "$APPS_DIR" && uv run -q --python "$LAB_PYTHON" deploy.py "${args[@]}" </dev/null) >"$log" 2>&1; then
      tail -30 "$log" | sed 's/^/    /' >&2
      die "[$label] deploy.py failed; rollback: bash $0 --rollback --steps b --only $app"
    fi
    grep -E "^\[$app\] |^wrote " "$log" | grep -v 'rsconnect deploy' | sed -E 's/[0-9a-f]{8}-[0-9a-f-]{27}/<guid>/g; s/job [A-Za-z0-9]{16}/job <key>/; s/^/    /' || true
    [ "$(jq -r --arg a "$app" '[.items[] | select(.app == $a and (.deleted | not)) | .guid] | join(" ")' "$STATE_JSON")" = "$g" ] \
      || die "[$label] deployed.json no longer maps $app to the recorded item only"
    if [ "$kind" = fastapi ]; then settle_one_job "$g" "$label" "$old"; fi
    if [ -n "$nsched" ]; then
      [ "$(schedule_count "$g")" = "$nsched" ] || die "[$label] schedule count changed ($nsched -> $(schedule_count "$g"))"
      say "  [$label] schedules unchanged ($nsched)"
    fi
    has_identity_env "$g" || die "[$label] CONTENT_NAME/WORKLOAD not in the content env after deploy"
    bundle_matches "$g" "$APPS_DIR/$app" "${files[@]}" || die "[$label] active bundle does not match the repo"
    say "  [$label] redeployed in place; rollback: bash $0 --rollback --steps b --only $app"
  done 3< <(jq -r '[.items[] | select(.deleted | not)] | sort_by(.kind == "notebook") | .[]
    | [.app, .guid, .kind, ((.env_names // []) | index("TELEMETRY_DB") != null)] | @tsv' "$STATE_JSON")
}

# ---------------------------------------------------------------- step c: fastapi-load-app

keepburn_alive() { [ -s "$KEEPBURN_PIDFILE" ] && kill -0 "$(cat "$KEEPBURN_PIDFILE")" 2>/dev/null; }
keepburn_start() {  # <guid> : the loop from examples/fastapi-load-app/README.md Deploy step 6
  URL="$CONNECT_SERVER/content/$1/burn?seconds=$KEEPBURN_SECONDS" PIDF="$KEEPBURN_PIDFILE" LOG="$KEEPBURN_LOG" \
  PAUSE=$((60 - KEEPBURN_SECONDS > 1 ? 60 - KEEPBURN_SECONDS : 10)) \
  setsid nohup bash -c 'echo $$ > "$PIDF"; trap "exit 0" TERM INT
    while :; do
      printf "%s " "$(date -u +%FT%TZ)" >> "$LOG"
      printf "header = \"Authorization: Key %s\"\n" "$CONNECT_API_KEY" |
        curl -sS -m 70 -o /dev/null -w "%{http_code} %{time_total}s\n" -K - "$URL" >> "$LOG" 2>&1
      sleep "$PAUSE" & wait $!
    done' >/dev/null 2>&1 </dev/null &
  sleep 1
  keepburn_alive || die "keep-burn loop did not start"
}
keepburn_ensure() {  # <guid> <since epoch>
  local g=$1 since=$2 i
  if keepburn_alive; then say "  keep-burn loop running (same GUID, so its URL is still valid)"
  else keepburn_start "$g"; say "  keep-burn loop started ($KEEPBURN_PIDFILE)"; fi
  for i in $(seq 40); do  # a /burn call that answered 200 after the redeploy
    if [ -f "$KEEPBURN_LOG" ] && [ "$(stat -c %Y "$KEEPBURN_LOG")" -ge "$since" ] \
       && tail -1 "$KEEPBURN_LOG" | grep -qE ' 200 [0-9.]+s$'; then
      say "  keep-burn answered: $(tail -1 "$KEEPBURN_LOG" | cut -d' ' -f2-)"; return 0
    fi
    sleep 3
  done
  say "  WARNING: no 200 from the keep-burn loop in 120 s; check $KEEPBURN_LOG"
}
step_c() {
  local g name wl title old t0 body id
  say "== c. $LOAD_APP_NAME"
  g=$(guid_by_name "$LOAD_APP_NAME")
  [ -n "$g" ] || { say "  not deployed; skipped"; return 0; }
  [ -f "$LOAD_APP_DIR/app.py" ] || die "$LOAD_APP_DIR/app.py missing"
  grep -q '^from labcommon import' "$LOAD_APP_DIR/app.py" \
    || die "$LOAD_APP_DIR/app.py predates native telemetry: rsync examples/fastapi-load-app/ there first"
  cmp -s "$APPS_DIR/_shared/labcommon.py" "$LOAD_APP_DIR/labcommon.py" \
    || { [ "$DRY" = 1 ] || install -m 0644 "$APPS_DIR/_shared/labcommon.py" "$LOAD_APP_DIR/labcommon.py"; }
  name=$(content_field "$g" name); title=$(content_field "$g" title)
  wl=$(workload_of "$g"); [ -n "$wl" ] || { wl=$LOAD_APP_DEFAULT_WORKLOAD; say "  no workload tag: using $wl"; }
  if [ "$FORCE" = 0 ] && has_identity_env "$g" \
     && bundle_matches "$g" "$LOAD_APP_DIR" app.py labcommon.py requirements.txt; then
    say "  already native (bundle matches $LOAD_APP_DIR, CONTENT_NAME/WORKLOAD set); skipped deploy"
    [ "$DRY" = 1 ] || keepburn_ensure "$g" 0
    return 0
  fi
  if [ "$DRY" = 1 ]; then say "  dry-run: would redeploy in place with CONTENT_NAME=$name WORKLOAD=$wl"; return 0; fi
  record_pre loadapp "$LOAD_APP_NAME" "$g"
  wait_safe "$LOAD_APP_NAME" "$MIN_AVAIL_MB" "$g"
  old=$(running_jobs "$g"); t0=$(date +%s)
  body=$(jq -nc --arg n "$name" --arg w "$wl" '[{name:"CONTENT_NAME",value:$n},{name:"WORKLOAD",value:$w},
    {name:"OPENBLAS_NUM_THREADS",value:"1"},{name:"OMP_NUM_THREADS",value:"1"}]')
  api -f -o /dev/null -X PATCH -d "$body" "$S/v1/content/$g/environment"
  say "  env: CONTENT_NAME=$name WORKLOAD=$wl (+ *_NUM_THREADS=1)"
  local log="$STATE_DIR/rsconnect-$LOAD_APP_NAME.log"
  say "  rsconnect deploy fastapi --guid <same GUID> (log $log)"
  if ! "$RSCONNECT" deploy fastapi --guid "$g" --title "$title" --entrypoint app:app "$LOAD_APP_DIR" >"$log" 2>&1 </dev/null; then
    tail -20 "$log" | sed 's/^/    /' >&2
    die "rsconnect deploy failed; rollback: bash $0 --rollback --steps c"
  fi
  api -f -o /dev/null -X PATCH -d '{"min_processes":1,"max_processes":1,"idle_timeout":3600,"otel_enabled":true,"metrics_collection_enabled":true}' \
    "$S/v1/content/$g"
  settle_one_job "$g" "$LOAD_APP_NAME" "$old"
  id=$(api -f -m 60 "$CONNECT_SERVER/content/$g/" | jq -c '{otel_available, span_identity}')
  say "  app reports $id"
  jq -e --arg n "$name" --arg w "$wl" '.otel_available and .span_identity["content.name"] == $n and .span_identity.workload == $w' \
    <<<"$id" >/dev/null || die "$LOAD_APP_NAME does not report the expected span identity"
  bundle_matches "$g" "$LOAD_APP_DIR" app.py labcommon.py requirements.txt || die "active bundle does not match $LOAD_APP_DIR"
  keepburn_ensure "$g" "$t0"
  say "  redeployed in place; rollback: bash $0 --rollback --steps c"
}

# ---------------------------------------------------------------- rollback b / c

rollback_items() {  # <kind> <step label>
  local want=$1 kind label g b cn cur old body
  say "== rollback $2"
  while IFS=$'\t' read -r kind label g b cn <&3; do
    [ "$kind" = "$want" ] || continue
    in_only "$label" || continue
    if [ "$(api -o /dev/null -w '%{http_code}' "$S/v1/content/$g")" != 200 ]; then say "  [$label] gone; skipped"; continue; fi
    cur=$(content_field "$g" bundle_id)
    if [ "$cur" = "$b" ] && { [ "$cn" = 1 ] || ! has_identity_env "$g"; }; then
      say "  [$label] already at the pre-cutover bundle and env"; continue
    fi
    [ "$DRY" = 1 ] && { say "  [$label] dry-run: would re-deploy the pre-cutover bundle and drop CONTENT_NAME/WORKLOAD"; continue; }
    [ "$(api -o /dev/null -w '%{http_code}' "$S/v1/content/$g/bundles/$b")" = 200 ] || die "[$label] pre-cutover bundle is gone"
    local need=$MIN_AVAIL_MB k; k=$(content_field "$g" app_mode)
    [[ "$k" == *-static ]] && need=$((MIN_AVAIL_MB + BATCH_EXTRA_MB))
    wait_safe "$label" "$need" "$g" "$([[ "$k" == *-static ]] && echo notebook)"
    old=$(running_jobs "$g")
    if [ "$cn" = 0 ]; then
      api -f -o /dev/null -X PATCH -d '[{"name":"CONTENT_NAME","value":null},{"name":"WORKLOAD","value":null}]' \
        "$S/v1/content/$g/environment"
    fi
    if [ "$cur" != "$b" ]; then
      body=$(jq -nc --arg b "$b" '{bundle_id: $b}')
      wait_task "$(api -f -X POST -d "$body" "$S/v1/content/$g/deploy" | jq -r .task_id)" "$label"
    fi
    [[ "$k" == *-static ]] || settle_one_job "$g" "$label" "$old"
    say "  [$label] back on the pre-cutover bundle$([ "$cn" = 0 ] && echo ', CONTENT_NAME/WORKLOAD removed')"
    if [ "$kind" = loadapp ]; then keepburn_ensure "$g" "$(date +%s)"; fi
  done 3<"$PRE"
}

# ---------------------------------------------------------------- main

say "native OTel cutover: steps $STEPS$([ "$ROLLBACK" = 1 ] && echo ' (rollback)')$([ "$DRY" = 1 ] && echo ' (dry run)'), state $STATE_DIR"
if [ "$ROLLBACK" = 1 ]; then
  for s in ${STEPS//,/ }; do
    case "$s" in
      c) rollback_items loadapp "c. $LOAD_APP_NAME" ;;
      b) rollback_items app "b. deploy.py apps" ;;
      a) rollback_a ;;
      d) ;;
      *) die "unknown step $s" ;;
    esac
  done
  say "rollback done."
  if has_step b; then say "deploy.py's out/deployed.json still lists CONTENT_NAME/WORKLOAD in env_names (cosmetic)."; fi
  exit 0
fi
has_step a && step_a
has_step b && step_b
has_step c && step_c
if has_step d; then
  say "== d. verify"
  [ "$DRY" = 1 ] && W=0 || W=$VERIFY_WAIT
  vargs=(--wait "$W")
  [ -n "${NATIVE_INCLUDE:-}" ] && vargs+=(--include "$NATIVE_INCLUDE")
  [ -n "${NATIVE_EXCLUDE:-}" ] && vargs+=(--exclude "$NATIVE_EXCLUDE")
  python3 "$HERE/native_coverage.py" "${vargs[@]}"
fi
