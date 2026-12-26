"""Webdienst: HTTPS, Login und Schnittstelle zum Agenten; alles andere geht nach dem Login an Homepage.

Läuft als Benutzer serverdash ohne besondere Rechte. Ohne gültige Sitzung sind nur die Login-Seite und ihre
Gestaltung erreichbar.
"""
import gzip
import http.client
import json
import os
import re
import socket
import ssl
import sys
import threading
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import auth, bsi, sites

AGENT = os.environ.get("SERVERDASH_AGENT", "/run/serverdash/agent.sock")
HOMEPAGE = os.environ.get("SERVERDASH_HOMEPAGE", "127.0.0.1:3010")
LISTEN = os.environ.get("SERVERDASH_LISTEN", "0.0.0.0:9443")
CERT, KEY = "/etc/serverdash/tls/cert.pem", "/etc/serverdash/tls/key.pem"
# Nur zum Entwickeln auf dem eigenen Rechner: HTTP statt HTTPS
PLAIN = os.environ.get("SERVERDASH_PLAIN") == "1" and LISTEN.startswith("127.0.0.1:")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TYPES = {"js": "text/javascript", "css": "text/css", "html": "text/html", "svg": "image/svg+xml"}
PUBLIC = {"login.js", "password.js", "login.css", "theme.css", "mark.svg"}
COOKIE = "__Host-serverdash"
BODY_LIMIT = 64 << 10
AGENT_OPS = {"overview", "history", "processes", "containers", "container_action", "container_logs", "services",
             "service_action", "service_logs", "tree", "scan", "update_start", "update_status"}
CSP_OWN = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
           "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
# Homepage (Next.js) bringt eigene Inline-Skripte und Inline-Stile mit
CSP_HOMEPAGE = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; form-action 'self'; "
                "base-uri 'self'; frame-ancestors 'none'")
# Kopfzeilen, die der Proxy nicht durchreicht, in beide Richtungen
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding",
       "upgrade", "content-length", "content-encoding", "host", "cookie", "set-cookie", "accept-encoding", "server", "date",
       "content-security-policy", "x-frame-options", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto"}


class AgentError(Exception):
    pass


def ask(op, args=None):
    try:
        if AGENT.startswith("tcp:"):
            host, port = AGENT[4:].split(":")
            sock = socket.create_connection((host, int(port)), 130)
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(130)
            sock.connect(AGENT)
        with sock, sock.makefile("rb") as f:
            sock.sendall(json.dumps({**(args or {}), "op": op}).encode() + b"\n")
            answer = json.loads(f.readline())
    except (OSError, ValueError) as e:
        print(f"Agent nicht erreichbar: {e!r}", file=sys.stderr, flush=True)
        raise AgentError("Der Agent antwortet nicht. Prüfe auf dem Server: systemctl status serverdash-agent")
    if not answer["ok"]:
        raise AgentError(answer["error"])
    return answer["data"]


