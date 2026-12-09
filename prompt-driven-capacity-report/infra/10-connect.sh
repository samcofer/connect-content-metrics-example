#!/usr/bin/env bash
# Install Posit Connect 2026.11.1 + Python 3.12 on a fresh Ubuntu 24.04 host,
# apply the telemetry-lab gcfg, and bootstrap the first admin API key.
#
# Run ON THE LAB VM (as a sudo-capable user), from a directory containing this
# script and rstudio-connect.gcfg. Stage a Connect license file at /tmp/PCT.lic
# first. The admin API key is written to ~/.connect_api_key (mode 600).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CONNECT_DEB_URL="https://cdn.posit.co/connect/2026.11/rstudio-connect_2026.11.1~ubuntu24_amd64.deb"
PYTHON_DEB_URL="https://cdn.posit.co/python/ubuntu-2404/pkgs/python-3.12.11_1_amd64.deb"
PRIV_IP="$(hostname -I | awk '{print $1}')"

echo "=== wait for apt/dpkg lock ==="
for i in $(seq 1 90); do
  if sudo fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || sudo fuser /var/lib/apt/lists/lock >/dev/null 2>&1; then
    sleep 5
  else break; fi
done

echo "=== apt deps ==="
sudo DEBIAN_FRONTEND=noninteractive apt-get update -y -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl jq >/dev/null

echo "=== download + install Connect and Python 3.12 ==="
cd /tmp
[ -s connect.deb ] || curl -fsSL --retry 3 -o connect.deb "$CONNECT_DEB_URL"
[ -s python312.deb ] || curl -fsSL --retry 3 -o python312.deb "$PYTHON_DEB_URL"
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq /tmp/connect.deb /tmp/python312.deb >/dev/null
/opt/rstudio-connect/bin/connect --version || true
/opt/python/3.12.11/bin/python3 --version

echo "=== license ==="
if [ -f /tmp/PCT.lic ]; then
  sudo /opt/rstudio-connect/bin/license-manager activate-file /tmp/PCT.lic
  rm -f /tmp/PCT.lic
fi

echo "=== bootstrap secret ==="
if [ ! -s /etc/rstudio-connect/bootstrap-secret.key ]; then
  head -c 32 /dev/urandom | base64 | sudo tee /etc/rstudio-connect/bootstrap-secret.key >/dev/null
fi
sudo chown rstudio-connect:rstudio-connect /etc/rstudio-connect/bootstrap-secret.key
sudo chmod 600 /etc/rstudio-connect/bootstrap-secret.key

echo "=== gcfg ==="
sed "s|@CONNECT_ADDRESS@|http://${PRIV_IP}:3939|" "$HERE/rstudio-connect.gcfg" \
  | sudo tee /etc/rstudio-connect/rstudio-connect.gcfg >/dev/null

echo "=== restart Connect ==="
sudo systemctl restart rstudio-connect
for i in $(seq 1 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3939/__ping__)" = "200" ] && break
  sleep 2
done
sudo systemctl is-active rstudio-connect || { sudo journalctl -u rstudio-connect --no-pager -n 80; exit 1; }
echo "ping: $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3939/__ping__)"

echo "=== rsconnect-python tool venv ==="
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh >/dev/null
fi
sudo mkdir -p /opt/connect-tools && sudo chown "$(id -u):$(id -g)" /opt/connect-tools
[ -x /opt/connect-tools/bin/python ] || uv venv -q --python /opt/python/3.12.11/bin/python3 /opt/connect-tools
uv pip install -q --python /opt/connect-tools/bin/python rsconnect-python

echo "=== bootstrap admin API key ==="
KEYFILE="$HOME/.connect_api_key"
if [ ! -s "$KEYFILE" ]; then
  TMPKEY="$(mktemp)"; sudo cat /etc/rstudio-connect/bootstrap-secret.key > "$TMPKEY"
  ( umask 077; /opt/connect-tools/bin/rsconnect bootstrap --raw \
      --server http://127.0.0.1:3939 --jwt-keypath "$TMPKEY" > "$KEYFILE" )
  rm -f "$TMPKEY"
fi
chmod 600 "$KEYFILE"
# The key goes to curl as a config on stdin, never on argv.
api() { printf 'header = "Authorization: Key %s"\n' "$(<"$KEYFILE")" | curl -s -K - "$@"; }
api http://127.0.0.1:3939/__api__/v1/user \
  | jq '{username, user_role}'

echo "=== registered Python ==="
api http://127.0.0.1:3939/__api__/v1/server_settings/python \
  | jq -c '[.installations[]? | .version]'
curl -s http://127.0.0.1:3939/__api__/server_settings | jq -c '{version}'
echo "=== DONE 10-connect ==="
