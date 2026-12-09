#!/usr/bin/env bash
# Remove the attribution exporter service installed per README.md. Idempotent: safe to re-run.
# Removes: the systemd unit, /opt/connect-content-exporter (code + .venv),
# /etc/connect-content-exporter (env file with the API key) and the connect-exporter user.
# Does not touch the Prometheus scrape job; remove that separately.
set -euo pipefail

UNIT=connect-content-exporter
APP_DIR=/opt/connect-content-exporter
ENV_DIR=/etc/connect-content-exporter
SVC_USER=connect-exporter

if grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
  echo "refusing: WSL host detected; run this only on the Connect host" >&2
  exit 97
fi
if [[ ! -d /opt/rstudio-connect && "${LAB_VM:-}" != "1" ]]; then
  echo "refusing: /opt/rstudio-connect not found (set LAB_VM=1 to override)" >&2
  exit 97
fi
SUDO=""; [[ $EUID -eq 0 ]] || SUDO=sudo

if $SUDO systemctl list-unit-files "$UNIT.service" --no-legend 2>/dev/null | grep -q "$UNIT"; then
  $SUDO systemctl disable --now "$UNIT.service" || true
fi
$SUDO rm -f "/etc/systemd/system/$UNIT.service"
$SUDO systemctl daemon-reload
$SUDO systemctl reset-failed "$UNIT.service" 2>/dev/null || true
$SUDO rm -rf "$APP_DIR" "$ENV_DIR"
if id -u "$SVC_USER" >/dev/null 2>&1; then
  $SUDO userdel "$SVC_USER"
fi
getent group "$SVC_USER" >/dev/null && $SUDO groupdel "$SVC_USER"

# Report what is left (expect nothing).
left=0
systemctl cat "$UNIT.service" >/dev/null 2>&1 && { echo "left: unit"; left=1; }
for p in "$APP_DIR" "$ENV_DIR" "/etc/systemd/system/$UNIT.service"; do
  [[ -e $p ]] && { echo "left: $p"; left=1; }
done
id -u "$SVC_USER" >/dev/null 2>&1 && { echo "left: user $SVC_USER"; left=1; }
[[ $left -eq 0 ]] && echo "uninstalled: $UNIT"
exit "$left"
