"""Local stand-ins for external systems: an SMTP server and an HTTP server
(serves feed files, receives Teams webhook posts). No network access needed."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading


class FakeSMTP:
    """Minimal SMTP server (EHLO/HELO, MAIL, RCPT, DATA, QUIT, RSET, NOOP).
    Messages are kept in ``self.messages`` as (from, [to], data)."""

    def __init__(self):
        self.messages: list[tuple[str, list[str], str]] = []
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                w = lambda s: self.wfile.write((s + "\r\n").encode())  # noqa: E731
                w("220 fake-smtp ready")
                sender, rcpts = "", []
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    cmd = line.decode(errors="replace").strip()
                    up = cmd.upper()
                    if up.startswith(("EHLO", "HELO")):
                        w("250 fake-smtp")
                    elif up.startswith("MAIL FROM:"):
                        sender, rcpts = cmd[10:].strip(" <>"), []
                        w("250 OK")
                    elif up.startswith("RCPT TO:"):
                        rcpts.append(cmd[8:].strip(" <>"))
                        w("250 OK")
                    elif up == "DATA":
                        w("354 end with .")
                        buf = []
                        while True:
                            ln = self.rfile.readline().decode(errors="replace")
                            if ln.rstrip("\r\n") == ".":
                                break
                            buf.append(ln)
                        outer.messages.append((sender, rcpts, "".join(buf)))
                        w("250 queued")
                    elif up == "QUIT":
                        w("221 bye")
                        return
                    else:
                        w("250 OK")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeHTTP:
    """Serves ``self.files[path] = (status, bytes)`` for GET; records POST bodies in
    ``self.posts[path]`` and answers ``self.post_status`` (default 200)."""

    def __init__(self):
        self.files: dict[str, tuple[int, bytes]] = {}
        self.requests: list[dict] = []
        self.posts: dict[str, list] = {}
        self.post_status = 200
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def do_GET(self):  # noqa: N802
                outer.requests.append({"path": self.path, "headers": dict(self.headers)})
                status, body = outer.files.get(self.path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n)
                try:
                    outer.posts.setdefault(self.path, []).append(json.loads(data))
                except ValueError:
                    outer.posts.setdefault(self.path, []).append(data)
                self.send_response(outer.post_status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
