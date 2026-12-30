"""Negative controls for the conservative IPC-to-network reachability gate.

Decision (2026-12-03, product rename): ``PRE_RENAME_FINGERPRINTS`` are the
fingerprints of the baseline as it stood under the previous product name
(``origin/dev`` at the rename, the merge parent ``0ca475467e``), in file order.
A fingerprint is the sha256 of the ``root``, ``caller`` and ``boundary`` names,
so it changes when the package does.  ``PRE_RENAME_REFS`` names the refs that
may hold the pre-rename baseline, tried in order: the first parent of a
pull-request merge commit on a shallow CI runner, the base branch on a full
clone, the merge parent of the rename in history.

Decision (2026-12-21, #1357 slice 8 / #1414): ``autoupdate.trigger`` and
``ps`` now dispatch through ``MaintenancePort`` (``_IpcDispatchMixin.autoupdate_trigger``
and ``_StatusViewsMixin.ps``) instead of ``_ipc_*`` private names. The
registry-handler visibility pin keeps both rows and verifies that the
conservative reachability graph still resolves each callback to its exact
concrete producer (ignoring only the ``mobe.core.edge.api.ports`` Protocol
stub).
"""

from __future__ import annotations

import importlib.util
import json
from collections import defaultdict
from pathlib import Path
import subprocess
import sys
import textwrap


ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts/ci/check_network_reachability.py"
CATALOG = "mobe.core.edge.api.request_catalog"
REGISTRY_INVOKE = f"{CATALOG}.registry.MethodRegistry.invoke"
WORKFLOW_CONTROL = f"{CATALOG}.workflow.control"
WORKFLOW_PRODUCERS = "mobe.core.app.application.workflows._WorkflowSurfaceMixin"
IPC_HANDLE = "mobe.core.edge.api.ipc.router._IpcDispatchMixin.handle"
REMOTE_WORKFLOW = "mobe.core.domain.messaging.dispatch.remote"
REMOTE_WIRE_CALL = f"{REMOTE_WORKFLOW}.wire.RemoteWire.call"
SPEC = importlib.util.spec_from_file_location("network_reachability", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)


def _write(root: Path, relative: str, source: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source))


def _fixture(root: Path, *, add_new_path: bool = False) -> None:
    _write(
        root,
        "src/mobe/core/edge/api/ipc/router.py",
        """
        class _IpcDispatchMixin:
            def handle(self):
                return self._ipc_send()
        """,
    )
    _write(
        root,
        "src/mobe/core/app/application/send.py",
        """
        class SendMixin:
            def _ipc_send(self):
                return self._deliver()
            def _deliver(self):
                return self._session.put('key', b'value')
        """,
    )
    _write(
        root,
        "src/mobe/core/edge/adapters/transport/transport/zenoh/transport.py",
        """
        class ZenohTransport:
            def put(self, key, payload):
                return None
        """,
    )
    if add_new_path:
        _write(
            root,
            "src/mobe/core/app/application/extra.py",
            """
            class ExtraMixin:
                def _ipc_send(self):
                    return self._session.query('key', b'value')
            """,
        )
        _write(
            root,
            "src/mobe/core/edge/adapters/transport/transport/session_actor.py",
            """
            class TransportSessionAuthority:
                def query(self, key, payload):
                    return None
            """,
        )


def test_core_without_ipc_root_fails(tmp_path: Path) -> None:
    (tmp_path / "src/mobe/core").mkdir(parents=True)

    report = GATE.scan(tmp_path, baseline=frozenset())

    assert report["status"] == "FAIL"
    assert {row["kind"] for row in report["violations"]} == {"missing-ipc-root"}


def test_transitive_ipc_to_transport_path_is_reported(tmp_path: Path) -> None:
    _fixture(tmp_path)
    report = GATE.scan(tmp_path, baseline=frozenset())
    assert report["status"] == "FAIL"
    violation = report["violations"][0]
    assert violation["kind"] == "network-reachable-from-ipc"
    assert violation["root"].endswith("._IpcDispatchMixin.handle")
    assert violation["boundary"].endswith(".ZenohTransport.put")
    assert violation["path"][0] == violation["root"]
    assert violation["path"][-1] == violation["boundary"]


RUST_TRANSPORT = "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport"
RUST_OPERATIONS = (
    "put", "get", "query", "reconfigure_connect", "subscribe", "declare_queryable",
    "declare_query_handler", "get_liveliness", "declare_liveliness", "observe_liveliness",
)


