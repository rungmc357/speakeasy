"""The loopback link between the gateway connector and the Speakeasy server process (SPK-682).

Speakeasy's server runs in its own process so a busy gateway (Discord, Telegram, cron, every running
agent sharing one Python lock) can't stall Home and history. A few things only exist inside the
gateway process: Hermes' running-agent table (liveness), the secret/sudo/login prompts an agent turn
blocks on (secure input), and the per-model-call hook (context use). Each side runs one small JSON
server on an ephemeral loopback port and calls the other's named methods.

Every call carries a random token (handed to the child on stdin, never in argv or the environment);
a request without it gets 403. Both ports are loopback only and never published by Tailscale serve
or a tunnel: those front the app port (8795) alone.
"""
from __future__ import annotations

import hmac
import json
import logging
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

logger = logging.getLogger(__name__)

MAX_BODY = 256 * 1024
PATH = "/rpc"


class BridgeError(Exception):
    """The other side couldn't be reached, refused the call, or its method raised."""


class _Handler(BaseHTTPRequestHandler):
    server_version = "SpeakeasyBridge/1"

    def log_message(self, format: str, *args: Any) -> None:  # quiet: agent.log isn't an access log
        return

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:  # noqa: N802
        srv: RpcServer = self.server.owner  # type: ignore[attr-defined]
        supplied = (self.headers.get("Authorization") or "").removeprefix("Bearer ").encode()
        if self.path != PATH or not hmac.compare_digest(supplied, srv.token.encode()):
            self._reply(403, {"error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._reply(413, {"error": "too large"})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            method, args = body["m"], body.get("a") or {}
            fn = srv.handlers[method]
        except (ValueError, KeyError, TypeError):
            self._reply(400, {"error": "bad call"})
            return
        try:
            result = fn(**args)
        except Exception as exc:
            logger.warning("speakeasy: bridge call %s failed: %s", method, type(exc).__name__)
            self._reply(500, {"error": type(exc).__name__})
            return
        self._reply(200, {"r": result})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class RpcServer:
    """Serves ``handlers`` (name -> callable taking keyword args, returning JSON) on 127.0.0.1."""

    def __init__(self, token: str, handlers: dict[str, Callable[..., Any]], name: str = "speakeasy-bridge"):
        self.token = token
        self.handlers = dict(handlers)
        self.httpd = _Server(("127.0.0.1", 0), _Handler)
        self.httpd.owner = self  # type: ignore[attr-defined]
        self.name = name
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{PATH}"

    def start(self) -> "RpcServer":
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.25},
                                       name=self.name, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()


class RpcClient:
    def __init__(self, url: str, token: str):
        self.url, self.token = url, token
        # Never through a proxy: an HTTP(S)_PROXY in the user's environment must not see the token.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, name: str, timeout: float = 5.0, **args: Any) -> Any:
        method = name
        data = json.dumps({"m": method, "a": args}, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                body = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise BridgeError(f"{method}: HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise BridgeError(f"{method}: {type(exc).__name__}") from None
        if not isinstance(body, dict) or "r" not in body:
            raise BridgeError(f"{method}: bad reply")
        return body["r"]
