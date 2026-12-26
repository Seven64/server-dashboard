"""Agent: läuft als root ohne Netzwerkzugriff und beantwortet eine feste Liste von Anfragen
über einen Unix-Socket. Es gibt bewusst keine Operation, die etwas löscht. Ändern kann er nur zweierlei: Container und
Dienste starten, stoppen, neu starten, und ein geprüftes Update beim Dienst serverdash-update anfordern."""
import collections
import datetime
import glob
import http.client
import json
import os
import re
import secrets
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

STATE = os.environ.get("SERVERDASH_STATE", "/var/lib/serverdash")
SOCKET = os.environ.get("SERVERDASH_SOCKET", "/run/serverdash/agent.sock")
CGROUP = "/sys/fs/cgroup"
SCAN_FILE = os.path.join(STATE, "scan.json")
SCAN_EVERY = 6 * 3600
CHECK_EVERY = 6 * 3600
UPDATE_UNIT = "serverdash-update.service"
SAMPLE_EVERY = 10
KEEP_DAYS = 7
RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400}
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent"}

# Diese Dienste lassen sich nicht stoppen: Ohne sie ist der Server oder das Dashboard nicht mehr erreichbar.
PROTECTED = re.compile(
    r"^(ssh|sshd|dbus|dbus-broker|polkit|tailscaled|docker|containerd|serverdash-.*|systemd-.*|user@.*|user-runtime-dir@.*"
    r"|.*getty.*|emergency|rescue|initrd-.*|cloud-.*|networkd-dispatcher|netplan-.*)\.service$")
STARTABLE = {"enabled", "enabled-runtime", "disabled", "linked", "generated", "transient"}
UNIT_NAME = re.compile(r"^[A-Za-z0-9:_.\\@-]{1,200}\.service$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|[\x00-\x08\x0b-\x1f\x7f]")


class AgentError(Exception):
    pass


def read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return default


def run(args, timeout=30, check=True):
    try:
        p = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, env=ENV,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise AgentError("Zeitüberschreitung bei " + args[0])
    if check and p.returncode:
        raise AgentError((p.stderr or p.stdout).strip()[:500] or f"{args[0]} endete mit {p.returncode}")
    return p.stdout


