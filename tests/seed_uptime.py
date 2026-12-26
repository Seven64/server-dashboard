"""Erfundener Verlauf für die Oberfläche, nur für tests/dev.py (tests/dev-state). Vor dem Start von dev.py aufrufen."""
import os
import random
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
sys.dont_write_bytecode = True
from serverdash import sites  # noqa: E402

path = os.path.join(here, "dev-state", "uptime.db")
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(path + suffix):
        os.remove(path + suffix)
history, now = sites.History(path), time.time()
random.seed(7)
with history.db:
    for key in sys.argv[1:]:
        at = now - 40 * 86400
        while at < now:
            end = min(now, at + random.expovariate(1 / (6 * 86400)))
            history.db.execute("INSERT INTO spans VALUES (?,?,?,1,'')", (key, at, end))
            at = min(now, end + random.choice((120, 900, 5400, 30000)))
            if end < now and random.random() < 0.8:  # sonst bleibt eine nicht gemessene Lücke
                history.db.execute("INSERT INTO spans VALUES (?,?,?,0,'Testausfall')", (key, end, at))
