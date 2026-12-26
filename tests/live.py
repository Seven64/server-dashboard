"""Aufruf auf dem Server als root. Fragt den laufenden Agenten; installiert nur etwas am eigenen Testcontainer dashtest."""
import json, socket, sys, time
def ask(op, **a):
    s = socket.socket(socket.AF_UNIX); s.settimeout(130); s.connect("/run/serverdash/agent.sock")
    s.sendall(json.dumps({"op": op, **a}).encode() + b"\n"); r = json.loads(s.makefile("rb").readline()); s.close(); return r
def order(mode, kind, names):
    r = ask("update_start", mode=mode, kind=kind, names=names)
    if not r["ok"]: return print(mode, kind, names, "ABGELEHNT:", r["error"])
    t = time.time()
    while True:
        time.sleep(1); s = ask("update_status")["data"]
        if s.get("id") == r["data"]["id"] and s["state"] != "running": break
    print(mode, kind, names, s["state"], s["error"], f"{time.time()-t:.0f}s", s["plan"][:4], len(s["plan"]))
    return s
if sys.argv[1] == "lesen":
    d = ask("security")["data"]
    print("Container:", [(c["name"], c["newer"], c["fixable"]) for c in d["containers"]]); print("Snaps:", d["snap_updates"])
    order("preview", "apt", ["nodejs"])
    order("preview", "apt", [n for n in d["upgrades"] if n.startswith("linux-image")])
    order("install", "apt", ["bash"]); order("install", "container", ["homepage"]); order("install", "container", ["jellyfin"])
else:
    for _ in range(40):
        c = [c for c in ask("security")["data"]["containers"] if c["name"] == "dashtest"]
        if c and c[0]["newer"]: break
        time.sleep(2)
    print(c); order("preview", "container", ["dashtest"]); s = order("install", "container", ["dashtest"])
    print(ask("update_status")["data"]["log"][-700:]); time.sleep(6); print([c for c in ask("security")["data"]["containers"] if c["name"] == "dashtest"])
