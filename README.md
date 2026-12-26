# Server-Dashboard

Passwortgeschützte Startseite für einen Linux-Server. Basis ist [Homepage](https://gethomepage.dev/) 2.11 mit komplett eigenem Layout in der Designsprache von SAP_OPS (Genre „Quiet“).

| Reiter | Inhalt |
|---|---|
| Übersicht | Prozessor, Arbeitsspeicher, alle Laufwerke, Meldungen, Kacheln für Anwendungen und Webseiten |
| Belegung | Treemap wie in WinDirStat: Fläche = Größe, Farbe = Dateiart, Klick öffnet den Ordner |
| Verbrauch | Verlauf über 1 Stunde bis 7 Tage, aufschlüsselbar bis zum einzelnen Container, Dienst und Prozess |
| Container | Zustand, Verbrauch, Log, Start, Stop, Neustart |
| Dienste | dasselbe für systemd-Dienste |
| Webseiten | alle Apache-Seiten und Cloudflare-Tunnel-Routen, jede Minute geprüft, mit dauerhafter Uptime je Adresse |
| Sicherheit | BSI-Meldungen (CERT-Bund), abgeglichen mit der installierten Software, mit Update-Knopf |

Löschen kann das Dashboard nichts.

## Schnellstart

Voraussetzungen: Debian 11 oder Ubuntu 22.04 (oder neuer), root-Zugang per SSH, Docker mit Compose.

```bash
gh repo clone Seven64/server-dashboard
cd server-dashboard
bash deploy/push.sh root@203.0.113.10
```

Am Ende nennt das Skript die Adresse und ein zufälliges Initialpasswort. Nach der ersten Anmeldung verlangt das Dashboard ein eigenes. Danach ist das Dashboard unter `https://203.0.113.10:9443` erreichbar, sofern die Firewall den Port durchlässt. Alle Wege und Einzelheiten: [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Aufbau

```
Browser ──HTTPS──> serverdash-web ──────> Homepage (Container, nur 127.0.0.1:3010)
                   Login, Sperre, BSI, Webseiten-Prüfung
                        │ Unix-Socket
                        v
                   serverdash-agent ────> misst, schaltet, liest Logs (root, schreibgeschützt)
                        │ geprüfter Auftrag
                        v
                   serverdash-update ───> installiert ein Update und endet
```

| Ordner | Inhalt |
|---|---|
| `serverdash/` | Python-Programm ohne Zusatzpakete: `web.py`, `agent.py`, `update.py`, `scan.py`, `bsi.py`, `sites.py`, `auth.py` |
| `serverdash/static/` | Oberfläche ohne Build-Schritt: Layout, Treemap, Graph, Login |
| `homepage/` | Konfiguration für Homepage |
| `deploy/` | Installation, systemd-Dienste, Compose-Datei |
| `tests/` | automatische Tests und Hilfen zum Ausprobieren |

Bedienung, Sicherheitsmodell, Anpassung, Fehlersuche: [docs/BETRIEB.md](docs/BETRIEB.md).

## Tests

```bash
python -m unittest tests/test_serverdash.py
node --test tests/ui.test.mjs
```
