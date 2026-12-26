"""Schwachstellen-Meldungen des BSI (CERT-Bund, WID) und Abgleich mit der installierten Software.

Der Abgleich läuft über Produktnamen. Er ersetzt keinen Schwachstellen-Scan: Ob eine Meldung wirklich zutrifft,
hängt von Version und Konfiguration ab. Deshalb sagt der Status nur, was der Server sicher weiß.
"""
import email.utils
import json
import os
import re
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

FEED = "https://wid.cert-bund.de/content/public/securityAdvisory/rss"
CSAF = "https://wid.cert-bund.de/.well-known/csaf/white/{year}/wid-sec-w-{number}.json"
STATE = os.environ.get("SERVERDASH_WEB_STATE", "/var/lib/serverdash-web")
EVERY = 3 * 3600
KEEP_DAYS = 120
SEVERITIES = ["kritisch", "hoch", "mittel", "niedrig"]
ID = re.compile(r"WID-SEC-\d{4}-\d{4,6}")

# Muster im Produktteil der Meldung, Anzeigename, Pakete (* als Platzhalter), Teile von Image-Namen, Snaps
RULES = [(re.compile(pattern, re.I), *rest) for pattern, *rest in [
    (r"linux.?kernel", "Linux-Kernel", ["linux-image-*"], [], []),
    (r"apache http|apache httpd", "Apache HTTP Server", ["apache2"], ["httpd"], []),
    (r"openssl", "OpenSSL", ["openssl", "libssl3*"], [], []),
    (r"openssh", "OpenSSH", ["openssh-server"], [], []),
    (r"docker|moby", "Docker", ["docker.io", "docker-ce"], [], []),
    (r"containerd", "containerd", ["containerd", "containerd.io"], [], []),
    (r"\brunc\b", "runc", ["runc"], [], []),
    (r"node\.?js", "Node.js", ["nodejs"], [], []),
    (r"clamav", "ClamAV", ["clamav*"], [], []),
    (r"samba", "Samba", ["samba"], [], []),
    (r"systemd", "systemd", ["systemd"], [], []),
    (r"\bcups\b", "CUPS", ["cups"], [], ["cups"]),
    (r"glibc", "glibc", ["libc6"], [], []),
    (r"\bcurl\b", "cURL", ["curl"], [], []),
    (r"\bsudo\b", "sudo", ["sudo"], [], []),
    (r"\bphp\b", "PHP", ["php*-common"], [], []),
    (r"python", "Python", ["python3"], [], []),
    (r"\bperl\b", "Perl", ["perl"], [], []),
    (r"\bvim\b", "Vim", ["vim"], [], []),
    (r"\bgit\b", "Git", ["git"], [], []),
    (r"gnupg|\bgpg", "GnuPG", ["gnupg"], [], []),
    (r"\brsync\b", "rsync", ["rsync"], [], []),
    (r"\bxz\b", "XZ Utils", ["xz-utils"], [], []),
    (r"sqlite", "SQLite", ["libsqlite3-0"], [], []),
    (r"libxml2", "libxml2", ["libxml2"], [], []),
    (r"fail2ban", "Fail2ban", ["fail2ban"], [], []),
    (r"tailscale", "Tailscale", ["tailscale"], [], []),
    (r"cloudflared", "cloudflared", ["cloudflared"], [], []),
    (r"google chrome|chromium", "Chromium", [], [], ["chromium"]),
    (r"nextcloud", "Nextcloud", [], ["nextcloud"], []),
    (r"jellyfin", "Jellyfin", [], ["jellyfin"], []),
    (r"vaultwarden|bitwarden", "Vaultwarden", [], ["vaultwarden"], []),
    (r"\bn8n\b", "n8n", [], ["n8n"], []),
    (r"mariadb|mysql", "MariaDB", ["mariadb-server"], ["mariadb"], []),
    (r"\bredis\b", "Redis", ["redis-server"], ["redis"], []),
    (r"ffmpeg", "FFmpeg", ["ffmpeg"], ["jellyfin"], []),
]]


