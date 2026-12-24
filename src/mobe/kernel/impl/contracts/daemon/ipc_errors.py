# Decision (boundary-gui-host move-B step 1, 2026-12-08): the onboarding wire
# failure ``OnboardingGatewayError`` and ``DaemonOwnershipBusy`` live here,
# beside the other IPC exception types.  Both are raised and caught on the daemon
# side and on the GUI runtime host side, which may import only kernel; their
# names, ``code`` values, messages and ``data`` are unchanged.  ``mobe.error``
# keeps only wire code vocabulary, and ``kernel/impl/contracts/daemon`` already
# holds seven direct files, so a separate module was not added.
#
# Decision (#1637, owner 2026-12-21, d-agent-acts-as-user): an Agent may act as
# the user, so an owner method admits every caller on this home's local IPC
# socket and refuses every other origin with LOCAL_OPERATOR_REQUIRED.
# ``require_local_operator`` is that one rule.  It reads the origin the
# transport supplies, never the peer's process topology and never request
# params: ``actor``, ``sessionRef`` and ``onBehalfOf`` do not change the answer.
# It lives here because both ``core/app`` and the edge adapters apply it.
"""Daemon IPC exception types and the transient-code registry.

The wire error-code constants and ``ALL_CODES`` live in
``mobe.error.codes`` (owner decision of 2026-11-19, recorded in that
module's header).  They are re-exported here so every existing
``ipc_errors.X`` reference keeps working; ``mobe.kernel.ipc_errors`` is
unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from mobe.error.codes import (
    ALL_CODES as ALL_CODES,
    MODEL_CONFIGURATION_INVALID as MODEL_CONFIGURATION_INVALID,
    MODEL_CONFIGURATION_CONFLICT as MODEL_CONFIGURATION_CONFLICT,
    MODEL_CONFIGURATION_INCOMPLETE as MODEL_CONFIGURATION_INCOMPLETE,
    MODEL_OPERATION_CAPACITY_EXCEEDED as MODEL_OPERATION_CAPACITY_EXCEEDED,
    MODEL_SESSION_BUSY as MODEL_SESSION_BUSY,
    MODEL_COMBINATION_UNSUPPORTED as MODEL_COMBINATION_UNSUPPORTED,
    MODEL_AUTH_UNAVAILABLE as MODEL_AUTH_UNAVAILABLE,
    MODEL_RESUME_MISMATCH as MODEL_RESUME_MISMATCH,
    INTERACTIVE_KEY_CONNECTION_UNSUPPORTED as INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
    INTERACTIVE_PROVIDER_UNSUPPORTED as INTERACTIVE_PROVIDER_UNSUPPORTED,
    TERMINAL_STILL_FINISHING as TERMINAL_STILL_FINISHING,
    TERMINAL_HOST_UNAVAILABLE as TERMINAL_HOST_UNAVAILABLE,
    TERMINAL_SOCKET_PATH_TOO_LONG as TERMINAL_SOCKET_PATH_TOO_LONG,
    MODEL_UPSTREAM_ERROR as MODEL_UPSTREAM_ERROR,
    USER_KEY_ABSENT as USER_KEY_ABSENT,
    USER_KEY_UNBOUND as USER_KEY_UNBOUND,
    USER_KEY_BINDING_EXPIRED as USER_KEY_BINDING_EXPIRED,
    USER_KEY_QUARANTINED as USER_KEY_QUARANTINED,
    PURPOSE_UNKNOWN as PURPOSE_UNKNOWN,
    PAYLOAD_INVALID as PAYLOAD_INVALID,
    RATE_LIMITED as RATE_LIMITED,
    ORG_MAILBOX_LIMIT_REACHED as ORG_MAILBOX_LIMIT_REACHED,
    ORG_REQUESTS_CLOSED as ORG_REQUESTS_CLOSED,
    ORG_STORAGE_UNAVAILABLE as ORG_STORAGE_UNAVAILABLE,
    ORG_REQUEST_OWNER_UNSUPPORTED as ORG_REQUEST_OWNER_UNSUPPORTED,
    ORG_REQUEST_AUTHORITY_CHANGED as ORG_REQUEST_AUTHORITY_CHANGED,
    REQUEST_EXPIRED as REQUEST_EXPIRED,
    REQUEST_PENDING as REQUEST_PENDING,
    INVITE_SUPERSEDED as INVITE_SUPERSEDED,
    DAEMON_ERROR as DAEMON_ERROR,
    INVALID_REQUEST as INVALID_REQUEST,
    INVALID_ARGUMENT as INVALID_ARGUMENT,
    METHOD_NOT_FOUND as METHOD_NOT_FOUND,
    VERSION_MISMATCH as VERSION_MISMATCH,
    PAGE_INCOMPATIBLE as PAGE_INCOMPATIBLE,
    PAGE_SESSION_ENDED as PAGE_SESSION_ENDED,
    PAGE_SESSION_LIMIT as PAGE_SESSION_LIMIT,
    IPC_REQUEST_TOO_LARGE as IPC_REQUEST_TOO_LARGE,
    DAEMON_NOT_READY as DAEMON_NOT_READY,
    DAEMON_RESTORING as DAEMON_RESTORING,
    DAEMON_UNAVAILABLE as DAEMON_UNAVAILABLE,
    IPC_TIMEOUT as IPC_TIMEOUT,
    DAEMON_DISCONNECTED as DAEMON_DISCONNECTED,
    DAEMON_START_FAILED as DAEMON_START_FAILED,
    HARNESS_CREDENTIAL_MISSING as HARNESS_CREDENTIAL_MISSING,
    HARNESS_LAUNCH_UNTRUSTED as HARNESS_LAUNCH_UNTRUSTED,
    HARNESS_START_FAILED as HARNESS_START_FAILED,
    HARNESS_BINARY_MISSING as HARNESS_BINARY_MISSING,
    DAEMON_START_TIMEOUT as DAEMON_START_TIMEOUT,
    MOBE_HOME_IN_USE as MOBE_HOME_IN_USE,
    AMBIGUOUS_TARGET as AMBIGUOUS_TARGET,
    INVALID_AGENT_NAME as INVALID_AGENT_NAME,
    UNSUPPORTED_TARGET as UNSUPPORTED_TARGET,
    TARGET_IS_NODE as TARGET_IS_NODE,
    TARGET_UNRESOLVED as TARGET_UNRESOLVED,
    SENDER_UNRESOLVED as SENDER_UNRESOLVED,
    TARGET_NOT_AUTHORIZED as TARGET_NOT_AUTHORIZED,
    SENDER_NOT_AUTHENTICATED as SENDER_NOT_AUTHENTICATED,
    ORG_REQUIRED as ORG_REQUIRED,
    MESSAGE_REPLY_UNAVAILABLE as MESSAGE_REPLY_UNAVAILABLE,
    MESSAGE_REPLY_RESOURCES_UNSUPPORTED as MESSAGE_REPLY_RESOURCES_UNSUPPORTED,
    SUMMARY_REQUIRED as SUMMARY_REQUIRED,
    MESSAGE_BODY_UNAVAILABLE as MESSAGE_BODY_UNAVAILABLE,
    MESSAGE_ACK_UNAVAILABLE as MESSAGE_ACK_UNAVAILABLE,
    INBOX_BATCH_SPILL_UNAVAILABLE as INBOX_BATCH_SPILL_UNAVAILABLE,
    INBOX_CONTENT_INVALID as INBOX_CONTENT_INVALID,
    USER_DELIVERY_UNAVAILABLE as USER_DELIVERY_UNAVAILABLE,
    USER_DELIVERY_FAILED as USER_DELIVERY_FAILED,
    ATTACHMENT_PATH_REFUSED as ATTACHMENT_PATH_REFUSED,
    USER_DELIVERY_TIMEOUT as USER_DELIVERY_TIMEOUT,
    SUBMIT_OUTCOME_UNKNOWN as SUBMIT_OUTCOME_UNKNOWN,
    PREVIEW_UNKNOWN as PREVIEW_UNKNOWN,
    PREVIEW_EXPIRED as PREVIEW_EXPIRED,
    PREVIEW_STALE as PREVIEW_STALE,
    OPERATION_IN_PROGRESS as OPERATION_IN_PROGRESS,
    SESSION_SUPERSEDED as SESSION_SUPERSEDED,
    STALE_SESSION as STALE_SESSION,
    STALE_DAEMON_GENERATION as STALE_DAEMON_GENERATION,
    MCP_CHANNEL_STALE as MCP_CHANNEL_STALE,
    AGENT_EXISTS as AGENT_EXISTS,
    AGENT_NOT_FOUND as AGENT_NOT_FOUND,
    AGENT_NOT_ON_THIS_DEVICE as AGENT_NOT_ON_THIS_DEVICE,
    USER_AGENT_IMMUTABLE as USER_AGENT_IMMUTABLE,
    MAIN_AGENT_UNDELETABLE as MAIN_AGENT_UNDELETABLE,
    MAIN_AGENT_NOT_MOVABLE as MAIN_AGENT_NOT_MOVABLE,
    CONVERSATION_NOT_FOUND as CONVERSATION_NOT_FOUND,
    CONVERSATION_NOT_MEMBER as CONVERSATION_NOT_MEMBER,
    MESSAGE_NOT_IN_CONVERSATION as MESSAGE_NOT_IN_CONVERSATION,
    BLOCK_NOT_FOUND as BLOCK_NOT_FOUND,
    BLOCK_NOT_PUBLISHABLE as BLOCK_NOT_PUBLISHABLE,
    FEED_REF_INVALID as FEED_REF_INVALID,
    AGENT_ADDRESS_RETIRED as AGENT_ADDRESS_RETIRED,
    RESUME_AGENT_RESTORE_FAILED as RESUME_AGENT_RESTORE_FAILED,
    AGENT_MIGRATION_BUSY as AGENT_MIGRATION_BUSY,
    AGENT_SECRET_RESOLUTION_FAILED as AGENT_SECRET_RESOLUTION_FAILED,
    HARNESS_ARGS_CONFLICT as HARNESS_ARGS_CONFLICT,
    HARNESS_ARGS_INVALID as HARNESS_ARGS_INVALID,
    HARNESS_ARGS_DANGEROUS_CONFIRMATION_REQUIRED as HARNESS_ARGS_DANGEROUS_CONFIRMATION_REQUIRED,
    UNSUPPORTED_CAPABILITY as UNSUPPORTED_CAPABILITY,
    ADAPTER_NOT_FOUND as ADAPTER_NOT_FOUND,
    ADAPTER_RELOAD_FAILED as ADAPTER_RELOAD_FAILED,
    USE_ADAPTER_COMMAND as USE_ADAPTER_COMMAND,
    DISPATCH_ROLE_MISMATCH as DISPATCH_ROLE_MISMATCH,
    CONTEXT_EXHAUSTED as CONTEXT_EXHAUSTED,
    LIFECYCLE_MANAGER_UNAVAILABLE as LIFECYCLE_MANAGER_UNAVAILABLE,
    LIFECYCLE_OPERATION_UNSETTLED as LIFECYCLE_OPERATION_UNSETTLED,
    LIFECYCLE_OPERATION_TIMEOUT as LIFECYCLE_OPERATION_TIMEOUT,
    PORT_CLOSING as PORT_CLOSING,
    PORT_OVERLOADED as PORT_OVERLOADED,
    LIFECYCLE_DOMAIN_FAILED as LIFECYCLE_DOMAIN_FAILED,
    LIFECYCLE_COMPENSATION_TIMEOUT as LIFECYCLE_COMPENSATION_TIMEOUT,
    DOMAIN_COMMAND_TIMEOUT as DOMAIN_COMMAND_TIMEOUT,
    ROUTE_LEASE_STALE as ROUTE_LEASE_STALE,
    ROUTE_IO_FAILED as ROUTE_IO_FAILED,
    ROUTE_CLOSED_BEFORE_COMPLETION as ROUTE_CLOSED_BEFORE_COMPLETION,
    HARNESS_RUNTIME_CLOSING as HARNESS_RUNTIME_CLOSING,
    HARNESS_LIFECYCLE_IN_PROGRESS as HARNESS_LIFECYCLE_IN_PROGRESS,
    LIFECYCLE_ATTEMPT_SETTLED as LIFECYCLE_ATTEMPT_SETTLED,
    HARNESS_LIFECYCLE_RECEIPT_MISMATCH as HARNESS_LIFECYCLE_RECEIPT_MISMATCH,
    HARNESS_LIFECYCLE_STORE_MISSING as HARNESS_LIFECYCLE_STORE_MISSING,
    HARNESS_IO_FAILED as HARNESS_IO_FAILED,
    STALE_HARNESS_IO_COMPLETION as STALE_HARNESS_IO_COMPLETION,
    HARNESS_START_TIMEOUT as HARNESS_START_TIMEOUT,
    HARNESS_COMPLETION_HANDOFF_FAILED as HARNESS_COMPLETION_HANDOFF_FAILED,
    AGENT_HOME_ACCESS_FAILED as AGENT_HOME_ACCESS_FAILED,
    AGENT_RUNTIME_CONTEXT_STALE as AGENT_RUNTIME_CONTEXT_STALE,
    AGENT_RUNTIME_LAUNCH_MISMATCH as AGENT_RUNTIME_LAUNCH_MISMATCH,
    AGENT_LAUNCH_IN_PROGRESS as AGENT_LAUNCH_IN_PROGRESS,
    AGENT_DESTROY_SETTLEMENT_UNKNOWN as AGENT_DESTROY_SETTLEMENT_UNKNOWN,
    AGENT_VERSION_CONFLICT as AGENT_VERSION_CONFLICT,
    ACTOR_STOPPED_UNDELIVERED as ACTOR_STOPPED_UNDELIVERED,
    ACTOR_RESTARTED_UNDELIVERED as ACTOR_RESTARTED_UNDELIVERED,
    ACTOR_QUARANTINED_UNDELIVERED as ACTOR_QUARANTINED_UNDELIVERED,
    SERVICE_INVALID_TARGET as SERVICE_INVALID_TARGET,
    SERVICE_PORT_IN_USE as SERVICE_PORT_IN_USE,
    SERVICE_UNAVAILABLE as SERVICE_UNAVAILABLE,
    SERVICE_NOT_REGISTERED as SERVICE_NOT_REGISTERED,
    SERVICE_SIDECAR_UNSUPPORTED as SERVICE_SIDECAR_UNSUPPORTED,
    SERVICE_REGISTRY_INVALID as SERVICE_REGISTRY_INVALID,
    SERVICE_DEVICE_UNAVAILABLE as SERVICE_DEVICE_UNAVAILABLE,
    SERVICE_NOT_AUTHORIZED as SERVICE_NOT_AUTHORIZED,
    MEMBERSHIP_SIDECAR_TIMEOUT as MEMBERSHIP_SIDECAR_TIMEOUT,
    FORWARDING_RECONCILE_TIMEOUT as FORWARDING_RECONCILE_TIMEOUT,
    FORWARDING_RECONCILE_FAILED as FORWARDING_RECONCILE_FAILED,
    ROUTINE_SCHEMA_ERROR as ROUTINE_SCHEMA_ERROR,
    ENFORCEMENT_ERROR as ENFORCEMENT_ERROR,
    ENFORCEMENT_SCOPE_INVALID as ENFORCEMENT_SCOPE_INVALID,
    VISIBILITY_ERROR as VISIBILITY_ERROR,
    VISIBILITY_SCOPE_INVALID as VISIBILITY_SCOPE_INVALID,
    ROUTINE_UNAVAILABLE as ROUTINE_UNAVAILABLE,
    ROUTINE_NAME_IMMUTABLE as ROUTINE_NAME_IMMUTABLE,
    ROUTINE_BINDING_IMMUTABLE as ROUTINE_BINDING_IMMUTABLE,
    ROUTINE_LAST_BINDING as ROUTINE_LAST_BINDING,
    WORKFLOW_UNAVAILABLE as WORKFLOW_UNAVAILABLE,
    ORG_SOURCE_UNREACHABLE as ORG_SOURCE_UNREACHABLE,
    ORG_SPACE_NOT_JOINED as ORG_SPACE_NOT_JOINED,
    ORG_PATH_SHAPE_INVALID as ORG_PATH_SHAPE_INVALID,
    ORGFS_CONTENT_PENDING as ORGFS_CONTENT_PENDING,
    ORGFS_INVALID_SPACE_DIRECTORY as ORGFS_INVALID_SPACE_DIRECTORY,
    ORGFS_LAYOUT_UNSUPPORTED as ORGFS_LAYOUT_UNSUPPORTED,
    ORGFS_SPACES_FULL as ORGFS_SPACES_FULL,
    ORGFS_INVALID_URI as ORGFS_INVALID_URI,
    ORGFS_CROSS_SPACE_URI as ORGFS_CROSS_SPACE_URI,
    ORGFS_ACL_SPACE_EXTERNAL_MUTATION as ORGFS_ACL_SPACE_EXTERNAL_MUTATION,
    ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG as ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG,
    ORG_ACL_WRITE_DENIED as ORG_ACL_WRITE_DENIED,
    ORG_ACL_GRANT_FORBIDDEN as ORG_ACL_GRANT_FORBIDDEN,
    ORG_ACL_GRANT_NOT_OWNED as ORG_ACL_GRANT_NOT_OWNED,
    UNSUPPORTED as UNSUPPORTED,
    PAYLOAD_TOO_LARGE as PAYLOAD_TOO_LARGE,
    IDENTITY_OVERRIDE_FORBIDDEN as IDENTITY_OVERRIDE_FORBIDDEN,
    IDENTITY_UNBOUND as IDENTITY_UNBOUND,
    IDENTITY_CONFLICT as IDENTITY_CONFLICT,
    IDENTITY_SOURCE_UNAVAILABLE as IDENTITY_SOURCE_UNAVAILABLE,
    CALLER_NOT_AUTHORIZED as CALLER_NOT_AUTHORIZED,
    LOCAL_OPERATOR_REQUIRED as LOCAL_OPERATOR_REQUIRED,
    TARGET_NOT_FOUND as TARGET_NOT_FOUND,
    HOST_BRIDGE_TRANSPORT_ERROR as HOST_BRIDGE_TRANSPORT_ERROR,
    AGENT_INCARNATION_MISMATCH as AGENT_INCARNATION_MISMATCH,
    AGENT_CONFIG_CAS_MISMATCH as AGENT_CONFIG_CAS_MISMATCH,
    AGENT_CONFIG_REBIND_INVALID_SOURCE as AGENT_CONFIG_REBIND_INVALID_SOURCE,
    AGENT_CONFIG_REBIND_INVALID_MAPPING as AGENT_CONFIG_REBIND_INVALID_MAPPING,
    AGENT_CONFIG_REBIND_SYMLINK as AGENT_CONFIG_REBIND_SYMLINK,
    AGENT_CONFIG_REBIND_OWNERSHIP as AGENT_CONFIG_REBIND_OWNERSHIP,
    AGENT_CONFIG_REBIND_MODE as AGENT_CONFIG_REBIND_MODE,
    AGENT_CONFIG_REBIND_SECRET_CONTENT as AGENT_CONFIG_REBIND_SECRET_CONTENT,
    AGENT_CONFIG_REBIND_IN_PROGRESS as AGENT_CONFIG_REBIND_IN_PROGRESS,
    AGENT_CONFIG_REBIND_NO_BINDING as AGENT_CONFIG_REBIND_NO_BINDING,
    AGENT_CONFIG_REBIND_SOURCE_DRIFT as AGENT_CONFIG_REBIND_SOURCE_DRIFT,
    AGENT_CONFIG_REBIND_RECEIPT_INVALID as AGENT_CONFIG_REBIND_RECEIPT_INVALID,
    AGENT_CONFIG_REBIND_TARGET_DRIFT as AGENT_CONFIG_REBIND_TARGET_DRIFT,
    AGENT_CONFIG_REBIND_NOT_QUIESCENT as AGENT_CONFIG_REBIND_NOT_QUIESCENT,
    AGENT_CONFIG_REBIND_CLEANUP_FAILED as AGENT_CONFIG_REBIND_CLEANUP_FAILED,
    LIFECYCLE_INCARNATION_UNSUPPORTED as LIFECYCLE_INCARNATION_UNSUPPORTED,
    HARNESS_RUNTIME_OBSERVATION_UNAUTHORIZED as HARNESS_RUNTIME_OBSERVATION_UNAUTHORIZED,
    TRANSFER_CUSTODY_UNAVAILABLE as TRANSFER_CUSTODY_UNAVAILABLE,
    STRICT_RESUME_FAILED as STRICT_RESUME_FAILED,
    RESUME_SESSION_NOT_FOUND as RESUME_SESSION_NOT_FOUND,
    PROVIDER_UNSUPPORTED as PROVIDER_UNSUPPORTED,
    PROVIDER_SOURCE_MISSING as PROVIDER_SOURCE_MISSING,
    PROVIDER_SOURCE_AMBIGUOUS as PROVIDER_SOURCE_AMBIGUOUS,
    PROVIDER_UNSAFE_PATH as PROVIDER_UNSAFE_PATH,
    PROVIDER_CREDENTIAL_EXISTS as PROVIDER_CREDENTIAL_EXISTS,
    PROVIDER_GRANT_MISSING as PROVIDER_GRANT_MISSING,
    PROVIDER_GRANT_REVOKED as PROVIDER_GRANT_REVOKED,
    PROVIDER_KEY_NOT_FOUND as PROVIDER_KEY_NOT_FOUND,
    PROVIDER_KEY_RECIPIENT_PENDING as PROVIDER_KEY_RECIPIENT_PENDING,
    PROVIDER_KEY_UNSEAL_FAILED as PROVIDER_KEY_UNSEAL_FAILED,
    PROVIDER_KEY_SIGNATURE_INVALID as PROVIDER_KEY_SIGNATURE_INVALID,
    PROVIDER_STORE_UNAVAILABLE as PROVIDER_STORE_UNAVAILABLE,
    PROVIDER_STORE_CONFLICT as PROVIDER_STORE_CONFLICT,
    AUTH_OPERATION_CONFLICT as AUTH_OPERATION_CONFLICT,
    AUTH_OPERATION_NOT_FOUND as AUTH_OPERATION_NOT_FOUND,
    DEVICE_ENSURE_FAILED as DEVICE_ENSURE_FAILED,
    REGISTRATION_UNAVAILABLE as REGISTRATION_UNAVAILABLE,
    ORG_CELL_UNBOUND as ORG_CELL_UNBOUND,
    ORG_ALREADY_DELETED as ORG_ALREADY_DELETED,
    ORG_ACTOR_TIMEOUT as ORG_ACTOR_TIMEOUT,
    MODEL_GATEWAY_PROXY_UNSUPPORTED as MODEL_GATEWAY_PROXY_UNSUPPORTED,
    PROXY_REVISION_CONFLICT as PROXY_REVISION_CONFLICT,
)


class DaemonRequestError(RuntimeError):
    """One daemon IPC refusal carrying its stable wire code and optional data."""

    def __init__(self, code: str, message: str, data: Any | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


def require_local_operator(origin: str | None, message: str) -> None:
    """Admit a request from this home's local IPC socket; refuse any other origin."""
    if origin != "ipc":
        raise DaemonRequestError(LOCAL_OPERATOR_REQUIRED, message)


