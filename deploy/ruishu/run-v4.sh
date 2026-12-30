#!/bin/bash
# Manual-run wrapper for the v4 Ruishu adapter: loads credentials.env as root,
# then drops to the low-priv swu-checkin user with the unit's environment.
set -a
. /etc/swu-checkin/credentials.env
set +a
exec sudo -u swu-checkin env \
  PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright \
  SWUDK_STATUS_FILE=/var/lib/swu-checkin/status.json \
  SWUDK_USERNAME="$SWUDK_USERNAME" \
  SWUDK_PASSWORD="$SWUDK_PASSWORD" \
  /opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-rust-v4/ruishu.py