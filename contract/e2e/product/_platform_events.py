"""The repository's loopback Lark gateway for an isolated desktop and its adapter worker."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _fake_lark import FAKE_APP_ID, FAKE_APP_SECRET, FakeLark, assert_isolated_app_id
from _fake_lark_ws import FakeLarkEvents, FakeLarkEventsError, ack_status, message_receive_event
from _platform_setup import SetupService, accounts


def emit(result: dict) -> None:
    print(json.dumps(result), flush=True)


def exercise() -> None:
    assert os.environ.get("MOBE_NETWORK_ISOLATED") == "1"
    assert_isolated_app_id(FAKE_APP_ID)
    setup = sys.argv[1:] == ["--onboarding"]
    assert setup or not sys.argv[1:]
    instance = SetupService() if setup else FakeLark()
    registration = accounts(instance) if setup else nullcontext({})
    with instance as service, FakeLarkEvents() as events, registration as extra:
        service.attach_events(events.url)
        environment = service.environment()
        endpoint = environment["MOBE_LARK_BASE_URL"]
        assert all(urlparse(url).hostname == "127.0.0.1" for url in (endpoint, events.url))
        emit({"base": endpoint, "id": FAKE_APP_ID, "sample": FAKE_APP_SECRET, **extra})
        for line in sys.stdin:
            action = line.strip()
            if setup and action in {"deny", "pending", "accept"}:
                emit(service.choose(action))
            elif action == "stopped":
                try:
                    events.wait_for_connection(timeout=0.5)
                except FakeLarkEventsError:
                    closed = True
                else:
                    closed = False
                if setup:
                    attempts = sum(n for route, n in service.state.hits.items()
                                   if route.startswith("POST /open-apis/im/v1/messages"))
                    emit({**service.snapshot(), "closed": closed, "sent": max(attempts, len(service.state.sent)),
                          "endpoints": service.hits("POST /callback/ws/endpoint")
                          + service.hits("GET /callback/ws/endpoint")})
                else:
                    emit({"closed": closed})
            elif action in {"first", "second"}:
                events.wait_for_connection(timeout=15)
                events.deliver(message_receive_event(text="route-" + action))
                emit({"ack": ack_status(events.wait_for_ack(timeout=15))})
            else:
                raise RuntimeError("unknown action")
        service.assert_every_emitted_url_is_loopback()
        service.assert_no_unserved_routes()


if __name__ == "__main__":
    exercise()
