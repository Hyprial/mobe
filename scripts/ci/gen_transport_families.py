#!/usr/bin/env python3
"""Generate the transport key-family allowlist and Python golden keys.

The static gate runs before project dependencies are installed. This module
therefore loads the dependency-free KeySpace and URI modules by path and
compiles only the six bespoke key-building functions from their ASTs. It still
executes the repository's real builder code, but does not import the daemon.

``families.json`` maps each of the 27 live families to allowed transport
operations and key-expression patterns. A single ``*`` occupies one segment;
``**`` is the Zenoh multi-segment wildcard. The two unused KeySpace builders,
``registry`` and ``receipt_all``, are present in ``keys.jsonl`` but deliberately
absent from the allowlist.

Only this generator writes the contract JSON and the Rust allowlist source.
Before S1, ``--check`` compares only the contract and reports that the crate is
absent. Once the crate directory exists, missing or different Rust source fails.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import importlib.util
import inspect
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
KEYSPACE_PATH = "src/mobe/core/runtime/ports/transport/keys.py"
URI_PATH = "src/mobe/kernel/impl/primitives/uri.py"
CONTRACT_PATH = "contract/transport-wire/families.json"
GOLDEN_PATH = "contract/transport-wire/keys.jsonl"
CRATE_DIR = "crates/mobe-transport"
CRATE_PATH = "crates/mobe-transport/src/keys/families.rs"
OPERATIONS = {
    "put": "Put",
    "get": "Get",
    "query": "Query",
    "subscribe": "Subscribe",
    "declare_queryable": "Queryable",
    "declare_query_handler": "QueryHandler",
    "get_liveliness": "GetLiveliness",
    "declare_liveliness": "DeclareLiveliness",
    "observe_liveliness": "ObserveLiveliness",
}


@dataclass(frozen=True)
class OperationCase:
    family: str
    operation: str
    builder: str
    key: str
    identities: tuple[str, ...] = ()


GOLDEN_ARGUMENTS = {
    "inbox": ("a.safe", "m.safe"),
    "inbox_all": ("a.safe",),
    "receipt": ("a.safe", "m.safe"),
    "receipt_all": ("a.safe",),
    "receipt_any": (),
    "fetch_receipt": ("a.safe", "m.safe"),
    "fetch_receipt_any": (),
    "custody": ("a.safe", "m.safe"),
    "custody_all": ("a.safe",),
    "custody_receipt": ("a.safe", "m.safe"),
    "custody_receipt_any": (),
    "system_notice": ("n.safe", "m.safe"),
    "system_notice_all": ("n.safe",),
    "progress": ("n.safe", "m.safe"),
    "progress_all": ("n.safe",),
    "registry": ("a.safe",),
    "actor_liveliness": ("a.safe",),
    "mailbox_liveliness": ("n.safe",),
    "mailbox_liveliness_all": (),
    "mailbox_liveliness_keys": ("n safe",),
    "daemon_liveliness": ("n.safe", "g.safe"),
    "daemon_liveliness_for_node": ("n.safe",),
    "user_delivery": ("u.safe", "m.safe"),
    "user_delivery_any": (),
    "user_receipt": ("a.safe", "m.safe"),
    "user_receipt_any": (),
    "user_status": ("u.safe", "a.safe", "k.safe"),
    "user_status_any": (),
    "org_context": ("n.safe",),
    "org_context_any": (),
    "org_request": ("n.safe",),
    "org_request_any": (),
    "agent_teleport": ("n.safe", "prepare", "o.safe"),
    "agent_teleport_all": ("n.safe",),
    "orgfs_blob": ("d.safe",),
    "orgfs_blob_any": (),
    "orgfs_announce": ("n.safe",),
    "orgfs3_sync": ("s.safe", "n.safe"),
    "orgfs3_sync_any": ("n.safe",),
    "orgfs3_update": ("s.safe",),
    "message_status_root": ("a.safe",),
    "message_status": ("a.safe", "m.safe"),
    "message_status_any": (),
}
SAFE_ONLY_BUILDERS = frozenset({"orgfs_blob", "orgfs3_sync", "orgfs3_sync_any", "orgfs3_update", "orgfs_announce"})


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_keyspace(root: Path):
    module = _load_module(root / KEYSPACE_PATH, "_transport_contract_keys")
    return module.KeySpace()


def keyspace_builder_names(root: Path) -> list[str]:
    module = _load_module(root / KEYSPACE_PATH, "_transport_contract_key_inventory")
    return sorted(
        name
        for name, _value in inspect.getmembers(module.KeySpace, inspect.isfunction)
        if not name.startswith("_") and name not in {"encode_identity", "decode_identity", "announced_identity"}
    )


def _extract_function(root: Path, relative: str, qualified: str, namespace: dict, constants=()):
    path = root / relative
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    body = []
    wanted = set(constants)
    for statement in tree.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if any(isinstance(target, ast.Name) and target.id in wanted for target in targets):
                body.append(statement)
    current = tree.body
    parts = qualified.split(".")
    for part in parts[:-1]:
        statement = next(
            (node for node in current if isinstance(node, ast.ClassDef) and node.name == part),
            None,
        )
        if statement is None:
            raise ValueError(f"missing {qualified} in {relative}")
        current = statement.body
    function = next(
        (
            node
            for node in current
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == parts[-1]
        ),
        None,
    )
    if function is None:
        raise ValueError(f"missing {qualified} in {relative}")
    body.append(function)
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[parts[-1]]


def _bespoke_builders(root: Path, keys):
    feed = _extract_function(
        root,
        "src/mobe/core/app/composition/feed_recovery/channel.py",
        "FeedChannel._key",
        {},
    )
    user_device = _extract_function(
        root,
        "src/mobe/core/app/composition/cell_delivery/peer.py",
        "_key",
        {},
    )
    owner = _extract_function(
        root,
        "src/mobe/core/app/application/messaging/direct_users/owner.py",
        "OwnerExchange._key",
        {},
    )
    direct = _extract_function(
        root,
        "src/mobe/core/app/application/messaging/direct_users/peer.py",
        "DirectMessages._key",
        {},
    )
    group = _extract_function(
        root,
        "src/mobe/core/app/application/messaging/inbox_surface/groups/remote/channel.py",
        "GroupChannel.key",
        {},
    )
    uri = _load_module(root / URI_PATH, "_transport_contract_uri")
    pac = _extract_function(
        root,
        "src/mobe/core/domain/messaging/dispatch/remote/wire.py",
        "endpoint",
        {"KeySpace": type(keys), "parse_agent_uri": uri.parse_agent_uri, "PacError": ValueError},
        constants=("PREFIX",),
    )
    return {
        "feed": lambda device: feed(SimpleNamespace(keys=keys), device),
        "user_device": lambda owner, device: user_device(keys, owner, device),
        "owner": lambda device: owner(SimpleNamespace(direct=SimpleNamespace(keys=keys)), device),
        "direct": lambda device: direct(SimpleNamespace(keys=keys), device),
        "group": lambda device: group(SimpleNamespace(direct=SimpleNamespace(keys=keys)), device),
        "pac": pac,
    }


def _operation_cases(root: Path) -> list[OperationCase]:
    keys = load_keyspace(root)
    bespoke = _bespoke_builders(root, keys)
    cases: list[OperationCase] = []

    def add(family, operation, builder, key, identities=()):
        cases.append(OperationCase(family, operation, builder, key, tuple(identities)))

    def keyspace(family, operation, method, *arguments):
        identities = tuple(value for index, value in enumerate(arguments) if method != "agent_teleport" or index != 1)
        add(family, operation, method, getattr(keys, method)(*arguments), identities)

    keyspace("inbox", "put", "inbox", "a.safe", "m.safe")
    keyspace("inbox", "subscribe", "inbox_all", "a.safe")
    keyspace("receipt", "get", "receipt", "a.safe", "m.safe")
    keyspace("receipt", "declare_queryable", "receipt_any")
    keyspace("fetch-receipt", "put", "fetch_receipt", "a.safe", "m.safe")
    keyspace("fetch-receipt", "declare_queryable", "fetch_receipt_any")
    keyspace("fetch-receipt", "subscribe", "fetch_receipt_any")
    keyspace("custody", "put", "custody", "a.safe", "m.safe")
    keyspace("custody", "subscribe", "custody_all", "a.safe")
    keyspace("custody-receipt", "get", "custody_receipt", "a.safe", "m.safe")
    keyspace("custody-receipt", "declare_queryable", "custody_receipt_any")
    keyspace("system-notice", "put", "system_notice", "n.safe", "m.safe")
    keyspace("system-notice", "subscribe", "system_notice_all", "n.safe")
    keyspace("progress", "put", "progress", "n.safe", "m.safe")
    keyspace("progress", "subscribe", "progress_all", "n.safe")
    keyspace("liveliness-actor", "declare_liveliness", "actor_liveliness", "a.safe")
    keyspace("liveliness-actor", "get_liveliness", "actor_liveliness", "a.safe")
    add("liveliness-actor", "observe_liveliness", "presence.actor", f"{keys.prefix}/liveliness/actor/*")
    keyspace("liveliness-mailbox", "declare_liveliness", "mailbox_liveliness", "n.safe")
    keyspace("liveliness-mailbox", "get_liveliness", "mailbox_liveliness", "n.safe")
    keyspace("liveliness-mailbox", "observe_liveliness", "mailbox_liveliness_all")
    keyspace("liveliness-daemon", "declare_liveliness", "daemon_liveliness", "n.safe", "g.safe")
    keyspace("liveliness-daemon", "observe_liveliness", "daemon_liveliness_for_node", "n.safe")
    keyspace("user", "put", "user_delivery", "u.safe", "m.safe")
    keyspace("user", "subscribe", "user_delivery_any")
    keyspace("user-receipt", "get", "user_receipt", "a.safe", "m.safe")
    keyspace("user-receipt", "declare_queryable", "user_receipt_any")
    keyspace("user-status", "get", "user_status", "u.safe", "a.safe", "k.safe")
    keyspace("user-status", "declare_queryable", "user_status_any")
    keyspace("org-context", "put", "org_context", "n.safe")
    keyspace("org-context", "subscribe", "org_context_any")
    keyspace("org-request", "get", "org_request", "n.safe")
    keyspace("org-request", "get", "org_request_any")
    keyspace("org-request", "declare_queryable", "org_request", "n.safe")
    teleport_ops = _load_module(root / KEYSPACE_PATH, "_transport_contract_operation_phases").AGENT_TELEPORT_OPS
    for phase in teleport_ops:
        keyspace("agent-teleport", "query", "agent_teleport", "n.safe", phase, "o.safe")
    keyspace("agent-teleport", "declare_query_handler", "agent_teleport_all", "n.safe")
    keyspace("orgfs-blob", "query", "orgfs_blob", "d.safe")
    keyspace("orgfs-blob", "declare_query_handler", "orgfs_blob_any")
    keyspace("orgfs-announce", "put", "orgfs_announce", "n.safe")
    keyspace("orgfs-announce", "subscribe", "orgfs_announce", "n.safe")
    keyspace("orgfs3-sync", "query", "orgfs3_sync", "s.safe", "n.safe")
    keyspace("orgfs3-sync", "declare_query_handler", "orgfs3_sync_any", "n.safe")
    keyspace("orgfs3-update", "put", "orgfs3_update", "s.safe")
    keyspace("orgfs3-update", "subscribe", "orgfs3_update", "s.safe")
    keyspace("msg-status", "get", "message_status_root", "a.safe")
    keyspace("msg-status", "get", "message_status", "a.safe", "m.safe")
    keyspace("msg-status", "declare_queryable", "message_status_any")
    add("feed-read", "query", "FeedChannel._key", bespoke["feed"]("d.safe"), ("d.safe",))
    add("feed-read", "declare_query_handler", "FeedChannel._key", bespoke["feed"]("d.safe"), ("d.safe",))
    add("user-device", "query", "cell_delivery._key", bespoke["user_device"]("u.safe", "d.safe"), ("u.safe", "d.safe"))
    add("user-device", "declare_query_handler", "cell_delivery._key", bespoke["user_device"]("u.safe", "d.safe"), ("u.safe", "d.safe"))
    add("owner-direct", "query", "OwnerExchange._key", bespoke["owner"]("d.safe"), ("d.safe",))
    add("owner-direct", "declare_query_handler", "OwnerExchange._key", bespoke["owner"]("d.safe"), ("d.safe",))
    add("dm", "query", "DirectMessages._key", bespoke["direct"]("d.safe"), ("d.safe",))
    add("dm", "declare_query_handler", "DirectMessages._key", bespoke["direct"]("d.safe"), ("d.safe",))
    add("group", "query", "GroupChannel.key", bespoke["group"]("d.safe"), ("d.safe",))
    add("group", "declare_query_handler", "GroupChannel.key", bespoke["group"]("d.safe"), ("d.safe",))
    pac_root: str = bespoke["pac"]("agent:owner.safe:node.safe:worker.safe")
    add("pac-workflow", "put", "RemoteWire.request", pac_root + "/request", ("owner.safe", "node.safe"))
    add("pac-workflow", "subscribe", "RemoteWire.request", pac_root + "/request", ("owner.safe", "node.safe"))
    add("pac-workflow", "put", "RemoteWire.reply", pac_root + "/reply/t.safe", ("owner.safe", "node.safe", "t.safe"))
    add("pac-workflow", "subscribe", "RemoteWire.reply", pac_root + "/reply/*", ("owner.safe", "node.safe"))
    return cases


def operation_cases(root: Path = ROOT) -> list[OperationCase]:
    return _operation_cases(root)


def build_families(root: Path = ROOT) -> dict:
    if set(keyspace_builder_names(root)) != set(GOLDEN_ARGUMENTS):
        raise ValueError("KeySpace constructor inventory changed; update the transport family inventory")
    grouped: dict[str, dict[str, set[str]]] = {}
    keys = load_keyspace(root)
    for case in _operation_cases(root):
        replacements = {type(keys).encode_identity(identity) for identity in case.identities}
        pattern = "/".join("*" if segment in replacements else segment for segment in case.key.split("/"))
        operations = grouped.setdefault(case.family, {})
        operations.setdefault(case.operation, set()).add(pattern)
    return {
        "schema": 1,
        "families": [
            {
                "name": family,
                "operations": {
                    operation: sorted(patterns)
                    for operation, patterns in sorted(operations.items())
                },
            }
            for family, operations in sorted(grouped.items())
        ],
    }


def _render_families(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_families(root: Path = ROOT) -> str:
    return _render_families(build_families(root))


def _rust_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + "".join(
        f"\\u{{{ord(char):x}}}" if ord(char) < 32 or ord(char) == 127 else char
        for char in escaped
    ) + '"'


def _render_crate_families(document: dict) -> str:
    lines = [
        "// Generated by scripts/ci/gen_transport_families.py; do not edit.",
        "",
        "use super::Operation;",
        "",
        "#[rustfmt::skip]",
        "pub(super) const fn patterns(operation: Operation) -> &'static [&'static str] {",
        "    match operation {",
    ]
    by_operation: dict[str, set[str]] = {name: set() for name in OPERATIONS}
    for family in document["families"]:
        for operation, patterns in family["operations"].items():
            by_operation[operation].update(patterns)
    for operation, variant in OPERATIONS.items():
        entries = [_rust_string(pattern) for pattern in sorted(by_operation[operation])]
        if len(entries) <= 1:
            lines.append(f"        Operation::{variant} => &[{', '.join(entries)}],")
        else:
            lines.append(f"        Operation::{variant} => &[")
            lines.extend(f"            {entry}," for entry in entries)
            lines.append("        ],")
    lines.extend(["    }", "}", ""])
    return "\n".join(lines)


def _unsafe_arguments(builder: str, arguments: tuple[str, ...]) -> tuple[str, ...] | None:
    if not arguments or builder in SAFE_ONLY_BUILDERS:
        return None
    unsafe = list(arguments)
    for index in range(len(unsafe)):
        if builder == "agent_teleport" and index == 1:
            continue
        unsafe[index] = f"unsafe/segment-{index} *?#[]"
    return tuple(unsafe)


def golden_rows(root: Path = ROOT) -> list[dict]:
    keys = load_keyspace(root)
    if set(keyspace_builder_names(root)) != set(GOLDEN_ARGUMENTS):
        raise ValueError("KeySpace constructor inventory changed; update the golden key inventory")
    rows = []
    for builder, safe in GOLDEN_ARGUMENTS.items():
        variants = [(safe, _unsafe_arguments(builder, safe))]
        if builder == "agent_teleport":
            variants = []
            module = _load_module(root / KEYSPACE_PATH, "_transport_contract_teleport")
            for operation in module.AGENT_TELEPORT_OPS:
                arguments = (safe[0], operation, safe[2])
                variants.append((arguments, _unsafe_arguments(builder, arguments)))
        for arguments, unsafe in variants:
            for actual in (arguments, unsafe):
                if actual is None:
                    continue
                built = getattr(keys, builder)(*actual)
                for key in (built,) if isinstance(built, str) else built:
                    rows.append({"builder": builder, "arguments": list(actual), "key": key})
    return sorted(rows, key=lambda row: (row["builder"], row["arguments"], row["key"]))


def render_golden(root: Path = ROOT) -> str:
    return "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in golden_rows(root)
    )


def _matches(pattern: str, key: str) -> bool:
    expression = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(expression, key) is not None


def classify(document: dict, key: str, operation: str) -> list[str]:
    return [
        family["name"]
        for family in document["families"]
        if any(_matches(pattern, key) for pattern in family["operations"].get(operation, []))
    ]


def check(root: Path = ROOT, *, source_root: Path = ROOT) -> dict:
    document = build_families(source_root)
    violations = []
    notices = []
    contract = root / CONTRACT_PATH
    if not contract.is_file() or contract.read_bytes() != _render_families(document).encode():
        violations.append({"kind": "stale-contract", "path": CONTRACT_PATH})
    crate = root / CRATE_DIR
    source = root / CRATE_PATH
    if crate.is_dir():
        if not source.is_file():
            violations.append({"kind": "missing-crate-source", "path": CRATE_PATH})
        elif source.read_bytes() != _render_crate_families(document).encode():
            violations.append({"kind": "stale-crate-source", "path": CRATE_PATH})
    else:
        notices.append(f"pre-S1: {CRATE_DIR} is absent; checked {CONTRACT_PATH} only")
    return {"status": "FAIL" if violations else "PASS", "violations": violations, "notices": notices}


def write(root: Path = ROOT, *, source_root: Path = ROOT) -> None:
    document = build_families(source_root)
    contract = root / CONTRACT_PATH
    contract.parent.mkdir(parents=True, exist_ok=True)
    contract.write_bytes(_render_families(document).encode())
    if (root / CRATE_DIR).is_dir():
        source = root / CRATE_PATH
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(_render_crate_families(document).encode())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate transport key-family and golden-key contracts")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write-golden", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.check and args.write_golden:
        parser.error("--check and --write-golden are mutually exclusive")
    if args.write_golden:
        golden = root / GOLDEN_PATH
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(render_golden(root), encoding="utf-8")
        print(GOLDEN_PATH)
        return 0
    if not args.check:
        write(root)
        print(CONTRACT_PATH)
        if (root / CRATE_DIR).is_dir():
            print(CRATE_PATH)
        return 0
    report = check(root)
    for notice in report["notices"]:
        print(notice)
    for violation in report["violations"]:
        print(json.dumps(violation, sort_keys=True), file=sys.stderr)
    if report["status"] == "PASS" and (root / CRATE_DIR).is_dir():
        print("transport families: PASS")
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
