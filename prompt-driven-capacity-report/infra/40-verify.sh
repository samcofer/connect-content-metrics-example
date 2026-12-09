#!/usr/bin/env bash
# End-to-end check of the telemetry lab. Run ON THE LAB VM after content has
# served some traffic.
set -uo pipefail
P=http://127.0.0.1:9090
count() { curl -s --data-urlencode "query=count($1)" "$P/api/v1/query" | jq -r '.data.result[0].value[1] // "0"'; }
check() { printf '%-70s %s\n' "$1" "$(count "$1")"; }

echo "== services"
for u in http://127.0.0.1:3939/__ping__ http://127.0.0.1:9090/-/ready http://127.0.0.1:3200/ready \
         http://127.0.0.1:3100/ready http://127.0.0.1:3000/api/health; do
  printf '%-70s %s\n' "$u" "$(curl -s -o /dev/null -w '%{http_code}' "$u")"
done

echo "== Connect OTel metrics via OTLP (series count)"
for m in worker_pool_utilization_ratio worker_pool_busy worker_pool_size process_count \
         job_duration_seconds_count job_completion_total requests_rejected_total users_active \
         content_count http_server_request_duration_seconds_count; do
  check "$m{job=\"capacity-lab/posit-connect\"}"
done

echo "== span-derived metrics (collector connectors)"
for m in traces_span_metrics_calls_total content_memory_rss_bytes content_cpu_user_seconds \
         content_cpu_system_seconds cache_size_bytes cache_requests_total search_duration_milliseconds_count; do
  check "$m"
done

echo "== node_exporter"
for m in node_memory_MemAvailable_bytes node_memory_Cached_bytes node_memory_SReclaimable_bytes \
         node_memory_SwapTotal_bytes node_memory_SwapFree_bytes node_vmstat_oom_kill; do
  check "$m"
done

echo "== Tempo: content.resource.sample traces in the last hour"
NOW=$(date +%s)
curl -s -G http://127.0.0.1:3200/api/search --data-urlencode 'q={name="content.resource.sample"}' \
  --data-urlencode "start=$((NOW-3600))" --data-urlencode "end=$NOW" --data-urlencode limit=100 \
  | jq -r '"traces: \(.traces | length)"'

echo "== Loki: log streams by service_name"
curl -s http://127.0.0.1:3100/loki/api/v1/label/service_name/values | jq -c .data
