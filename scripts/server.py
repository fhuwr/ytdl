"""Локальный приём ссылок от расширения браузера."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 4417
ORIGIN = "chrome-extension://helcggknmehblihlbjeefbbgcmjkfkhl"  # принимаем только наше расширение


def start(add, status):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.headers.get("Origin") != ORIGIN or self.headers.get("Host") != f"127.0.0.1:{PORT}":
                return self.send_error(403)
            try:
                size = min(int(self.headers.get("Content-Length", 0)), 10000)
                data = json.loads(self.rfile.read(size))
                ids = data["ids"] if self.path == "/status" else [data["id"]]
                if not all(re.fullmatch(r"[\w-]{11}", v, re.ASCII) for v in ids):
                    raise ValueError(ids)
            except (ValueError, KeyError, TypeError):
                return self.send_error(400)
            result = status(ids) if self.path == "/status" else add(ids[0])
            body = json.dumps({"result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