def parse_feed(xml):
    items = {}
    for node in ET.fromstring(xml).iter("item"):
        found = ID.search(node.findtext("link") or "")
        title = (node.findtext("title") or "").strip()
        m = re.match(r"^\[(NEU|UPDATE)\]\s*(?:\[([^\]]+)\]\s*)?(.*)$", title, re.S)
        kind, severity, text = m.groups() if m else ("NEU", None, title)
        severity = (severity or node.findtext("category") or "").strip().lower()
        try:
            date = email.utils.parsedate_to_datetime(node.findtext("pubDate") or "").isoformat()
        except (TypeError, ValueError):
            continue
        if found and text:
            items[found[0]] = {"title": text, "update": kind == "UPDATE", "date": date,
                               "severity": severity if severity in SEVERITIES else "unbekannt",
                               "text": (node.findtext("description") or "").strip()}
    return items


def fits(pattern, name):
    head, star, tail = pattern.partition("*")
    if not star:
        return name == pattern
    return len(name) > len(head + tail) and name.startswith(head) and name.endswith(tail)


# Zu allgemein, um allein ein Produkt zu bezeichnen: "Windows Server" ist nicht das Image vaultwarden/server
GENERIC = set("server client manager enterprise linux system file make time tools common base build app web api core cloud data "
              "database desktop agent proxy service services platform engine studio office windows hub ops node runner".split())


def names_in(product):
    """Mögliche Paket- und Image-Namen aus dem Produktteil: "Mozilla Firefox, GNU tar" -> firefox, mozilla-firefox, tar ..."""
    out = set()
    for part in re.split(r",|/|;| und | and ", re.sub(r"\(.*?\)", "", product.lower())):
        words = part.split()
        for some in (words, words[1:]):  # auch ohne vorangestellten Hersteller
            if some:
                out |= {"-".join(some), "".join(some)}
    return {n for n in out if len(n) > 2} - GENERIC


def find(title, inventory):
    """(Anzeigename, Pakete, Container, Snaps) zur Meldung: erst die festen Regeln, dann gleiche Paket- oder Image-Namen."""
    product = title.split(":", 1)[0]
    packages = inventory["packages"]
    for pattern, label, wanted, images, snaps in RULES:
        if pattern.search(product):
            names = {n for n in packages if any(fits(p, n) for p in wanted)}
            boxes = [c for c in inventory["containers"] if any("/" + i in "/" + c["image"] for i in images)]
            used = [s for s in inventory["snaps"] if s in snaps]
            if names or boxes or used:
                return label, names, boxes, used
    wanted = names_in(product)
    names = {n for n, (_, source) in packages.items() if n in wanted or source in wanted}
    boxes = [c for c in inventory["containers"] if re.split(r"[:@]", c["image"].rpartition("/")[2])[0] in wanted]
    used = [s for s in inventory["snaps"] if s in wanted]
    return (product.strip(), names, boxes, used) if names or boxes or used else None


def match(title, inventory):
    """Welche installierte Software die Meldung nennt und womit sie sich aktualisieren lässt; None, wenn keine."""
    found = find(title, inventory)
    if not found:
        return None
    label, names, boxes, snaps = found
    packages, upgrades = inventory["packages"], inventory["upgrades"]
    kernel = label == "Linux-Kernel"
    if kernel:
        version, pending = inventory["kernel"], [n for n in upgrades if n.startswith("linux-image")]
    else:
        # Bibliotheken aus derselben Quelle gehören dazu, z. B. libssl3 zu openssl
        sources = {packages[n][1] for n in names}
        version = packages[min(names, key=len)][0] if names else ""
        pending = [n for n in upgrades if n in packages and packages[n][1] in sources]
    fixes = [{"kind": "apt", "names": sorted(pending)}] if pending else []
    fixes += [{"kind": "container", "names": [c["name"]]} for c in boxes if c["newer"] and c["fixable"]]
    fixes += [{"kind": "snap", "names": [s]} for s in snaps if s in inventory["snap_updates"]]
    if fixes:
        status = "update"
    elif kernel and inventory["reboot"]:
        status = "neustart"
    elif any(c["newer"] is not False for c in boxes):
        status = "pruefen"
    else:
        status = "aktuell"
    return {"product": label, "version": version, "containers": boxes, "snaps": snaps, "fixes": fixes, "status": status}