def test_every_rust_transport_operation_is_seen_from_ipc(tmp_path: Path) -> None:
    calls = "\n".join(f"        self._transport.{name}()" for name in RUST_OPERATIONS)
    methods = "\n".join(f"    def {name}(self):\n        return None" for name in RUST_OPERATIONS)
    _write(tmp_path, "src/mobe/core/edge/api/ipc/router.py", """
        class _IpcDispatchMixin:
            def handle(self):
                return self._ipc_send()
        """)
    _write(tmp_path, "src/mobe/core/app/application/send.py",
           f"class SendMixin:\n    def _ipc_send(self):\n{calls}\n")
    _write(tmp_path, "src/mobe/core/edge/adapters/transport/transport/native/adapter.py",
           f"class RustTransport:\n{methods}\n")

    report = GATE.scan(tmp_path, baseline=frozenset())

    assert {row["boundary"] for row in report["violations"]} == {
        f"{RUST_TRANSPORT}.{name}" for name in RUST_OPERATIONS
    }


def test_injected_orgfs_reaches_storage_implementations_with_a_common_method_name(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _write(tmp_path, "src/mobe/core/edge/api/ipc/router.py", """
        class _IpcDispatchMixin:
            def handle(self):
                return self._ipc_org_spaces()
        """)
    _write(tmp_path, "src/mobe/core/domain/cells/kinds/org/network/service.py", """
        class OrgNetworkService:
            def _ipc_org_spaces(self):
                return self._fs.spaces()
        """)
    _write(tmp_path, "src/mobe/core/edge/adapters/storage/replicated_spaces/extra.py", """
        class ExtraStorage:
            def spaces(self):
                return self._session.put("key", b"value")
        """)
    unrelated = "\n".join(f"class Other{i}:\n    def spaces(self): return ()" for i in range(9))
    _write(tmp_path, "src/mobe/core/app/other_spaces.py", unrelated)

    report = GATE.scan(tmp_path, baseline=frozenset())

    assert any(
        any(step.endswith("extra.ExtraStorage.spaces") for step in finding["path"])
        for finding in report["violations"]
    )


def test_baseline_suppresses_only_the_exact_known_path(tmp_path: Path) -> None:
    _fixture(tmp_path)
    first = GATE.scan(tmp_path, baseline=frozenset())
    known = frozenset({first["violations"][0]["fingerprint"]})
    assert GATE.scan(tmp_path, baseline=known)["status"] == "PASS"

    _fixture(tmp_path, add_new_path=True)
    changed = GATE.scan(tmp_path, baseline=known)
    assert changed["status"] == "FAIL"
    assert any("query" in row["boundary"] for row in changed["violations"])


def test_stale_baseline_entry_fails_until_review_removes_it(tmp_path: Path) -> None:
    _fixture(tmp_path)
    first = GATE.scan(tmp_path, baseline=frozenset())
    known = first["violations"][0]["fingerprint"]

    report = GATE.scan(tmp_path, baseline=frozenset({known, "stale-fingerprint"}))

    assert report["status"] == "FAIL"
    assert report["staleBaseline"] == ["stale-fingerprint"]
    assert {row["kind"] for row in report["violations"]} == {"stale-baseline"}


def _typed_fixture(root: Path, *, entry: str, owner: str, extra: str = "") -> None:
    _write(root, "src/mobe/core/edge/api/ipc/router.py", """
        class _IpcDispatchMixin:
            def handle(self):
                return self._ipc_release()
        """)
    _write(root, "src/mobe/core/app/owner.py", "from typing import Protocol\n\n" + textwrap.dedent(owner) + extra)
    _write(root, "src/mobe/core/app/release.py", f"""
        from dataclasses import dataclass
        from mobe.core.app.owner import Owner

        @dataclass
        class Holder:
            owner: Owner | None = None

            def release(self):
                self.owner.unbind("target")

        def by_parameter(owner: "Owner"):
            owner.unbind("target")

        class ReleaseMixin:
            def _ipc_release(self):
                return {entry}
        """)
    _write(root, "src/mobe/core/app/endpoints.py", """
        class Endpoints:
            def unbind(self, peer):
                return self._session.put("key", b"value")
        """)
    _write(root, "src/mobe/core/edge/adapters/transport/transport/zenoh/transport.py", """
        class ZenohTransport:
            def put(self, key, payload):
                return None
        """)


CONCRETE_OWNER = """
class Owner:
    def unbind(self, target):
        return None
"""


def test_annotated_receivers_resolve_to_their_class_instead_of_every_same_named_method(
    tmp_path: Path,
) -> None:
    for entry in ("by_parameter(None)", "self._holder.release()"):
        _typed_fixture(tmp_path, entry=entry, owner=CONCRETE_OWNER)

        report = GATE.scan(tmp_path, baseline=frozenset())

        assert report["status"] == "PASS", (entry, report["violations"])


def test_annotated_receivers_stay_conservative_when_the_class_may_dispatch_elsewhere(
    tmp_path: Path,
) -> None:
    owners = {
        "protocol": "class Owner(Protocol):\n    def unbind(self, target):\n        ...\n",
        "subclassed": CONCRETE_OWNER + "\n\nclass Special(Owner):\n    def unbind(self, target):\n        return 1\n",
        "inherited": "class Owner(Base):\n    def other(self):\n        return None\n",
        "abstract": "class Owner:\n    def unbind(self, target):\n        raise NotImplementedError\n",
    }
    for label, owner in owners.items():
        for entry in ("by_parameter(None)", "self._holder.release()"):
            _typed_fixture(tmp_path, entry=entry, owner=owner)

            report = GATE.scan(tmp_path, baseline=frozenset())

            boundaries = {row.get("boundary", "") for row in report["violations"]}
            assert any(name.endswith("ZenohTransport.put") for name in boundaries), (label, entry)


def test_annotations_follow_package_reexports_to_the_defining_class(tmp_path: Path) -> None:
    for label, extra, expected in (
        ("concrete", "", "PASS"),
        ("subclassed", "\nfrom mobe.core.app.owner import Owner\n\n\nclass Special(Owner):\n"
                       "    def unbind(self, target):\n        return 1\n", "FAIL"),
    ):
        case = tmp_path / label
        for entry in ("by_parameter(None)", "self._holder.release()"):
            _typed_fixture(case, entry=entry, owner="")
            (case / "src/mobe/core/app/owner.py").unlink()
            _write(case, "src/mobe/core/app/owner/__init__.py", "from .ports import Owner as Owner\n")
            _write(case, "src/mobe/core/app/owner/ports.py", CONCRETE_OWNER)
            _write(case, "src/mobe/core/app/special.py", extra)

            report = GATE.scan(case, baseline=frozenset())

            assert report["status"] == expected, (label, entry, report["violations"])


def test_configured_boundary_without_a_definition_fails(tmp_path: Path, monkeypatch) -> None:
    _fixture(tmp_path)
    present = "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.put"
    retired = "mobe.core.domain.retired.client.RetiredClient.call"
    monkeypatch.setattr(GATE, "BOUNDARIES", frozenset({present, retired}))
    known = frozenset(row["fingerprint"] for row in GATE.scan(tmp_path, baseline=frozenset())["violations"])

    report = GATE.scan(tmp_path, baseline=known, require_boundaries=True)

    assert report["status"] == "FAIL"
    assert report["missingBoundaryCount"] == 1
    assert report["violations"] == [{"kind": "missing-boundary", "boundary": retired}]
    assert GATE.scan(tmp_path, baseline=known)["status"] == "PASS"
    monkeypatch.setattr(GATE, "BOUNDARIES", frozenset({present}))
    assert GATE.scan(tmp_path, baseline=known, require_boundaries=True)["status"] == "PASS"


def test_checked_in_baseline_keeps_repository_gate_green() -> None:
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(ROOT)],
        check=False,
        capture_output=True,
        text=True,
    )
    report = json.loads(completed.stdout)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert report["status"] == "PASS"
    assert report["ipcRoots"] == ["mobe.core.edge.api.ipc.router._IpcDispatchMixin.handle"]
    functions, _, errors = GATE._load(ROOT)
    assert not errors
    assert RETIRED_CASDOOR_BOUNDARIES.isdisjoint(functions.keys() | GATE.BOUNDARIES)
    assert report["missingBoundaryCount"] == 0
    assert report["configuredBoundaryCount"] == len(GATE.BOUNDARIES) >= 47 - len(RETIRED_CASDOOR_BOUNDARIES)
    assert "mobe.core.edge.services.forwarding.authority.ForwardingControllerAuthority._call" in GATE.BOUNDARIES
    baseline = json.loads(BASELINE.read_text())["violations"]
    assert report["knownViolationCount"] == len(baseline) > 0

    applied = {row["fingerprint"]: row for row in GATE.scan(ROOT)["knownViolations"]}
    assert applied.keys() == {row["fingerprint"] for row in baseline}
    for row in baseline:
        assert row == {key: applied[row["fingerprint"]][key] for key in row}

    remote_paths = {row["caller"]: row["path"] for row in applied.values() if row["boundary"] == REMOTE_WIRE_CALL}
    for operation, tail in (
        ("remote_current", [f"{REMOTE_WORKFLOW}.RemoteWorkflow.delivery_current"]),
        ("expansion_plan", [
            f"{REMOTE_WORKFLOW}.RemoteWorkflow.preview_expansion",
            f"{REMOTE_WORKFLOW}.expansion.forward_expansion_preview",
        ]),
    ):
        assert remote_paths[tail[-1]] == [
            IPC_HANDLE, REGISTRY_INVOKE, f"{WORKFLOW_CONTROL}._handle_workflow_{operation}",
            f"{WORKFLOW_PRODUCERS}.workflow_{operation}", *tail, REMOTE_WIRE_CALL,
        ]


