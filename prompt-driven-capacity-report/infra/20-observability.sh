#!/usr/bin/env bash
# Install Docker and start the telemetry-lab observability stack
# (otelcol-contrib, Prometheus, node_exporter, Tempo, Loki, Grafana).
#
# Run ON THE LAB VM (sudo-capable user) from the directory holding this script
# and obs/. Installs to /opt/capacity-lab/obs. Grafana's admin password is
# generated once into /opt/capacity-lab/obs/.env (root, 600).
# Dashboard JSON goes in /opt/capacity-lab/obs/grafana/dashboards (owned by the
# invoking user so it can be scp'd into directly).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/capacity-lab/obs

echo "=== wait for apt/dpkg lock ==="
for i in $(seq 1 90); do
  if sudo fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then sleep 5; else break; fi
done

echo "=== docker ==="
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -y -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose-v2 >/dev/null
fi
sudo systemctl enable --now docker >/dev/null
sudo docker compose version

echo "=== stage config ==="
sudo mkdir -p "$DEST"
sudo cp -r "$HERE/obs/." "$DEST/"
sudo mkdir -p "$DEST/grafana/dashboards"   # empty dirs aren't tracked by git
sudo chown -R "$(id -u):$(id -g)" "$DEST/grafana/dashboards"
sudo chmod 755 "$DEST/grafana/dashboards"
if ! sudo test -s "$DEST/.env"; then
  PW="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)"
  printf 'GF_SECURITY_ADMIN_USER=admin\nGF_SECURITY_ADMIN_PASSWORD=%s\n' "$PW" | sudo tee "$DEST/.env" >/dev/null
  unset PW
fi
sudo chmod 600 "$DEST/.env"

echo "=== validate collector config ==="
sudo docker run --rm -v "$DEST/otelcol.yaml:/c.yaml:ro" \
  otel/opentelemetry-collector-contrib:0.166.0 validate --config=/c.yaml

echo "=== start stack ==="
cd "$DEST"
sudo docker compose pull -q
sudo docker compose up -d
sleep 10
sudo docker compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'

echo "=== health ==="
for u in http://127.0.0.1:9090/-/ready http://127.0.0.1:3200/ready http://127.0.0.1:3100/ready \
         http://127.0.0.1:9100/metrics http://127.0.0.1:3000/api/health; do
  printf '%-40s %s\n' "$u" "$(curl -s -o /dev/null -w '%{http_code}' "$u")"
done
echo "=== DONE 20-observability ==="