def fetch(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "server-dashboard"})
    with urllib.request.urlopen(req, timeout=20) as res:
        body = res.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Antwort zu groß")
    return body


def parse_cves(raw):
    return sorted({v["cve"] for v in json.loads(raw).get("vulnerabilities", []) if v.get("cve")})


class Advisories(threading.Thread):
    def __init__(self, get_inventory):
        super().__init__(daemon=True)
        self.get_inventory = get_inventory
        self.path = os.path.join(STATE, "bsi.json")
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.error = ""
        self.busy = False
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {"fetched": None, "items": {}}

    def run(self):
        while True:
            self.busy = True
            self.wake.clear()
            try:
                self.refresh()
                self.error = ""
            except Exception as e:  # Ein Abruf darf scheitern, der nächste Lauf versucht es erneut
                self.error = f"Abruf beim BSI fehlgeschlagen: {e}"
                print(self.error, file=sys.stderr, flush=True)
            self.busy = False
            self.wake.wait(600 if self.error else EVERY)

    def refresh(self):
        fresh = parse_feed(fetch(FEED, 8 << 20))
        if not fresh:
            raise ValueError("Der Feed enthält keine Meldungen.")
        with self.lock:
            items = dict(self.data["items"])
        for key, item in fresh.items():
            old = items.get(key, {})
            if old.get("date") == item["date"] and "cves" in old:
                item["cves"] = old["cves"]
            items[key] = item
        limit = time.strftime("%Y-%m-%d", time.gmtime(time.time() - KEEP_DAYS * 86400))
        newest = sorted(items.items(), key=lambda kv: kv[1]["date"], reverse=True)[:4000]
        items = {k: v for k, v in newest if v["date"][:10] >= limit}
        inventory = self.get_inventory()
        for key in [k for k, v in items.items() if "cves" not in v and match(v["title"], inventory)][:40]:
            try:
                items[key]["cves"] = parse_cves(fetch(CSAF.format(year=key[8:12], number=key[8:]), 30 << 20))
            except (OSError, ValueError) as e:
                print(f"CVE-Liste zu {key} fehlt: {e}", file=sys.stderr, flush=True)
        data = {"fetched": time.time(), "items": items}
        with open(self.path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(self.path + ".tmp", self.path)
        with self.lock:
            self.data = data

    def report(self):
        inventory = self.get_inventory()
        with self.lock:
            data = self.data
        hits, others = [], []
        for key, item in sorted(data["items"].items(), key=lambda kv: kv[1]["date"], reverse=True):
            cves = item.get("cves", [])
            entry = {**item, "id": key, "count": len(cves), "cves": cves[:60],
                     "url": "https://wid.cert-bund.de/portal/wid/securityadvisory?name=" + key}
            found = match(item["title"], inventory)
            if found:
                hits.append({**entry, "match": found})
            elif len(others) < 400:
                others.append(entry)
        rank = {"update": 0, "neustart": 1, "pruefen": 2, "aktuell": 3}
        severity = {s: i for i, s in enumerate(SEVERITIES)}
        hits.sort(key=lambda h: (rank[h["match"]["status"]], severity.get(h["severity"], 9)))
        updates = [{"name": n, "from": inventory["packages"].get(n, [""])[0], **u} for n, u in inventory["upgrades"].items()]
        return {"fetched": data["fetched"], "error": self.error, "busy": self.busy, "total": len(data["items"]),
                "hits": hits, "others": others, "updates": sorted(updates, key=lambda u: (not u["security"], u["name"])),
                "reboot": inventory["reboot"], "broken_sources": inventory["broken_sources"], "listeners": inventory["listeners"]}
