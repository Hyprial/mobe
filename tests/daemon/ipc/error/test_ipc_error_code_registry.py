"""Registry guard for proto-facing IPC error codes (docs/reference/proto.md §3.7).

Three locks, in the spirit of the E2E-010 frozen fixture:

1. Registry membership must equal the frozen set of admitted wire values.
   Changing the registry without updating the approved fixture fails this test.
2. No file under ``src/mobe`` spells a registered code as a string literal
   outside the registry module.  Writing ``DaemonRequestError("SOME_CODE")``
   (or comparing ``error.code == "SOME_CODE"``) instead of importing the
   constant is exactly the drift §3.7 documents; the AST guard catches it
   at test time.
3. A payload from an old peer carrying the raw historical string still
   matches the constant a new receiver branches on.

Decision (T2b, 2026-11-19 / A7(b)): retired the six ``LINK_*`` codes
(``LINK_MINTING``, ``LINK_PEER_FULL``, ``LINK_RECLAIMED``, ``LINK_SELF_FULL``,
``LINK_UNKNOWN``, ``LINK_WINDOW_FULL``).

Decision (S3b, 2026-11-23 / ruling 12.1.4): retired ``TARGET_SQUIRE_UNCONFIGURED``
and ``TARGET_SQUIRE_ADAPTER_UNAVAILABLE``; no receiver mints them and no
consumer branches on them, with no compatibility reading for old peers.

Decision (2026-12-03 A8, owner approved): CODEX_CREDENTIAL_MISSING retired;
HARNESS_CREDENTIAL_MISSING and HARNESS_LAUNCH_UNTRUSTED added.
CLAUDE_CREDENTIAL_MISSING and PI_P2_LAUNCH_UNTRUSTED were never in this registry.

负责人 2026-12-05 批准：ORG_ACTOR_TIMEOUT joins the frozen set because the
caller can receive it after the organization actor admits a command.

Decision (S9 layer H, owner 2026-12-09): INTERACTIVE_CARRIER_STOP_FAILED is
retired.  Its only producer was the in-place interactive-to-headless switch
(``replaceInteractive``) deleted with ``lifecycle.start`` in S9 layer C+E; the
owner approved deleting codes that nothing produces any more.

owner 2026-12-08 批准（经 t1rd 转达，KP-223 gap B）：MODEL_GATEWAY_PROXY_UNSUPPORTED
joins the frozen set; ``network.expose`` refuses a model-gateway exposure that
would send a PROXY v2 preface, because Magpie answers such a connection with 400.

Decision (feed/recap #746 Slice 3, 2026-12-13): BLOCK_NOT_FOUND and
BLOCK_NOT_PUBLISHABLE join the frozen set as ``conversations.block.edit`` and
``feed.blocks.publish`` become live daemon handlers.

Decision (feed/recap #746 Slice 4c, 2026-12-13): FEED_REF_INVALID joins the
frozen set as ``feed.blocks.ref.resolve`` becomes a live daemon handler.

Decision (#505 E1, owner approved): retire the 27 entries with no current
producer, method declaration, or code-specific consumer. The fixture still
requires exact membership, and the retained wire values keep their spelling.

Decision (#505 E2/E4): retire six more codes and their obsolete declarations.

Decision (#1808 O1, design docs/design/orgfs-space-cost-2026-12-21.md §1):
ORGFS_SPACES_FULL joins the frozen set; ``orgfs.create`` and ``orgfs.join`` and
the org methods that call them refuse a space the transport has no room for.

Decision (#2308 Step 2, design docs/design/im-common-interface-2026-12-23.md §3):
ADAPTER_OPERATION_FAILED joins the frozen set for declared platform operation
failures (first batch: ``kind=unsupported``) on ``adapter.routes.send``.

Decision (#2493, design docs/design/desktop-direct-2026-12-24.md): the three
``PAGE_*`` codes join the frozen set. The daemon answers them only to a page window
on its local entry; contract/daemon-request/desktop-page.md says for each whether
the call was executed. A sign-in the daemon no longer remembers is reported with
the existing SUBMIT_OUTCOME_UNKNOWN.
"""

