from __future__ import annotations

import logging
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

LOGGER = logging.getLogger("wager_bot.health")


class _HealthHandler(BaseHTTPRequestHandler):
    def _send_health_response(self, include_body: bool) -> None:
        request_path = self.path.split("?", 1)[0]
        if request_path not in {"/", "/healthz"}:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        body = b'{"status":"ok","service":"lookout-wager-bot"}\n'
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._send_health_response(include_body=True)

    def do_HEAD(self) -> None:
        self._send_health_response(include_body=False)

    def log_message(self, format: str, *args: object) -> None:
        LOGGER.debug("health request: %s", format, *args)


def start_health_server() -> ThreadingHTTPServer:
    raw_port = os.getenv("PORT", "10000")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise SystemExit(f"PORT must be an integer, received {raw_port!r}.") from exc

    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    server.daemon_threads = True
    thread = Thread(
        target=server.serve_forever,
        name="health-server",
        daemon=True,
    )
    thread.start()
    LOGGER.info("Health server listening on port %d.", port)
    return server
