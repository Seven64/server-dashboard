# Betrieb

## Bedienung

**Belegung.** Ein Klick auf einen Ordner öffnet ihn, der Pfad darüber führt zurück. Ein Klick auf eine Dateiart in der Legende hebt sie hervor. Der Scan läuft alle 6 Stunden mit niedrigster Priorität, „Neu scannen“ startet ihn sofort. Einträge unter 1 MB sind zusammengefasst.

**Verbrauch.** Ein Klick auf eine Fläche oder einen Namen schlüsselt auf: Bereich, einzelner Container oder Dienst, Prozesse. Arbeitsspeicher heißt hier ohne den Cache, den der Kernel jederzeit freigeben kann. Gemessen wird alle 10 Sekunden, gespeichert je Minute für 7 Tage.

**Container und Dienste.** Stop und Neustart fragen nach. Diese Einträge sind geschützt, weil du dich sonst aussperren würdest: SSH, Tailscale, Netzwerk- und Systemdienste, Docker, der Homepage-Container und das Dashboard selbst.

**Passwort ändern.** Unten rechts neben „Abmelden“. Verlangt das bisherige Passwort und meldet alle anderen Geräte ab. Fehlversuche zählen wie bei der Anmeldung.

**Tastatur.** Auf der Seite lostippen öffnet die Schnellsuche von Homepage.

## Webseiten und Uptime

Der Reiter „Webseiten“ füllt sich selbst. Du musst nichts eintragen, auch nicht auf einem weiteren Server.

| Quelle | Woher | Was in der Liste steht |
|---|---|---|
| Apache | `/etc/apache2/apache2.conf` mit allen eingebundenen Dateien | jeder `ServerName` und `ServerAlias` |
| Cloudflare-Tunnel | Auskunft des laufenden `cloudflared` auf `127.0.0.1` | jede Route mit Hostnamen, auch getrennt nach Pfad |

Namen ohne Punkt (`localhost`) und Platzhalter (`*.example.org`) fehlen, weil sie keine einzelne Adresse sind. Neue Seiten und Routen erscheinen nach spätestens einer Minute. Aufgeklappt zeigt jede Zeile den Weg der Anfrage, zum Beispiel `Cloudflare-Tunnel → http://localhost → Apache → /var/www/html`, und die letzten 20 Störungen.

**So wird geprüft.** Jede Minute ruft das Dashboard jede Adresse so auf wie ein Besucher, also über DNS und Cloudflare.

- Jede Antwort unter 500 zählt als erreichbar, auch Weiterleitungen, Anmeldeseiten und 404. Ob der Inhalt stimmt, prüft das Dashboard nicht.
- Eine Störung zählt erst, wenn auch ein zweiter Versuch nach 5 Sekunden scheitert.
- Zu einer Störung sucht das Dashboard den Grund auf dem Server, zum Beispiel „Auf diesem Server läuft an Port 3000 nichts“.
- Apache-Seiten ohne DNS-Eintrag prüft es direkt auf dem Server und kennzeichnet sie.

**So entsteht die Uptime.** Erreichbare Zeit geteilt durch beobachtete Zeit, dauerhaft seit der ersten Messung und ohne Löschfrist. Zusätzlich gibt es 24 Stunden, 7 und 30 Tage.

| Zeit | Zählt als |
|---|---|
| Server war aus oder startete neu | Ausfall, ab der letzten Messung bis zum Start |
| Nur das Dashboard stand, zum Beispiel beim Aktualisieren | bis 5 Minuten wie der Zustand danach, darüber „nicht gemessen“ |
| Vor der ersten Messung | nicht enthalten, weil es dazu keine Daten gibt |

100 % steht nur da, wenn es keine einzige Störung gab; gerundet wird immer ab. Der Verlauf hängt am Namen: Verschwindet eine Adresse und kommt wieder, geht er weiter.

| Zustand | Bedeutung |
|---|---|
| erreichbar | letzte Prüfung erfolgreich |
| gestört | war schon erreichbar und ist es gerade nicht; steht auch unter „Meldungen“ in der Übersicht |
| nie erreicht | seit Beginn der Messung nie erreichbar, meist eine alte Route oder ein alter Eintrag |

Grenzen: Geprüft wird vom Server selbst aus. Fällt er oder seine Internetverbindung aus, kann er das erst danach eintragen und dich nicht benachrichtigen. Zeigt der DNS-Eintrag einer Apache-Seite auf einen anderen Server, misst das Dashboard jenen. In den Zugriffslogs erscheinen die Prüfungen als `server-dashboard-monitor`.

## Sicherheitsbericht und Updates