from __future__ import annotations

import ast
from pathlib import Path

from mobe.kernel import ipc_errors

SRC = Path(__file__).resolve().parents[4] / 'src/mobe'
REGISTRY_FILE = SRC / "error" / "codes.py"

# The complete proto-facing code set. New codes normally append here with the
# module; the frozen identity §5 contract explicitly retired its never-shipped
# UNION_ID_UNKNOWN draft before the resolver landed.
FROZEN_CODES = frozenset(
    {
        "MODEL_CONFIGURATION_INVALID",
        "MODEL_CONFIGURATION_CONFLICT",
        "PROXY_REVISION_CONFLICT",
        "MODEL_CONFIGURATION_INCOMPLETE",
        "MODEL_OPERATION_CAPACITY_EXCEEDED",
        "MODEL_SESSION_BUSY",
        "MODEL_COMBINATION_UNSUPPORTED",
        "MODEL_AUTH_UNAVAILABLE",
        "MODEL_RESUME_MISMATCH",
        "INTERACTIVE_KEY_CONNECTION_UNSUPPORTED",
        "TERMINAL_STILL_FINISHING",
        "TERMINAL_HOST_UNAVAILABLE",
        "TERMINAL_SOCKET_PATH_TOO_LONG",
        "MODEL_UPSTREAM_ERROR",
        "USER_KEY_ABSENT",
        "USER_KEY_UNBOUND",
        "USER_KEY_BINDING_EXPIRED",
        "USER_KEY_QUARANTINED",
        "PURPOSE_UNKNOWN",
        "PAYLOAD_INVALID",
        "RATE_LIMITED",
        "ADAPTER_NOT_FOUND",
        "ADAPTER_OPERATION_FAILED",
        "ADAPTER_RELOAD_FAILED",
        "AGENT_ADDRESS_RETIRED",
        "AGENT_CONFIG_CAS_MISMATCH",
        "AGENT_CONFIG_REBIND_CLEANUP_FAILED",
        "AGENT_CONFIG_REBIND_IN_PROGRESS",
        "AGENT_CONFIG_REBIND_INVALID_MAPPING",
        "AGENT_CONFIG_REBIND_INVALID_SOURCE",
        "AGENT_CONFIG_REBIND_MODE",
        "AGENT_CONFIG_REBIND_NOT_QUIESCENT",
        "AGENT_CONFIG_REBIND_NO_BINDING",
        "AGENT_CONFIG_REBIND_OWNERSHIP",
        "AGENT_CONFIG_REBIND_RECEIPT_INVALID",
        "AGENT_CONFIG_REBIND_SECRET_CONTENT",
        "AGENT_CONFIG_REBIND_SOURCE_DRIFT",
        "AGENT_CONFIG_REBIND_SYMLINK",
        "AGENT_CONFIG_REBIND_TARGET_DRIFT",
        "AGENT_EXISTS",
        "AUTH_OPERATION_CONFLICT",
        "AUTH_OPERATION_NOT_FOUND",
        "DEVICE_ENSURE_FAILED",
        "REGISTRATION_UNAVAILABLE",
        "ORG_CELL_UNBOUND",
        "ORG_ALREADY_DELETED",
        "AGENT_INCARNATION_MISMATCH",
        "AGENT_MIGRATION_BUSY",
        "USER_AGENT_IMMUTABLE",
        "MAIN_AGENT_UNDELETABLE",
        "MAIN_AGENT_NOT_MOVABLE",
        "CONVERSATION_NOT_FOUND",
        "CONVERSATION_NOT_MEMBER",
        "MESSAGE_NOT_IN_CONVERSATION",
        "BLOCK_NOT_FOUND",
        "BLOCK_NOT_PUBLISHABLE",
        "FEED_REF_INVALID",
        "AGENT_NOT_FOUND",
        "AGENT_NOT_ON_THIS_DEVICE",
        "INVALID_AGENT_NAME",
        "AGENT_SECRET_RESOLUTION_FAILED",
        "AMBIGUOUS_TARGET",
        "ATTACHMENT_PATH_REFUSED",
        "CALLER_NOT_AUTHORIZED",
        "LOCAL_OPERATOR_REQUIRED",
        "HARNESS_CREDENTIAL_MISSING",
        "HARNESS_LAUNCH_UNTRUSTED",
        "CONTEXT_EXHAUSTED",
        "DAEMON_DISCONNECTED",
        "DAEMON_ERROR",
        "DAEMON_NOT_READY",
        "DAEMON_RESTORING",
        "DAEMON_START_FAILED",
        "DAEMON_START_TIMEOUT",
        "DAEMON_UNAVAILABLE",
        "DISPATCH_ROLE_MISMATCH",
        "DOMAIN_COMMAND_TIMEOUT",
        "FORWARDING_RECONCILE_FAILED",
        "FORWARDING_RECONCILE_TIMEOUT",
        "HARNESS_COMPLETION_HANDOFF_FAILED",
        "HARNESS_ARGS_CONFLICT",
        "HARNESS_ARGS_DANGEROUS_CONFIRMATION_REQUIRED",
        "HARNESS_ARGS_INVALID",
        "HARNESS_IO_FAILED",
        "HARNESS_LIFECYCLE_IN_PROGRESS",
        "HARNESS_LIFECYCLE_RECEIPT_MISMATCH",
        "HARNESS_LIFECYCLE_STORE_MISSING",
        "HARNESS_RUNTIME_CLOSING",
        "HARNESS_RUNTIME_OBSERVATION_UNAUTHORIZED",
        "HARNESS_START_FAILED",
        "HARNESS_BINARY_MISSING",
        "HARNESS_START_TIMEOUT",
        "MOBE_HOME_IN_USE",
        "IDENTITY_CONFLICT",
        "IDENTITY_OVERRIDE_FORBIDDEN",
        "IDENTITY_SOURCE_UNAVAILABLE",
        "IDENTITY_UNBOUND",
        "INVALID_ARGUMENT",
        "INVALID_REQUEST",
        "IPC_REQUEST_TOO_LARGE",
        "IPC_TIMEOUT",
        "LIFECYCLE_ATTEMPT_SETTLED",
        "LIFECYCLE_COMPENSATION_TIMEOUT",
        "LIFECYCLE_DOMAIN_FAILED",
        "LIFECYCLE_INCARNATION_UNSUPPORTED",
        "LIFECYCLE_MANAGER_UNAVAILABLE",
        "LIFECYCLE_OPERATION_TIMEOUT",
        "LIFECYCLE_OPERATION_UNSETTLED",
        "MCP_CHANNEL_STALE",
        "INBOX_BATCH_SPILL_UNAVAILABLE",
        "INBOX_CONTENT_INVALID",
        "MESSAGE_ACK_UNAVAILABLE",
        "MESSAGE_BODY_UNAVAILABLE",
        "MESSAGE_REPLY_RESOURCES_UNSUPPORTED",
        "MESSAGE_REPLY_UNAVAILABLE",
        "MEMBERSHIP_SIDECAR_TIMEOUT",
        "METHOD_NOT_FOUND",
        "ORGFS_ACL_SPACE_EXTERNAL_MUTATION",
        # #2069: startup refuses a non-UUID directory under orgfs/spaces/ instead
        # of loading a compaction backup as a second space.  The code names the
        # offending path and carries the same grow-only contract as the rest.
        "ORGFS_INVALID_SPACE_DIRECTORY",
        "ORGFS_LAYOUT_UNSUPPORTED",
        "ORGFS_SPACES_FULL",
        "ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG",
        "ORG_ACL_GRANT_FORBIDDEN",
        "ORG_ACL_GRANT_NOT_OWNED",
        "ORG_ACL_WRITE_DENIED",
        "ORG_PATH_SHAPE_INVALID",
        "ORG_REQUIRED",
        "ORG_SOURCE_UNREACHABLE",
        "ORG_SPACE_NOT_JOINED",
        "PAYLOAD_TOO_LARGE",
        "PORT_CLOSING",
        "PORT_OVERLOADED",
        "PREVIEW_EXPIRED",
        "PREVIEW_STALE",
        "PREVIEW_UNKNOWN",
        "OPERATION_IN_PROGRESS",
        "RESUME_AGENT_RESTORE_FAILED",
        "RESUME_SESSION_NOT_FOUND",
        "ROUTE_CLOSED_BEFORE_COMPLETION",
        "ROUTE_IO_FAILED",
        "ROUTE_LEASE_STALE",
        "ROUTINE_BINDING_IMMUTABLE",
        "ROUTINE_LAST_BINDING",
        "ROUTINE_NAME_IMMUTABLE",
        "ROUTINE_SCHEMA_ERROR",
        "ENFORCEMENT_ERROR",
        "ENFORCEMENT_SCOPE_INVALID",
        "VISIBILITY_ERROR",
        "VISIBILITY_SCOPE_INVALID",
        "ROUTINE_UNAVAILABLE",
        "SENDER_NOT_AUTHENTICATED",
        "SENDER_UNRESOLVED",
        "SERVICE_DEVICE_UNAVAILABLE",
        "SERVICE_INVALID_TARGET",
        "SERVICE_NOT_AUTHORIZED",
        "SERVICE_NOT_REGISTERED",
        "SERVICE_PORT_IN_USE",
        "SERVICE_REGISTRY_INVALID",
        "SERVICE_SIDECAR_UNSUPPORTED",
        "SERVICE_UNAVAILABLE",
        "SESSION_SUPERSEDED",
        "STALE_DAEMON_GENERATION",
        "STALE_HARNESS_IO_COMPLETION",
        "STALE_SESSION",
        "STRICT_RESUME_FAILED",
        "SUBMIT_OUTCOME_UNKNOWN",
        "SUMMARY_REQUIRED",
        "ACTOR_QUARANTINED_UNDELIVERED",
        "ACTOR_RESTARTED_UNDELIVERED",
        "ACTOR_STOPPED_UNDELIVERED",
        "AGENT_DESTROY_SETTLEMENT_UNKNOWN",
        "AGENT_HOME_ACCESS_FAILED",
        "AGENT_LAUNCH_IN_PROGRESS",
        "AGENT_RUNTIME_CONTEXT_STALE",
        "AGENT_RUNTIME_LAUNCH_MISMATCH",
        "AGENT_VERSION_CONFLICT",
        "TARGET_IS_NODE",
        "TARGET_NOT_AUTHORIZED",
        "TARGET_NOT_FOUND",
        "TARGET_UNRESOLVED",
        "TRANSFER_CUSTODY_UNAVAILABLE",
        "HOST_BRIDGE_TRANSPORT_ERROR",
        "UNSUPPORTED",
        "UNSUPPORTED_CAPABILITY",
        "UNSUPPORTED_TARGET",
        "USER_DELIVERY_FAILED",
        "USER_DELIVERY_TIMEOUT",
        "USER_DELIVERY_UNAVAILABLE",
        "USE_ADAPTER_COMMAND",
        "VERSION_MISMATCH",
        "WORKFLOW_UNAVAILABLE",
        "PROVIDER_UNSUPPORTED",
        "PROVIDER_SOURCE_MISSING",
        "PROVIDER_SOURCE_AMBIGUOUS",
        "PROVIDER_UNSAFE_PATH",
        "PROVIDER_CREDENTIAL_EXISTS",
        "PROVIDER_GRANT_MISSING",
        "PROVIDER_GRANT_REVOKED",
        "PROVIDER_KEY_NOT_FOUND",
        "PROVIDER_KEY_RECIPIENT_PENDING",
        "PROVIDER_KEY_UNSEAL_FAILED",
        "PROVIDER_KEY_SIGNATURE_INVALID",
        "PROVIDER_STORE_UNAVAILABLE",
        "PROVIDER_STORE_CONFLICT",
        "content-pending",
        "cross-space-uri",
        "invalid-uri",
        "ORG_ACTOR_TIMEOUT",
        "MODEL_GATEWAY_PROXY_UNSUPPORTED",
        "REQUEST_PENDING",
        "REQUEST_EXPIRED",
        "ORG_REQUESTS_CLOSED",
        "INVITE_SUPERSEDED",
        "ORG_STORAGE_UNAVAILABLE",
        "ORG_MAILBOX_LIMIT_REACHED",
        "ORG_REQUEST_OWNER_UNSUPPORTED",
        "ORG_REQUEST_AUTHORITY_CHANGED",
        "PAGE_INCOMPATIBLE",
        "PAGE_SESSION_ENDED",
        "PAGE_SESSION_LIMIT",
    }
)