def test_retired_discord_heartbeat_alias_is_not_baselined() -> None:
    document = json.loads((ROOT / "scripts/ci/network-reachability-baseline.json").read_text())
    fingerprint = "ccf5d6a7fa919e13b652ed6b7096cbbc28cb454c65bbe4a5e2194ff3b4e9584c"
    assert fingerprint not in {row["fingerprint"] for row in document["violations"]}
    assert "KP-008" in document["description"]
    assert "HeartbeatSender" in document["description"]
    assert "DiscordTransport.send" in document["description"]
    assert "eaa63db54b374230e4815187a1bccaff24e814452ca502a36a6d1afa4aed7fb1" not in {
        row["fingerprint"] for row in document["violations"]
    }


def test_discord_heartbeat_still_reaches_its_transport() -> None:
    import asyncio
    from mobe.core.edge.adapters.platform.discord.components import HeartbeatSupervisor
    from mobe.core.edge.adapters.platform.discord.provider import DiscordGatewayRuntime

    calls = []
    runtime = DiscordGatewayRuntime.__new__(DiscordGatewayRuntime)
    runtime._last_seen_seq = 17

    class Transport:
        async def send(self, payload):
            calls.append(payload)
            supervisor._generation = 2

    async def sleep(_seconds):
        return None

    async def missed(_generation):
        raise AssertionError("unexpected missed heartbeat")

    runtime._transport = Transport()
    supervisor = HeartbeatSupervisor(send_heartbeat=runtime._send_heartbeat, on_missed_ack=missed,
                                     sleep=sleep, jitter=lambda _low, _high: 0.0)
    supervisor._generation = 1
    asyncio.run(supervisor._run(1, 1.0))
    assert calls == [{"op": 1, "d": 17}]


