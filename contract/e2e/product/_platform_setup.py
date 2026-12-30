"""Isolated SDK onboarding and scope observations using the E2E-011 account service."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import runpy
from threading import Lock
from urllib.parse import urlparse

from _fake_lark import FAKE_APP_ID, FAKE_APP_SECRET, FakeLark, assert_isolated_app_id


class SetupService(FakeLark):
    def __init__(self):
        super().__init__()
        self._lock = Lock()
        self.choice = "pending"
        self.granted = False
        self.scope_reads = 0
        self.tenant_scopes = []
        self.started = self.polled = self.accepted = self.refused = 0

    def choose(self, choice):
        if choice not in {"pending", "deny", "accept"}:
            raise ValueError("unknown decision")
        with self._lock:
            self.choice = choice
        return self.snapshot()

    def snapshot(self):
        with self._lock:
            return {"started": self.started, "polled": self.polled, "accepted": self.accepted,
                    "refused": self.refused, "granted": self.granted,
                    "scopeReads": self.scope_reads, "tenantScopes": list(self.tenant_scopes)}

    def registration(self, method, result):
        with self._lock:
            if method == "begin":
                self.started += 1
                return {**result, "interval": 0.25,
                        "verification_uri_complete": "https://accounts.feishu.cn/authorize?user_code=fixture"}
            if method != "poll":
                return result
            self.polled += 1
            if self.choice == "deny":
                self.refused += 1
                return {"error": "access_denied", "error_description": "denied"}
            if self.choice != "accept":
                return {"error": "authorization_pending"}
            self.accepted += 1
            self.granted = True
            self.scope_reads = 0
            self.tenant_scopes = []
            return {"client_id": FAKE_APP_ID, "client_secret": FAKE_APP_SECRET}

    def respond(self, method, path, query, body, content_type=""):
        status, value = super().respond(method, path, query, body, content_type)
        if method == "GET" and path == "/open-apis/application/v6/scopes" and status == 200 and value.get("code") == 0:
            with self._lock:
                if self.granted:
                    value["data"]["scopes"] = [
                        {"scope_name": key, "scope_type": "tenant", "grant_status": 1}
                        for key in ("im:message", "im:message.group_at_msg:readonly")
                    ]
                    self.tenant_scopes = [s["scope_name"] for s in value["data"]["scopes"]
                                          if s["scope_type"] == "tenant" and s["grant_status"] == 1]
                    self.scope_reads += 1
        return status, value


@contextmanager
def accounts(service):
    assert_isolated_app_id(FAKE_APP_ID)
    path = Path(__file__).resolve().parents[1] / "run-lark-app-onboarding.py"
    server, stub, origin = runpy.run_path(str(path))["start_stub"]()
    try:
        assert urlparse(origin).hostname == "127.0.0.1"
        original = stub.respond

        def respond(path, form):
            result = original(path, form)
            return service.registration(form["action"][0], result)

        stub.respond = respond
        yield {"accounts": origin}
    finally:
        server.shutdown()
        server.server_close()
