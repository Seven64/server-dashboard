import http.client
import importlib.util
import json
import os
import socketserver
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

TMP = tempfile.mkdtemp(prefix="serverdash-test-")
os.environ.update(SERVERDASH_AUTH=os.path.join(TMP, "auth.json"), SERVERDASH_WEB_STATE=TMP, SERVERDASH_STATE=TMP)

from serverdash import agent, auth, bsi, scan, sites, update, web  # noqa: E402

PASSWORD = "nur-fuer-tests-0815"
MB = 1 << 20


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class AuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        auth.save(PASSWORD)

    def setUp(self):
        self.clock = Clock()
        self.auth = auth.Auth(self.clock)

    def test_login_and_logout(self):
        token = self.auth.login(PASSWORD, "a")
        self.assertTrue(self.auth.check(token))
        self.assertFalse(self.auth.check(token + "x"))
        self.auth.logout(token)
        self.assertFalse(self.auth.check(token))

    def test_lockout_blocks_even_the_right_password(self):
        for _ in range(auth.TRIES):
            self.assertIsNone(self.auth.login("falsch", "a"))
        self.assertGreater(self.auth.locked("a"), 0)
        self.assertIsNone(self.auth.login(PASSWORD, "a"))
        self.assertEqual(self.auth.locked("b"), 0)
        self.clock.now += auth.LOCK_SECONDS + 1
        self.assertEqual(self.auth.locked("a"), 0)
        self.assertTrue(self.auth.login(PASSWORD, "a"))

    def test_sessions_expire(self):
        token = self.auth.login(PASSWORD, "a")
        self.clock.now += auth.SESSION_IDLE - 1
        self.assertTrue(self.auth.check(token, touch=False))
        self.clock.now += 2
        self.assertFalse(self.auth.check(token))

    def test_new_password_ends_sessions(self):
        token = self.auth.login(PASSWORD, "a")
        auth.save(PASSWORD)
        self.assertFalse(self.auth.check(token))


    def test_change_needs_the_old_password(self):
        self.addCleanup(auth.save, PASSWORD)
        old = self.auth.login(PASSWORD, "a")
        self.assertIsNone(self.auth.change("falsch", "ein-neues-passwort", "a"))
        self.assertTrue(self.auth.check(old))
        new = self.auth.change(PASSWORD, "ein-neues-passwort", "a")
        self.assertTrue(self.auth.check(new))
        self.assertFalse(self.auth.check(old))
        self.assertIsNone(self.auth.login(PASSWORD, "b"))

    def test_guessing_the_old_password_locks(self):
        for _ in range(auth.TRIES):
            self.assertIsNone(self.auth.change("falsch", "ein-neues-passwort", "a"))
        self.assertIsNone(self.auth.change(PASSWORD, "ein-neues-passwort", "a"))
        self.assertTrue(self.auth.login(PASSWORD, "b"))

    def test_initial_password_only_once(self):
        self.addCleanup(auth.save, PASSWORD)
        self.assertIsNone(auth.create_initial())
        os.remove(auth.AUTH_FILE)
        first = auth.create_initial()
        self.assertRegex(first, r"^([a-z2-9]{5}-){3}[a-z2-9]{5}$")
        self.assertTrue(auth.load()[2])
        self.assertIsNone(auth.create_initial())
        self.assertTrue(self.auth.change(first, "ein-neues-passwort", "a"))
        self.assertFalse(auth.load()[2])


class FakeAgent(socketserver.StreamRequestHandler):
    seen = []

    def handle(self):
        req = json.loads(self.rfile.readline())
        self.seen.append(req)
        self.wfile.write(json.dumps({"ok": True, "data": {"name": "x", "echo": req}}).encode() + b"\n")