Alle 3 Stunden holt das Dashboard die Meldungen des [Warn- und Informationsdienstes des BSI](https://wid.cert-bund.de/) und hebt sie 120 Tage auf. Der Agent ermittelt alle 6 Stunden selbst, was installiert ist und wo es etwas Neueres gibt:

| Art | Woran erkannt | Was der Knopf tut |
|---|---|---|
| Paket | dpkg, einschließlich Bibliotheken aus derselben Quelle | `apt-get install --only-upgrade --no-remove` |
| Snap | `snap refresh --list` | `snap refresh` |
| Container mit Compose | Digest des Images im Vergleich zur Registry | `docker compose pull` und `up -d` für diesen einen Dienst |

Vor jeder Installation zeigt eine Vorschau, was sich ändert. Danach läuft das Protokoll live mit.

Was die Hinweise bedeuten:

- **Update liegt bereit:** Es gibt einen neueren Stand, der Knopf installiert ihn.
- **Neustart nötig:** Der neue Kernel ist installiert, läuft aber erst nach einem Neustart des Servers. Den löst das Dashboard nicht aus.
- **Version prüfen:** Der Stand lässt sich nicht automatisch feststellen (selbst gebautes Image) oder nicht per Knopf ändern (Container ohne Compose).
- **Kein Update ausstehend:** Die Lücke ist schon geschlossen, oder ein Fix fehlt noch.

Grenzen: Der Abgleich läuft über Produktnamen und ist kein Schwachstellen-Scan. Ein Update schließt nicht zwingend genau die genannte Lücke. Software, die weder als Paket noch als Snap oder Container installiert ist (zum Beispiel npm-Projekte unter PM2), erkennt er nicht. Bei festen Image-Tags wie `mariadb:10.11` findet er nur Neues innerhalb dieses Tags.

Weitere Produkte mit abweichenden Namen ergänzt du in `serverdash/bsi.py` in der Liste `RULES`.

## Sicherheitsmodell

| Teil | Rechte |
|---|---|
| `serverdash-web` | eigener Benutzer ohne Rechte; einziger Teil mit offenem Port |
| Homepage | Container ohne Docker-Zugriff, nur lokal erreichbar |
| `serverdash-agent` | root, damit der Scan alles sieht; Dateisystem schreibgeschützt, kein Netzwerk, feste Liste von Befehlen |
| `serverdash-update` | root mit vollem Zugriff, läuft nur während eines Updates; nimmt nur Namen an, für die der Agent selbst ein Update festgestellt hat |

- Das Passwort liegt nur als scrypt-Hash in `/var/lib/serverdash-web/auth.json`.
- Mit dem Initialpasswort lässt sich nichts öffnen außer der Seite zum Ändern.
- Nach 5 Fehlversuchen ist die Adresse 15 Minuten gesperrt.
- Sitzungen enden nach 1 Stunde ohne Bedienung, spätestens nach 12 Stunden.
- Wer angemeldet ist, sieht alle Dateinamen und Logs und kann Dienste stoppen. Behandle das Passwort wie einen Root-Zugang.
- Anmeldungen und Aktionen protokolliert `journalctl -u serverdash-web`.

## Dateien auf dem Server

| Pfad | Inhalt |
|---|---|
| `/opt/serverdash` | Programm und Compose-Datei |
| `/etc/serverdash` | Zertifikat, Port (`web.env`), Homepage-Konfiguration |
| `/var/lib/serverdash` | Verlauf, letzter Scan, letztes Update |
| `/var/lib/serverdash-web` | Passwort-Hash, BSI-Meldungen, Uptime-Verlauf (`uptime.db`), letzte Tunnel-Routen (`routes.json`) |

## Fehlersuche

| Anzeichen | Ursache und Abhilfe |
|---|---|
| Seite lädt gar nicht | Firewall oder Dienst: `systemctl status serverdash-web` |
| „Homepage startet gerade oder ist gestoppt“ | `docker logs homepage`, dann `docker compose --project-directory /opt/serverdash up -d` |
| „Der Agent antwortet nicht“ | `journalctl -u serverdash-agent -n 50` |
| Tunnel-Routen fehlen im Reiter Webseiten | `ss -tlnp \| grep cloudflared` muss eine Adresse auf `127.0.0.1` zeigen. Läuft `cloudflared` in einem Container, sieht das Dashboard seine Routen nicht |
| Nach einem Update fehlt etwas Neues in der Oberfläche | Seite mit Strg+F5 neu laden. Hilft das nicht, in Cloudflare unter Caching den Cache leeren |
| Cloudflare zeigt Fehler 502 | In der Route des Tunnels die Zertifikatsprüfung ausschalten und als Service `https://localhost:9443` eintragen |
| Passwort vergessen oder gesperrt | auf dem Server `serverdash-passwort`; `systemctl restart serverdash-web` hebt die Sperre auf |
| Warnung zu einer Paketquelle | meist ein abgelaufener Schlüssel: `apt-get update` nennt ihn, der Anbieter der Quelle erklärt den Tausch |
| Update bricht ab | Das Protokoll steht im Dialog und in `/var/lib/serverdash/update.log` |

## Entwickeln

`tests/dev.py` startet den Webdienst lokal auf `http://localhost:9500` mit einem Testpasswort (steht in der Datei) und spricht über einen SSH-Tunnel mit einem echten Server. Den Tunnel-Befehl nennt der Kopf der Datei. `tests/flow.js`, `tests/looks.js`, `tests/password.js`, `tests/sites.js` und `tests/update.js` sind Klickstrecken für Playwright.

Die Homepage-Version ist in `deploy/compose.yaml` festgelegt, weil das Layout an ihrem Markup hängt. Prüfe nach einer Anhebung alle Reiter hell, dunkel und in Smartphone-Breite. Neue Reiter brauchen einen Eintrag in `homepage/settings.yaml` und eine Funktion in `VIEWS` (`serverdash/static/app.js`).

`theme.css` stammt aus SAP_OPS (`client/src/renderer/styles/theme.css`) und ist um die Diagrammfarben ergänzt.