def test_send_and_lookup_remain_visible_to_network_gate() -> None:
    """Pin both real registry bindings and their scanner-resolved handler edges."""
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.core.edge.api.request_catalog.daemon.message_lookup import message_send_lookup
    from mobe.core.edge.api.request_catalog.message.send.specs import message_send

    functions, imports, errors = GATE._load(ROOT)
    assert not errors
    by_short_name: dict[str, set[str]] = defaultdict(set)
    for name in functions:
        by_short_name[name.rsplit(".", 1)[-1]].add(name)
    ipc_root = functions["mobe.core.edge.api.ipc.router._IpcDispatchMixin.handle"]
    ipc_edges = GATE._resolve_calls(
        ipc_root, functions=functions, imports=imports, by_short_name=by_short_name,
    )
    assert ipc_edges & by_short_name["invoke"] == {
        "mobe.core.edge.api.request_catalog.registry.MethodRegistry.invoke"
    }

    for method, handler, short_name in (
        ("message.send", message_send, "submit_message"),
        ("message.send.lookup", message_send_lookup, "lookup_sent_message"),
    ):
        assert METHOD_REGISTRY.get(method).handler is handler
        name = handler.__module__ + "." + handler.__qualname__
        edges = GATE._resolve_calls(
            functions[name], functions=functions, imports=imports, by_short_name=by_short_name,
        )
        targets = by_short_name[short_name]
        assert targets and targets <= edges, f"registered {method} handler hides {short_name}"


def _repository_edges(*names: str) -> dict[str, set[str]]:
    functions, imports, errors = GATE._load(ROOT)
    assert not errors
    by_short_name: dict[str, set[str]] = defaultdict(set)
    for name in functions:
        by_short_name[name.rsplit(".", 1)[-1]].add(name)
    classes = GATE._class_index(functions, imports)
    return {
        name: GATE._resolve_calls(
            functions[name], functions=functions, imports=imports, by_short_name=by_short_name, classes=classes,
        )
        for name in names
    }


