"""Webseiten: findet alle Apache-Seiten und Cloudflare-Tunnel-Routen, prüft sie jede Minute und rechnet die Uptime aus.

Gespeichert werden nur Zeitabschnitte (erreichbar oder nicht), deshalb bleibt der Verlauf dauerhaft klein.
Läuft im Webdienst, weil der Agent kein Netzwerk hat.
"""
import concurrent.futures
import http.client
import json
import os
import re
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.parse

STATE = os.environ.get("SERVERDASH_WEB_STATE", "/var/lib/serverdash-web")
EVERY = 60
RETRY = 5  # Erst ein zweiter Fehlversuch nach dieser Pause zählt als Störung
GAP = 300  # Ab dieser Lücke gilt die Zeit dazwischen nicht mehr als beobachtet
KEEP_ROUTES = 7 * 86400
RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}  # alles andere: seit Beginn der Messung
HEADERS = {"User-Agent": "server-dashboard-monitor", "Accept": "text/html,*/*", "Connection": "close"}
OFF = "Der Server war aus"
REASONS = {
    502: "Cloudflare erreicht den Dienst dahinter nicht (Fehler 502)",
    521: "Der Server nimmt keine Verbindung von Cloudflare an (Fehler 521)",
    522: "Der Server antwortet Cloudflare nicht rechtzeitig (Fehler 522)",
    523: "Cloudflare findet den Server hinter der Adresse nicht (Fehler 523)",
    525: "Cloudflare und der Server einigen sich nicht auf eine Verschlüsselung (Fehler 525)",
    526: "Cloudflare hält das Zertifikat des Servers für ungültig (Fehler 526)",
    530: "Cloudflare kennt kein erreichbares Ziel für diese Adresse (Fehler 530), meist ein alter Tunnel oder DNS-Eintrag",
}


# ---------- Welche Webseiten gibt es? ----------
def parse_routes(raw):
    """Routen aus der Auskunft, die cloudflared lokal unter /config gibt."""
    rules = (json.loads(raw).get("config") or {}).get("ingress") or []
    return [{"host": r["hostname"].lower(), "path": r.get("path") or "", "service": r["service"],
             "unverified": bool((r.get("originRequest") or {}).get("noTLSVerify"))} for r in rules if r.get("hostname")]


def local_get(address, path):
    conn = http.client.HTTPConnection(address, timeout=5)
    try:
        conn.request("GET", path)
        return conn.getresponse().read(4 << 20)
    finally:
        conn.close()


def is_site(name):
    """Ohne Platzhalter und ohne Rechnernamen wie localhost."""
    return "." in name and "*" not in name


def local_port(url, addresses):
    """Port eines Dienstes auf diesem Server; None, wenn das Ziel kein Dienst oder woanders ist."""
    url = urllib.parse.urlsplit(url)
    if url.scheme not in ("http", "https") or url.hostname not in {"localhost", "127.0.0.1", *addresses}:
        return None
    return url.port or {"http": 80, "https": 443}[url.scheme]


def combine(found, routes):
    """Eine Zeile je Adresse, mit dem Weg, den ein Besucher nimmt."""
    vhosts = {}
    for v in found["vhosts"]:
        for name in filter(is_site, v["names"]):
            vhosts.setdefault(name, v)
    out = {}
    for r in filter(lambda r: is_site(r["host"]), routes):
        # Der Pfad einer Route ist ein regulärer Ausdruck; geprüft wird sein fester Anfang
        path = re.match(r"\^?/?([\w/.-]*)", r["path"])[1] if r["path"] else ""
        way, port = ["Cloudflare-Tunnel", r["service"]], local_port(r["service"], found["addresses"])
        apache = port in found["ports"]
        if apache:
            way += ["Apache", vhosts.get(r["host"], {}).get("target") or "Standardseite"]
        site = {"key": r["host"] + (f"/{path}" if r["path"] else ""), "host": r["host"], "path": "/" + path, "way": way, "tunnel": True,
                "apache": apache, "port": port, "note": "", "behind": local_port(way[-1], found["addresses"]) if apache else None,
                "strict": port is not None and r["service"].startswith("https:") and not r["unverified"]}
        if r["host"] in vhosts and not apache:
            site["note"] = "In Apache gibt es für diese Adresse ebenfalls einen Eintrag. Er wird nicht benutzt, weil der Tunnel daran vorbeiführt."
        out.setdefault(site["key"], site)
    tunneled = {s["host"] for s in out.values()}
    for name, v in vhosts.items():
        if name not in tunneled:
            out[name] = {"key": name, "host": name, "path": "/", "way": ["Apache", v["target"] or "Standardseite"], "tunnel": False,
                         "apache": True, "port": v["port"], "note": "", "behind": local_port(v["target"], found["addresses"]), "strict": False}
    return out


