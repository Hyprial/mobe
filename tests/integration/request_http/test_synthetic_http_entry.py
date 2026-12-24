"""Synthetic declaration eligibility over a real isolated daemon and embedded ASGI.

The daemon subprocess loads synthetic declarations through ``sitecustomize``.
The embedded app loads the same fixture for the duration of the test.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import runpy
import sys
import textwrap
from types import ModuleType

import pytest

from mobe.kernel import daemon_request_once

from tests.integration.request_http.conftest import (
    ACTOR,
    DaemonProcess,
    Isolation,
    running_http,
)

OTHER = "agent:h01-owner:h01-node:other"
PROBE_NAMES = {
    "synthetic.echo",
    "synthetic.internal",
    "synthetic.hidden",
    "synthetic.write",
}

_PROBE = textwrap.dedent(
    '''
    """Test-only synthetic declarations; no business handler is copied."""
    from __future__ import annotations

    from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

    _PARAMS = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "additionalProperties": False,
    }
    _RESULT = {
        "type": "object",
        "properties": {
            "ok": {"const": True},
            "value": {"type": "string"},
            "seen": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["ok", "value", "seen"],
        "additionalProperties": False,
    }
    _ERRORS = (MethodError(ipc_errors.DAEMON_ERROR),)


    def _echo(app, params, **_kwargs):
        return {
            "ok": True,
            "value": str(params.get("value", "")),
            "seen": sorted(str(key) for key in params),
        }


    def _spec(name, owner, audience, *, exposed, mutates=False):
        return MethodSpec(
            name=name,
            owner=owner,
            params_schema=_PARAMS,
            result_schema=_RESULT,
            errors=_ERRORS,
            mode="unary",
            mutates=mutates,
            retry="never" if mutates else "safe",
            audience=audience,
            http_exposed=exposed,
            http_binding=None,
            confirmation="none",
            idempotency=IdempotencySpec(mode="never" if mutates else "safe"),
        )


    SYNTHETIC_BINDINGS = (
        (_spec("synthetic.echo", "synthetic.probe", ("local-operator",), exposed=True), _echo),
        (_spec("synthetic.internal", "synthetic.probe", ("internal",), exposed=True), _echo),
        (_spec("synthetic.hidden", "synthetic.probe", ("local-operator",), exposed=False), _echo),
        (
            _spec(
                "synthetic.write",
                "synthetic.probe",
                ("local-operator",),
                exposed=True,
                mutates=True,
            ),
            _echo,
        ),
    )
    '''
).lstrip()

_DECLARATIONS_HOOK = textwrap.dedent(
    '''

    import mobe.kernel as _kernel

    _PACKAGED = _kernel.daemon_request_declarations


    def _declarations():
        packaged = _PACKAGED()
        names = {entry["name"] for entry in packaged}
        catalog = _registry.export_catalog(_registry.METHOD_REGISTRY.specs, metaschema=False)
        added = [entry for entry in catalog["methods"] if entry["name"] not in names]
        return [*packaged, *added]


    _kernel.daemon_request_declarations = _declarations
    '''
)

_SITECUSTOMIZE = textwrap.dedent(
    '''
    """Extend the frozen registry and the packaged declarations only inside the test subprocesses."""
    from mobe.core.edge.api.request_catalog import registry as _registry
    import mobe.core.edge.api.request_catalog as _package
    from synthetic_probe import SYNTHETIC_BINDINGS


    def _extended():
        existing = [
            (
                binding.spec,
                binding.handler,
                binding.param_error,
            )
            for name in _registry.METHOD_REGISTRY.names
            for binding in (_registry.METHOD_REGISTRY.get(name),)
        ]
        return _registry.MethodRegistry.from_bindings(
            (*existing, *SYNTHETIC_BINDINGS)
        )


    _REGISTRY = _extended()
    _registry.METHOD_REGISTRY = _REGISTRY
    _registry.BUILD_REGISTRY = _extended
    _package.METHOD_REGISTRY = _REGISTRY
    '''
).lstrip() + _DECLARATIONS_HOOK


def _write_probe(root: Path) -> Path:
    root.mkdir(mode=0o700)
    (root / "synthetic_probe.py").write_text(_PROBE, encoding="utf-8")
    (root / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    return root


@contextmanager
def synthetic_declarations(probe: Path):
    from mobe import kernel
    from mobe.core.edge.api import request_catalog
    from mobe.core.edge.api.request_catalog import registry
    from mobe.gui.request.request_http import app, server

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(registry, "METHOD_REGISTRY", registry.METHOD_REGISTRY)
        patch.setattr(registry, "BUILD_REGISTRY", registry.BUILD_REGISTRY)
        patch.setattr(request_catalog, "METHOD_REGISTRY", request_catalog.METHOD_REGISTRY)
        patch.setattr(kernel, "daemon_request_declarations", kernel.daemon_request_declarations)
        bindings = probe / "synthetic_probe.py"
        if bindings.is_file():
            fixture = ModuleType("synthetic_probe")
            fixture.__dict__.update(runpy.run_path(str(bindings)))
            patch.setitem(sys.modules, "synthetic_probe", fixture)
        runpy.run_path(str(probe / "sitecustomize.py"))
        patch.setattr(app, "daemon_request_declarations", kernel.daemon_request_declarations)
        patch.setattr(server, "daemon_request_declarations", kernel.daemon_request_declarations)
        yield


def test_declaration_only_synthetic_read_and_write_are_callable_over_real_http(
    isolation: Isolation, tmp_path: Path
) -> None:
    probe = _write_probe(tmp_path / "synthetic")
    daemon = DaemonProcess(isolation, pythonpath=probe)
    daemon.start()
    try:
        declared = daemon_request_once(
            "daemon.catalog", {}, socket_path=isolation.socket_path, timeout=5
        )
        assert PROBE_NAMES <= {item["name"] for item in declared["methods"]}

        with synthetic_declarations(probe), running_http(isolation) as http:
            status, _, catalog = http.request("GET", "/daemon/request")
            assert status == 200, catalog
            methods = {item["name"]: item for item in catalog["methods"]}
            echo = methods["synthetic.echo"]
            default_binding = {
                "identity": {"mode": "none", "param": None},
                "readiness": None,
            }
            assert echo["state"] == "available"
            assert echo["httpBinding"] == default_binding
            assert echo["paramsSchema"]["additionalProperties"] is False
            assert set(methods).isdisjoint({"synthetic.internal", "synthetic.hidden"})
            write = methods["synthetic.write"]
            assert write["mutates"] is True and write["retry"] == "never"
            status, _, payload = http.request(
                "POST", "/daemon/request/synthetic.write", body={"value": "write"}
            )
            assert (status, payload["dispatch"]) == (200, "dispatched")
            assert payload["result"] == {"ok": True, "value": "write", "seen": ["value"]}

            status, _, payload = http.request(
                "POST", "/daemon/request/synthetic.echo", body={"value": "hello"}
            )
            assert status == 200, payload
            assert payload["dispatch"] == "dispatched"
            assert payload["result"] == {
                "ok": True,
                "value": "hello",
                "seen": ["value"],
            }

            # No selector is inferred from a caller-looking body field: the
            # declared schema rejects extras before any daemon dispatch.
            for extra in ("actor", "from", "caller"):
                status, _, payload = http.request(
                    "POST",
                    "/daemon/request/synthetic.echo",
                    body={"value": "x", extra: OTHER},
                )
                assert (status, payload["code"], payload["dispatch"]) == (
                    400,
                    "INVALID_ARGUMENT",
                    "not-dispatched",
                )

            for name in ("synthetic.internal", "synthetic.hidden"):
                status, _, payload = http.request(
                    "POST", f"/daemon/request/{name}", body={}
                )
                assert (status, payload["code"]) == (404, "METHOD_NOT_FOUND")

            status, _, payload = http.request(
                "POST", "/daemon/request/conversations.list", body={"from": OTHER}
            )
            assert (status, payload["code"], payload["dispatch"]) == (
                400,
                "INVALID_ARGUMENT",
                "not-dispatched",
            )
            status, _, payload = http.request(
                "POST", "/daemon/request/message.query", body={"view": "inbox", "from": OTHER}
            )
            assert status == 200 and payload["result"]["actor"] == ACTOR

            status, _, document = http.request("GET", "/openapi.json")
            assert status == 200
            operation = document["paths"]["/daemon/request/synthetic.echo"]["post"]
            assert operation["x-mobe-http-binding"] == default_binding
            assert operation["requestBody"]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/params.synthetic.echo"
            }
            components = document["components"]["schemas"]
            assert components["params.synthetic.echo"] == echo["paramsSchema"]
            assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/success.synthetic.echo"
            }
            assert components["success.synthetic.echo"]["properties"]["result"] == {
                "$ref": "#/components/schemas/result.synthetic.echo"
            }
            assert components["result.synthetic.echo"] == echo["resultSchema"]
            write_operation = document["paths"]["/daemon/request/synthetic.write"]["post"]
            assert write_operation["x-mobe-call-profile"] == "write"
            assert write_operation["x-mobe-mutates"] is True
            assert write_operation["x-mobe-retry"] == "never"
            assert "/docs" not in document["paths"]
    finally:
        daemon.stop()