# ---------- Docker ----------
class DockerConnection(http.client.HTTPConnection):
    def __init__(self, timeout):
        super().__init__("docker", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def docker(method, path, timeout=20):
    conn = DockerConnection(timeout)
    try:
        conn.request(method, path)
        res = conn.getresponse()
        body = res.read()
    except (OSError, http.client.HTTPException) as e:
        raise AgentError(f"Docker antwortet nicht: {e}")
    finally:
        conn.close()
    if res.status >= 400:
        try:
            message = json.loads(body)["message"]
        except (ValueError, KeyError):
            message = f"HTTP {res.status}"
        raise AgentError("Docker: " + message)
    return body


_containers = {"at": None, "list": []}
_containers_lock = threading.Lock()


def docker_containers(max_age=5):
    with _containers_lock:
        if _containers["at"] is None or time.monotonic() - _containers["at"] > max_age:
            _containers["list"] = json.loads(docker("GET", "/containers/json?all=1"))
            _containers["at"] = time.monotonic()
        return _containers["list"]


def container_name(c):
    return (c.get("Names") or ["/" + c["Id"][:12]])[0].lstrip("/")


def own_container(c):
    """Homepage trägt die Oberfläche: Wer sie hier stoppt, kann sie hier nicht wieder starten."""
    return (c.get("Labels") or {}).get("com.docker.compose.project") == "serverdash"


def find_container(cid):
    for c in docker_containers(0):
        if c["Id"] == cid:
            return c
    raise AgentError("Diesen Container gibt es nicht mehr.")


def demux(body):
    """Docker-Logs ohne TTY: Rahmen aus 8 Byte Kopf (Strom, Länge) und Nutzdaten."""
    out, pos = [], 0
    while pos + 8 <= len(body):
        size = struct.unpack(">I", body[pos + 4:pos + 8])[0]
        out.append(body[pos + 8:pos + 8 + size])
        pos += 8 + size
    return b"".join(out)


# ---------- Messung ----------
def meminfo():
    return {k: int(v.split()[0]) * 1024 for k, v in
            (line.split(":", 1) for line in read("/proc/meminfo").splitlines() if ":" in line)}


def filesystems():
    """Echte Laufwerke, je Gerät einmal; Bind-Mounts desselben Geräts zählen nicht doppelt."""
    found = {}
    for line in read("/proc/self/mountinfo").splitlines():
        left, _, right = line.partition(" - ")
        dev, root, mount = left.split()[2:5]
        fstype, source = right.split()[:2]
        if root != "/" or fstype not in ("ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "zfs", "nfs", "nfs4", "cifs"):
            continue
        mount = mount.replace("\\040", " ")
        if dev not in found or len(mount) < len(found[dev]["mount"]):
            found[dev] = {"mount": mount, "source": source, "type": fstype}
    out = []
    for fs in found.values():
        try:
            v = os.statvfs(fs["mount"])
        except OSError:
            continue
        minor = fs["mount"].startswith("/boot")
        label = "Systemplatte" if fs["mount"] == "/" else "Startpartition" if minor else "Zusatzspeicher"
        out.append({**fs, "size": v.f_blocks * v.f_frsize, "used": (v.f_blocks - v.f_bfree) * v.f_frsize,
                    "free": v.f_bavail * v.f_frsize, "label": label, "minor": minor})
    return sorted(out, key=lambda f: (f["minor"], f["mount"] != "/", f["mount"]))


def unmounted_disks():
    """Datenträger ohne Partition und Einbindung, z. B. ein frisch gebuchtes IONOS-Paket."""
    try:
        disks = json.loads(run(["lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,MOUNTPOINTS"], 10))["blockdevices"]
    except (AgentError, ValueError, KeyError):
        return []
    return [{"name": d["name"], "size": int(d["size"])} for d in disks
            if d["type"] == "disk" and not d.get("children") and not any(d.get("mountpoints") or [])]


def cgroups():
    """Schlüssel -> Cgroup-Pfad. c: Container, s: Dienst, u: Sitzungen."""
    out = {}
    base = CGROUP + "/system.slice"
    running = {os.path.basename(p)[7:-6] for p in glob.glob(base + "/docker-*.scope")}
    names = {}
    for max_age in (30, 0):  # neu gestartete Container fehlen noch in der gemerkten Liste
        try:
            names = {c["Id"]: container_name(c) for c in docker_containers(max_age)}
        except AgentError:
            break
        if running <= names.keys():
            break
    for path in glob.glob(base + "/*.scope") + glob.glob(base + "/*.service") + glob.glob(base + "/*.slice/*.service"):
        unit = os.path.basename(path)
        if unit.startswith("docker-") and unit.endswith(".scope"):
            cid = unit[7:-6]
            out["c:" + names.get(cid, cid[:12])] = path
        elif unit.endswith(".service"):
            out["s:" + unit] = path
    if os.path.isdir(CGROUP + "/user.slice"):
        out["u:Sitzungen"] = CGROUP + "/user.slice"
    return out


def cg_cpu(path):
    m = re.search(r"usage_usec (\d+)", read(path + "/cpu.stat"))
    return int(m[1]) if m else None


def cg_mem(path):
    """Arbeitsspeicher ohne Datei- und Verzeichniscache, den der Kernel jederzeit freigeben kann."""
    current = read(path + "/memory.current").strip()
    if not current:
        return None
    cache = sum(int(v) for v in re.findall(r"^(?:inactive_file|active_file|slab_reclaimable) (\d+)", read(path + "/memory.stat"), re.M))
    return max(0, int(current) - cache)


def cpu_ticks():
    v = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
    return sum(v), v[3] + v[4]


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.recent = collections.deque(maxlen=3600 // SAMPLE_EVERY)
        self.lock = threading.Lock()
        self.prev = None
        self.query("CREATE TABLE IF NOT EXISTS sample (ts INTEGER PRIMARY KEY, data TEXT NOT NULL)")

    def query(self, sql, args=()):
        db = sqlite3.connect(os.path.join(STATE, "history.db"), timeout=10)
        try:
            with db:
                return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def measure(self):
        now, ncpu = time.monotonic(), os.cpu_count() or 1
        groups = cgroups()
        cpu = {k: cg_cpu(p) for k, p in groups.items()}
        ticks = cpu_ticks()
        prev, self.prev = self.prev, (now, cpu, ticks)
        if not prev:
            return None
        info = meminfo()
        used = info["MemTotal"] - info["MemAvailable"]
        mem = {k: v for k, v in ((k, cg_mem(p)) for k, p in groups.items()) if v}
        mem["x:System"] = max(0, used - sum(mem.values()))
        span = (now - prev[0]) * 1e6 * ncpu
        shares = {k: max(0.0, (v - prev[1][k]) / span * 100)
                  for k, v in cpu.items() if v is not None and prev[1].get(k) is not None}
        total, idle = ticks[0] - prev[2][0], ticks[1] - prev[2][1]
        host = 100 * (1 - idle / total) if total > 0 else 0.0
        shares["x:System"] = max(0.0, host - sum(shares.values()))
        return {"t": int(time.time()), "c": {k: round(v, 3) for k, v in shares.items()}, "m": mem,
                "d": {f["mount"]: f["used"] for f in filesystems() if not f["minor"]},
                "h": {"cpu": round(host, 2), "mem": used, "mem_total": info["MemTotal"],
                      "swap": info["SwapTotal"] - info["SwapFree"], "swap_total": info["SwapTotal"], "ncpu": ncpu}}

    def run(self):
        minute = []
        while True:
            try:
                sample = self.measure()
                if sample:
                    with self.lock:
                        self.recent.append(sample)
                    minute.append(sample)
                    if len(minute) >= 60 // SAMPLE_EVERY:
                        self.store(merge(minute))
                        minute = []
            except Exception as e:  # Ein Messfehler darf die Reihe nicht beenden
                print(f"Messung fehlgeschlagen: {e!r}", file=sys.stderr, flush=True)
            time.sleep(SAMPLE_EVERY if self.recent else 2)

    def store(self, sample):
        self.query("INSERT OR REPLACE INTO sample VALUES (?, ?)", (sample["t"], json.dumps(sample, separators=(",", ":"))))
        self.query("DELETE FROM sample WHERE ts < ?", (sample["t"] - KEEP_DAYS * 86400,))

    def latest(self):
        with self.lock:
            return self.recent[-1] if self.recent else None

    def history(self, span):
        since = int(time.time()) - span
        with self.lock:
            fine = [s for s in self.recent if s["t"] >= since] if span <= 3600 else []
        until = fine[0]["t"] if fine else 1 << 60
        rows = [json.loads(r[0]) for r in
                self.query("SELECT data FROM sample WHERE ts >= ? AND ts < ? ORDER BY ts", (since, until))] + fine
        step = max(1, span // 240)
        buckets = collections.OrderedDict()
        for r in rows:
            buckets.setdefault(r["t"] // step, []).append(r)
        return [merge(b) for b in buckets.values()]


def merge(samples):
    """Mittelwert mehrerer Messungen; fehlende Einträge zählen als 0."""
    n = len(samples)
    out = {"t": samples[-1]["t"], "h": dict(samples[-1]["h"])}
    for part in ("c", "m", "d"):
        total = collections.defaultdict(float)
        for s in samples:
            for k, v in s[part].items():
                total[k] += v
        out[part] = {k: round(v / n, 3) if part == "c" else int(v / n) for k, v in total.items()}
    for k in ("cpu", "mem", "swap"):
        out["h"][k] = round(sum(s["h"][k] for s in samples) / n, 2)
    return out


# ---------- Belegung ----------
class Scanner(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.wake = threading.Event()
        self.running = False
        self.error = ""
        self.data = None
        self.lock = threading.Lock()
        self.load()

    def load(self):
        try:
            with open(SCAN_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        with self.lock:
            self.data = data

    def run(self):
        while True:
            age = time.time() - self.data["finished"] if self.data else SCAN_EVERY
            self.wake.wait(max(0, SCAN_EVERY - age))
            self.running = True
            self.wake.clear()
            try:
                roots = [f["mount"] for f in filesystems() if not f["minor"]]
                p = subprocess.run(["nice", "-n", "19", "ionice", "-c", "3", sys.executable, "-m", "serverdash.scan",
                                    SCAN_FILE, *roots], capture_output=True, text=True, timeout=3600,
                                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                self.error = p.stderr.strip()[-300:] or "Scan abgebrochen" if p.returncode else ""
                self.load()
            except (subprocess.SubprocessError, OSError) as e:
                self.error = str(e)
            self.running = False
            if self.error:
                print("Belegungs-Scan fehlgeschlagen: " + self.error, file=sys.stderr, flush=True)
                self.wake.wait(600)

    def status(self):
        with self.lock:
            return {"running": self.running, "error": self.error, "finished": self.data and self.data["finished"]}


def cut(node, depth, floor):
    """Teilbaum bis zur Tiefe; ein gekürzter Ordner trägt 1 statt seiner Kinder."""
    kids = node[4]
    if kids is None:
        return node
    if kids and (depth <= 0 or node[1] < floor):
        return node[:4] + [1]
    return node[:4] + [[cut(k, depth - 1, floor) for k in kids]]


# ---------- Dienste ----------
def services():
    units = {}
    for f in json.loads(run(["systemctl", "list-unit-files", "--type=service", "--output=json"])):
        if not f["unit_file"].endswith("@.service"):
            units[f["unit_file"]] = {"name": f["unit_file"], "file": f["state"], "active": "inactive", "sub": "dead", "text": ""}
    for u in json.loads(run(["systemctl", "list-units", "--type=service", "--all", "--output=json"])):
        if u["load"] != "loaded":
            continue
        entry = units.setdefault(u["unit"], {"name": u["unit"], "file": "transient" if "@" not in u["unit"] else "enabled"})
        entry.update(active=u["active"], sub=u["sub"], text=u["description"])
    sample = SAMPLER.latest() or {"c": {}, "m": {}}
    out = []
    for name, u in units.items():
        if u["file"] in ("alias", "masked", "masked-runtime", "indirect"):
            continue
        protected = bool(PROTECTED.match(name))
        out.append({**u, "protected": protected, "startable": not protected and u["file"] in STARTABLE,
                    "cpu": sample["c"].get("s:" + name), "mem": sample["m"].get("s:" + name)})
    order = {"failed": 0, "active": 1, "activating": 1}
    return sorted(out, key=lambda u: (order.get(u["active"], 2), u["name"]))


def find_service(name):
    if not isinstance(name, str) or not UNIT_NAME.match(name):
        raise AgentError("Ungültiger Dienstname.")
    for u in services():
        if u["name"] == name:
            return u
    raise AgentError("Diesen Dienst gibt es nicht.")


def processes(path):
    pids = []
    for base, _, files in os.walk(path):
        if "cgroup.procs" in files:
            pids += [int(p) for p in read(base + "/cgroup.procs").split()]
    out = []
    for pid in pids:
        status = read(f"/proc/{pid}/status")
        rss = re.search(r"^RssAnon:\s+(\d+)", status, re.M)
        swap = re.search(r"^VmSwap:\s+(\d+)", status, re.M)
        name = re.search(r"^Name:\s+(.+)", status, re.M)
        if not rss or not name:
            continue
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = ""
        # Nur Programmname und Ordner: Kommandozeilen können Zugangsdaten enthalten
        out.append({"pid": pid, "name": name[1], "cwd": "" if cwd == "/" else cwd, "mem": int(rss[1]) * 1024,
                    "swap": int(swap[1]) * 1024 if swap else 0})
    return sorted(out, key=lambda p: -p["mem"])[:60]


# ---------- Sicherheit ----------
_inventory = {"at": 0, "data": None}
_inventory_lock = threading.Lock()


def parse_upgrades(text):
    """Zeilen von apt list --upgradable: paket/quelle,quelle version arch [upgradable from: alt]"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([^/\s]+)/(\S+) (\S+) ", line)
        if m:
            out[m[1]] = {"to": m[3], "security": "-security" in m[2]}
    return out


def listeners():
    found = {}
    for line in run(["ss", "-tlnpH"], 10, check=False).splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        host, _, port = parts[3].rpartition(":")
        if host.strip("[]").split("%")[0] in ("0.0.0.0", "::", "*"):
            m = re.search(r'\(\("([^"]+)"', line)
            found.setdefault(int(port), m[1] if m else "")
    names = {}
    try:
        for c in docker_containers(30):
            for p in c.get("Ports") or []:
                if p.get("PublicPort"):
                    names[p["PublicPort"]] = container_name(c)
    except AgentError:
        pass
    return [{"port": p, "process": names.get(p) or n} for p, n in sorted(found.items())]


def apache_lines(path, root="/etc/apache2", depth=0):
    """Alle wirksamen Zeilen der Apache-Konfiguration, Include-Dateien eingeschlossen."""
    for line in re.sub(r"\\\n", " ", read(path)).splitlines():
        line = line.strip()
        m = re.match(r"Include(?:Optional)?\s+(.+)", line, re.I)
        if m and depth < 8:
            pattern = os.path.join(root, m[1].strip().strip('"'))
            for name in sorted(glob.glob(os.path.join(pattern, "**") if os.path.isdir(pattern) else pattern, recursive=True)):
                if os.path.isfile(name):
                    yield from apache_lines(name, root, depth + 1)
        elif line and line[0] != "#":
            yield line


def parse_apache(lines):
    """(VirtualHosts, Ports). apache2ctl -S wüsste das auch, braucht aber Netzwerkrechte, die der Agent nicht hat."""
    vhosts, ports, v = [], set(), None
    for line in lines:
        words = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', line)]
        key, args = words[0].lower(), words[1:]
        if key == "listen" and args:
            ports.add(int(args[0].rpartition(":")[2]))
        elif key == "<virtualhost" and args:
            port = args[0].rstrip(">").rpartition(":")[2]
            v = {"names": [], "port": int(port) if port.isdigit() else 80, "target": ""}
        elif key == "</virtualhost>" and v:
            if v["names"]:
                vhosts.append(v)
            v = None
        elif v and key in ("servername", "serveralias"):
            v["names"] += [re.sub(r"^\w+://|:\d+$", "", a).lower() for a in args]
        elif v and key == "documentroot" and args:
            v["target"] = v["target"] or args[0]
        elif v and key == "proxypass" and args[:1] == ["/"] and len(args) > 1:
            v["target"] = args[1]
        elif v and key in ("redirect", "redirectpermanent", "redirecttemp") and args[-2:-1] == ["/"]:
            v["target"] = "Weiterleitung zu " + args[-1]
    return vhosts, sorted(ports)


def parse_boots(text):
    """Aus last -x: seit wann die Aufzeichnung reicht, Zahl der Starts und wie viele davon ohne vorheriges Herunterfahren."""
    events = sorted((datetime.datetime.fromisoformat(m[2]).timestamp(), m[1]) for m in
                    re.finditer(r"^(reboot|shutdown)\s.*?(\d{4}-\d\d-\d\dT[\d:]+[+-]\d\d:\d\d)", text, re.M))
    boots = [i for i, e in enumerate(events) if e[1] == "reboot"]
    return {"since": events[boots[0]][0], "starts": len(boots), "hard": sum(events[i - 1][1] == "reboot" for i in boots if i)} if boots else None


def op_sites(_):
    """Was der Webdienst zum Überwachen der Webseiten wissen muss."""
    vhosts, ports = parse_apache(apache_lines("/etc/apache2/apache2.conf"))
    tunnels = re.findall(r'\s(127\.0\.0\.1:\d+)\s.*\("cloudflared"', run(["ss", "-tlnpH"], 10, check=False))
    boot = time.time() - float(read("/proc/uptime", "0").split()[0])
    try:
        server = parse_boots(run(["last", "-x", "--time-format", "iso", "reboot", "shutdown"], 10, check=False))
    except (AgentError, OSError):
        server = None  # Debian 13 hat last nicht mehr dabei
    return {"vhosts": vhosts, "ports": ports, "tunnels": sorted(set(tunnels)), "boot": boot,
            "addresses": run(["hostname", "-I"], 10, check=False).split(),
            "server": {**(server or {"since": boot, "starts": 1, "hard": 0}), "boot": boot}}


def newer_image(c):
    """True: In der Registry liegt ein neueres Image. False: aktuell. None: nicht feststellbar, z. B. selbst gebaut."""
    try:
        local = json.loads(docker("GET", f"/images/{c['ImageID']}/json")).get("RepoDigests") or []
        if not local or "@" in c["Image"]:
            return None
        remote = json.loads(docker("GET", f"/distribution/{urllib.parse.quote(c['Image'], safe='/:')}/json", 30))
        return not any(d.endswith("@" + remote["Descriptor"]["digest"]) for d in local)
    except (AgentError, ValueError, KeyError):
        return None


def parse_snaps(text):
    """snap refresh --list: Name Version Rev ..."""
    return {p[0]: p[1] for p in (line.split() for line in text.splitlines()[1:]) if len(p) >= 3}


class Checker(threading.Thread):
    """Fragt regelmäßig nach neueren Images und Snaps. Die Netzwerkzugriffe machen Docker und snapd, nicht der Agent."""

    def __init__(self):
        super().__init__(daemon=True)
        self.wake = threading.Event()
        self.images = {}  # (Image, ImageID) -> newer_image()
        self.snaps = {}
        self.lists_at = 0

    def run(self):
        while True:
            self.wake.clear()
            try:
                self.check()
            except Exception as e:  # Der nächste Lauf versucht es erneut
                print(f"Update-Prüfung fehlgeschlagen: {e!r}", file=sys.stderr, flush=True)
            self.wake.wait(CHECK_EVERY)

    def check(self):
        try:
            self.images = {(c["Image"], c["ImageID"]): newer_image(c) for c in docker_containers(0)}
        except AgentError:
            self.images = {}
        if time.time() - self.lists_at > CHECK_EVERY - 60:
            self.lists_at = time.time()
            try:
                order_update("check", "apt", [])  # Paketlisten auffrischen; danach meldet sich after_update()
            except AgentError as e:
                print(f"Paketlisten nicht aufgefrischt: {e}", file=sys.stderr, flush=True)
        self.snaps = parse_snaps(run(["snap", "refresh", "--list"], 60, check=False)) if os.path.isdir("/snap") else {}
        forget_inventory()


def forget_inventory():
    with _inventory_lock:
        _inventory["data"] = None


def inventory():
    with _inventory_lock:
        if _inventory["data"] and time.monotonic() - _inventory["at"] < 1800:
            return _inventory["data"]
        packages = {}
        for line in run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${source:Package}\t${db:Status-Abbrev}\n"]).splitlines():
            name, version, source, state = line.split("\t")
            if state.startswith("ii"):
                packages[name] = [version, source]
        try:
            containers = [{"name": container_name(c), "image": c["Image"], "newer": CHECKER.images.get((c["Image"], c["ImageID"])),
                           "fixable": "com.docker.compose.project.config_files" in (c.get("Labels") or {}) and not own_container(c)}
                          for c in docker_containers(0)]
        except AgentError:
            containers = []
        _inventory["data"] = {
            "packages": packages, "upgrades": parse_upgrades(run(["apt", "list", "--upgradable"], 60, check=False)),
            "containers": containers, "kernel": os.uname().release, "reboot": os.path.exists("/run/reboot-required"),
            "snaps": sorted(d for d in os.listdir("/snap") if os.path.isdir(f"/snap/{d}/current")) if os.path.isdir("/snap") else [],
            "snap_updates": CHECKER.snaps,
            "broken_sources": json.loads(read(os.path.join(STATE, "sources.json"), "[]")),
            "node": run(["node", "--version"], 10, check=False).strip() if os.path.exists("/usr/bin/node") else "",
        }
        _inventory["at"] = time.monotonic()
        return _inventory["data"]


# ---------- Operationen ----------
def op_overview(_):
    release = dict(line.split("=", 1) for line in read("/etc/os-release").splitlines() if "=" in line)
    out = {"host": socket.gethostname(), "os": release.get("PRETTY_NAME", "").strip('"'), "kernel": os.uname().release,
           "uptime": float(read("/proc/uptime", "0").split()[0]), "load": os.getloadavg(), "ncpu": os.cpu_count(),
           "disks": filesystems(), "unmounted": unmounted_disks(), "scan": SCANNER.status(), "sample": SAMPLER.latest()}
    out["failed"] = [u["unit"] for u in json.loads(
        run(["systemctl", "list-units", "--type=service", "--state=failed", "--output=json"]))]
    try:
        cs = docker_containers()
        out["containers"] = {"total": len(cs), "running": sum(c["State"] == "running" for c in cs),
                             "unhealthy": [container_name(c) for c in cs if "(unhealthy)" in c["Status"]],
                             "stopped": [container_name(c) for c in cs if c["State"] != "running"]}
    except AgentError as e:
        out["containers"] = {"total": 0, "running": 0, "unhealthy": [], "stopped": [], "error": str(e)}
    return out


def op_history(req):
    if req.get("range") not in RANGES:
        raise AgentError("Unbekannter Zeitraum.")
    part = {"cpu": "c", "mem": "m", "disk": "d"}.get(req.get("metric"))
    if not part:
        raise AgentError("Unbekannte Messgröße.")
    rows = SAMPLER.history(RANGES[req["range"]])
    keys = sorted({k for r in rows for k in r[part]})
    return {"t": [r["t"] for r in rows], "series": {k: [r[part].get(k, 0) for r in rows] for k in keys},
            "mem_total": rows[-1]["h"]["mem_total"] if rows else None}


def op_processes(req):
    path = cgroups().get(req.get("key"))
    if not path:
        raise AgentError("Läuft gerade nicht.")
    return {"processes": processes(path)}


def op_containers(_):
    sample = SAMPLER.latest() or {"c": {}, "m": {}}
    out = []
    for c in docker_containers(0):
        name = container_name(c)
        ports = sorted({f"{p.get('IP', '')}:{p['PublicPort']}→{p['PrivatePort']}" for p in c.get("Ports") or []
                        if p.get("PublicPort") and p.get("IP") != "::"})
        out.append({"id": c["Id"], "name": name, "image": c["Image"], "state": c["State"], "status": c["Status"], "ports": ports,
                    "protected": own_container(c),
                    "cpu": sample["c"].get("c:" + name), "mem": sample["m"].get("c:" + name)})
    return {"containers": sorted(out, key=lambda c: (c["state"] == "running", c["name"]))}


def op_container_action(req):
    action = req.get("action")
    if action not in ("start", "stop", "restart"):
        raise AgentError("Unbekannte Aktion.")
    c = find_container(req.get("id"))
    if action == "stop" and own_container(c):
        raise AgentError("Dieser Container zeigt das Dashboard an und lässt sich hier nur neu starten.")
    docker("POST", f"/containers/{c['Id']}/{action}" + ("" if action == "start" else "?t=20"), timeout=60)
    return {"name": container_name(c)}


def lines_of(req):
    n = req.get("lines", 200)
    if not isinstance(n, int) or not 1 <= n <= 2000:
        raise AgentError("Ungültige Zeilenzahl.")
    return n


def op_container_logs(req):
    c = find_container(req.get("id"))
    info = json.loads(docker("GET", f"/containers/{c['Id']}/json"))
    query = urllib.parse.urlencode({"stdout": 1, "stderr": 1, "timestamps": 1, "tail": lines_of(req)})
    body = docker("GET", f"/containers/{c['Id']}/logs?{query}")
    text = (body if info["Config"]["Tty"] else demux(body)).decode("utf-8", "replace")
    return {"text": ANSI.sub("", text)[-2_000_000:]}


def op_services(_):
    return {"services": services()}


def op_service_action(req):
    action, unit = req.get("action"), find_service(req.get("name"))
    if action not in ("start", "stop", "restart"):
        raise AgentError("Unbekannte Aktion.")
    if unit["protected"]:
        raise AgentError("Dieser Dienst ist geschützt, sonst sperrst du dich selbst aus.")
    if not unit["startable"]:
        raise AgentError("Dieser Dienst wird vom System gesteuert und lässt sich hier nicht schalten.")
    run(["systemctl", "--no-ask-password", action, "--", unit["name"]], 100)
    return {"name": unit["name"]}


def op_service_logs(req):
    unit = find_service(req.get("name"))
    text = run(["journalctl", "--no-pager", "-o", "short-iso", "-n", str(lines_of(req)), "-u", unit["name"]], 30)
    return {"text": ANSI.sub("", text)[-2_000_000:]}


def op_tree(req):
    status = SCANNER.status()
    with SCANNER.lock:
        data = SCANNER.data
    if not data:
        return {"scan": status, "roots": []}
    out = {"scan": status, "roots": [{"root": r["root"], "size": r["tree"][1], "used": r["used"], "cats": r["cats"]}
                                     for r in data["roots"]]}
    chosen = next((r for r in data["roots"] if r["root"] == req.get("root")), None)
    if chosen:
        node = chosen["tree"]
        for part in req.get("path") or []:
            node = next((k for k in node[4] if k[0] == part and k[4] is not None), None)
            if not node:
                raise AgentError("Dieser Ordner ist im letzten Scan nicht enthalten.")
        out["node"] = cut(node, 7, node[1] // 3000)
    return out


def op_scan(_):
    if not SCANNER.running:
        SCANNER.wake.set()
    return {}


def op_security(_):
    return {**inventory(), "listeners": listeners()}


def update_state():
    state = json.loads(read(os.path.join(STATE, "update.json"), "{}")) or {"state": "idle"}
    if state["state"] == "running" and run(["systemctl", "is-active", UPDATE_UNIT], 10, check=False).strip() not in ("activating", "active"):
        state = json.loads(read(os.path.join(STATE, "update.json"), "{}"))  # gerade eben fertig geworden?
        if state["state"] == "running":
            state.update(state="failed", error="Der Update-Dienst wurde unterbrochen.")
    return state


def op_update_start(req):
    """Nur Namen, für die der Agent selbst ein Update festgestellt hat; der Update-Dienst nimmt nichts anderes entgegen."""
    mode, kind, names = req.get("mode"), req.get("kind"), req.get("names")
    if mode not in ("check", "preview", "install") or not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise AgentError("Ungültige Anforderung.")
    have = inventory()
    allowed = {"apt": set(have["upgrades"]), "snap": set(have["snap_updates"]),
               "container": {c["name"] for c in have["containers"] if c["newer"] and c["fixable"]}}.get(kind)
    if allowed is None or (mode == "check" and (kind != "apt" or names)) or (mode != "check" and not names):
        raise AgentError("Ungültige Anforderung.")
    if not set(names) <= allowed:
        raise AgentError("Dafür liegt kein Update mehr bereit. Prüfe die Liste neu.")
    return {"id": order_update(mode, kind, names), "name": " ".join([kind, *names])}


def order_update(mode, kind, names):
    with _update_lock:
        if run(["systemctl", "is-active", UPDATE_UNIT], 10, check=False).strip() in ("activating", "active"):
            raise AgentError("Es läuft schon ein Update oder eine Prüfung. Warte, bis sie fertig ist.")
        ticket = secrets.token_hex(8)
        path = os.path.join(STATE, "update-request.json")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"id": ticket, "mode": mode, "kind": kind, "names": names}, f)
        os.replace(path + ".tmp", path)
        run(["systemctl", "--no-ask-password", "start", "--no-block", UPDATE_UNIT], 20)
    threading.Thread(target=after_update, args=(ticket,), daemon=True).start()
    return ticket


_update_lock = threading.Lock()


def after_update(ticket):
    """Nach dem Lauf neu feststellen, was installiert ist."""
    for _ in range(1500):
        time.sleep(2)
        state = update_state()
        if state.get("id") == ticket and state["state"] != "running":
            break
    if state.get("mode") != "preview":
        forget_inventory()
        CHECKER.wake.set()


def op_update_status(_):
    return {**update_state(), "log": ANSI.sub("", read(os.path.join(STATE, "update.log")))[-60_000:]}


OPS = {name[3:]: fn for name, fn in list(globals().items()) if name.startswith("op_")}


class Handler(socketserver.StreamRequestHandler):
    timeout = 120

    def handle(self):
        try:
            req = json.loads(self.rfile.readline(65536))
            op = OPS.get(req.get("op"))
            if not op:
                raise AgentError("Unbekannte Anfrage.")
            out = {"ok": True, "data": op(req)}
        except AgentError as e:
            out = {"ok": False, "error": str(e)}
        except Exception as e:
            print(f"Fehler: {e!r}", file=sys.stderr, flush=True)
            out = {"ok": False, "error": "Interner Fehler im Agenten. Details stehen im Log von serverdash-agent."}
        try:
            self.wfile.write(json.dumps(out, separators=(",", ":")).encode() + b"\n")
        except OSError:
            pass


SAMPLER = SCANNER = CHECKER = None


def main():
    global SAMPLER, SCANNER, CHECKER
    SAMPLER, SCANNER, CHECKER = Sampler(), Scanner(), Checker()
    for thread in (SAMPLER, SCANNER, CHECKER):
        thread.start()

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    old = os.umask(0o117)
    server = Server(SOCKET, Handler)
    os.umask(old)
    print("Agent bereit", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
