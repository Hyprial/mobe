"""Expose the embedded ASGI app to the test's loopback fault proxy."""

from pathlib import Path
import json
import os
import socket

import uvicorn

from mobe.gui.request.request_http import RequestHttpConfig, RequestHttpServer
from mobe.gui.request.request_http.config import DEFAULT_BUDGETS, _budgets


def main() -> None:
    state = Path(os.environ["HARNESS_STATE_DIR"])
    owner = os.environ["MOBE_OWNER"]
    config = RequestHttpConfig(
        socket_path=state / "daemon.sock",
        owner=owner,
        actor=f"user:{owner}",
        allowed_hosts=("127.0.0.1", "localhost"),
        budgets=_budgets(DEFAULT_BUDGETS),
    )
    request_app = RequestHttpServer(config)
    request_app.start()
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            server = uvicorn.Server(uvicorn.Config(request_app.asgi_app(), access_log=False))
            print(json.dumps({"endpoint": f"http://{host}:{port}", "token": request_app.token}), flush=True)
            server.run(sockets=[listener])
    finally:
        request_app.shutdown()


if __name__ == "__main__":
    main()