class FakeHomepage(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        self.seen.append((self.path, dict(self.headers)))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "8")
        self.end_headers()
        self.wfile.write(b"homepage")

    def log_message(self, *args):
        pass


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        auth.save(PASSWORD)
        cls.servers = [socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeAgent),
                       ThreadingHTTPServer(("127.0.0.1", 0), FakeHomepage), web.Server(("127.0.0.1", 0), web.Handler)]
        for s in cls.servers:
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, daemon=True).start()
        web.AGENT = "tcp:127.0.0.1:%d" % cls.servers[0].server_address[1]
        web.HOMEPAGE = "127.0.0.1:%d" % cls.servers[1].server_address[1]
        cls.host = "127.0.0.1:%d" % cls.servers[2].server_address[1]

    @classmethod
    def tearDownClass(cls):
        for s in cls.servers:
            s.shutdown()
            s.server_close()

    def setUp(self):
        web.AUTH = auth.Auth()

    def call(self, method, path, data=None, cookie=None, **headers):
        conn = http.client.HTTPConnection(self.host, timeout=10)
        if method == "POST":
            headers.setdefault("Origin", "http://" + self.host)
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, None if data is None else json.dumps(data), headers)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    def sign_in(self):
        res, _ = self.call("POST", "/sd/api/login", {"password": PASSWORD})
        self.assertEqual(res.status, 200)
        value = res.getheader("Set-Cookie")
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, value)
        return value.split(";")[0]

    def test_nothing_without_login(self):
        before = len(FakeAgent.seen), len(FakeHomepage.seen)
        for path in ("/", "/api/services", "/api/config/custom.js", "/_next/static/x.js", "/sd/static/app.js", "/sd/login/../static/app.js"):
            self.assertEqual(self.call("GET", path)[0].status, 401, path)
        for op in ("overview", "container_action", "bsi", "logout"):
            self.assertEqual(self.call("POST", "/sd/api/" + op, {})[0].status, 401, op)
        res, _ = self.call("GET", "/", Accept="text/html")
        self.assertEqual((res.status, res.getheader("Location")), (303, "/sd/login"))
        self.assertEqual(before, (len(FakeAgent.seen), len(FakeHomepage.seen)))
        self.assertEqual(self.call("GET", "/sd/login")[0].status, 200)

    def test_no_stale_interface_after_updates(self):
        cookie = self.sign_in()
        for path in ("/sd/static/app.js", "/sd/static/v2/app.js", "/sd/static/v2/app.css", "/sd/static/login.js"):
            res, body = self.call("GET", path, cookie=cookie)
            self.assertEqual((res.status, res.getheader("Cache-Control")), (200, "no-store"), path)
        self.assertEqual(self.call("GET", "/sd/static/v2/app.js")[0].status, 401)
        self.assertEqual(self.call("GET", "/sd/static/v2/../web.py", cookie=cookie)[0].status, 404)

    def test_initial_password_opens_nothing_but_the_change(self):
        self.addCleanup(auth.save, PASSWORD)
        auth.save(PASSWORD, initial=True)
        cookie = self.sign_in()
        before = len(FakeAgent.seen), len(FakeHomepage.seen)
        for path in ("/", "/api/services", "/sd/static/app.js"):
            self.assertEqual(self.call("GET", path, cookie=cookie)[0].status, 403, path)
        for op in ("overview", "container_action", "bsi"):
            self.assertEqual(self.call("POST", "/sd/api/" + op, {}, cookie)[0].status, 403, op)
        self.assertEqual(before, (len(FakeAgent.seen), len(FakeHomepage.seen)))
        res, _ = self.call("GET", "/", cookie=cookie, Accept="text/html")
        self.assertEqual((res.status, res.getheader("Location")), (303, "/sd/password"))
        self.assertEqual(self.call("GET", "/sd/password", cookie=cookie)[0].status, 200)
        res, _ = self.call("POST", "/sd/api/password", {"current": PASSWORD, "password": "ein-neues-passwort"}, cookie)
        self.assertEqual(res.status, 200)
        self.assertEqual(self.call("GET", "/", cookie=res.getheader("Set-Cookie").split(";")[0])[0].status, 200)
        self.assertEqual(self.call("GET", "/", cookie=cookie)[0].status, 401)

    def test_password_change_is_guarded(self):
        change = lambda cookie=None, current=PASSWORD, new="ein-neues-passwort", **h: self.call(
            "POST", "/sd/api/password", {"current": current, "password": new}, cookie, **h)[0].status
        self.assertEqual(change(), 401)
        self.assertEqual(self.call("GET", "/sd/password")[0].status, 401)
        cookie = self.sign_in()
        self.assertEqual(change(cookie, Origin="https://boese.example"), 403)
        self.assertEqual(change(cookie, current="falsch"), 403)
        for new in ("kurz", PASSWORD, "x" * 1025, None, 5):
            self.assertEqual(change(cookie, new=new), 400, new)
        self.assertEqual(self.call("GET", "/", cookie=cookie)[0].status, 200)
        self.sign_in()

    def test_proxy_hides_the_session(self):
        cookie = self.sign_in()
        res, body = self.call("GET", "/api/services?a=1", cookie=cookie)
        self.assertEqual((res.status, body), (200, b"homepage"))
        path, headers = FakeHomepage.seen[-1]
        self.assertEqual(path, "/api/services?a=1")
        self.assertNotIn("Cookie", headers)
        self.assertEqual(headers["Host"], web.HOMEPAGE)
        self.assertIn("frame-ancestors 'none'", res.getheader("Content-Security-Policy"))
        self.assertEqual(self.call("GET", "/api/mcp", cookie=cookie)[0].status, 404)

    def test_actions_need_the_own_origin(self):
        cookie = self.sign_in()
        args = {"id": "1", "action": "stop"}
        for origin in ("https://evil.example", "null", ""):
            self.assertEqual(self.call("POST", "/sd/api/container_action", args, cookie, Origin=origin)[0].status, 403)
        self.assertEqual(self.call("GET", "/sd/api/container_action", cookie=cookie)[0].status, 404)
        with mock.patch("builtins.print"):
            self.assertEqual(self.call("POST", "/sd/api/container_action", {**args, "op": "scan"}, cookie)[0].status, 200)
        self.assertEqual(FakeAgent.seen[-1], {**args, "op": "container_action"})
        self.assertEqual(self.call("POST", "/sd/api/security", {}, cookie)[0].status, 404)

    def test_static_stays_inside_its_folder(self):
        cookie = self.sign_in()
        for name in ("../web.py", "..%2fweb.py", "web.py", "", "x/../app.js"):
            self.assertEqual(self.call("GET", "/sd/static/" + name, cookie=cookie)[0].status, 404, name)
        self.assertEqual(self.call("GET", "/sd/static/app.js", cookie=cookie)[0].status, 200)

    def test_lockout_answers_429(self):
        with mock.patch("builtins.print"):
            for _ in range(auth.TRIES):
                self.assertEqual(self.call("POST", "/sd/api/login", {"password": "falsch"})[0].status, 401)
        self.assertEqual(self.call("POST", "/sd/api/login", {"password": PASSWORD})[0].status, 429)

    def test_rejects_large_and_broken_bodies(self):
        self.assertEqual(self.call("POST", "/sd/api/login", {"password": "x" * 70000})[0].status, 413)
        cookie = self.sign_in()
        self.assertEqual(self.call("POST", "/sd/api/overview", ["liste"], cookie)[0].status, 400)