def test_workflow_and_pac_registry_handlers_remain_visible_to_network_gate() -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.core.edge.api.request_catalog.maintenance.controls import BINDINGS as MAINTENANCE_BINDINGS
    from mobe.core.edge.api.request_catalog.maintenance.process_status import PS_BINDING
    from mobe.core.edge.api.request_catalog.pac_control import BINDINGS as PAC_BINDINGS
    from mobe.core.edge.api.request_catalog.restore_light import RESTORE_LIGHT_BINDINGS
    from mobe.core.edge.api.request_catalog.worker_relay import _handle_worker_channel_request
    from mobe.core.edge.api.request_catalog.workflow.control import BINDINGS as CONTROL_BINDINGS
    from mobe.core.edge.api.request_catalog.workflow.state import BINDINGS as STATE_BINDINGS

    bindings = (
        *CONTROL_BINDINGS, *STATE_BINDINGS, *PAC_BINDINGS, *MAINTENANCE_BINDINGS,
        PS_BINDING, *RESTORE_LIGHT_BINDINGS,
        (METHOD_REGISTRY.get("worker.channel.request").spec, _handle_worker_channel_request),
    )
    producers = {
        "dispatch.matrix.resolve": "dispatch_matrix_resolve",
        "workflow.remote.current": "workflow_remote_current",
        "workflow.worker.stop": "workflow_worker_control",
        "workflow.worker.restart": "workflow_worker_control",
        "workflow.start": "workflow_start",
        "workflow.plan": "workflow_plan",
        "workflow.expansion.plan": "workflow_expansion_plan",
        "workflow.complete": "workflow_complete_or_fail",
        "workflow.fail": "workflow_complete_or_fail",
        "workflow.status": "workflow_status_group",
        "workflow.node.inspect": "workflow_status_group",
        "workflow.cancel": "workflow_status_group",
        "workflow.history.status": "workflow_status_group",
        "pac.flag.set": "dispatch_pac_write",
        "pac.flag.reset": "dispatch_pac_write",
        "pac.graph.activate": "dispatch_pac_write",
        "pac.graph.close": "dispatch_pac_write",
        "pac.actor.stop": "dispatch_pac_write",
    }
    producers = {method: f"{WORKFLOW_PRODUCERS}.{name}" for method, name in producers.items()}
    producers["autoupdate.trigger"] = IPC_HANDLE.rpartition(".")[0] + ".autoupdate_trigger"
    producers["down"] = "mobe.core.app.application.actors.lifecycle_ops._LifecycleOpsMixin.lifecycle_down"
    producers["ps"] = "mobe.core.app.application.messaging.status.views._StatusViewsMixin.ps"
    producers["ping"] = IPC_HANDLE.rpartition(".")[0] + ".read_daemon_ping"
    producers["shutdown"] = IPC_HANDLE.rpartition(".")[0] + ".request_daemon_shutdown"
    producers["worker.channel.request"] = IPC_HANDLE.rpartition(".")[0] + ".dispatch_worker_relay"
    assert {spec.name for spec, _ in bindings} == producers.keys()
    callbacks = {}
    for spec, handler in bindings:
        binding = METHOD_REGISTRY.get(spec.name)
        assert binding is not None and binding.handler is handler
        callbacks[spec.name] = handler.__module__ + "." + handler.__qualname__.replace(".<locals>.", ".")
    graph = _repository_edges(IPC_HANDLE, REGISTRY_INVOKE, *callbacks.values())
    assert REGISTRY_INVOKE in graph[IPC_HANDLE]
    assert GATE.REGISTRY_HANDLERS == set(callbacks.values())
    assert GATE.REGISTRY_HANDLERS <= graph[REGISTRY_INVOKE]
    assert len(set(callbacks.values())) == len(producers)
    for method, callback in callbacks.items():
        producer = producers[method]
        if producer.rsplit(".", 1)[-1].startswith("_ipc_"):
            assert {target for target in graph[callback] if target.rsplit(".", 1)[-1].startswith("_ipc_")} == {
                producer
            }
        else:
            expected = {producer}
            if method == "ping":
                expected.add("mobe.core.edge.api.request_catalog.restore_light.catalog_readiness")
            assert {
                target
                for target in graph[callback]
                if not target.startswith("mobe.core.edge.api.ports.")
            } == expected


