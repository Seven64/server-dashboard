# Installation

## 1. Voraussetzungen auf dem Server

- Debian 11 oder Ubuntu 22.04 oder neuer, mit systemd und cgroup v2
- Python 3.9 oder neuer (ist dort schon dabei), `openssl`
- Docker mit Compose: `docker compose version` muss eine Version ausgeben. Sonst nach der [Docker-Anleitung](https://docs.docker.com/engine/install/) installieren.
- rund 300 MB freier Arbeitsspeicher und 1 GB Platz
- freie Ports 9443 (Dashboard) und 3010 (nur intern)

Das Installationsskript prüft das alles und bricht mit einer klaren Meldung ab, bevor es etwas ändert.

## 2. Einrichten

### Weg A: vom eigenen Rechner aus

Unter Windows in der Git Bash:

```bash
gh repo clone Seven64/server-dashboard
cd server-dashboard
bash deploy/push.sh root@203.0.113.10
```

Mit eigenem SSH-Schlüssel hängst du die SSH-Optionen an:

```bash
bash deploy/push.sh root@203.0.113.10 -i ~/.ssh/mein_schluessel
```

### Weg B: direkt auf dem Server

```bash
gh auth login
gh repo clone Seven64/server-dashboard
cd server-dashboard
bash deploy/install.sh
```

Einen anderen Port setzt du mit `bash deploy/install.sh --port 8443`. Er bleibt bei späteren Updates erhalten.

## 3. Erste Anmeldung

Beim ersten Einrichten gibt das Skript einmalig ein zufälliges Passwort aus:

```
INITIALPASSWORT: xxxxx-xxxxx-xxxxx-xxxxx
```

Damit meldest du dich an. Das Dashboard öffnet sich erst, wenn du ein eigenes Passwort mit mindestens 12 Zeichen gesetzt hast. Später änderst du es unten rechts über „Passwort ändern“.

Initialpasswort verloren? Dann setzt du auf dem Server direkt ein eigenes:

```bash
ssh -t root@203.0.113.10 serverdash-passwort
```

## 4. Zugang wählen

Der Webdienst lauscht auf Port 9443 und spricht nur HTTPS. Das Zertifikat ist selbst erstellt, deshalb warnt der Browser beim ersten Besuch.

**Tailscale (empfohlen).** Ist der Server in deinem Tailnet, öffnest du `https://<Tailscale-IP>:9443`. Kein Port muss ins Internet offen sein.

**Cloudflare-Tunnel.** Im Cloudflare-Dashboard den Tunnel dieses Servers öffnen und eine Route vom Typ „Published application“ hinzufügen (früher „Public Hostname“):

| Feld | Wert |
|---|---|
| Subdomain, Domain | ein freier Name, zum Beispiel `dashboard` und `example.org` |
| Path | leer |
| Service | `https://localhost:9443` |
| Additional application settings, TLS | Zertifikatsprüfung ausschalten („No TLS Verify“ oder „Disable TLS certificate verification“) |

`localhost` stimmt, wenn `cloudflared` als Dienst auf demselben Server läuft. Die Prüfung muss aus sein, weil das Zertifikat selbst erstellt ist. Das betrifft nur die Strecke innerhalb des Servers. Ohne diese Einstellung meldet Cloudflare den Fehler 502.

Damit bekommst du ein gültiges Zertifikat. Die Sperre nach Fehlversuchen nutzt dann die Besucheradresse, die Cloudflare mitschickt. Für mehr Schutz lässt sich Cloudflare Access davorschalten.

**Direkt über die IP.** Port 9443 (TCP) in der Firewall des Anbieters freigeben, bei IONOS unter Netzwerk, Firewall-Richtlinien. Das Dashboard kann Dienste stoppen und Updates installieren. Gib den Port möglichst nur für deine eigene Adresse frei.

Eigenes Zertifikat: `/etc/serverdash/tls/cert.pem` und `key.pem` ersetzen (Rechte `640 root:serverdash`), dann `systemctl restart serverdash-web`.

## 5. Kacheln anpassen

Beim ersten Einrichten entstehen Kacheln aus den laufenden Containern mit offenem Port. Namen, Adressen und weitere Einträge änderst du in `/etc/serverdash/homepage/services.yaml` ([Format](https://gethomepage.dev/configs/services/)). Eine zweite Gruppe namens „Webseiten“ ist im Layout schon vorgesehen:

```yaml
- Anwendungen:
    - Nextcloud:
        href: https://cloud.example.org
        description: Dateien
        siteMonitor: http://127.0.0.1:8082
- Webseiten:
    - example.org:
        href: https://example.org
        siteMonitor: https://example.org
```

Danach in der Fußzeile auf das Neuladen-Symbol klicken.

## Aktualisieren

Im Repo `git pull`, dann denselben Befehl wie beim Einrichten erneut ausführen. Passwort, Zertifikat, Verlauf, Uptime und deine Homepage-Einstellungen bleiben erhalten. Überschrieben werden nur `custom.css` und `custom.js`; in `settings.yaml` ergänzt das Skript neue Reiter. Offene Sitzungen enden dabei, du meldest dich danach neu an.

## Entfernen

```bash
systemctl disable --now serverdash-web serverdash-agent
docker compose --project-directory /opt/serverdash down
rm /etc/systemd/system/serverdash-*.service /usr/local/sbin/serverdash-passwort
rm -r /opt/serverdash /etc/serverdash /var/lib/serverdash /var/lib/serverdash-web /root/serverdash-setup
systemctl daemon-reload
userdel serverdash
```