class AgentTest(unittest.TestCase):
    def test_critical_services_are_protected(self):
        for name in ("ssh", "sshd", "tailscaled", "docker", "dbus", "containerd", "systemd-networkd", "serverdash-web",
                     "serverdash-agent", "user@0", "getty@tty1", "serial-getty@ttyS0", "cloud-final"):
            self.assertTrue(agent.PROTECTED.match(name + ".service"), name)
        for name in ("apache2", "cloudflared", "clamav-daemon", "pm2-root", "fail2ban", "cron"):
            self.assertFalse(agent.PROTECTED.match(name + ".service"), name)

    def test_service_action_refuses(self):
        units = [{"name": "ssh.service", "protected": True, "startable": False},
                 {"name": "systemd-poweroff.service", "protected": True, "startable": False},
                 {"name": "static.service", "protected": False, "startable": False},
                 {"name": "cron.service", "protected": False, "startable": True}]
        with mock.patch.object(agent, "services", return_value=units), mock.patch.object(agent, "run") as run:
            for name in ("ssh.service", "systemd-poweroff.service", "static.service", "fehlt.service", "--now", "a b.service", None):
                with self.assertRaises(agent.AgentError):
                    agent.op_service_action({"name": name, "action": "stop"})
            for action in ("disable", "mask", "kill", None):
                with self.assertRaises(agent.AgentError):
                    agent.op_service_action({"name": "cron.service", "action": action})
            run.assert_not_called()
            agent.op_service_action({"name": "cron.service", "action": "stop"})
            self.assertEqual(run.call_args[0][0], ["systemctl", "--no-ask-password", "stop", "--", "cron.service"])

    def test_container_action_only_switches(self):
        box = {"Id": "abc", "Names": ["/web"]}
        with mock.patch.object(agent, "docker_containers", return_value=[box]), mock.patch.object(agent, "docker") as docker:
            for req in ({"id": "abc", "action": "remove"}, {"id": "abc", "action": "kill"}, {"id": "../x", "action": "stop"}):
                with self.assertRaises(agent.AgentError):
                    agent.op_container_action(req)
            docker.assert_not_called()
            agent.op_container_action({"id": "abc", "action": "stop"})
            agent.op_container_action({"id": "abc", "action": "start"})
            self.assertEqual([c[0] for c in docker.call_args_list],
                             [("POST", "/containers/abc/stop?t=20"), ("POST", "/containers/abc/start")])

    def test_own_container_only_restarts(self):
        box = {"Id": "abc", "Names": ["/homepage"], "Labels": {"com.docker.compose.project": "serverdash"}}
        with mock.patch.object(agent, "docker_containers", return_value=[box]), mock.patch.object(agent, "docker") as docker:
            with self.assertRaises(agent.AgentError):
                agent.op_container_action({"id": "abc", "action": "stop"})
            docker.assert_not_called()
            agent.op_container_action({"id": "abc", "action": "restart"})
            docker.assert_called_once()

    def test_docker_log_frames(self):
        frame = lambda n, text: struct.pack(">BxxxI", n, len(text)) + text
        self.assertEqual(agent.demux(frame(1, b"eins\n") + frame(2, b"zwei\n")), b"eins\nzwei\n")

    def test_merge_averages(self):
        head = {"cpu": 10, "mem": 4, "swap": 0, "mem_total": 8}
        out = agent.merge([{"t": 1, "h": head, "c": {"a": 2}, "m": {"a": 4}, "d": {}},
                           {"t": 2, "h": {**head, "cpu": 20}, "c": {}, "m": {"a": 8}, "d": {}}])
        self.assertEqual((out["t"], out["h"]["cpu"], out["c"], out["m"]), (2, 15, {"a": 1}, {"a": 6}))

    def test_upgrades(self):
        text = ("Listing...\nopenssl/noble-updates,noble-security 3.0.13-1 amd64 [upgradable from: 3.0.12-1]\n"
                "vim/noble-updates 9.1 amd64 [upgradable from: 9.0]\n")
        self.assertEqual(agent.parse_upgrades(text),
                         {"openssl": {"to": "3.0.13-1", "security": True}, "vim": {"to": "9.1", "security": False}})

    def test_cut_marks_shortened_folders(self):
        tree = ["/", 9, 0, 3, [["a", 8, 0, 2, [["b", 8, 0, 1, None]]], ["f", 1, 0, 1, None], ["leer", 0, 0, 0, []]]]
        self.assertEqual(agent.cut(tree, 1, 0)[4], [["a", 8, 0, 2, 1], ["f", 1, 0, 1, None], ["leer", 0, 0, 0, []]])


