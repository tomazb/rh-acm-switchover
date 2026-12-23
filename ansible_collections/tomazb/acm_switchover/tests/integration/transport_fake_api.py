"""A server that counts every request that reaches it, for the transport policy of #611.

Both form factors hold the same policy: the HTTP client repeats a read, and never a request that
may already have changed the hub. A mock above the socket cannot show a repeat, so the counts are
taken here, below the client.
"""

from __future__ import annotations

import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import urllib3
from kubernetes.client.exceptions import ApiException
from kubernetes.dynamic import DynamicClient

READS = ("GET", "HEAD")
WRITES = ("DELETE", "PUT", "POST", "PATCH")
# How often a request that is never answered, answered "try again" or broken by TLS is sent.
SENDS = {**dict.fromkeys(READS, 4), **dict.fromkeys(WRITES, 1)}


class CountingApi:
    """`mode` is what every request gets: "drop" (no reply), "redirect" (to a path that answers with
    an empty 200) or a status that is sent with Retry-After."""

    def __init__(self, mode: str | int):
        self.requests: list[tuple[str, str]] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _empty(self, status: int, **headers: str) -> None:
                self.send_response(status)
                for key, value in {**headers, "Content-Length": "0"}.items():
                    self.send_header(key.replace("_", "-"), value)
                self.end_headers()

            def _any(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                api.requests.append((self.command, self.path))
                if mode == "redirect" and self.path != "/moved":
                    self._empty(307, Location="/moved")
                elif mode == "redirect":
                    self._empty(200)
                elif isinstance(mode, int):
                    self._empty(mode, Retry_After="0")
                else:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)

            do_GET = do_HEAD = do_DELETE = do_PUT = do_POST = do_PATCH = _any

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def __enter__(self) -> "CountingApi":
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def send(api_client, method: str, url: str) -> None:
    """One request through the SDK's own REST client."""
    kwargs = {} if method in READS else {"body": {}, "headers": {"Content-Type": "application/json"}}
    try:
        api_client.rest_client.request(method, url, **kwargs)
    except Exception:  # noqa: BLE001 -- only what reached the server counts
        pass


def refused_status(api_client, method: str) -> int | None:
    """The status one request is refused with, or None if its reply was accepted.

    kubernetes 37 judges the status above its REST client, so this sends through the dynamic client.
    """
    dynamic = DynamicClient(api_client, discoverer=lambda *_args: None)
    try:
        dynamic.request(method, "/restores", body=None if method in READS else {})
    except ApiException as exc:
        return exc.status
    return None


def tls_connects(api_client, method: str) -> int:
    """How often one request connects when every TLS handshake fails, as while an API server restarts."""
    connects = []

    class Failing(urllib3.connection.HTTPConnection):
        def connect(self):
            connects.append(1)
            raise ssl.SSLEOFError("synthetic")

    api_client.rest_client.pool_manager.connection_from_url("http://fake.invalid").ConnectionCls = Failing
    send(api_client, method, "http://fake.invalid/restores")
    return len(connects)


def assert_only_reads_are_repeated(api_client_for) -> None:
    """`api_client_for(url)` builds the client under test for a server."""
    for mode in ("drop", 429, 503):
        for method, sends in SENDS.items():
            with CountingApi(mode) as api:
                send(api_client_for(api.url), method, api.url + "/restores")
                assert api.requests == [(method, "/restores")] * sends, (mode, method)
    # urllib3 counts a TLS failure apart from the other ones, and ignores the method there.
    for method, sends in SENDS.items():
        assert tls_connects(api_client_for("http://fake.invalid"), method) == sends, ("tls", method)
    # An API server redirects no resource request, so a redirect is an error and is not followed.
    for method in SENDS:
        with CountingApi("redirect") as api:
            assert refused_status(api_client_for(api.url), method) == 307, method
            assert api.requests == [(method, "/restores")], method
