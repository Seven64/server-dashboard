#!/bin/bash
# Vom eigenen Rechner: hochladen und einrichten oder aktualisieren.
# Aufruf: bash deploy/push.sh root@SERVER [ssh-Optionen ...]   z. B.  bash deploy/push.sh root@203.0.113.10 -i ~/.ssh/schluessel
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# -ge 1 ] || { sed -n '3p' "$0"; exit 1; }
target="$1"; shift
tar --exclude=__pycache__ -czf - serverdash homepage deploy | ssh "$@" "$target" \
  'mkdir -p /root/serverdash-setup && tar -xzf - -C /root/serverdash-setup && bash /root/serverdash-setup/deploy/install.sh'