class ScanTest(unittest.TestCase):
    def test_sizes_add_up(self):
        root = tempfile.mkdtemp(dir=TMP)
        os.makedirs(os.path.join(root, "filme", "neu"))
        for name, size in (("filme/a.mkv", 3 * MB), ("filme/neu/b.mp4", 2 * MB), ("x.log", 1000), ("dump.sql", 2 * MB)):
            with open(os.path.join(root, name), "wb") as f:
                f.write(b"x" * size)
        out = scan.scan(root)
        name, size, _, files, kids = out["tree"]
        self.assertEqual(files, 4)
        self.assertEqual(size, sum(out["cats"]))
        self.assertEqual(size, sum(k[1] for k in kids) + max(0, size - sum(k[1] for k in kids)))
        self.assertGreaterEqual(size, 7 * MB)
        self.assertEqual(kids[0][:1] + kids[0][2:4], ["filme", scan.MEDIA, 2])
        self.assertEqual(kids[-1][0], "")  # kleine Dateien zusammengefasst
        with open(os.path.join(root, "filme", "a.mkv"), "rb") as f:
            self.assertEqual(len(f.read()), 3 * MB)

    def test_categories(self):
        for path, cat in (("/mnt/v/docker/overlay2/x/a.js", scan.IMAGES), ("/usr/lib/x.so.1", scan.SYSTEM), ("/var/log/syslog", scan.LOGS),
                          ("/srv/a.MKV", scan.MEDIA), ("/srv/db/ibdata1", scan.DATABASE), ("/srv/x", scan.OTHER)):
            self.assertEqual(scan.categorize(path, path.rpartition("/")[2]), cat, path)