def test_registry_callback_paths_remain_auditable(tmp_path: Path, monkeypatch) -> None:
    callback = f"{WORKFLOW_CONTROL}._handle_workflow_remote_current"
    monkeypatch.setattr(GATE, "REGISTRY_HANDLERS", frozenset({callback}))
    registry_path = "src/mobe/core/edge/api/request_catalog/registry.py"
    callback_path = "src/mobe/core/edge/api/request_catalog/workflow/control.py"
    _write(tmp_path, "src/mobe/core/edge/api/ipc/router.py", """
        from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

        class _IpcDispatchMixin:
            def handle(self):
                return METHOD_REGISTRY.invoke()
        """)
    registry = """
        class MethodRegistry:
            def invoke(self):
                return binding.handler()
        """
    _write(tmp_path, registry_path, registry)
    _write(tmp_path, callback_path, """
        def _handle_workflow_remote_current(app):
            return app.workflow_remote_current()
        """)
    producer_path = "src/mobe/core/app/application/workflows.py"
    producer = """
        class WorkflowSurface:
            def workflow_remote_current(self):
                return self._wire.call()
        """
    _write(tmp_path, producer_path, producer)
    _write(tmp_path, "src/mobe/core/app/unrelated.py", """
        def _handle_workflow_remote_current(wire):
            return wire.call()
        """)
    _write(tmp_path, "src/mobe/core/domain/messaging/dispatch/remote/wire.py", """
        class RemoteWire:
            def call(self):
                return None
        """)

    report = GATE.scan(tmp_path, baseline=frozenset())
    assert [row["path"] for row in report["violations"]] == [[
        IPC_HANDLE, REGISTRY_INVOKE, callback,
        "mobe.core.app.application.workflows.WorkflowSurface.workflow_remote_current", REMOTE_WIRE_CALL,
    ]]
    known = frozenset({report["violations"][0]["fingerprint"]})
    assert GATE.scan(tmp_path, baseline=known)["status"] == "PASS"

    _write(tmp_path, producer_path, producer.replace(
        "return self._wire.call()", "additional_caller(self._wire)\n                return self._wire.call()",
    ) + "\n        def additional_caller(wire):\n            return wire.call()\n")
    changed = GATE.scan(tmp_path, baseline=known)
    assert changed["status"] == "FAIL"
    assert changed["knownViolationCount"] == 1
    assert changed["newViolationCount"] == 1
    assert changed["staleBaselineCount"] == 0
    assert changed["violations"][0]["caller"] == "mobe.core.app.application.workflows.additional_caller"

    _write(tmp_path, producer_path, producer)
    for old, new in (("binding.handler", "other_binding.handler"), ("MethodRegistry", "UnrelatedRegistry")):
        _write(tmp_path, registry_path, registry.replace(old, new))
        removed = GATE.scan(tmp_path, baseline=known)
        assert removed["violations"] == [{"kind": "stale-baseline", "fingerprint": next(iter(known))}]

    _write(tmp_path, registry_path, registry)
    (tmp_path / callback_path).unlink()
    missing = GATE.scan(tmp_path, baseline=frozenset())
    assert missing["violations"] == [{"kind": "missing-registry-handler", "handler": callback}]


def test_owned_attribute_named_after_its_class_survives_many_same_named_methods(
    tmp_path: Path,
) -> None:
    """More than eight unrelated ``admit`` methods must not erase the real edge."""

    _write(
        tmp_path,
        "src/mobe/core/edge/api/ipc/router.py",
        """
        class _IpcDispatchMixin:
            def handle(self):
                return self._remote_workflow.admit()
        """,
    )
    _write(
        tmp_path,
        "src/mobe/core/domain/messaging/dispatch/remote/__init__.py",
        """
        class RemoteWorkflow:
            def admit(self):
                return self._wire.call()
        """,
    )
    _write(
        tmp_path,
        "src/mobe/core/domain/messaging/dispatch/remote/wire.py",
        """
        class RemoteWire:
            def call(self):
                return None
        """,
    )
    for index in range(9):
        _write(
            tmp_path,
            f"src/mobe/core/app/other/unrelated_{index}.py",
            f"""
            class Unrelated{index}:
                def admit(self):
                    return None
            """,
        )
    report = GATE.scan(tmp_path, baseline=frozenset())
    assert report["status"] == "FAIL"
    assert [row["caller"] for row in report["violations"]] == [
        "mobe.core.domain.messaging.dispatch.remote.RemoteWorkflow.admit"
    ]


