"""Exercise the demo over loopback, including rejection before a write."""

import io
import json
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from http.client import HTTPConnection

from server import make_server


SUBMIT = dict(action="submit", key="first_001", study="payments", buyer="avery")
REPLY = dict(action="reply", id="Q001", kind="interested", lost=False)
WEBHOOK = dict(action="webhook", id="Q001", kind="interested", event="delivery_01", sent=0)
CRASH = dict(action="crash", id="Q001", kind="interested", point="after_write")
RESTART = dict(action="restart")
DECIDE = dict(action="decide", id="Q001", decision="interested")
RESOLVE = dict(action="resolve", id="Q001", account="capital.juniper.example")


class ServerTests(unittest.TestCase):
    def setUp(self):
        server = make_server()
        self.host, self.port = server.server_address
        self.assertEqual(self.host, "127.0.0.1")
        self.authority = f"{self.host}:{self.port}"
        self.origin = "http://" + self.authority
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.cookie = self.start_session()

    def request(self, method, path, status=200, body=None, headers=None):
        conn = HTTPConnection(self.host, self.port, timeout=3)
        try:
            conn.request(method, path, body, headers or {})
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, path)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
            if status >= 400 or path.startswith("/api/"):
                self.assertEqual(response.headers.get_content_type(), "application/json")
                data = json.loads(data)
                self.assertIsInstance(data, dict)
                if status >= 400:
                    self.assertEqual(set(data), {"error"})
                    self.assertIsInstance(data["error"], str)
            return response.headers, data
        finally:
            conn.close()

    def start_session(self):
        headers, state = self.request("GET", "/api/state")
        self.assertEqual(state["leads"], [])
        self.assertIsNone(state["result"])
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        if not hasattr(self, "generations"):
            self.generations = {}
        key = cookie.split(";", 1)[0]
        self.generations[key] = state["generation"]
        return key

    def state(self, cookie=None):
        return self.request("GET", "/api/state", headers={"Cookie": cookie or self.cookie})[1]

    def post(self, payload, status=200, **changes):
        headers = {"Origin": self.origin, "Cookie": self.cookie, "Content-Type": "application/json"}
        headers.update(changes)
        cookie = headers.get("Cookie")
        headers.setdefault("X-Demo-Generation", self.generations.get(cookie))
        body = payload if isinstance(payload, bytes) else json.dumps(payload)
        outcome = self.request("POST", "/api/action", status, body,
                            {k: v for k, v in headers.items() if v is not None})[1]
        if status == 200:
            self.generations[cookie] = outcome["generation"]
        return outcome

    def test_lost_confirmation_then_explicit_retry(self):
        initial = self.post(SUBMIT)
        error = self.post(dict(REPLY, lost=True), 503)
        self.assertEqual(error, {"error": "Confirmation lost. Retry the same reply."})
        committed = self.state()
        self.assertIsNone(committed["result"])
        self.assertEqual(committed["stats"]["writes"], initial["stats"]["writes"] + 1)
        self.assertEqual(committed["leads"][0]["status"], "interested")
        self.assertEqual(committed["leads"][0]["owner"], initial["leads"][0]["owner"])
        retried = self.post(REPLY)
        self.assertIs(retried["result"]["duplicate"], True)
        self.assertEqual(retried["result"]["writes"], 0)
        self.assertEqual(retried["leads"], committed["leads"])
        self.assertEqual(retried["stats"], committed["stats"])
        meeting = self.post(dict(action="meeting", id="Q001"))
        self.assertEqual(meeting["stats"]["meetings"], 1)

    def test_webhook_and_duplicate_delivery(self):
        before = self.post(SUBMIT)
        first = self.post(WEBHOOK)
        self.assertEqual(first["leads"][0]["status"], "interested")
        self.assertEqual(first["ledger"][-1]["via"], "webhook")
        self.assertEqual(first["stats"]["writes"], before["stats"]["writes"] + 1)
        again = self.post(WEBHOOK)
        self.assertEqual(again["ledger"][-1]["type"], "duplicate")
        self.assertEqual(again["stats"]["writes"], first["stats"]["writes"])

    def test_worker_conflict_and_restart(self):
        first = self.post(SUBMIT)
        down = self.post(CRASH)
        self.assertEqual(down["worker"], {"up": False, "pending": 1})
        self.assertEqual(down["stats"]["writes"], first["stats"]["writes"] + 1)
        for payload in (WEBHOOK, CRASH, RESOLVE, REPLY, DECIDE):
            with self.subTest(payload=payload):
                error = self.post(payload, 409)
                self.assertEqual(error, {"error": "The background job stopped. Restart it to finish the reply."})
                self.assertEqual(self.state()["stats"]["writes"], down["stats"]["writes"])
        up = self.post(RESTART)
        self.assertEqual(up["worker"], {"up": True, "pending": 0})
        self.assertEqual(up["leads"][0]["status"], "interested")
        self.assertEqual(up["stats"]["writes"], down["stats"]["writes"])

    def test_resolve_account(self):
        held = self.post(dict(SUBMIT, buyer="rowan"))
        candidates = held["leads"][0]["candidates"]
        self.assertGreaterEqual(len(candidates), 2)
        chosen = candidates[0]
        saved = self.post(dict(RESOLVE, account=chosen["domain"]))
        self.assertEqual(saved["leads"][0]["owner"], chosen["owner"])
        self.assertEqual(saved["ledger"][-1]["via"], "reviewer")
        self.assertEqual(saved["stats"]["writes"], held["stats"]["writes"] + 1)

    def test_new_actions_require_local_session(self):
        self.post(SUBMIT)
        before = self.state()
        for payload in (WEBHOOK, CRASH, RESTART, RESOLVE, DECIDE):
            for change in ({"Host": "example.invalid"}, {"Origin": "http://example.invalid"},
                           {"Cookie": None, "X-Demo-Generation": before["generation"]}):
                with self.subTest(action=payload["action"], headers=list(change)):
                    self.post(payload, 403, **change)
            self.post(payload, 409, **{"X-Demo-Generation": None})
            self.assertEqual(self.state()["stats"]["writes"], before["stats"]["writes"])
        self.assertEqual(self.state(), before)

    def test_reset_drops_pending_work_and_rejects_stale_tab(self):
        old_generation = self.post(SUBMIT)["generation"]
        down = self.post(dict(CRASH, point="before_write"))
        self.assertEqual(down["worker"], {"up": False, "pending": 1})
        cleared = self.post(dict(action="reset"))
        self.assertNotEqual(cleared["generation"], old_generation)
        self.assertEqual(cleared["worker"], {"up": True, "pending": 0})
        self.assertEqual(cleared["stats"]["writes"], 0)
        self.post(dict(SUBMIT, buyer="rowan"))
        before = self.state()
        for payload in (WEBHOOK, CRASH, RESTART, RESOLVE, DECIDE):
            with self.subTest(action=payload["action"]):
                error = self.post(payload, 409, **{"X-Demo-Generation": old_generation})
                self.assertEqual(error, {"error": "Session changed. Reload before continuing."})
                self.assertEqual(self.state(), before)

    def test_new_actions_reject_malformed_bodies(self):
        self.post(SUBMIT)
        before = self.state()
        for payload in (WEBHOOK, CRASH, RESTART, RESOLVE, DECIDE):
            self.post(dict(payload, lost=True), 400)
            self.post(dict(payload, extra=""), 400)
        for sent in (True, False, -1, 1.5, float("nan"), float("inf"), "0", None, [], {}):
            self.post(dict(WEBHOOK, sent=sent), 400)
        for payload in (dict(WEBHOOK, event="short"), dict(WEBHOOK, event="bad event"),
                        dict(WEBHOOK, event="a" * 65), dict(WEBHOOK, kind="unknown"),
                        dict(CRASH, point=False), dict(CRASH, point="during_write"),
                        dict(CRASH, kind="uncertain"), dict(RESOLVE, account=None),
                        dict(WEBHOOK, id=1), dict(WEBHOOK, id="Q1"), dict(RESTART, id="Q001")):
            self.post(payload, 400)
        self.post(json.dumps(WEBHOOK).encode()[:-1] + b', "sent": 1}', 400)
        self.post(json.dumps(WEBHOOK).encode().ljust(4097), 413)
        self.assertEqual(self.state(), before)

    def test_refused_reset_preserves_eviction_order(self):
        a, b = self.cookie, self.start_session()
        sessions = [a, b] + [self.start_session() for _ in range(62)]
        for cookie in sessions:
            self.assertTrue(self.state(cookie)["generation"] == self.generations[cookie])
        self.post({"action": "reset"}, 409, Cookie=a, **{"X-Demo-Generation": None})
        self.start_session()  # Probe B before recreating the evicted session A.
        self.assertTrue(self.state(b)["generation"] == self.generations[b], "B was evicted before A")
        self.assertTrue(self.state(a)["generation"] != self.generations[a], "A was retained")

    def test_decide_interested_then_meeting(self):
        self.post(SUBMIT)
        held = self.post(dict(REPLY, kind="uncertain"))
        decided = self.post(DECIDE)
        self.assertEqual(decided["leads"][0]["decided"]["decision"], "interested")
        self.assertIsNone(decided["leads"][0]["hold"])
        self.assertEqual(decided["stats"]["writes"], held["stats"]["writes"] + 1)
        event = decided["ledger"][-1]
        self.assertEqual((event["type"], event["via"], event["writes"]), ("decide", "reviewer", 1))
        self.assertEqual(self.post(DECIDE)["result"]["writes"], 0)
        self.post(dict(DECIDE, decision="not_now"), 409)
        self.assertEqual(self.post(dict(action="meeting", id="Q001"))["stats"]["meetings"], 1)

    def test_decide_not_now_and_invalid_decisions(self):
        self.post(SUBMIT)
        self.post(DECIDE, 409)
        self.post(dict(REPLY, kind="uncertain"))
        before = self.state()
        for invalid in (True, 1, None, "", "maybe", [], {}):
            self.post(dict(DECIDE, decision=invalid), 400)
        self.post(dict(action="decide", id="Q001"), 400)
        self.assertEqual(self.state(), before)
        decided = self.post(dict(DECIDE, decision="not_now"))
        self.assertEqual(decided["leads"][0]["status"], "assigned")
        self.post(dict(action="meeting", id="Q001"), 409)
        self.assertEqual(self.state()["stats"]["meetings"], 0)

    def test_session_isolation_and_reset(self):
        self.post(SUBMIT)
        second = self.start_session()
        self.assertNotEqual(second, self.cookie)
        self.post(SUBMIT, Cookie=second)
        self.post(REPLY)
        self.assertEqual(self.state(second)["leads"][0]["status"], "assigned")
        reset = self.post(dict(action="reset"))
        self.assertEqual(reset, self.state())
        self.assertEqual(reset["leads"], [])
        self.assertEqual(len(self.state(second)["leads"]), 1)
        self.assertEqual(self.post(SUBMIT)["leads"][0]["id"], "Q001")

    def test_simultaneous_replays(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.post, [SUBMIT] * 4))
        self.assertEqual(sum(s["result"]["writes"] for s in results), 1)
        self.assertEqual(len(self.state()["leads"]), 1)

    def test_engine_errors_take_priority_over_loss(self):
        self.post(dict(REPLY, lost=True), 404)
        first = self.post(SUBMIT)
        self.post(dict(SUBMIT, buyer="mira"), 409)
        self.post(dict(action="meeting", id="Q001"), 409)
        self.post(dict(SUBMIT, buyer="unknown"), 400)
        self.assertEqual(self.state()["leads"], first["leads"])

    def test_origin_host_and_cookie(self):
        for change in ({"Host": "example.invalid"}, {"Origin": None}, {"Origin": "null"},
                       {"Origin": self.origin + ".invalid"}, {"Cookie": None},
                       {"Cookie": self.cookie + "x"}, {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(change=list(change)):
                self.post(SUBMIT, 403, **change)
        self.request("GET", "/api/state", 403, headers={"Host": "example.invalid"})
        self.assertEqual(self.state()["leads"], [])

    def test_public_navigation_only_opens_the_static_entry_document(self):
        nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        headers, _ = self.request("GET", "/", headers=nav)
        self.assertIsNone(headers.get("Set-Cookie"))
        self.request("GET", "/api/state", 403, headers=nav)
        self.request("GET", "/app.js", 403, headers=nav)
        self.request("GET", "/", 403, headers={**nav, "Sec-Fetch-Dest": "iframe"})
        self.request("GET", "/", 403, headers={**nav, "Sec-Fetch-Mode": "cors"})
        self.request("GET", "/", 403, headers={**nav, "Host": "example.invalid"})
        self.post(SUBMIT, 403, **nav)
        self.assertEqual(self.state()["leads"], [])

    def test_invalid_json_and_shapes_cannot_reset_or_write(self):
        self.post(SUBMIT)
        before = self.state()
        for body in (b"", b"[]", b"null", b"{}{}", b"\xff", b'{"action":"reset", "action":"reset"}',
                     b'{"action":"reset","x":NaN}', b"[" * 1500 + b"]" * 1500, {}, {"action": []},
                     {"action": "win"}, {"action": "reset", "lost": False},
                     dict(SUBMIT, lost=True), dict(REPLY, lost=1), dict(REPLY, lost="false"),
                     dict(REPLY, kind=None), dict(REPLY, text="extra")):
            with self.subTest(body=str(body)[:40]):
                self.post(body, 400)
        self.assertEqual(before, self.state())

    def test_content_limits(self):
        for media in (None, "text/plain", "application/jsonp", "application/json; charset=utf-16"):
            self.post(SUBMIT, 415, **{"Content-Type": media})
        self.post(SUBMIT, 415, **{"Content-Encoding": "gzip"})
        valid = json.dumps(SUBMIT).encode()
        # Repeated early closes can otherwise lose the rejection on Windows.
        for _ in range(8):
            self.post(valid.ljust(4097), 413)
        self.assertEqual(self.state()["leads"], [])
        self.post(valid.ljust(4096), **{"Content-Type": "application/json; charset=UTF-8"})

    def test_unexpected_bodies_and_ambiguous_session(self):
        self.request("GET", "/api/state", 400, body=b"unexpected")
        self.post(SUBMIT, 417, Expect="100-continue")
        self.post(SUBMIT, 403, Cookie=self.cookie + "; " + self.cookie)
        self.assertEqual(self.state()["leads"], [])

    def test_framing_and_repeated_headers(self):
        body = json.dumps(SUBMIT)
        length = f"Content-Length: {len(body)}\r\n"
        head = (f"POST /api/action HTTP/1.1\r\nHost: {self.authority}\r\nOrigin: {self.origin}\r\n"
                f"Cookie: {self.cookie}\r\nContent-Type: application/json\r\n")
        for extra, expected in [
            ("", 411), (length * 2, 400), ("Content-Length: +2\r\n", 400),
            ("Content-Length: 4096\r\n", 400), ("Content-Length: 999999999999\r\n", 413),
            (length + "Transfer-Encoding: chunked\r\n", 400),
            (length + "Content-Type: application/json\r\n", 415),
            (length + f"Origin: {self.origin}\r\n", 403),
            (length + f"Host: {self.authority}\r\n", 403),
        ]:
            with self.subTest(extra=extra), socket.create_connection((self.host, self.port), 3) as sock:
                sock.sendall((head + extra + "\r\n" + body).encode())
                sock.shutdown(socket.SHUT_WR)
                with sock.makefile("rb") as stream:
                    self.assertEqual(int(stream.readline().split()[1]), expected)
        self.assertEqual(self.state()["leads"], [])

    def test_static_files_and_policy(self):
        for path, media in (("/", "text/html"), ("/app.js", "text/javascript"),
                            ("/style.css", "text/css"), ("/sales.js", "text/javascript"),
                            ("/sales.css", "text/css"), ("/folio.svg", "image/svg+xml")):
            headers, data = self.request("GET", path)
            self.assertTrue(data)
            self.assertEqual(headers.get_content_type(), media)
            policy = headers["Content-Security-Policy"]
            for rule in ("default-src 'none'", "connect-src 'self'", "worker-src 'none'",
                         "frame-ancestors 'none'", "script-src 'self'", "img-src 'self'"):
                self.assertIn(rule, policy)
            self.assertNotIn("unsafe", policy)

    def test_tour_and_ledger_files(self):
        for path, media in (("/tour.js", "text/javascript"), ("/tour.css", "text/css"),
                            ("/ledger.js", "text/javascript"), ("/ledger.css", "text/css"),
                            ("/evidence.json", "application/json")):
            with self.subTest(path=path):
                headers, data = self.request("GET", path)
                self.assertEqual(headers.get_content_type(), media)
                self.assertTrue(data)
                self.assertIsNone(headers.get("Set-Cookie"))
                if media == "application/json":
                    self.assertTrue(json.loads(data))
        for path in ("/ledger.sql", "/tour.js?x=1", "/evidence.json/", "/schema.sql"):
            self.request("GET", path, 404)

    def test_paths_and_logging(self):
        with redirect_stderr(io.StringIO()) as log:
            for path in ("/server.py", "/fixtures.json", "/index.html", "/../engine.py",
                         "/%2e%2e/server.py", "//api/state", "/api/State", "/?buyer=example"):
                self.request("GET", path, 404)
            self.request("PUT", "/api/action", 405)
            self.request("GET", "/api/action", 405)
            self.post(SUBMIT)
        self.assertEqual(log.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
