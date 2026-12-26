"""Schreibt beim ersten Einrichten eine services.yaml für Homepage aus den laufenden Containern mit offenem Port.
Aufruf: python3 deploy/services.py ADRESSE < Ausgabe von: docker ps --format '{{json .}}'"""
import json
import re
import sys


def entries(lines, host):
    out = []
    for line in lines:
        box = json.loads(line)
        found = re.search(r"(?:^|, )(\d+\.\d+\.\d+\.\d+):(\d+)->\d+/tcp", box["Ports"])
        if not found or box["Names"] == "homepage":
            continue
        entry = {"description": box["Image"].split("@")[0].rpartition("/")[2], "siteMonitor": f"http://127.0.0.1:{found[2]}"}
        if not found[1].startswith("127."):
            entry["href"] = f"http://{host}:{found[2]}"
        out.append((box["Names"], entry))
    return sorted(out)


def render(found):
    """JSON-Werte sind gültiges YAML, das erspart eigene Regeln für Anführungszeichen."""
    text = "# Kacheln im Reiter Übersicht. Felder: https://gethomepage.dev/configs/services/\n- Anwendungen:\n"
    for name, entry in found or [("Homepage-Doku", {"href": "https://gethomepage.dev/configs/services/", "description": "Eigene Kacheln anlegen"})]:
        text += f"    - {json.dumps(name)}:\n" + "".join(f"        {k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in entry.items())
    return text


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(render(entries(filter(str.strip, sys.stdin), sys.argv[1])), end="")