PRE_RENAME_FINGERPRINTS = (
    "af1cbdc7961d670b46bb7760453d3d8c400f8aa631d0d300276c48aa9de6e98f",
    "b9cdbd2f05f04a8cdfa1712d259ad0370c9b0154fc9fa4953c73580abc3964f0",
    "bd3eae46fdaeac0172f0ba2a1a849b1c2779826bc2a9b719eca1a73bce52bb43",
    "278606fdffc9168511b2ec9dfb8a7a14601f9091aad301bbe661b1e17fc2fefc",
    "03f918b356762caf9f2972006a3490f1df8a53279903bf8c190b60504d50bc6b",
    "f609ec2d8bdabc2a991fb41ffcb263576b11f030788dccde773fcbc473eabe07",
    "98b357e4ba685ff9be5789463465df4bc29348179195aa4bce6ffff0cacfbd28",
    "8efad6bd5c5431f1796856b423d2acb6521358e345ce5279d01b79c0fccbb447",
    "b848a335dd9c4043c658f58dce5316e84bae1a57fae1113df45a11055213a867",
    "b19078a7b9dd5c8a48c49f36a73d983be007c8400b788b26521fcd207fb811cf",
    "1655d9c50dc176cbefc7bee2d889d9f3c4e177ebd03fc00cd3fe61d9ae25caad",
    "357f257e239c65932a6f3f58720e5ae2d8686ecbf010bc552104b522f0f9deb9",
    "c8724abf52364d83d13225e7cb3157fa59574c4af00430529ec56d4c66b82e33",
    "ea341752b850bf46ea85729dad1b6a605b8a7171bd317e040cf63191b2d01a05",
    "b5d3146a97ac95d37bd7e5c9417aa9a0e6796d40f5f00aa45302837100a35723",
    "244b6f583a0b1274fceeb0e2e11a0aae19a6339f45defce1849db5f31511bace",
    "cb408e0789015247e6657da953e3d5b98fbde7fdf9db89821ae67787ace9edfc",
)
RETIRED_CASDOOR_BOUNDARIES = frozenset(
    f"mobe.core.domain.cells.kinds.org.network.casdoor.client.HttpCasdoorGroups.{method}"
    for method in ("_bearer", "_call", "member_state", "require_member", "add_member", "remove_member")
)
RETIRED_CASDOOR_ACL_REMOVAL = "6ec349eddb74f8b0df7a275fcf70f068d5289a403e818b2f80d571280ff65cbf"
RETIRED_CASDOOR_ORGFS_REMOVAL = "a58f96979e553b634cb01d7c2eedb5151a86ef7a0b7db7850205b29371423438"
RETIRED_HEADLESS_REMOTE_DIRECT = "6e1622f1e90fd0cc370e5684b053a2c8f0390546f905fe09eb768ad9f9389cd8"
REVIEWED_CORE_LAYOUT_FINGERPRINTS = (
    "d56501ff9e37fe57f618f2c9cc7f67bd6e645181df2a13e9f942ca6848e62352",
    "6e1622f1e90fd0cc370e5684b053a2c8f0390546f905fe09eb768ad9f9389cd8",
    "2ff2828478f2a09a973c2bb3cad54f35ac5ec535653d42c35344aef5c37aa73b",
    "f968f4d4933db5b0406c01c88a97989f686416f1bbacb9af92620c605cedaebe",
    "669f2c61d4fa4e3a11905af7eaea20f751cd21c6c1be3175fb3c4c2c3d32545b",
    "9618b42a0c77a12dcb4628c5f3db59ae3ca4667a88c5390653eeaa94f0a0af0b",
    "7f03a354eb75535d33b4285af325888ad9004a51f2e6f92c09110c015dbdb424",
    RETIRED_CASDOOR_ACL_REMOVAL,
    RETIRED_CASDOOR_ORGFS_REMOVAL,
    "e7f18c84dcc55a6989e5115fa9dce8fddc90aa7e6dc3101670b408e109f1ced9",
    "0bcc526d721635be566cd0db2d4e1a8ac81ccc3622364935d65e33c85fe08e28",
    "f4aa8acafdc3c96f317f1a8301655f9c5f4bf1039755decb05744fbbf36e059f",
    "b64ffa1519c722bc5e57f1a7cc13bb71ee05c682d67769c5fa7114a028061f07",
    "4d5a633b09ae2d508ad74b1a208f6b9152217ae591891dee1be723696802d8c8",
    "79d864e864b7d94f9d34b808f5d59a1d718983ad5dc4c76ed69e7c6b0940a17a",
    "fe1c1a3e1e585a0622f50218b09014024627743cb6e234ade27d48a17cee7b76",
    "e71eecdb24730a9096de961f36a74f3510ced6371cff5c9c64867baea5181d64",
)
NEW_REACHABILITY_FINGERPRINTS = frozenset({
    "6c229e8aa0a7663ff6154fe6482adafeb4ebac1f6c1947d01ab4f11cbf7b965f",
    "b5a27e04c2e676a9c481f48491c846d86dfe5dcc016be8828e6950786fa8ebcd",
    "3c6884f2c5598ed1061876037287d4678a07a9602392e09f7640d3119eed5e2f",
    "95b56fbd744d44bcc897ba9ebcadc4c7313d247d522dc816302a8e41297664b3",
    "339f02d04f79930f3d6345ae17217e1c9acc7de9d5fed3ba862a477ddc8f38fa",
    "738f64289d4f8688cf9604e5abc9e439a6231fbe1934da443be8d2aa7146b607",
})
RETIRED_TYPED_RECEIVER_ALIASES = frozenset({
    "7f03a354eb75535d33b4285af325888ad9004a51f2e6f92c09110c015dbdb424",
    "b64ffa1519c722bc5e57f1a7cc13bb71ee05c682d67769c5fa7114a028061f07",
    "e71eecdb24730a9096de961f36a74f3510ced6371cff5c9c64867baea5181d64",
})
BASELINE = ROOT / "scripts/ci/network-reachability-baseline.json"
PRE_RENAME_REFS = ("HEAD^1", "origin/dev", "0ca475467e")