# ---------- Ist sie erreichbar? ----------
def request(scheme, host, path, address=None, port=None):
    """HTTP-Status und Antwortzeit in ms. Weiterleitungen werden nicht verfolgt: Auch sie sind eine Antwort."""
    started = time.monotonic()
    if scheme == "https":
        context = ssl.create_default_context()
        # Python lehnt Namen mit Unterstrich bei Platzhalter-Zertifikaten ab, Browser nicht. Aussteller und Ablauf prüft es weiter.
        context.check_hostname = "_" not in host
        conn = http.client.HTTPSConnection(address or host, port, timeout=10, context=context)
    else:
        conn = http.client.HTTPConnection(address or host, port, timeout=10)
    try:
        conn.request("GET", path, headers={**HEADERS, "Host": host})
        return conn.getresponse().status, round((time.monotonic() - started) * 1000)
    finally:
        conn.close()


def attempt(site, public):
    """public: War die Adresse schon einmal öffentlich erreichbar? Dann ist fehlendes DNS eine Störung."""
    out = {"up": False, "status": None, "ms": None, "internal": False, "reason": ""}
    try:
        try:
            out["status"], out["ms"] = request("https", site["host"], site["path"])
        except (socket.gaierror, ssl.SSLCertVerificationError):
            raise
        except (OSError, http.client.HTTPException):
            if site["tunnel"]:
                raise
            out["status"], out["ms"] = request("http", site["host"], site["path"])
    except socket.gaierror:
        if site["tunnel"] or public:
            return {**out, "reason": "Für diese Adresse gibt es keinen DNS-Eintrag"}
        out["internal"] = True
        try:
            out["status"], out["ms"] = request("http", site["host"], site["path"], "127.0.0.1", site["port"])
        except (OSError, http.client.HTTPException):
            return {**out, "reason": "Apache antwortet nicht"}
    except ssl.SSLCertVerificationError as e:
        return {**out, "reason": f"Das Zertifikat ist ungültig: {e.verify_message}"}
    except TimeoutError:
        return {**out, "reason": "Keine Antwort innerhalb von 10 Sekunden"}
    except (OSError, http.client.HTTPException) as e:
        return {**out, "reason": f"Keine Verbindung: {getattr(e, 'strerror', None) or type(e).__name__}"}
    if out["status"] < 500:
        return {**out, "up": True}
    return {**out, "reason": diagnose(site, out["status"])}


def diagnose(site, status):
    """Zu einer Fehlerseite den Grund auf diesem Server suchen."""
    if site["port"] and not listening(site["port"]):
        return f"Auf diesem Server läuft an Port {site['port']} nichts (Fehler {status})"
    if site["behind"] and not listening(site["behind"]):
        return f"Apache leitet an Port {site['behind']} weiter, dort läuft nichts (Fehler {status})"
    if status == 502 and site["strict"]:
        return "Der Tunnel lehnt vermutlich das Zertifikat des Dienstes ab. Schalte in der Route die Zertifikatsprüfung aus (Fehler 502)"
    return REASONS.get(status, f"Die Seite antwortet mit Fehler {status}")


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), 3).close()
        return True
    except OSError:
        return False


def probe(site, public):
    result = attempt(site, public)
    if not result["up"]:
        time.sleep(RETRY)
        result = attempt(site, public)
    return result