class SubmitOutcomeUnknownError(DaemonRequestError):
    """A submitted command has no confirmed outcome; never proof of rejection.

    Deliberately outside the generic transient registry: retry requires the
    original target, payload and idempotency key, not an arbitrary new call.
    """

    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(SUBMIT_OUTCOME_UNKNOWN, message, data)


class OnboardingGatewayError(Exception):
    """A refused onboarding call carrying a public wire code and data.

    The port chooses a code from the MethodSpec's declared error set.  The
    handler still verifies the declaration and downgrades an undeclared code to
    ``DAEMON_ERROR``; internal receipt/recovery/store errors are never assigned
    a new wire code here.
    """

    def __init__(
        self, code: str, message: str, data: Any | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class DaemonOwnershipBusy(RuntimeError):
    code = "DAEMON_OWNERSHIP_BUSY"


#: Wire code -> registered transient class (PR #332 F4②).  Populated
#: exclusively by ``TransientDaemonError.__init_subclass__`` -- the ONE
#: registration point; nothing outside this module adds, removes or
#: re-points an entry.
_TRANSIENT_CODE_CLASSES: dict[str, type["TransientDaemonError"]] = {}


class TransientDaemonError(DaemonRequestError):
    """A daemon-IPC failure whose cause is expected to pass on its own.

    PR #332 F4② (Allen 2026-09-03): ONE exception hierarchy, ONE
    registration point, BOTH ends.  The daemon mints a subclass and its
    ``.code`` is what ``_response`` serialises onto the wire; every client
    (CLI / MCP agent-channel / Lark adapter worker / e2e runner) turns an
    envelope code back into THE SAME class through
    :func:`transient_error_from_code`, so "is this failure transient?" is
    answered exactly once in the codebase -- ``except TransientDaemonError``
    (or one of the registered subclasses).  Re-introducing a string
    comparison against one of these codes is a second judgment system and
    turns ``tests/test_ipc_transient_judgment.py`` red.

    ``DaemonRequestError`` base keeps every existing ``except
    DaemonRequestError`` / ``except RuntimeError`` handler working.
    """

    #: The registered wire code; each subclass declares exactly one.
    CODE: str

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        code = cls.__dict__.get("CODE")
        if not isinstance(code, str) or not code:
            raise TypeError(f"{cls.__name__} must declare its CODE string")
        registered = _TRANSIENT_CODE_CLASSES.setdefault(code, cls)
        if registered is not cls:
            raise TypeError(
                f"transient code {code} is already registered to "
                f"{registered.__name__}; one code, one class"
            )

    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(self.CODE, message, data)


class DaemonRestoringError(TransientDaemonError):
    """The restore gate refused a heavy method at dispatch (pre-side-effect).

    Safe to wait out: the refusal happens BEFORE any effect, so a refused
    mutation never executed (F4①).
    """

    CODE = DAEMON_RESTORING


class DaemonUnavailableError(TransientDaemonError):
    """Only a local connect failure proves no request frame was sent."""

    CODE = DAEMON_UNAVAILABLE

    def __init__(self, message: str, data: Any | None = None, *, before_send: bool = False) -> None:
        super().__init__(message, data)
        self.before_send = before_send


class DaemonDisconnectedError(TransientDaemonError):
    """The daemon peer closed the IPC connection before answering."""

    CODE = DAEMON_DISCONNECTED


class IpcTimeoutError(TransientDaemonError):
    """The daemon did not answer within the request timeout."""

    CODE = IPC_TIMEOUT

    def __init__(self, message: str, data: Any | None = None, *, before_send: bool = False) -> None:
        super().__init__(message, data)
        self.before_send = before_send


#: The frozen code -> class view of the transient registry.
TRANSIENT_CODE_CLASSES: Mapping[str, type[TransientDaemonError]] = MappingProxyType(
    _TRANSIENT_CODE_CLASSES
)


def transient_error_from_code(
    code: str, message: str, data: Any | None = None
) -> TransientDaemonError | None:
    """Deserialize a wire ``error.code`` into its registered class (F4②).

    Returns the registered instance, or ``None`` for every code that is not
    a registered transient code -- including codes a version-skewed newer
    peer minted that this build has never heard of.  ``None`` is the
    "fallback" half of the ruling: the caller routes it down its existing
    permanent-error class (``CliError`` / ``DaemonRequestRejected`` /
    ``DaemonRequestError`` / the runner's hard failure), which carries the
    unknown code verbatim; the lookup itself never raises, so an unknown
    code degrades to a permanent-looking refusal instead of crashing the
    client.
    """

    registered = _TRANSIENT_CODE_CLASSES.get(code)
    if registered is None:
        return None
    return registered(message, data)