def test_registry_membership_is_frozen() -> None:
    assert ipc_errors.ALL_CODES == FROZEN_CODES
    # Legacy OrgFS wire values retain their shipped lowercase spelling.
    orgfs_names = {
        "content-pending": "ORGFS_CONTENT_PENDING",
        "invalid-uri": "ORGFS_INVALID_URI",
        "cross-space-uri": "ORGFS_CROSS_SPACE_URI",
    }
    for code in FROZEN_CODES:
        name = orgfs_names.get(code, code)
        assert getattr(ipc_errors, name) == code


def test_retired_contract_codes_are_gone_from_the_registry() -> None:
    from mobe.error import codes
    from mobe.kernel.impl.contracts.daemon import ipc_errors as kernel_ipc_errors

    retired = {
        "INVALID_PARAMS",
        "PIN_CONFLICT",
        "SERVICE_BINDING_NOT_FOUND",
        "SERVICE_NAME_CONFLICT",
        "TRANSFER_STARTS_HELD",
        "TRANSFER_WORKER_NOT_FOUND",
    }
    assert retired.isdisjoint(ipc_errors.ALL_CODES)
    for module in (codes, ipc_errors, kernel_ipc_errors):
        assert retired.isdisjoint(vars(module))


def test_retired_squire_codes_are_gone_from_the_registry() -> None:
    from mobe.error import codes

    for name in ("TARGET_SQUIRE_UNCONFIGURED", "TARGET_SQUIRE_ADAPTER_UNAVAILABLE"):
        assert not hasattr(codes, name)
        assert not hasattr(ipc_errors, name)
        assert name not in ipc_errors.ALL_CODES


