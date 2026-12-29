"""Loopback HTTP server shared by the standalone walkthrough and PostgreSQL tests."""

import socket
import threading
import time
from contextlib import contextmanager

import httpx
import uvicorn

from backend.api import create_app


@contextmanager
def local_http(stores, clock):
    app = create_app(stores, clock)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(app, log_level="error", proxy_headers=False, lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Local HTTP server failed to start")
                time.sleep(0.01)
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}/v1/", trust_env=False, timeout=15
            ) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError("Local HTTP server failed to stop")


def headers(actor="alice", key=None, revision=None):
    value = {"X-Demo-Actor": actor}
    if key is not None:
        value["Idempotency-Key"] = key
    if revision is not None:
        value["If-Match"] = f'"{revision}"'
    return value
