"""The relay waits as long as the pinned catalog declares for the called method.

Decision (2026-12-10): a catalog method carrying ``timeoutSeconds`` is relayed
with that deadline plus 5 s, so request_http answers with its own timeout
envelope before the host gives up; a method without it keeps
``upstream_request_seconds``. The daemon driver relays through this same path
(an ASGI transport onto the in-process request_http), so this is the deadline
the browser actually meets.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mobe.gui.host.envelope import HostFailure
from mobe.gui.host.upstream import _catalog_methods
from tests.shell.gui.host.support import (
    FakeUpstream, Opened, catalog_payload, json_response, method_success, ready_payload, run_gateway,
)


def _catalog() -> dict[str, Any]:
    payload = catalog_payload()
    payload["methods"] = [
        *payload["methods"],
        {"name": "org.join", "state": "available", "callable": True, "mutates": True, "timeoutSeconds": 60},
    ]
    return payload


def _relayed_timeouts(method: str) -> list[float]:
    seen: list[float] = []

    def answer(request: httpx.Request, _: bytes) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return json_response(200, method_success(request.url.path.rsplit("/", 1)[-1]))

    upstream = FakeUpstream(catalog=_catalog(), method=answer)

    async def scenario(gateway) -> Any:
        opened = await gateway.open()
        return await gateway.call(f"/daemon/request/{method}", method="POST", body={}, headers=opened.headers())

    reply = run_gateway(scenario, upstream=upstream)
    assert reply.status == 200, reply.json
    return seen


def test_a_declared_method_is_relayed_with_its_deadline_plus_the_margin() -> None:
    assert _relayed_timeouts("org.join") == [65.0]


def test_an_undeclared_method_keeps_the_host_default() -> None:
    assert _relayed_timeouts("agent.create") == [15.0]


@pytest.mark.parametrize("value", [0, 121, 1.5, "60", True, None])
def test_a_catalog_deadline_outside_the_range_is_a_catalog_mismatch(value) -> None:
    method = {"name": "org.join", "state": "available", "callable": True, "mutates": True, "timeoutSeconds": value}
    with pytest.raises(HostFailure, match="timeoutSeconds") as error:
        _catalog_methods([method])
    assert error.value.code == "UPSTREAM_CONTRACT_MISMATCH"


def test_session_refresh_repins_the_declared_deadline() -> None:
    old_catalog = _catalog()
    del old_catalog["methods"][-1]["timeoutSeconds"]
    upstream = FakeUpstream(catalog=old_catalog)

    async def scenario(gateway) -> None:
        opened = await gateway.open()
        path = "/daemon/request/org.join"
        first = await gateway.call(path, method="POST", body={}, headers=opened.headers())
        assert first.status == 200

        updated = _catalog()
        updated.update(catalogDigest="updated-catalog", declarationDigest="updated-declaration")
        upstream.catalog = updated
        upstream.ready = ready_payload(catalog={
            "fresh": True, "catalogDigest": updated["catalogDigest"], "declarationDigest": updated["declarationDigest"],
        })
        reply = await gateway.call("/daemon/session", method="POST", body={}, headers=opened.headers())
        assert reply.status == 200
        refreshed = Opened(reply)
        assert refreshed.session["catalog"]["digest"] == "updated-catalog"
        retired = await gateway.call(path, method="POST", body={}, headers=opened.headers())
        assert retired.status == 401
        second = await gateway.call(path, method="POST", body={}, headers=refreshed.headers())
        assert second.status == 200
        assert [(r.headers["x-mobe-catalog-digest"], r.extensions["timeout"]["read"]) for r in upstream.posts()] == [
            (old_catalog["catalogDigest"], 15.0), ("updated-catalog", 65.0),
        ]

    run_gateway(scenario, upstream=upstream)