def test_harness_named_credential_codes_are_retired() -> None:
    from mobe.error import codes

    name = "CODEX_CREDENTIAL_MISSING"
    assert not hasattr(codes, name)
    assert not hasattr(ipc_errors, name)
    assert name not in ipc_errors.ALL_CODES


RETIRED_ROUTE_CODES = (
    "ROUTE_ADAPTER_UNCONFIGURED",
    "ROUTE_SEND_FAILED",
    "ROUTE_RESOURCES_UNSUPPORTED",
    "ROUTE_RESOURCE_REPLY_UNSUPPORTED",
)
KEPT_ROUTE_CODES = (
    "ROUTE_LEASE_STALE",
    "ROUTE_IO_FAILED",
    "ROUTE_CLOSED_BEFORE_COMPLETION",
)


def test_the_route_send_codes_are_gone_from_the_registry() -> None:
    from mobe.error import codes
    from mobe.kernel.impl.contracts.daemon import ipc_errors as kernel_ipc_errors

    for name in RETIRED_ROUTE_CODES:
        assert not hasattr(codes, name)
        assert not hasattr(ipc_errors, name)
        assert not hasattr(kernel_ipc_errors, name)
        assert name not in ipc_errors.ALL_CODES
        assert name not in FROZEN_CODES


def test_the_route_lease_codes_stay_registered() -> None:
    for name in KEPT_ROUTE_CODES:
        assert getattr(ipc_errors, name) == name
        assert name in ipc_errors.ALL_CODES