class BsiTest(unittest.TestCase):
    inventory = {"packages": {"openssl": ["3.0.13", "openssl"], "libssl3t64": ["3.0.13", "openssl"], "python3": ["3.12", "python3"],
                              "linux-image-6.8.0-1-generic": ["6.8", "linux-signed"], "firefox": ["140", "firefox"], "libc6": ["2.39", "glibc"]},
                 "upgrades": {n: {"to": "3.0.14", "security": True} for n in ("openssl", "libssl3t64", "vim")},
                 "kernel": "6.8.0-1-generic", "snaps": ["chromium"], "snap_updates": {},
                 "containers": [{"name": "cloud", "image": "nextcloud:apache", "newer": True, "fixable": True},
                                {"name": "alt", "image": "mariadb:10", "newer": True, "fixable": False},
                                {"name": "cache", "image": "redis:alpine", "newer": False, "fixable": True},
                                {"name": "tresor", "image": "vaultwarden/server:latest", "newer": False, "fixable": True},
                                {"name": "tafel", "image": "grafana/grafana:12", "newer": None, "fixable": True}],
                 "reboot": False, "listeners": [], "broken_sources": []}

    def test_feed(self):
        items = bsi.parse_feed(
            "<rss><channel><item><title>[UPDATE] [hoch] OpenSSL: Lücke</title><link>https://x/?name=WID-SEC-2026-0001</link>"
            "<description>Text</description><category>hoch</category><pubDate>Thu, 24 Dec 2026 12:30:46 GMT</pubDate></item>"
            "<item><title>[NEU] ohne Datum</title><link>https://x/?name=WID-SEC-2026-0002</link></item></channel></rss>")
        self.assertEqual(items, {"WID-SEC-2026-0001": {"title": "OpenSSL: Lücke", "update": True, "severity": "hoch",
                                                       "date": "2026-12-24T12:30:46+00:00", "text": "Text"}})

    def test_match(self):
        status = lambda title: (bsi.match(title, self.inventory) or {}).get("status")
        self.assertEqual(status("OpenSSL: Schwachstelle"), "update")
        self.assertEqual(status("Linux Kernel: Mehrere Schwachstellen"), "aktuell")
        self.assertEqual(status("Nextcloud Server: Umgehung"), "update")
        self.assertEqual(status("MariaDB: Schwachstelle"), "pruefen")  # neueres Image, aber ohne Compose nicht per Knopf
        self.assertEqual(status("Redis: Schwachstelle"), "aktuell")
        self.assertEqual(status("Google Chrome / Microsoft Edge: Codeausführung"), "aktuell")
        self.assertIsNone(status("MongoDB Ops Manager: betrifft auch OpenSSL"))
        self.assertIsNone(status("Samba: Schwachstelle"))

    def test_fixes_cover_all_packages_of_the_source(self):
        fixes = lambda title: bsi.match(title, self.inventory)["fixes"]
        self.assertEqual(fixes("OpenSSL: x"), [{"kind": "apt", "names": ["libssl3t64", "openssl"]}])
        self.assertEqual(fixes("Nextcloud: x"), [{"kind": "container", "names": ["cloud"]}])
        self.assertEqual(fixes("MariaDB: x"), [])

    def test_finds_software_without_a_rule(self):
        product = lambda title: (bsi.match(title, self.inventory) or {}).get("product")
        self.assertEqual(product("Mozilla Firefox und Thunderbird: x"), "Mozilla Firefox und Thunderbird")
        self.assertEqual(product("Grafana: x"), "Grafana")
        self.assertIsNone(product("Mozilla Thunderbird: x"))
        self.assertIsNone(product("IBM Db2: betrifft firefox"))
        for title in ("Microsoft Windows und Windows Server: x", "MongoDB Ops Manager, MCP Server und Compass: x",
                      "Red Hat Enterprise Linux (firefox, libc6) und Red Hat Build: x"):
            self.assertIsNone(product(title), title)

    def test_placeholder_needs_a_version(self):
        self.assertTrue(bsi.fits("php*-common", "php8.3-common"))
        self.assertFalse(bsi.fits("php*-common", "php-common"))

    def test_kernel_waits_for_reboot(self):
        self.assertEqual(bsi.match("Linux Kernel: x", {**self.inventory, "reboot": True})["status"], "neustart")

    def test_report_puts_updates_first(self):
        with mock.patch.object(bsi, "STATE", tempfile.mkdtemp(dir=TMP)):
            advisories = bsi.Advisories(lambda: self.inventory)
        item = {"update": False, "text": "", "date": "2026-12-24T12:30:46+00:00"}
        advisories.data = {"fetched": 1, "items": {
            "WID-SEC-2026-0001": {**item, "title": "Linux Kernel: x", "severity": "kritisch"},
            "WID-SEC-2026-0002": {**item, "title": "OpenSSL: x", "severity": "mittel"},
            "WID-SEC-2026-0003": {**item, "title": "Fremdes Produkt: x", "severity": "hoch"}}}
        report = advisories.report()
        self.assertEqual([h["match"]["product"] for h in report["hits"]], ["OpenSSL", "Linux-Kernel"])
        self.assertEqual(len(report["others"]), 1)


