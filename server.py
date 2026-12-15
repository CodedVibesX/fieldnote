"""Local demo. Each browser session owns one volatile engine."""

import argparse
import json
import re
import secrets
import socket
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import engine


ROOT = Path(__file__).resolve().parent
FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/sales.js": ("sales.js", "text/javascript"),
    "/sales.css": ("sales.css", "text/css"),
    "/tour.js": ("tour.js", "text/javascript"),
    "/tour.css": ("tour.css", "text/css"),
    "/ledger.js": ("ledger.js", "text/javascript"),
    "/ledger.css": ("ledger.css", "text/css"),
    "/evidence.json": ("evidence.json", "application/json"),
    "/folio.svg": ("folio.svg", "image/svg+xml"),
}
FIELDS = {
    "submit": {"key", "study", "buyer"},
    "reply": {"id", "kind", "lost"},
    "meeting": {"id"},
    "webhook": {"event", "id", "kind", "sent"},
    "crash": {"id", "kind", "point"},
    "restart": set(),
    "resolve": {"id", "account"},
    "decide": {"id", "decision"},
    "reset": set(),
}
MAX_BODY = 4096
MAX_SESSIONS = 64
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; worker-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'none'"
)


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def parse_action(body):
    data = json.loads(body.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError
    action = data.pop("action", None)
    if not isinstance(action, str) or action not in FIELDS:
        raise ValueError
    fields = FIELDS[action]
    if action == "submit" and "focus" in data:
        fields = fields | {"focus"}
    if data.keys() != fields:
        raise ValueError
    lost = data.pop("lost", False)
    if not isinstance(lost, bool):
        raise ValueError
    for key, value in data.items():
        if key == "sent":
            # JSON booleans are not logical ticks, even though bool subclasses int.
            if type(value) is not int or value < 0:
                raise ValueError
        elif not isinstance(value, str) or not value.isascii():
            raise ValueError
    if action == "webhook" and not re.fullmatch("[A-Za-z0-9_]{8,64}", data["event"]):
        raise ValueError
    return action, data, lost


class DemoServer(ThreadingHTTPServer):
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.cookie_name = f"demo_{self.server_port}"
        self.sessions = OrderedDict()
        self.lock = threading.Lock()

    def handle_error(self, request, client_address):
        # Never dump request details or exception values to stderr.
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def respond(self, status, data, media="application/json", cookie=None):
        if media == "application/json" and not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        self.send_response_only(status)
        self.send_header("Content-Type", media + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie:
            self.send_header("Set-Cookie", f"{self.server.cookie_name}={cookie}; Path=/api; HttpOnly; SameSite=Strict")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.close_connection = True

    def fail(self, status, message):
        self.respond(status, {"error": message})
        # A rejected body can still be arriving. Let the client see the error
        # before closing the socket, even on Windows. Never parse discarded data.
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.05)
            for _ in range(8):
                if not self.connection.recv(8192):
                    break
        except OSError:
            pass

    def send_error(self, code, message=None, explain=None):
        # The base handler otherwise echoes request text in an HTML page.
        if code == 501:
            return self.fail(405, "Method not allowed.")
        self.fail(code, "Invalid request.")

    def single(self, header):
        values = self.headers.get_all(header, [])
        return values[0] if len(values) == 1 else None

    def allowed(self):
        if self.single("Host") != self.server.authority:
            return False
        if self.command == "POST" or "Origin" in self.headers:
            if self.single("Origin") != "http://" + self.server.authority:
                return False
        if "Sec-Fetch-Site" in self.headers:
            if self.single("Sec-Fetch-Site") not in ("same-origin", "none"):
                # A link may open the static shell. No data, cookies or embedding.
                return (self.command == "GET" and self.path == "/"
                        and self.single("Sec-Fetch-Site") in ("cross-site", "same-site")
                        and self.single("Sec-Fetch-Mode") == "navigate"
                        and self.single("Sec-Fetch-Dest") == "document")
        return True

    def do_GET(self):
        if not self.allowed():
            return self.fail(403, "Local requests only.")
        if (self.headers.defects or "Transfer-Encoding" in self.headers
                or self.headers.get_all("Content-Length", []) not in ([], ["0"])):
            return self.fail(400, "GET does not accept a body.")
        # The base parser normalizes leading double slashes.
        if self.requestline.split()[1] != self.path:
            return self.fail(404, "Not found.")
        if self.path == "/api/state":
            return self.session()
        if self.path == "/api/action":
            return self.fail(405, "Use POST.")
        if self.path not in FILES:
            return self.fail(404, "Not found.")
        name, media = FILES[self.path]
        path = ROOT / name
        try:
            if path.is_symlink():
                return self.fail(404, "Not found.")
            content = path.read_bytes()
        except OSError:
            return self.fail(404, "Not found.")
        self.respond(200, content, media)

    def do_POST(self):
        if not self.allowed():
            return self.fail(403, "Local requests only.")
        if self.path != "/api/action" or self.requestline.split()[1] != self.path:
            return self.fail(404, "Not found.")
        if "Transfer-Encoding" in self.headers or self.headers.defects:
            return self.fail(400, "Invalid request headers.")
        if "Expect" in self.headers:
            return self.fail(417, "Unsupported expectation.")
        if "Content-Length" not in self.headers:
            return self.fail(411, "Body length required.")
        length = self.single("Content-Length") or ""
        if not re.fullmatch(r"[0-9]+", length):
            return self.fail(400, "Invalid body length.")
        if len(length) > len(str(MAX_BODY)) or int(length) > MAX_BODY:
            return self.fail(413, "Body too large.")
        media = self.single("Content-Type") or ""
        if "Content-Encoding" in self.headers or not re.fullmatch(
            r'application/json(?:[ \t]*;[ \t]*charset=(?:utf-8|"utf-8"))?', media, re.I | re.ASCII
        ):
            return self.fail(415, "Use UTF 8 JSON.")
        try:
            body = self.rfile.read(int(length))
            if len(body) != int(length):
                raise ValueError
            action, payload, lost = parse_action(body)
        except TimeoutError:
            return self.fail(408, "Request timed out.")
        except (ValueError, RecursionError):
            return self.fail(400, "Invalid action body.")
        self.session(action, payload, lost)

    def session(self, action=None, payload=None, lost=False):
        name = self.server.cookie_name + "="
        parts = (self.single("Cookie") or "").split(";")
        tokens = [p.strip()[len(name):] for p in parts if p.strip().startswith(name)]
        token = tokens[0] if len(tokens) == 1 else None
        sessions = self.server.sessions
        cookie = None
        try:
            # Keep session selection, commits and reset atomic. No socket IO under the lock.
            with self.server.lock:
                if token not in sessions:
                    if action:
                        raise PermissionError
                    token = cookie = secrets.token_urlsafe(32)
                    generation, db = secrets.token_hex(12), engine.Engine()
                else:
                    generation, db = sessions[token]
                # A tab displaying old Q001 must never mutate a different Q001 after reset.
                if action and self.single("X-Demo-Generation") != generation:
                    raise engine.Error(409, "Session changed. Reload before continuing.")
                if action == "reset":
                    db = engine.Engine()
                    state = db.state()
                    generation = secrets.token_hex(12)
                elif action:
                    state = db.apply(action, payload)
                else:
                    state = db.state()
                state["generation"] = generation
                # A refusal must not affect eviction. Lost confirmation still commits.
                sessions[token] = (generation, db)
                sessions.move_to_end(token)
                if len(sessions) > MAX_SESSIONS:
                    sessions.popitem(last=False)
        except PermissionError:
            return self.fail(403, "Reload to start a session.")
        except engine.Error as exc:
            return self.fail(exc.status, str(exc))
        except Exception:
            return self.fail(500, "Unable to process the request.")
        if lost:
            return self.fail(503, "Confirmation lost. Retry the same reply.")
        self.respond(200, state, cookie=cookie)


def make_server(port=0):
    return DemoServer(port)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the local demo.")
    parser.add_argument("--port", type=int, default=4643)
    with make_server(parser.parse_args().port) as server:
        print(f"http://{server.authority}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