def test_unused_capability_errors_are_gone_from_the_registry() -> None:
    from mobe.error import codes
    from mobe.kernel.impl.contracts.daemon import ipc_errors as kernel_ipc_errors

    for name in ("CHANNEL_NOT_AUTHORIZED", "ORG_CONTEXT_NOT_AUTHORIZED"):
        assert not hasattr(codes, name)
        assert not hasattr(ipc_errors, name)
        assert not hasattr(kernel_ipc_errors, name)
        assert name not in ipc_errors.ALL_CODES
        assert name not in FROZEN_CODES


def test_no_literal_proto_code_outside_the_registry() -> None:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path == REGISTRY_FILE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in ipc_errors.ALL_CODES
            ):
                offenders.append(
                    f"{path.relative_to(SRC.parent.parent)}:{node.lineno}: "
                    f'"{node.value}" must be ipc_errors.{node.value}'
                )
    assert not offenders, (
        "proto-facing error codes must come from mobe.error.codes, "
        "never a string literal:\n" + "\n".join(offenders)
    )


def test_codes_from_old_peers_are_recognised() -> None:
    # An old daemon serialises the raw string; a new receiver compares the
    # payload against the imported constant and must match byte-for-byte.
    old_payload = {"code": "SESSION_SUPERSEDED", "message": "superseded"}
    assert old_payload["code"] == ipc_errors.SESSION_SUPERSEDED
    from mobe.core.edge.api.mcp.api import SESSION_SUPERSEDED_CODE

    assert old_payload["code"] == SESSION_SUPERSEDED_CODE
    assert FROZEN_CODES <= ipc_errors.ALL_CODES