class UpdateTest(unittest.TestCase):
    have = {"upgrades": {"curl": {}}, "snap_updates": {"chromium": "1"},
            "containers": [{"name": "a", "newer": True, "fixable": True}, {"name": "b", "newer": True, "fixable": False},
                           {"name": "c", "newer": False, "fixable": True}]}

    def test_only_known_updates_are_ordered(self):
        started = []
        run = lambda args, *a, **k: started.append(args) or ""
        with mock.patch.object(agent, "inventory", return_value=self.have), mock.patch.object(agent, "run", run), \
                mock.patch.object(agent, "after_update"):
            for kind, names in (("apt", ["vim"]), ("apt", ["curl", "vim"]), ("apt", ["curl; reboot"]), ("apt", ["--reinstall"]), ("apt", []),
                                ("snap", ["core"]), ("container", ["b"]), ("container", ["c"]), ("pip", ["curl"]), ("apt", "curl"), ("apt", [1])):
                with self.assertRaises(agent.AgentError, msg=(kind, names)):
                    agent.op_update_start({"mode": "install", "kind": kind, "names": names})
            self.assertEqual(started, [])
            with self.assertRaises(agent.AgentError):
                agent.op_update_start({"mode": "remove", "kind": "apt", "names": ["curl"]})
            for kind, names in (("apt", ["curl"]), ("snap", ["chromium"]), ("container", ["a"])):
                agent.op_update_start({"mode": "install", "kind": kind, "names": names})
        self.assertEqual(started[-1][-3:], ["start", "--no-block", agent.UPDATE_UNIT])
        with open(os.path.join(TMP, "update-request.json")) as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if k != "id"}, {"mode": "install", "kind": "container", "names": ["a"]})

    def test_one_update_at_a_time(self):
        with mock.patch.object(agent, "inventory", return_value=self.have), mock.patch.object(agent, "run", return_value="activating\n"):
            with self.assertRaises(agent.AgentError):
                agent.op_update_start({"mode": "install", "kind": "apt", "names": ["curl"]})

    def perform(self, request, output=""):
        calls = []
        with open(update.REQUEST, "w") as f:
            json.dump({"id": "x", **request}, f)
        with mock.patch.object(update, "run", lambda args, log, check=True: calls.append(args) or output), mock.patch("builtins.print"):
            update.main()
        with open(update.RESULT) as f:
            return calls, json.load(f)

    def test_preview_changes_nothing(self):
        text = "Inst curl [8.5-1] (8.5-2 Ubuntu:24.04/noble [amd64]) []\nInst neu (1.0 Ubuntu:24.04/noble [amd64])\nConf curl (8.5-2 x)\n"
        calls, result = self.perform({"mode": "preview", "kind": "apt", "names": ["curl"]}, text)
        self.assertEqual(result["plan"], [{"name": "curl", "from": "8.5-1", "to": "8.5-2"}, {"name": "neu", "from": "", "to": "1.0"}])
        self.assertFalse([c for c in calls if "install" in c and "-s" not in c])

    def test_broken_source_warns_but_does_not_block(self):
        text = "Hit:1 http://a noble InRelease\nErr:2 https://b/php noble InRelease\n  NO_PUBKEY\nInst curl [1] (2 x)\n"
        _, result = self.perform({"mode": "preview", "kind": "apt", "names": ["curl"]}, text)
        self.assertEqual((result["state"], len(result["plan"]), len(result["warnings"])), ("done", 1, 1))
        self.assertIn("https://b/php", result["warnings"][0])

    def test_install_never_removes(self):
        calls, result = self.perform({"mode": "install", "kind": "apt", "names": ["curl"]}, "Inst curl [1] (2 x)\n")
        self.assertEqual(result["state"], "done")
        for call in (c for c in calls if "install" in c):
            self.assertIn("--no-remove", call)
            self.assertIn("--only-upgrade", call)
            self.assertEqual(call[-2:], ["--", "curl"])

    def test_bad_names_never_reach_a_command(self):
        for name in ("-y", "a b", "$(id)", "a;b", ""):
            calls, result = self.perform({"mode": "install", "kind": "apt", "names": [name]})
            self.assertEqual((calls, result["state"]), ([], "failed"), name)

    def test_compose_needs_its_file(self):
        with self.assertRaises(update.UpdateError):
            update.compose_target({"Config": {"Labels": {}}})
        labels = {"com.docker.compose." + k: v for k, v in
                  {"project": "p", "service": "s", "project.config_files": "/fehlt.yml", "project.working_dir": "/x"}.items()}
        with self.assertRaises(update.UpdateError):
            update.compose_target({"Config": {"Labels": labels}})


