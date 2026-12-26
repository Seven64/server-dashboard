#!/bin/bash
# Richtet das Server-Dashboard ein oder aktualisiert es. Aufruf als root: bash deploy/install.sh [--port 9443]
# Legt nur Neues an; bestehende Webserver, Container und Dienste bleiben unberührt.
set -euo pipefail
cd "$(dirname "$0")/.."
fail() { echo "FEHLER: $*" >&2; exit 1; }

port=""
while [ $# -gt 0 ]; do
  case "$1" in
    --port) port="${2:-}"; [[ "$port" =~ ^[0-9]{2,5}$ ]] || fail "--port braucht eine Zahl."; shift 2 ;;
    *) fail "Unbekannte Option: $1" ;;
  esac
done

# ---------- Voraussetzungen ----------
[ "$(id -u)" = 0 ] || fail "Bitte als root ausführen."
[ -d /run/systemd/system ] || fail "Dieser Server läuft nicht mit systemd."
command -v apt-get >/dev/null || fail "Das Dashboard braucht Debian oder Ubuntu (apt)."
[ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ] || fail "Das Dashboard braucht cgroup v2 (Debian 11, Ubuntu 22.04 oder neuer)."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || fail "Python 3.9 oder neuer fehlt: apt install python3"
docker compose version >/dev/null 2>&1 || fail "Docker mit Compose fehlt. Anleitung: https://docs.docker.com/engine/install/"
command -v openssl >/dev/null || fail "openssl fehlt: apt install openssl"

env_file=/etc/serverdash/web.env
if [ -z "$port" ]; then port="$(sed -n 's/^SERVERDASH_LISTEN=.*:\([0-9]*\)$/\1/p' "$env_file" 2>/dev/null || true)"; port="${port:-9443}"; fi
if ! systemctl is-active --quiet serverdash-web && [ -n "$(ss -tlnH "sport = :$port")" ]; then fail "Port $port ist schon belegt. Wähle einen anderen mit --port."; fi
if ! docker inspect homepage >/dev/null 2>&1; then
  [ -z "$(ss -tlnH "sport = :3010")" ] || fail "Port 3010 (intern für Homepage) ist schon belegt."
elif [ "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' homepage)" != serverdash ]; then
  fail "Es gibt schon einen anderen Container namens homepage. Benenne ihn um: docker rename homepage homepage-alt"
fi

# ---------- Programm ----------
id serverdash >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin serverdash
install -d -m 755 /opt/serverdash /opt/serverdash/serverdash /opt/serverdash/serverdash/static
install -m 644 serverdash/*.py /opt/serverdash/serverdash/
install -m 644 serverdash/static/* /opt/serverdash/serverdash/static/
install -m 644 deploy/compose.yaml /opt/serverdash/compose.yaml
printf 'PUID=%s\nPGID=%s\n' "$(id -u serverdash)" "$(id -g serverdash)" > /opt/serverdash/.env

# ---------- Einstellungen ----------
install -d -m 750 -o root -g serverdash /etc/serverdash /etc/serverdash/tls
install -d -m 750 -o serverdash -g serverdash /etc/serverdash/homepage
printf 'SERVERDASH_LISTEN=0.0.0.0:%s\n' "$port" > "$env_file"
# Eigene Änderungen an der Homepage-Konfiguration bleiben erhalten; nur die Layout-Dateien werden aktualisiert
for f in homepage/*; do
  target="/etc/serverdash/homepage/$(basename "$f")"
  case "$f" in *custom.*) ;; *) [ -e "$target" ] && continue ;; esac
  install -m 640 -o serverdash -g serverdash "$f" "$target"
done
# Neuer Reiter für bestehende Installationen
layout=/etc/serverdash/homepage/settings.yaml
grep -q '^  Modul Webseiten:' "$layout" || sed -i 's/^  Modul Sicherheit:/  Modul Webseiten:\n    tab: Webseiten\n&/' "$layout"
address="$(hostname -I | cut -d' ' -f1)"
if [ ! -e /etc/serverdash/homepage/services.yaml ]; then
  docker ps --format '{{json .}}' | python3 deploy/services.py "$address" > /etc/serverdash/homepage/services.yaml
  chown serverdash:serverdash /etc/serverdash/homepage/services.yaml
  chmod 640 /etc/serverdash/homepage/services.yaml
fi

if [ ! -e /etc/serverdash/tls/key.pem ]; then
  names="IP:127.0.0.1,DNS:localhost"
  for ip in $(hostname -I); do names="$names,IP:$ip"; done
  (umask 077; openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -subj "/CN=Server-Dashboard" \
    -addext "subjectAltName=$names" -addext "extendedKeyUsage=serverAuth" \
    -keyout /etc/serverdash/tls/key.pem -out /etc/serverdash/tls/cert.pem 2>/dev/null)
  chown root:serverdash /etc/serverdash/tls/*.pem
  chmod 640 /etc/serverdash/tls/*.pem
fi

# ---------- Dienste ----------
printf '#!/bin/sh\n# Setzt das Passwort des Server-Dashboards\ncd /opt/serverdash && exec runuser -u serverdash -- python3 -B -m serverdash.auth "$@"\n' > /usr/local/sbin/serverdash-passwort
chmod 755 /usr/local/sbin/serverdash-passwort
install -d -m 700 -o serverdash -g serverdash /var/lib/serverdash-web
initial="$(/usr/local/sbin/serverdash-passwort --initial)"
install -m 644 deploy/serverdash-*.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/serverdash-*.service
systemctl daemon-reload
systemctl enable --quiet serverdash-agent serverdash-web
systemctl restart serverdash-agent serverdash-web
docker compose --project-directory /opt/serverdash --progress quiet up -d

echo "EINGERICHTET: https://$address:$port"
if [ -n "$initial" ]; then
  echo "INITIALPASSWORT: $initial"
  echo "Es gilt nur für die erste Anmeldung, danach verlangt das Dashboard ein eigenes."
fi
