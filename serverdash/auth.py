"""Passwort, Sitzungen und Sperre nach Fehlversuchen.

Ändern: im Dashboard über "Passwort ändern" oder auf dem Server mit serverdash-passwort.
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

AUTH_FILE = os.environ.get("SERVERDASH_AUTH", "/var/lib/serverdash-web/auth.json")
MIN_LENGTH, MAX_LENGTH = 12, 1024
SESSION_IDLE = 60 * 60
SESSION_MAX = 12 * 3600
TRIES = 5
LOCK_SECONDS = 15 * 60
_hashing = threading.Semaphore(1)  # scrypt braucht 32 MB; nacheinander, der Server hat wenig RAM


def digest(password, salt):
    with _hashing:
        return hashlib.scrypt(password.encode(), salt=salt, n=1 << 15, r=8, p=1, maxmem=64 << 20)


def load():
    """(Salz, Hash, ist noch das Initialpasswort); None, wenn keines gesetzt ist."""
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return bytes.fromhex(data["salt"]), bytes.fromhex(data["hash"]), data.get("initial", False)
    except (OSError, ValueError, KeyError):
        return None


def save(password, initial=False):
    salt = secrets.token_bytes(16)
    data = json.dumps({"salt": salt.hex(), "hash": digest(password, salt).hex(), "initial": initial})
    tmp = AUTH_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, AUTH_FILE)


def create_initial():
    """Zufälliges Initialpasswort, nur wenn noch keines gesetzt ist. Ohne leicht verwechselbare Zeichen."""
    if load():
        return None
    password = "-".join("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(5)) for _ in range(4))
    save(password, initial=True)
    return password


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

    def verify(self, password, ip):
        """Der gespeicherte Hash, wenn das Passwort stimmt, sonst None. Zählt Fehlversuche."""
        stored = load()
        if not stored or not isinstance(password, str) or len(password) > MAX_LENGTH:
            return None
        with self.lock:  # vor dem Prüfen zählen, damit parallele Versuche die Sperre nicht umgehen
            if len(self.fails) > 10000:
                self.fails.clear()
            self.fails[ip] = (self.fails.get(ip, (0, 0))[0] + 1, self.clock())
            if self.fails[ip][0] > TRIES:
                return None
        if not hmac.compare_digest(digest(password, stored[0]), stored[1]):
            return None
        with self.lock:
            self.fails.pop(ip, None)
        return stored[1]

    def login(self, password, ip):
        """Token bei Erfolg, sonst None."""
        stored = self.verify(password, ip)
        if not stored:
            return None
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.lock:
            self.sessions = {k: s for k, s in self.sessions.items() if self.valid(s, now)}
            self.sessions[self.key(token)] = [now, now, stored]
        return token

    def change(self, current, new, ip):
        """Neues Passwort setzen. Beendet alle Sitzungen und liefert das Token einer neuen; None, wenn das alte nicht stimmt."""
        if not self.verify(current, ip):
            return None
        save(new)
        return self.login(new, ip)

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


def problem(new, current=None):
    """Warum sich das neue Passwort nicht eignet; leer, wenn es passt."""
    if not isinstance(new, str) or len(new) < MIN_LENGTH:
        return f"Das neue Passwort braucht mindestens {MIN_LENGTH} Zeichen."
    if len(new) > MAX_LENGTH:
        return "Das neue Passwort ist zu lang."
    return "Das neue Passwort ist dasselbe wie das bisherige." if new == current else ""


def main():
    if sys.argv[1:] == ["--initial"]:
        password = create_initial()
        if password:
            print(password)
        return
    print("Neues Passwort für das Server-Dashboard (mindestens 12 Zeichen, die Eingabe bleibt unsichtbar)")
    first = getpass.getpass("Passwort: ")
    if problem(first):
        sys.exit(problem(first) + " Es wurde nichts geändert.")
    if first != getpass.getpass("Wiederholen: "):
        sys.exit("Die Eingaben stimmen nicht überein. Es wurde nichts geändert.")
    save(first)
    print("PASSWORT-GESETZT")


if __name__ == "__main__":
    main()