class SitesTest(unittest.TestCase):
    routes = json.dumps({"version": 1, "config": {"ingress": [
        {"hostname": "a.de", "path": None, "service": "http://localhost", "originRequest": {}},
        {"hostname": "app.de", "path": "api*", "service": "http://localhost:8000"},
        {"hostname": "app.de", "path": None, "service": "http://localhost:3000"},
        {"hostname": "dash.de", "service": "https://localhost:9443", "originRequest": {"noTLSVerify": True}},
        {"hostname": "fern.de", "service": "https://anderswo.example"},
        {"hostname": "*.stern.de", "service": "http://localhost"}, {"hostname": "", "service": "http_status:404"}]}})
    found = {"ports": [80, 443], "addresses": ["192.0.2.1"], "vhosts": [
        {"names": ["a.de", "www.a.de"], "port": 80, "target": "/var/www/a"}, {"names": ["app.de"], "port": 80, "target": "/x"},
        {"names": ["localhost", "*.b.de"], "port": 80, "target": ""}]}
    up = {"up": True, "internal": False, "reason": ""}
    down = {"up": False, "internal": False, "reason": "kaputt"}

    def history(self):
        history = sites.History(":memory:")
        self.addCleanup(history.db.close)
        return history

    def test_apache_config(self):
        base = os.path.join(TMP, "apache")
        os.makedirs(os.path.join(base, "sites-enabled"))
        with open(os.path.join(base, "apache2.conf"), "w") as f:
            f.write("Listen 80\n<IfModule ssl_module>\n  Listen [::]:443\n</IfModule>\nIncludeOptional sites-enabled/*.conf\nInclude fehlt.conf\n")
        with open(os.path.join(base, "sites-enabled", "a.conf"), "w") as f:
            f.write('<VirtualHost *:80>\n ServerName https://A.de:443\n serveralias www.a.de \\\n  b.de\n DocumentRoot "/var/www/mit leer"\n'
                    "</VirtualHost>\n<VirtualHost _default_:80>\n DocumentRoot /leer\n</VirtualHost>\n"
                    "<VirtualHost *:8080>\n ServerName p.de\n DocumentRoot /alt\n ProxyPass /ws ws://x/\n ProxyPass / http://127.0.0.1:1/\n</VirtualHost>\n"
                    "# ServerName nein.de\n<VirtualHost *:80>\n ServerName w.de\n Redirect 302 / https://ziel.de/\n</VirtualHost>\n")
        with open(os.path.join(base, "sites-enabled", "a.conf.bak"), "w") as f:
            f.write("<VirtualHost *:80>\n ServerName alt.de\n</VirtualHost>\n")
        vhosts, ports = agent.parse_apache(agent.apache_lines(os.path.join(base, "apache2.conf"), base))
        self.assertEqual(ports, [80, 443])
        self.assertEqual(vhosts, [{"names": ["a.de", "www.a.de", "b.de"], "port": 80, "target": "/var/www/mit leer"},
                                  {"names": ["p.de"], "port": 8080, "target": "http://127.0.0.1:1/"},
                                  {"names": ["w.de"], "port": 80, "target": "Weiterleitung zu https://ziel.de/"}])
        self.assertEqual(agent.parse_apache(agent.apache_lines("/gibt/es/nicht")), ([], []))

    def test_boots(self):
        text = ("reboot   system boot  6.8 2026-12-10T19:03:18+00:00   still running\n"
                "reboot   system boot  6.8 2026-10-10T23:05:23+00:00   still running\n"
                "shutdown system down  6.8 2026-10-10T23:05:17+00:00 - 2026-10-10T23:05:23+00:00  (00:00)\n"
                "reboot   system boot  6.8 2026-06-30T08:42:22+00:00 - 2026-10-10T23:05:17+00:00 (35+03:48)\n\nwtmp begins x\n")
        self.assertEqual(agent.parse_boots(text), {"since": 1782808942.0, "starts": 3, "hard": 1})
        self.assertIsNone(agent.parse_boots(""))

    def test_every_address_once_with_its_way(self):
        found = sites.combine(self.found, sites.parse_routes(self.routes))
        self.assertEqual(sorted(found), ["a.de", "app.de", "app.de/api", "dash.de", "fern.de", "www.a.de"])
        self.assertEqual(found["a.de"]["way"], ["Cloudflare-Tunnel", "http://localhost", "Apache", "/var/www/a"])
        self.assertEqual(found["www.a.de"]["way"], ["Apache", "/var/www/a"])
        self.assertTrue(found["app.de"]["note"] and not found["app.de"]["apache"])
        self.assertEqual((found["fern.de"]["port"], found["dash.de"]["strict"]), (None, False))
        self.assertEqual((found["a.de"]["port"], found["a.de"]["behind"], found["app.de"]["port"]), (80, None, 3000))
        proxy = sites.combine({**self.found, "vhosts": [{"names": ["a.de"], "port": 80, "target": "http://127.0.0.1:8085/"}]}, sites.parse_routes(self.routes))
        self.assertEqual(proxy["a.de"]["behind"], 8085)

    def test_uptime_over_everything(self):
        history = self.history()
        for t, r in ((0, self.up), (60, self.up), (120, self.down), (180, self.down), (240, self.up), (300, self.up)):
            history.record({"a": r}, 1000 + t, 0)
        s = history.summary("a", 0)
        self.assertEqual((s["downs"], s["observed"], s["gaps"]), ([[1060, 1180, "kaputt"]], 300, []))
        self.assertAlmostEqual(s["uptime"], 0.6)
        self.assertAlmostEqual(history.summary("a", 1180)["uptime"], 1)
        self.assertEqual(history.db.execute("SELECT COUNT(*) FROM spans").fetchone()[0], 3)

    def test_server_off_counts_but_a_stopped_monitor_does_not(self):
        history = self.history()
        for t in (1000, 1100):
            history.record({"a": self.up}, t, 0)
        history.record({"a": self.up}, 3000, 0)  # nur das Dashboard stand
        self.assertEqual((history.summary("a", 0)["uptime"], history.summary("a", 0)["gaps"]), (1, [[1100, 3000]]))
        history.record({"a": self.up}, 5000, 4900)  # Server neu gestartet
        s = history.summary("a", 0)
        self.assertEqual(s["downs"], [[3000, 4900, sites.OFF]])
        self.assertAlmostEqual(s["uptime"], 100 / 2000)

    def test_checks(self):
        site = {"host": "x.de", "path": "/", "tunnel": False, "port": 80, "behind": None, "strict": False}
        dns, refused = sites.socket.gaierror(-2, "x"), ConnectionRefusedError(111, "Connection refused")
        def check(answers, public=False, **more):
            with mock.patch.object(sites, "request", side_effect=answers) as request, mock.patch.object(sites, "listening", return_value=more.pop("open", True)):
                return sites.attempt({**site, **more}, public), [c.args[0] for c in request.call_args_list]
        self.assertEqual(check([(404, 5)])[0]["up"], True)
        self.assertEqual(check([refused, (200, 5)]), ({"up": True, "status": 200, "ms": 5, "internal": False, "reason": ""}, ["https", "http"]))
        self.assertTrue(check([dns, (200, 5)])[0]["internal"])
        for result, _ in (check([dns], public=True), check([dns], tunnel=True)):
            self.assertIn("DNS", result["reason"])
        self.assertIn("Port 3000", check([(502, 5)], tunnel=True, port=3000, open=False)[0]["reason"])
        with mock.patch.object(sites, "listening", lambda port: port == 80):
            self.assertIn("Apache leitet an Port 8085", sites.diagnose({**site, "behind": 8085}, 503))
        self.assertIn("Zertifikatsprüfung", check([(502, 5)], tunnel=True, strict=True)[0]["reason"])
        self.assertIn("530", check([(530, 5)], tunnel=True, port=None)[0]["reason"])
        self.assertIn("10 Sekunden", check([TimeoutError()], tunnel=True)[0]["reason"])

    def test_routes_stay_while_the_tunnel_is_down(self):
        monitor = sites.Monitor(lambda op: {**self.found, "tunnels": tunnels, "boot": 0})
        monitor.routes_file = os.path.join(TMP, "routes.json")
        tunnels = ["127.0.0.1:1"]
        with mock.patch.object(sites, "local_get", lambda a, p: self.routes if p == "/config" else '{"connectorId": "c", "readyConnections": 4}'):
            monitor.discover()
        self.assertEqual(monitor.tunnels, [{"id": "c", "connections": 4, "routes": 6}])
        tunnels = []
        monitor.discover()
        self.assertEqual(monitor.tunnels, [])
        self.assertIn("fern.de", monitor.sites)


class ServicesTest(unittest.TestCase):
    def test_tiles_from_containers(self):
        spec = importlib.util.spec_from_file_location("services", os.path.join(os.path.dirname(__file__), "..", "deploy", "services.py"))
        services = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(services)
        boxes = [{"Names": "web", "Image": "ghcr.io/x/web:1", "Ports": "0.0.0.0:80->8080/tcp, [::]:80->8080/tcp"},
                 {"Names": "nur-lokal", "Image": "db", "Ports": "127.0.0.1:81->80/tcp"},
                 {"Names": "ohne", "Image": "x", "Ports": "3306/tcp"}, {"Names": "homepage", "Image": "x", "Ports": "0.0.0.0:3->3/tcp"}]
        found = services.entries(map(json.dumps, boxes), "192.0.2.1")
        self.assertEqual(found, [("nur-lokal", {"description": "db", "siteMonitor": "http://127.0.0.1:81"}),
                                 ("web", {"description": "web:1", "siteMonitor": "http://127.0.0.1:80", "href": "http://192.0.2.1:80"})])
        self.assertIn('    - "web":\n        description: "web:1"', services.render(found))
        self.assertIn("Homepage-Doku", services.render([]))


if __name__ == "__main__":
    unittest.main()
