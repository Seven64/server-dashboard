"""Lokaler Testlauf: echter Agent und echte Homepage über SSH-Tunnel, eigenes Testpasswort, nur auf 127.0.0.1.
Tunnel: ssh -N -L 127.0.0.1:9701:/run/serverdash/agent.sock -L 127.0.0.1:3010:127.0.0.1:3010 \
        -L 127.0.0.1:20241:127.0.0.1:20241 root@SERVER"""
import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
state = os.path.join(here, "dev-state")
os.environ.update(SERVERDASH_AUTH=os.path.join(state, "auth.json"), SERVERDASH_WEB_STATE=state, SERVERDASH_AGENT="tcp:127.0.0.1:9701",
                  SERVERDASH_LISTEN="127.0.0.1:9500", SERVERDASH_PLAIN="1")
sys.path.insert(0, os.path.dirname(here))
sys.dont_write_bytecode = True
from serverdash import auth, web  # noqa: E402

auth.save("nur-fuer-tests-0815")
web.main()