AUTH = auth.Auth()
ADVISORIES = bsi.Advisories(lambda: ask("security"))
MONITOR = sites.Monitor(ask)
# Antworten, die der Webdienst selbst zusammenstellt
OWN_OPS = {"bsi": lambda args: ADVISORIES.report(), "sites": lambda args: MONITOR.report(args.get("range"))}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "serverdash"
    sys_version = ""
    timeout = 60

    def log_message(self, *args):
        pass  # Anfragen nicht mitschreiben; Anmeldungen und Aktionen protokolliert audit()

    def audit(self, text):
        print(f"{self.ip()} {text}", flush=True)

    def ip(self):
        peer = self.client_address[0]
        # Nur dem Cloudflare-Tunnel auf diesem Server die Besucheradresse glauben
        forwarded = self.headers.get("CF-Connecting-IP", "") if peer == "127.0.0.1" else ""
        return forwarded if re.fullmatch(r"[0-9a-fA-F.:]{3,45}", forwarded) else peer

    def token(self):
        try:
            morsel = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def send(self, status, body=b"", ctype="application/json; charset=utf-8", csp=CSP_OWN, cache="no-store", extra=()):
        if len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "") and re.search(r"text|json|javascript|svg", ctype):
            body = gzip.compress(body, 5)
            extra = [*extra, ("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
        self.send_response(status)
        for name, value in [("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", cache),
                            ("Content-Security-Policy", csp), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                            ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Opener-Policy", "same-origin"), *extra]:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, data, extra=()):
        self.send(status, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), extra=extra)

    def body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if self.headers.get("Transfer-Encoding") or not 0 <= length <= BODY_LIMIT:
            self.close_connection = True
            return None
        return self.rfile.read(length)

    def same_origin(self):
        """Schreibende Anfragen nur von der eigenen Seite, zusätzlich zu SameSite=Strict."""
        origin = urllib.parse.urlsplit(self.headers.get("Origin", ""))
        return bool(origin.netloc) and origin.netloc == self.headers.get("Host")

    def do_GET(self):
        body = self.body()
        if body is None:
            return self.json(413, {"error": "Anfrage zu groß."})
        path, post = urllib.parse.urlsplit(self.path).path, self.command == "POST"
        path = re.sub(r"^/sd/static/v\d+/", "/sd/static/", path)  # Versionsnummer nur gegen alte Kopien im Browser
        if post and not self.same_origin():
            return self.json(403, {"error": "Anfrage von einer fremden Seite abgelehnt."})
        if path.startswith("/sd/static/") and path[11:] in PUBLIC:
            return self.static(path[11:])
        if path == "/sd/api/login" and post:
            return self.login(body)
        # Automatische Abfragen halten eine verlassene Sitzung nicht am Leben
        touch = path in ("/", "/sd/password") or path.startswith("/sd/api/") and self.headers.get("X-Automatic") != "1"
        signed_in = AUTH.check(self.token(), touch)
        if path == "/sd/login":
            return self.send(303, extra=[("Location", "/")]) if signed_in else self.static("login.html")
        if not signed_in:
            if "text/html" in self.headers.get("Accept", "") and not post:
                return self.send(303, extra=[("Location", "/sd/login")])
            return self.json(401, {"error": "Bitte melde dich neu an."})
        if path == "/sd/password":
            return self.static("password.html")
        if path == "/sd/api/password" and post:
            return self.password(body)
        # Mit dem Initialpasswort geht nur eines: ein eigenes setzen
        if (auth.load() or (0, 0, True))[2] and path != "/sd/api/logout":
            if "text/html" in self.headers.get("Accept", "") and not post:
                return self.send(303, extra=[("Location", "/sd/password")])
            return self.json(403, {"error": "Setze zuerst ein eigenes Passwort."})
        if path.startswith("/sd/static/"):
            return self.static(path[11:])
        if path.startswith("/sd/api/") and post:
            return self.api(path[8:], body)
        if path.startswith("/sd/") or path.startswith("/api/mcp"):
            return self.json(404, {"error": "Nicht gefunden."})
        return self.homepage(body)

    do_HEAD = do_POST = do_GET

    def locked(self):
        """Beantwortet die Anfrage selbst, wenn die Adresse gesperrt ist."""
        left = AUTH.locked(self.ip())
        if left:
            self.json(429, {"error": f"Zu viele Fehlversuche. Versuch es in {left // 60 + 1} Minuten wieder."})
        return left > 0

    def session(self, token):
        self.json(200, {}, [("Set-Cookie", f"{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict")])

    def password(self, body):
        if self.locked():
            return
        try:
            data = json.loads(body)
            current, new = data["current"], data["password"]
        except (ValueError, KeyError, TypeError):
            return self.json(400, {"error": "Ungültige Anfrage."})
        reason = auth.problem(new, current)
        if reason:
            return self.json(400, {"error": reason})
        token = AUTH.change(current, new, self.ip())
        if not token:
            self.audit("Passwortwechsel fehlgeschlagen")
            return self.json(403, {"error": "Das bisherige Passwort stimmt nicht."})
        self.audit("Passwort geändert")
        self.session(token)

    def login(self, body):
        if self.locked():
            return
        if not auth.load():
            return self.json(409, {"error": "Es ist noch kein Passwort gesetzt. Führe auf dem Server serverdash-passwort aus."})
        try:
            password = json.loads(body)["password"]
        except (ValueError, KeyError, TypeError):
            password = None
        token = AUTH.login(password, self.ip())
        if not token:
            self.audit("Anmeldung fehlgeschlagen")
            return self.json(401, {"error": "Das Passwort stimmt nicht."})
        self.audit("Anmeldung")
        self.session(token)

    def api(self, op, body):
        try:
            args = json.loads(body or b"{}")
        except ValueError:
            args = None
        if not isinstance(args, dict):
            return self.json(400, {"error": "Ungültige Anfrage."})
        if op == "logout":
            AUTH.logout(self.token())
            return self.json(200, {}, [("Set-Cookie", f"{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0")])
        if op in ("bsi_refresh", "sites_refresh"):
            (ADVISORIES if op == "bsi_refresh" else MONITOR).wake.set()
            return self.json(200, {})
        if op not in OWN_OPS and op not in AGENT_OPS:
            return self.json(404, {"error": "Nicht gefunden."})
        action = op.endswith("_action") or op == "update_start"
        try:
            data = OWN_OPS[op](args) if op in OWN_OPS else ask(op, args)
        except AgentError as e:
            if action:
                self.audit(f"{args.get('action') or args.get('mode')!r} fehlgeschlagen: {e}")
            return self.json(502, {"error": str(e)})
        if action:
            self.audit(f"{args.get('action') or args.get('mode')} {data['name']}")
        self.json(200, data)

    def static(self, name):
        path = os.path.join(STATIC, name)
        if not re.fullmatch(r"[a-z0-9_-]+\.(js|css|html|svg)", name) or not os.path.isfile(path):
            return self.json(404, {"error": "Nicht gefunden."})
        # Bewusst no-store: Aus no-cache macht Cloudflare bei .js und .css "4 Stunden behalten", dann bliebe nach Updates die alte Oberfläche
        with open(path, "rb") as f:
            self.send(200, f.read(), TYPES[name.rpartition(".")[2]] + "; charset=utf-8")

    def homepage(self, body):
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        headers["Host"] = HOMEPAGE
        conn = http.client.HTTPConnection(HOMEPAGE, timeout=60)
        try:
            conn.request(self.command, self.path, body or None, headers)
            res = conn.getresponse()
            data = res.read()
        except (OSError, http.client.HTTPException) as e:
            print(f"Homepage nicht erreichbar: {e!r}", file=sys.stderr, flush=True)
            return self.send(502, "Homepage startet gerade oder ist gestoppt. Lade die Seite gleich neu.".encode(),
                             "text/plain; charset=utf-8")
        finally:
            conn.close()
        cache = "private, max-age=31536000, immutable" if self.path.startswith("/_next/static/") else "no-store"
        extra = [(k, v) for k, v in res.getheaders() if k.lower() not in HOP | {"content-type", "cache-control", "vary"}]
        self.send(res.status, data, res.getheader("Content-Type", "application/octet-stream"), CSP_HOMEPAGE, cache, extra)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    slots = threading.BoundedSemaphore(64)
    context = None

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(15)
            if self.context:  # Handshake im eigenen Thread, damit langsame Gegenstellen niemanden aufhalten
                request = self.context.wrap_socket(request, server_side=True)
            super().process_request_thread(request, client_address)
        except OSError:  # auch ssl.SSLError: Portscanner, abgebrochene Verbindungen
            self.shutdown_request(request)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):
            print(f"Fehler bei {client_address[0]}: {error!r}", file=sys.stderr, flush=True)


def main():
    host, port = LISTEN.rsplit(":", 1)
    server = Server((host, int(port)), Handler)
    if not PLAIN:
        server.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        server.context.minimum_version = ssl.TLSVersion.TLSv1_2
        server.context.load_cert_chain(CERT, KEY)
    ADVISORIES.start()
    MONITOR.start()
    print(f"Bereit auf {LISTEN}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
