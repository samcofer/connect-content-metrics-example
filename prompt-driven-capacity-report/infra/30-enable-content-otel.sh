#!/usr/bin/env bash
# Turn on per-content OpenTelemetry (otel_enabled=true) so Connect injects the
# OTel SDK/env into the content process. Without it a content item emits no
# spans, even with [OpenTelemetry] Enabled = true. Connect restarts the
# content's processes with the new environment.
#
# Run ON THE LAB VM. Usage: 30-enable-content-otel.sh [GUID ...]  (default: all)
set -euo pipefail
SERVER="${CONNECT_SERVER:-http://127.0.0.1:3939}"
KEY="${CONNECT_API_KEY:-$(cat "$HOME/.connect_api_key")}"
# The key goes to curl as a config on stdin, never on argv.
api() { printf 'header = "Authorization: Key %s"\n' "$KEY" | curl -fsS -K - -H 'Content-Type: application/json' "$@"; }

if [ $# -gt 0 ]; then GUIDS=("$@"); else
  mapfile -t GUIDS < <(api "$SERVER/__api__/v1/content" | jq -r '.[].guid')
fi
for g in "${GUIDS[@]}"; do
  api -X PATCH -d '{"otel_enabled": true}' "$SERVER/__api__/v1/content/$g" \
    | jq -r '"\(.guid)  \(.title // .name)  otel_enabled=\(.otel_enabled)"'
done
