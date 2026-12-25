# Decision notes (S8b, 2026-12-07, t1rd ruling A applied to the remaining runners):
# - The legacy rows are read with ``message.query``, which shows the driver's
#   waiting messages with their text and changes nothing (#2992).
"""Private scenario implementation; the entry owns configuration and patch seams.

The explicit live entry mapping avoids a second cache or copied runtime state.
These helpers do not start any scenario during import.
"""
from __future__ import annotations
from typing import Any
def write_channels(_entry: dict[str, Any], /, home):
    gateways = []
    for index, name in enumerate(_entry['ADAPTER_NAMES'], 1):
        credential_ref = f"lark-{name}"
        gateways.append({
            "provider": "lark",
            "name": name,
            "appId": f"isolated_upgrade_{index}",
            "credentialRef": credential_ref,
            "routes": [{"name": "default", "type": "direct",
                        "nativeId": f"agent:isolated:{name}"}],
            "defaultRoute": "default",
        })
        secret_path = home / "secrets" / f"{credential_ref}.json"
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        secret_path.write_text(
            _entry['json'].dumps({"appSecret": f"{_entry['SECRET_MARKER']}-{index}"}), encoding="utf-8"
        )
        secret_path.chmod(0o600)
    channels = home / "channels.json"
    channels.parent.mkdir(parents=True, exist_ok=True)
    channels.write_text(
        _entry['json'].dumps({"version": 1, "gateways": gateways}, indent=2), encoding="utf-8"
    )


def adapters_online(_entry: dict[str, Any], /, status):
    return {
        item["name"]: item
        for item in status.get("adapters", [])  # type: ignore[union-attr]
        if isinstance(item, dict)
    }


def wait_for_adapters(_entry: dict[str, Any], /, executable, env, timeout):
    deadline = _entry['time'].monotonic() + timeout
    latest: dict[str, object] = {}
    while _entry['time'].monotonic() < deadline:
        latest = _entry['adapters_online'](_entry['ps'](env))
        if all(
            latest.get(name, {}).get("status") == "online"  # type: ignore[union-attr]
            for name in _entry['ADAPTER_NAMES']
        ) and len(latest) == len(_entry['ADAPTER_NAMES']):
            return latest
        _entry['time'].sleep(0.2)
    raise AssertionError(f"adapters did not all recover online: {latest}")


def pending_ids(_entry: dict[str, Any], /, status):
    return [item["messageId"] for item in status.get("pendingMessages", [])]  # type: ignore[union-attr]


def delivery_for(_entry: dict[str, Any], /, status, message_id):
    for item in status.get("pendingMessages", []):  # type: ignore[union-attr]
        if item.get("messageId") == message_id:
            return str(item.get("deliveryId"))
    raise AssertionError(f"no pending delivery for {message_id}: {status}")


def pending_delivery_for(_entry: dict[str, Any], /, pending, message_id):
    """Extract a deliveryId from a message.pending.list result (any era)."""

    for item in pending.get("messages", []):  # type: ignore[union-attr]
        if item.get("messageId") == message_id:
            return str(item.get("deliveryId"))
    raise AssertionError(f"no pending delivery for {message_id}: {pending}")


def init_daemon_identity(_entry: dict[str, Any], /, init):
    """init's daemon identity, across the readiness-split shape change.

    Builds since the restore gate spread the ping payload -- flat
    running/pid/epoch/nodeId/owner -- while older builds nested the ps
    daemon block under "daemon".  This scenario drives both.
    """

    daemon = init.get("daemon")
    if isinstance(daemon, dict) and daemon:
        return daemon
    return init


def local_channel_actor(_entry: dict[str, Any], /, daemon):
    """Mint the Channel actor from the old daemon's real local identity."""

    owner = daemon.get("owner")
    node_id = daemon.get("nodeId")
    if not isinstance(owner, str) or not owner or ":" in owner:
        raise AssertionError(f"old daemon omitted a usable owner: {daemon}")
    if not isinstance(node_id, str) or not node_id or ":" in node_id:
        raise AssertionError(f"old daemon omitted a usable nodeId: {daemon}")
    return f"agent:{owner}:{node_id}:channel-probe"


def assert_legacy_rows(
    _entry: dict[str, Any], /, state, driver_uri: str, expectations: dict[str, str],
    *, written_for: dict[str, str] | None = None,
):
    """C48: rows written by the old version stay readable on the new one.

    *expectations* maps message id to body, oldest first.  The driver's waiting
    messages are exactly these, in this order, with the exact bodies.  A row the
    user wrote in an Agent's name (``written_for``, message id to Agent) still says so.
    """

    shown = _entry['ipc'](state, "message.query", {"actor": driver_uri, "view": "inbox"})
    rows = [item for item in shown["entries"] if item.get("kind") == "message"]
    if [item["messageId"] for item in rows] != list(expectations):
        raise AssertionError(f"waiting messages expected={list(expectations)} actual={rows}")
    for item in rows:
        message_id = item["messageId"]
        if item.get("message") != expectations[message_id]:
            raise AssertionError(f"legacy row {message_id} body mismatch: {item.get('message')!r}")
        agent = (written_for or {}).get(message_id)
        if agent is not None and item.get("origin") != {"via": "operator", "onBehalfOf": agent}:
            raise AssertionError(f"legacy row {message_id} lost its origin: {item.get('origin')!r}")