def test_every_code_is_defined_in_the_shared_vocabulary() -> None:
    from mobe.error import codes

    hint = (
        "add new wire error codes to src/mobe/error/codes.py and re-export them "
        "from ipc_errors.py; a constant defined only in ipc_errors.py is not registered"
    )
    exported = {
        name: value
        for name, value in vars(ipc_errors).items()
        if name.isupper() and isinstance(value, str)
    }
    for name, value in exported.items():
        assert getattr(codes, name, None) is value, f"{name}: {hint}"
    assert set(exported.values()) == set(ipc_errors.ALL_CODES), hint
    assert ipc_errors.ALL_CODES is codes.ALL_CODES, hint


def _imports_kernel_ipc_errors(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "mobe.kernel"
        and any(alias.name == "ipc_errors" and alias.asname is None for alias in node.names)
        for node in ast.walk(tree)
    )


def test_every_ipc_errors_attribute_used_in_src_exists() -> None:
    """A name read off ``ipc_errors`` must be defined, or the branch dies with AttributeError."""
    missing: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if not _imports_kernel_ipc_errors(tree):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "ipc_errors"
                and not hasattr(ipc_errors, node.attr)
            ):
                missing.append(f"{path.relative_to(SRC)}:{node.lineno}: ipc_errors.{node.attr}")
    assert missing == []


def test_the_interactive_carrier_stop_code_is_gone_from_the_registry() -> None:
    from mobe.error import codes
    from mobe.kernel.impl.contracts.daemon import ipc_errors as kernel_ipc_errors

    name = "INTERACTIVE_CARRIER_STOP_FAILED"
    assert not hasattr(codes, name)
    assert not hasattr(ipc_errors, name)
    assert not hasattr(kernel_ipc_errors, name)
    assert name not in ipc_errors.ALL_CODES
    assert name not in FROZEN_CODES