def _rename_rules():
    spec = importlib.util.spec_from_file_location(
        "network_reachability_rename_rules", ROOT / "scripts/rename/impl/rules.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _moved_name(name: str, layout: dict[str, str]) -> str:
    prefix = max(
        (old for old in layout if name == old or name.startswith(old + ".")),
        key=len,
    )
    return layout[prefix] + name[len(prefix):]


MOVED_ANNOUNCE_FINGERPRINTS = {
    "e7f18c84dcc55a6989e5115fa9dce8fddc90aa7e6dc3101670b408e109f1ced9":
        "813c595502902e4b8d4998e8841a20cfb4d79a5ba1550054791e059f5d80e991",
    "4d5a633b09ae2d508ad74b1a208f6b9152217ae591891dee1be723696802d8c8":
        "babc17162a1a0c7a2b8a7e53270d1f06088f3a63d18e8b22273be02762cda53f",
}


def test_the_baseline_fingerprints_follow_the_reviewed_renames() -> None:
    """Keep all 17 reviewed identities through the product rename and #163 layout move.

    The pre-rename anchors predate the recomputation in ``96196fd1d8``.
    PR #166 retired the two Casdoor membership removal paths. Typed receiver
    resolution retired three same-name aliases: the CellMount ``owner.unbind``
    route to the forwarding sidecar and the teleport ``receiver.abort`` route
    to ``TeleportLink._ask``. Shallow runners verify the ordered fingerprints of
    the 11 surviving identities. With pre-rename history, both mappings must
    reproduce all 17 reviewed fingerprints.  #1846 moved the OrgFS announce from
    ``StateSpaceSync.announce`` to ``RuntimeBinding._announce_all``: the same two
    boundaries under a new caller, in the same places of the list.  #2827
    (``4a789b931d``) retired ``RemoteWorkflow._handle_direct``
    (``6e1622f1…``) after headless/``REPORT_REGISTRY`` removal left it
    unreachable from IPC.
    """

    rules = _rename_rules()
    current = json.loads(BASELINE.read_text())["violations"]
    current_fingerprints = tuple(row["fingerprint"] for row in current)
    historical_fingerprints = tuple(
        fingerprint for fingerprint in current_fingerprints
        if fingerprint not in NEW_REACHABILITY_FINGERPRINTS
    )
    retired = {
        RETIRED_CASDOOR_ACL_REMOVAL,
        RETIRED_CASDOOR_ORGFS_REMOVAL,
        RETIRED_HEADLESS_REMOTE_DIRECT,
        *RETIRED_TYPED_RECEIVER_ALIASES,
    }
    assert RETIRED_TYPED_RECEIVER_ALIASES <= set(REVIEWED_CORE_LAYOUT_FINGERPRINTS)

    assert len(PRE_RENAME_FINGERPRINTS) == len(REVIEWED_CORE_LAYOUT_FINGERPRINTS) == 17
    assert MOVED_ANNOUNCE_FINGERPRINTS.keys() <= set(REVIEWED_CORE_LAYOUT_FINGERPRINTS)
    assert historical_fingerprints == tuple(
        MOVED_ANNOUNCE_FINGERPRINTS.get(fingerprint, fingerprint)
        for fingerprint in REVIEWED_CORE_LAYOUT_FINGERPRINTS
        if fingerprint not in retired
    )
    assert not set(current_fingerprints) & set(PRE_RENAME_FINGERPRINTS)
    for row in current:
        assert row["fingerprint"] == GATE._fingerprint(row["root"], row["caller"], row["boundary"])
        for key in ("root", "caller", "boundary", "boundarySite"):
            renamed, replaced = rules.apply_rules(row[key])
            assert (renamed, replaced) == (row[key], 0)

    pre_renamed = None
    for ref in PRE_RENAME_REFS:
        shown = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{ref}:{BASELINE.relative_to(ROOT).as_posix()}"],
            check=False,
            capture_output=True,
        )
        if shown.returncode == 0 and b"hyp" + b"rial." in shown.stdout:
            pre_renamed = json.loads(shown.stdout)["violations"]
            break
    if pre_renamed is None:
        return
    assert tuple(row["fingerprint"] for row in pre_renamed) == PRE_RENAME_FINGERPRINTS
    layout = json.loads((ROOT / "scripts/rename/core_layout.json").read_text())
    renamed_fingerprints = []
    for row in pre_renamed:
        root, caller, boundary = (
            _moved_name(rules.apply_rules(row[key])[0], layout)
            for key in ("root", "caller", "boundary")
        )
        renamed_fingerprints.append(GATE._fingerprint(root, caller, boundary))
    assert tuple(renamed_fingerprints) == REVIEWED_CORE_LAYOUT_FINGERPRINTS