# ---------- Verlauf ----------
class History:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS spans (site TEXT, start REAL, end REAL, up INTEGER, reason TEXT);
            CREATE INDEX IF NOT EXISTS spans_site ON spans (site, end);
            CREATE TABLE IF NOT EXISTS public (site TEXT PRIMARY KEY);""")

    def public(self):
        with self.lock:
            return {row[0] for row in self.db.execute("SELECT site FROM public")}

    def record(self, results, now, boot):
        """results: Schlüssel -> Ergebnis von probe(). Gleicher Zustand verlängert den Abschnitt, ein anderer beginnt einen neuen."""
        with self.lock, self.db:
            last_run = self.db.execute("SELECT MAX(end) FROM spans").fetchone()[0] or 0
            for key, r in results.items():
                last = self.db.execute("SELECT rowid, end, up FROM spans WHERE site=? ORDER BY end DESC, rowid DESC LIMIT 1", (key,)).fetchone()
                if last and now - last[1] > GAP:
                    # War der Server aus, waren es die Webseiten auch. Stand nur die Überwachung, bleibt die Zeit unbekannt.
                    if boot > last[1] and last_run - last[1] <= GAP:
                        self.db.execute("INSERT INTO spans VALUES (?,?,?,0,?)", (key, last[1], min(boot, now), OFF))
                    last = None
                if last and last[2] == r["up"]:
                    self.db.execute("UPDATE spans SET end=?, reason=? WHERE rowid=?", (max(now, last[1]), r["reason"], last[0]))
                else:
                    self.db.execute("INSERT INTO spans VALUES (?,?,?,?,?)", (key, last[1] if last else now, now, r["up"], r["reason"]))
                if r["up"] and not r["internal"]:
                    self.db.execute("INSERT OR IGNORE INTO public VALUES (?)", (key,))

    def first(self):
        with self.lock:
            return self.db.execute("SELECT MIN(start) FROM spans").fetchone()[0]

    def summary(self, key, begin):
        """Uptime, Störungen und unbeobachtete Lücken seit begin; seen: war je erreichbar."""
        with self.lock:
            rows = self.db.execute("SELECT start, end, up, reason FROM spans WHERE site=? AND end>=? ORDER BY start, rowid", (key, begin)).fetchall()
            since = self.db.execute("SELECT MIN(start) FROM spans WHERE site=?", (key,)).fetchone()[0]
            seen = self.db.execute("SELECT 1 FROM spans WHERE site=? AND up=1 LIMIT 1", (key,)).fetchone()
        total = good = 0
        downs, gaps, previous = [], [], None
        for start, end, up, reason in rows:
            start = max(start, begin)
            if previous is not None and start > previous:
                gaps.append([previous, start])
            previous = end
            total += end - start
            if up:
                good += end - start
            else:
                downs.append([start, end, reason])
        longest = lambda spans: sorted(sorted(spans, key=lambda s: s[0] - s[1])[:300])
        return {"since": since, "seen": bool(seen), "observed": total, "uptime": good / total if total else None,
                "count": len(downs), "downs": longest(downs), "gaps": longest(gaps)}


class Monitor(threading.Thread):
    def __init__(self, ask):
        super().__init__(daemon=True)
        self.ask = ask
        self.wake = threading.Event()
        self.history = self.found = self.checked = None
        self.sites, self.results, self.tunnels = {}, {}, []
        self.routes_file = os.path.join(STATE, "routes.json")
        self.busy, self.error = False, ""

    def run(self):
        self.history = History(os.path.join(STATE, "uptime.db"))
        while True:
            started = time.monotonic()
            self.wake.clear()
            self.busy = True
            try:
                self.discover()
                self.check()
                self.error = ""
            except Exception as e:  # Der nächste Lauf versucht es erneut
                self.error = f"Die Prüfung der Webseiten ist fehlgeschlagen: {e}"
                print(self.error, file=sys.stderr, flush=True)
            self.busy = False
            self.wake.wait(max(5, EVERY - (time.monotonic() - started)))

    def discover(self):
        try:
            self.found = self.ask("sites")
        except Exception:  # Agent startet gerade neu: mit der letzten Liste weiterprüfen
            if not self.found:
                raise
        try:
            with open(self.routes_file, encoding="utf-8") as f:
                known = json.load(f)
        except (OSError, ValueError):
            known = {}
        # Steht der Tunnel, bleiben seine Routen in der Liste: Gerade dann sollen sie als gestört erscheinen
        known = {a: k for a, k in known.items() if time.time() - k["at"] < KEEP_ROUTES}
        tunnels = []
        for address in self.found["tunnels"]:
            try:
                known[address] = {"at": time.time(), "routes": parse_routes(local_get(address, "/config"))}
                ready = json.loads(local_get(address, "/ready"))
                tunnels.append({"id": ready.get("connectorId", ""), "connections": ready.get("readyConnections", 0),
                                "routes": len(known[address]["routes"])})
            except (OSError, ValueError, KeyError, http.client.HTTPException) as e:
                print(f"Tunnel an {address} gibt keine Auskunft: {e!r}", file=sys.stderr, flush=True)
        with open(self.routes_file + ".tmp", "w", encoding="utf-8") as f:
            json.dump(known, f)
        os.replace(self.routes_file + ".tmp", self.routes_file)
        self.tunnels = tunnels
        self.sites = combine(self.found, [r for k in known.values() for r in k["routes"]])

    def check(self):
        public = self.history.public()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            jobs = {key: pool.submit(probe, site, key in public) for key, site in self.sites.items()}
            results = {key: job.result() for key, job in jobs.items()}
        now = time.time()
        self.history.record(results, now, self.found["boot"])
        self.results, self.checked = results, now

    def report(self, range_=None):
        now, first = self.checked or time.time(), self.history and self.history.first()
        length = RANGES.get(str(range_))
        begin = now - length if length else first or now
        rows = []
        for key, site in list(self.sites.items()):
            if key in self.results:
                scheme = "http" if self.results[key]["internal"] else "https"
                rows.append({**{k: site[k] for k in ("key", "way", "tunnel", "apache", "note")}, "url": f"{scheme}://{site['host']}{site['path']}",
                             **self.results[key], **self.history.summary(key, begin)})
        rank = lambda r: (1 if r["up"] else 0 if r["seen"] else 2, r["key"])
        found = self.found or {}
        return {"sites": sorted(rows, key=rank), "begin": begin, "now": now, "checked": self.checked, "first": first, "busy": self.busy,
                "error": self.error, "tunnels": self.tunnels, "server": found.get("server"), "ports": found.get("ports", [])}
