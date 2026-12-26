"""Update-Dienst: installiert genau das Update, das der Agent geprüft und angefordert hat, und endet dann.

Läuft als eigener systemd-Dienst (serverdash-update), damit der Agent selbst schreibgeschützt bleiben kann.
Es werden nie Pakete entfernt: apt bricht mit --no-remove ab, wenn ein Update das verlangen würde.
"""
import json
import os
import re
import subprocess
import sys
import time

STATE = os.environ.get("SERVERDASH_STATE", "/var/lib/serverdash")
REQUEST, RESULT, LOG, SOURCES = (os.path.join(STATE, n) for n in ("update-request.json", "update.json", "update.log", "sources.json"))
NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,120}$")
APT = ["apt-get", "-o", "DPkg::Lock::Timeout=120"]
ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin", "LC_ALL": "C.UTF-8", "HOME": "/root",
       # Dienste mit alten Bibliotheken neu starten, ohne nachzufragen (Ubuntu: needrestart)
       "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a"}


class UpdateError(Exception):
    pass


def write_json(path, data):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def run(args, log, check=True):
    """Ausführen und Ausgabe zeilenweise mitschreiben, damit die Oberfläche sie live zeigen kann."""
    log.write("$ " + " ".join(args) + "\n")
    log.flush()
    out = []
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                          errors="replace", env=ENV) as p:
        for line in p.stdout:
            out.append(line)
            log.write(line)
            log.flush()
    if p.returncode and check:
        raise UpdateError(f"{args[0]} endete mit Fehler {p.returncode}. Details stehen im Protokoll.")
    return "".join(out)


def parse_plan(text):
    """Zeilen aus apt-get -s: Inst paket [alt] (neu quelle); ohne [alt] kommt das Paket neu dazu."""
    plan = []
    for line in text.splitlines():
        m = re.match(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+)", line)
        if m:
            plan.append({"name": m[1], "from": m[2] or "", "to": m[3]})
    return plan


def broken_sources(text):
    """Paketquellen, die apt-get update nicht laden konnte. Die übrigen Quellen gelten trotzdem."""
    return sorted(set(re.findall(r"^Err:\d+ (\S+)", text, re.M)))


def apt(mode, names, log, warn=lambda text: None):
    broken = broken_sources(run([*APT, "update", "-q"], log, check=False))
    write_json(SOURCES, broken)
    if broken:
        warn("Diese Paketquellen lassen sich nicht laden, Updates daraus fehlen: " + ", ".join(broken))
    if mode == "check":
        return []
    target = ["install", "--only-upgrade", "--no-remove", "--", *names]
    plan = parse_plan(run([*APT, "-s", *target], log))
    if mode == "install" and plan:
        run([*APT, "-y", "-q", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold", *target], log)
    return plan


def snap(mode, names, log, warn=None):
    if mode == "install":
        run(["snap", "refresh", "--", *names], log)
    return [{"name": n, "from": "", "to": ""} for n in names]


def compose_target(info):
    """Compose-Aufruf und Dienst aus den Labels eines Containers."""
    labels = info["Config"].get("Labels") or {}
    get = lambda key: labels.get("com.docker.compose." + key, "")
    files = [f for f in get("project.config_files").split(",") if f]
    if not files or not get("project") or not get("service"):
        raise UpdateError("Dieser Container wurde nicht mit Docker Compose angelegt.")
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        raise UpdateError("Die Compose-Datei fehlt: " + ", ".join(missing))
    args = ["docker", "compose", "-p", get("project"), "--project-directory", get("project.working_dir") or os.path.dirname(files[0])]
    for f in files:
        args += ["-f", f]
    return args, get("service")


def container(mode, names, log, warn=None):
    plan = []
    for name in names:
        inspect = lambda: json.loads(subprocess.run(["docker", "container", "inspect", "--", name], capture_output=True, text=True,
                                                    env=ENV, check=True).stdout)[0]
        info = inspect()
        base, service = compose_target(info)
        entry = {"name": name, "from": info["Image"][7:19], "to": "neuestes Image von " + info["Config"]["Image"]}
        if mode == "install":
            run([*base, "--progress", "plain", "pull", service], log)
            run([*base, "--progress", "plain", "up", "-d", "--no-deps", service], log)
            time.sleep(8)
            now = inspect()
            entry["to"] = now["Image"][7:19]
            if not now["State"]["Running"] or now["State"].get("Restarting"):
                raise UpdateError(f"{name} läuft nach dem Update nicht. Das Log des Containers zeigt den Grund. "
                                  f"Das vorherige Image {entry['from']} ist noch vorhanden.")
        plan.append(entry)
    return plan


KINDS = {"apt": apt, "snap": snap, "container": container}


def main():
    with open(REQUEST, encoding="utf-8") as f:
        req = json.load(f)
    result = {"id": req["id"], "mode": req["mode"], "kind": req["kind"], "names": req["names"], "state": "running",
              "started": time.time(), "plan": [], "error": "", "warnings": []}
    write_json(RESULT, result)
    with open(LOG, "w", encoding="utf-8") as log:
        try:
            if req["mode"] not in ("check", "preview", "install") or not all(NAME.match(n) for n in req["names"]):
                raise UpdateError("Ungültige Anforderung.")
            result["plan"] = KINDS[req["kind"]](req["mode"], req["names"], log, result["warnings"].append)
            result["state"] = "done"
        except (UpdateError, OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
            result.update(state="failed", error=str(e) if isinstance(e, UpdateError) else f"Unerwarteter Fehler: {e}")
            log.write(result["error"] + "\n")
    result["finished"] = time.time()
    write_json(RESULT, result)
    print(f"{req['mode']} {req['kind']} {' '.join(req['names'])}: {result['state']} {result['error']}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
