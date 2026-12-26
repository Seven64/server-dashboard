"""Passwort, Sitzungen und Sperre nach Fehlversuchen.

Passwort setzen (auf dem Server, im Terminal): serverdash-passwort
"""
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time

AUTH_FILE = os.environ.get("SERVERDASH_AUTH", "/etc/serverdash/auth.json")
MIN_LENGTH = 12
SESSION_IDLE = 60 * 60
SESSION_MAX = 12 * 3600
TRIES = 5
LOCK_SECONDS = 15 * 60
_hashing = threading.Semaphore(1)  # scrypt braucht 32 MB; nacheinander, der Server hat wenig RAM


def digest(password, salt):
    with _hashing:
        return hashlib.scrypt(password.encode(), salt=salt, n=1 << 15, r=8, p=1, maxmem=64 << 20)


def load():
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return bytes.fromhex(data["salt"]), bytes.fromhex(data["hash"])
    except (OSError, ValueError, KeyError):
        return None


def save(password):
    salt = secrets.token_bytes(16)
    data = json.dumps({"salt": salt.hex(), "hash": digest(password, salt).hex()})
    tmp = AUTH_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    if os.name == "posix":
        os.chown(tmp, 0, os.stat(os.path.dirname(AUTH_FILE)).st_gid)
        os.chmod(tmp, 0o640)
    os.replace(tmp, AUTH_FILE)


class Auth:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.sessions = {}  # Hash des Tokens -> [erstellt, zuletzt benutzt, Passwort-Hash]
        self.fails = {}  # Adresse -> (Anzahl, Zeitpunkt)

    def locked(self, ip):
        """Restliche Sperrzeit in Sekunden, 0 = nicht gesperrt."""
        with self.lock:
            count, at = self.fails.get(ip, (0, 0))
            left = LOCK_SECONDS - (self.clock() - at)
            if count and left <= 0:
                del self.fails[ip]
                return 0
            return int(left) + 1 if count >= TRIES else 0

    def login(self, password, ip):
        """Token bei Erfolg, sonst None."""
        stored = load()
        if not stored or not isinstance(password, str) or len(password) > 1024:
            return None
        with self.lock:  # vor dem Prüfen zählen, damit parallele Versuche die Sperre nicht umgehen
            if len(self.fails) > 10000:
                self.fails.clear()
            self.fails[ip] = (self.fails.get(ip, (0, 0))[0] + 1, self.clock())
            if self.fails[ip][0] > TRIES:
                return None
        if not hmac.compare_digest(digest(password, stored[0]), stored[1]):
            return None
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.lock:
            self.fails.pop(ip, None)
            self.sessions = {k: s for k, s in self.sessions.items() if self.valid(s, now)}
            self.sessions[self.key(token)] = [now, now, stored[1]]
        return token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).digest()

    @staticmethod
    def valid(session, now):
        return now - session[0] < SESSION_MAX and now - session[1] < SESSION_IDLE

    def check(self, token, touch=True):
        """touch=False für automatische Abfragen: Sie halten eine verlassene Sitzung nicht am Leben."""
        if not token:
            return False
        now, stored = self.clock(), load()
        with self.lock:
            session = self.sessions.get(self.key(token))
            # Ein neues Passwort beendet alle alten Sitzungen
            if not session or not self.valid(session, now) or not stored or session[2] != stored[1]:
                self.sessions.pop(self.key(token), None)
                return False
            if touch:
                session[1] = now
            return True

    def logout(self, token):
        with self.lock:
            self.sessions.pop(self.key(token or ""), None)


def main():
    print("Neues Passwort für das Server-Dashboard (mindestens 12 Zeichen, die Eingabe bleibt unsichtbar)")
    first = getpass.getpass("Passwort: ")
    if len(first) < MIN_LENGTH:
        sys.exit("Zu kurz. Es wurde nichts geändert.")
    if first != getpass.getpass("Wiederholen: "):
        sys.exit("Die Eingaben stimmen nicht überein. Es wurde nichts geändert.")
    save(first)
    print("PASSWORT-GESETZT")


if __name__ == "__main__":
    main()
