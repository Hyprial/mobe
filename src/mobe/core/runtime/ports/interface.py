"""Public model provider and user-delivery contracts for runtime callers and adapters."""

from collections.abc import Sequence
from enum import StrEnum
from dataclasses import dataclass, field
from typing import Protocol

from .actor_custody import (
    ActorHostCustody,
    ActorHostCustodyPort,
    ActorHostRegistryPort,
)
from .adapter_spec import (
    ADAPTER_PROVIDERS,
    DEFAULT_ADAPTER_PROVIDER,
    AdapterSpec,
    is_adapter_platform,
    is_adapter_provider,
    split_legacy_launch_rows,
)
from .adapter_contracts import (
    AgentIdentitySnapshot,
    ClaimReceiptV1,
    ManagementAuthorizationRefV1,
    OrganizationAuthorizationLeaseV1,
    OrgRef,
)
from .agent_runtime import (
    BASE_CHILD_ENVIRONMENT_NAMES, GENERATED_CHILD_ENVIRONMENT_NAMES, GIT_ONE_SHOT_TRIPLE,
    NATIVE_CONFIG_MAPPING_VERSION, NO_PROXY_ENVIRONMENT_NAMES, P2_CONTROLLED_ENVIRONMENT_NAMES,
    PROXY_ENVIRONMENT_NAMES, SHARED_CREDENTIAL_CONFLICT, SHARED_CREDENTIAL_DIVERGED,
    SHARED_CREDENTIAL_INVALID, SHARED_CREDENTIAL_UNSUPPORTED, AgentConfigError,
    AgentRuntimeContext, AgentRuntimeError, AgentRuntimeNotice, AgentRuntimeRoots,
    ChildEnvironmentLaunch, CompleteChildEnvironment, ConfigManifest, ConfigManifestItem,
    ConfigProjectionReceipt, GitAuthorUnresolvedError, HomeReceipt, NativeAuthLaunchPort,
    NativeConfigProjection, NativeCredentialError, NativeProjectionItem,
    SharedCredentialBinding, apply_runtime_environment_profile, derive_runtime_roots,
    derived_proxy_environment, git_one_shot_is_valid, native_secrets_root,
    preflight_codex_credential, prepare_legacy_claude_native_root,
    validate_shared_credential_binding, validate_shared_credential_environment,
    verify_native_projection, whitelist_replacement_environment,
)
from .harness import (
    PROCESS_FORCE_JOIN_SECONDS, STDERR_TAIL_BYTES, STDERR_TAIL_LINES,
    STDERR_TRUNCATION_MARKER, TURN_IDLE_TIMEOUT_ENV, TURN_TIMEOUT_ENV, BaseRunState,
    BaseTurnProcess, ConcurrentTurnProcess, DeliveryEnqueueGate, HarnessConcurrency,
    HarnessStartError, ObservationHealth, ProgressObservation, RunCertainty, RunFacts,
    RunScope, RunState, SessionFileAmbiguous, SessionFileError, SessionFileNotFound,
    SessionFileOutsideCwd, SteerRejected, SteerUnknown, TurnClient, TurnClientFactory,
    TurnCompletedObserver, TurnFailureSpecObserver, TurnStartedObserver,
    WorkerAuthorityPolicy, WorkerChannel, claude_project_dir_name, concurrency,
    resolve_turn_timeout_seconds, summarize_stderr, worker_mcp_server_config,
    is_user_named_session, mark_user_named_session,
)
from .model_provider import (
    AGY_EFFORTS, ANTHROPIC_BASE_URL_ENV, CLAUDE_AUTO_COMPACT_WINDOW_ENV,
    CLAUDE_CONTEXT_WINDOWS, CLAUDE_CONTEXT_WINDOW_ENV, CLAUDE_EFFORTS, CODEX_EFFORTS,
    DEEPSEEK_ANTHROPIC_BASE_URL, DEEPSEEK_API_KEY_ENV, DEEPSEEK_MODEL,
    DEEPSEEK_OPENAI_BASE_URL, DEEPSEEK_PROVIDER, GEMINI_API_KEY_ENV, GOOGLE_PROVIDER,
    MODEL_BINDING_FAILURES, OPENAI_BASE_URL_ENV, PI_PROJECT_SETTINGS_DIR,
    PI_SETTINGS_NAME, PROFILE, RETIRED_MODEL_NAMES, AgentProviderCredentialMissing,
    HarnessModelProviderError, ModelConnection, agy_provider_environment,
    anthropic_base_url, claude_context_defaults, claude_provider_environment,
    codex_provider_configuration, configuration, integer, openai_base_url,
    pi_effective_model_selection, pi_model_args, pi_model_definitions,
    pi_provider_environment, require_deepseek_key, split_effort_args,
    validate_endpoint, validate_key, validate_model_selection, with_reasoning_effort,
)
from .cadence.bounded_cadence import (
    BoundedCadence,
    CadenceCompleted,
    CadenceProjection,
    CadenceTick,
)
from .lifecycle.operations import (
    LifecycleKind,
    LifecycleOperation,
)
from .lifecycle.receipts import (
    DecideHarnessRestoreCommand,
    HarnessRestoreRegistered,
    RegisterHarnessRestoreCommand,
    AgentLifecycleMutationPort,
    AtomicLifecycleMutationPort,
    ConfirmLifecycleReceiptCommand,
    EndUnfinishedHarnessStartsCommand,
    UnfinishedHarnessStartsEnding,
    FailHarnessLifecycleCommand,
    HarnessLifecycleFailureSettled,
    HarnessLifecycleMutationPort,
    HarnessLifecycleTerminalized,
    LifecycleMutationFailed,
    LifecycleReceiptCompleted,
    RetireLifecycleReceiptCommand,
    RouteLifecycleMutationPort,
    StoredLifecycleReceipt,
    StoredLifecycleResource,
    TerminalizeHarnessLifecycleCommand,
)
from .inbox_watch import (
    Action,
    BACKOFF_CAP_MS,
    Heartbeat,
    InboxChange,
    InboxWatch,
    ListInbox,
    Ok,
    Outcome,
    Quiet,
    Refresh,
    Register,
    Rejected,
    Request,
    Sleep,
    Unreachable,
    Wait,
    backoff_ms,
)
from .model_projection import binding_directory, execution_directory, write_settings
from .harness import communication as external_wire
from .member_terminal import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from .observation import (
    AgentDirectoryNotice,
    LifecycleObservationOwner,
    LifecycleObservationProjection,
    LifecycleObservationReader,
    ignore_agent_directory_notice,
)
from .platform.values import (
    AdapterInstanceRef,
    AudienceSnapshot,
    ChatRef,
    DingTalkProvenanceV1,
    DiscordProvenanceV1,
    FrozenJsonMap,
    FrozenJsonV1,
    IMessageProvenanceV1,
    MailAddressV1,
    MailEnvelopeV1,
    MailProvenanceV1,
    MailRecipientV1,
    MatrixProvenanceV1,
    NativeAlias,
    PlatformRefsV1,
    PlatformScopeV1,
    PlatformUnknownV1,
    PrincipalRef,
    QQProvenanceV1,
    SlackProvenanceV1,
    SourceProvenance,
    TelegramProvenanceV1,
    WeComAppProvenanceV1,
    WeComBotProvenanceV1,
    WeixinProvenanceV1,
    WhatsAppProvenanceV1,
    canonical_json_v1,
    freeze_json_v1,
    frozen_json_digest_v1,
)
from .platform.content import (
    AttachmentBlock,
    AttachmentHandle,
    AuthorizedByteStream,
    ChatContext,
    ChatMessage,
    MentionBlock,
    ReplyReference,
    RichTextBlock,
    TextBlock,
    UnsupportedNativeBlock,
)
from .platform.intents import (
    IntentCapability,
    IntentV1,
)
from .platform.driver import (
    AdapterCloseOutcome,
    AdapterHealth,
    AuthorizedChatTarget,
    CapabilityFactV1,
    CapabilitySnapshot,
    CustodyReceipt,
    HydratedEvent,
    IngressObservation,
    IngressSink,
    IngressUnit,
    NativeCheckpoint,
    NativeSubmissionOutcome,
    NativeTargetResolution,
    NormalizedIngress,
    OnboardingAttempt,
    OnboardingPreflight,
    OperationDraft,
    OperationDraftNode,
    PlatformEventEnvelope,
    RuntimeSession,
    SealedProviderMediaRef,
    VerifiedCallbackRequest,
    VerifiedPlatformIdentity,
)
from .platform.receipts import (
    ChatAuthorizationResourceV1,
    InstanceAuthorizationResourceV1,
    MailDeliveryObservation,
    MailboxEpochV1,
    OperationNode,
    PartSubmission,
    RequiredAuthorizationV1,
    ServiceAuthorizationRefV1,
    SmtpRecipientSubmission,
    SmtpTransactionReceipt,
    TargetReceipt,
    derive_target_receipt,
    reconcile_part_indexes,
    retry_part_indexes,
)
from .platform.transport.effects import (
    HttpEffectAttempt,
    NativeMediaAuthority,
    NativeMediaDenied,
    PlatformTransportEffects,
    TransportResourcePort,
)
from .platform.transport.types import (
    HttpAccepted,
    HttpEffectObservation,
    HttpEffectState,
    HttpRequestPhase,
    NativeMediaScope,
    ResourceCloseOutcome,
    ResourceCloseState,
    SealedNativeMedia,
    WebSocketCloseObservation,
    WebSocketCloseOrigin,
    WebSocketLocalClose,
)
from .process import (
    DaemonInterruptibleHarnessProcess,
    HarnessDelivery,
    HarnessLauncher,
    HarnessResult,
    HarnessResultStatus,
    ManagedHarnessProcess,
    ORIGIN_CHAT_KINDS,
    ORIGIN_FIELD_MAX_CHARS,
    ORIGIN_SENDER_FIELDS,
    COALESCE_KEPT_PHASES,
    KNOWN_PHASES,
    PAYLOAD_LIMIT,
    PHASE_COMPACTION,
    PHASE_MESSAGE_SEGMENT,
    PHASE_RETRY,
    PHASE_THINKING,
    PHASE_TOOL_CALL,
    PHASE_TOOL_RESULT,
    PHASE_TURN_END,
    PHASE_TURN_START,
    PROGRESS_INTENT,
    PROGRESS_SCHEMA,
    ProcessLiveness,
    ProcessLivenessProbeError,
    ProgressEvent,
    ProgressEventError,
    SUMMARY_LIMIT,
    OrphanProcessFactory,
    OrphanProcessPort,
    OwnedHarnessProcess,
    ProcessFactsObserved,
    ProcessOwnerFactory,
    StandaloneActorHostFactory,
    StandaloneActorHostHandle,
    StreamingHarnessProcess,
    classify_harness_failure,
    decode_progress_event,
    delivery_prompt,
    describe_sender,
    encode_progress_event,
    harness_failure_code_error,
    harness_failure_is_permanent,
    origin_sender,
    published_message_origin,
    published_origin,
    visible_message_origin,
)
from .session_ports import (
    HeartbeatSessionCommand,
    RefreshSessionCommand,
    RegisterSessionCommand,
    UnregisterSessionCommand,
)
from .transport import (
    AGENT_TELEPORT_OPS,
    ActorOnlineTransition,
    KeySpace,
    PresenceProjection,
    PresenceView,
    TransportSample,
    TransportSession,
)
from .platform_messaging import (
    AttachmentKind, ChatTarget, FAILURE_KINDS, FailureKind, FailureState, ItemState,
    OperationFailure, PlatformMessaging, SendAttachment, SendItemReceipt, SendReceipt,
    SendRequest, display_sender, items_with_state,
)
from .storage import (
    OwnerFileSnapshot,
    LEFT_ORGS_RELPATH,
    left_orgs_path,
    read_left_orgs,
    PathRules,
    SpaceAdmissionSnapshot,
    SpaceMember,
    SpaceMembersSnapshot,
    EntryChange,
    EntryStore,
    StorageError,
    StoreWatch,
    StoredNode,
    StoredWrite,
    StoredWrites,
    SpaceProtectedDocument,
    SpaceProtectedSection,
)
from .tailnet import (
    AllLocal,
    AuthoritySeed,
    Binding,
    ConfirmedDevices,
    CreateReceipt,
    DeleteConfirmation,
    DestroyPhase,
    DestroyReceipt,
    DeviceKeyMaterial,
    InviteGrant,
    InviteReceipt,
    JoinEntry,
    JoinReceipt,
    JoinStage,
    LeaveReason,
    LeaveReceipt,
    LocalReferences,
    MemberRecord,
    MembershipSnapshot,
    Op,
    PreparedSpaceImport,
    Readiness,
    RedeemInvite,
    ResumeReceipt,
    RemovalJournalPort,
    RevokePlan,
    RevokeReceipt,
    RevokeRequest,
    Scope,
    SnapshotSource,
    StatusSelection,
    TailnetAdmissionPort,
    TailnetBindPort,
    TailnetCreatePort,
    TailnetDestroyPort,
    TailnetDeviceKeyPort,
    TailnetError,
    TailnetInvitePort,
    TailnetJoinPort,
    TailnetLeavePort,
    TailnetPort,
    TailnetRevokePort,
    TailnetRow,
    TailnetStatusPort,
)
from .user_delivery import (
    FencedBeforeAdmission,
    HandoffError,
    LEGACY_USER_DELIVERY_ABSENT,
    ReceivingJournal,
    Registration,
    UserDeliveryIngress,
    UserDeliveryPort,
    UserDeliveryReceipts,
    UserDeliveryRequest,
    UserDeliveryResult,
    UserDeliveryTarget,
    is_user_target,
    optional_receipt_text,
)


PI_CONNECTION_KEY_ENV = "MOBE_PI_CONNECTION_KEY"


class ModelProviderError(RuntimeError):
    """A provider failure identified by a neutral reason without upstream payloads.

    ``problem`` is a key of ``codes.MAGPIE_PROBLEMS``: what the user has to fix.
    It stays ``unknown`` unless the adapter can tell.
    """

    def __init__(
        self, reason: str, *, gateway_status: int | None = None, detail: str | None = None,
        guidance: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.guidance = guidance
        self.problem = "unknown"
        self.reason = reason
        self.gateway_status = gateway_status
        self.detail = detail


@dataclass(frozen=True, slots=True)
class TurnRoute:
    message_id: str
    label: str
    message: str


@dataclass(frozen=True, slots=True)
class ModelExecution:
    model_id: str
    gateway_url: str


@dataclass(frozen=True, slots=True)
class DecisionModelExecution(ModelExecution):
    gateway_key: str = field(repr=False)


class ChatSpeaker(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class ChatTurn:
    speaker: ChatSpeaker
    text: str


@dataclass(frozen=True, slots=True)
class ChatCompletion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ModelProviderPort(Protocol):
    def verified_gateway(self) -> tuple[str, int]:
        """Return the verified local gateway host and port without starting it."""
        ...

    def complete_chat(
        self, model_id: str, messages: Sequence[ChatTurn], *, temperature: float = 0.2,
    ) -> ChatCompletion:
        """Complete a chat using a logical model selected by the runtime."""
        ...

    def list_models(self) -> tuple[str, ...]:
        """Read exact logical IDs without starting the gateway.

        Adapters signal directory failures with ModelProviderError, whose
        ``problem`` names what the user has to fix. A local I/O
        failure can also surface as OSError, including TimeoutError.
        """
        ...

    def probe_decision_model(self, model_id: str) -> None:
        """Verify one selected decision model by making one inference through the gateway."""
        ...

    def prepare_decision_model(self, model_id: str) -> DecisionModelExecution:
        """Validate this selection and return the private worker inputs."""
        ...

    def prepare_model(self, model_id: str) -> ModelExecution:
        """Ensure the gateway is serving this logical ID and return launch inputs."""
        ...


class _GatewayHost(Protocol):
    model_provider: ModelProviderPort


def verified_local_gateway(host: _GatewayHost) -> tuple[str, int] | None:
    """Project discovery and identity failures as unavailability without upstream details."""
    try:
        return host.model_provider.verified_gateway()
    except (ModelProviderError, OSError):
        return None


__all__ = [
    "BoundedCadence",
    "CadenceCompleted",
    "CadenceProjection",
    "CadenceTick",
    "AgentLifecycleMutationPort",
    "AtomicLifecycleMutationPort",
    "ConfirmLifecycleReceiptCommand",
    "EndUnfinishedHarnessStartsCommand",
    "UnfinishedHarnessStartsEnding",
    "FailHarnessLifecycleCommand",
    "DecideHarnessRestoreCommand",
    "HarnessRestoreRegistered",
    "RegisterHarnessRestoreCommand",
    "HarnessLifecycleFailureSettled",
    "HarnessLifecycleMutationPort",
    "HarnessLifecycleTerminalized",
    "LifecycleKind",
    "LifecycleMutationFailed",
    "AgentDirectoryNotice",
    "LifecycleObservationOwner",
    "LifecycleObservationProjection",
    "LifecycleObservationReader",
    "LifecycleOperation",
    "LifecycleReceiptCompleted",
    "RetireLifecycleReceiptCommand",
    "RouteLifecycleMutationPort",
    "StoredLifecycleReceipt",
    "StoredLifecycleResource",
    "TerminalizeHarnessLifecycleCommand",
    "ActorHostCustody",
    "ActorHostCustodyPort",
    "ActorHostRegistryPort",
    "HeartbeatSessionCommand",
    "RefreshSessionCommand",
    "RegisterSessionCommand",
    "UnregisterSessionCommand",
    "Action",
    "BACKOFF_CAP_MS",
    "Heartbeat",
    "InboxChange",
    "InboxWatch",
    "ListInbox",
    "Ok",
    "Outcome",
    "Quiet",
    "Refresh",
    "Register",
    "Rejected",
    "Request",
    "Sleep",
    "Unreachable",
    "Wait",
    "backoff_ms",
    "AgentIdentitySnapshot",
    "ClaimReceiptV1",
    "ManagementAuthorizationRefV1",
    "OrganizationAuthorizationLeaseV1",
    "OrgRef",
    "ADAPTER_PROVIDERS",
    "DEFAULT_ADAPTER_PROVIDER",
    "AdapterSpec",
    "is_adapter_platform",
    "is_adapter_provider",
    "split_legacy_launch_rows",
    "external_wire",
    "MemberTerminalKey",
    "ObservedTerminal",
    "TurnRoute",
    "TerminalEvidence",
    "ModelExecution",
    "ChatCompletion",
    "ChatSpeaker",
    "ChatTurn",
    "DecisionModelExecution",
    "binding_directory",
    "execution_directory",
    "write_settings",
    "ModelProviderError",
    "ModelProviderPort",
    "verified_local_gateway",
    "PI_CONNECTION_KEY_ENV",
    "LEFT_ORGS_RELPATH",
    "left_orgs_path",
    "read_left_orgs",
    "PathRules",
    "SpaceAdmissionSnapshot",
    "OwnerFileSnapshot",
    "SpaceMember",
    "SpaceMembersSnapshot",
    "EntryChange",
    "EntryStore",
    "StorageError",
    "StoreWatch",
    "StoredNode",
    "StoredWrite",
    "StoredWrites",
    "SpaceProtectedDocument",
    "SpaceProtectedSection",
    "AllLocal",
    "AuthoritySeed",
    "Binding",
    "ConfirmedDevices",
    "CreateReceipt",
    "DeleteConfirmation",
    "DestroyPhase",
    "DestroyReceipt",
    "DeviceKeyMaterial",
    "InviteGrant",
    "InviteReceipt",
    "JoinEntry",
    "JoinReceipt",
    "JoinStage",
    "LeaveReason",
    "LeaveReceipt",
    "LocalReferences",
    "MemberRecord",
    "MembershipSnapshot",
    "Op",
    "PreparedSpaceImport",
    "Readiness",
    "RedeemInvite",
    "ResumeReceipt",
    "RemovalJournalPort",
    "RevokePlan",
    "RevokeReceipt",
    "RevokeRequest",
    "Scope",
    "SnapshotSource",
    "StatusSelection",
    "TailnetAdmissionPort",
    "TailnetBindPort",
    "TailnetCreatePort",
    "TailnetDestroyPort",
    "TailnetDeviceKeyPort",
    "TailnetError",
    "TailnetInvitePort",
    "TailnetJoinPort",
    "TailnetLeavePort",
    "TailnetPort",
    "TailnetRevokePort",
    "TailnetRow",
    "TailnetStatusPort",
    "FencedBeforeAdmission",
    "HandoffError",
    "ReceivingJournal",
    "Registration",
    "UserDeliveryIngress",
    "UserDeliveryPort",
    "UserDeliveryReceipts",
    "UserDeliveryRequest",
    "LEGACY_USER_DELIVERY_ABSENT",
    "UserDeliveryResult",
    "UserDeliveryTarget",
    "is_user_target",
    "optional_receipt_text",
    "AdapterInstanceRef",
    "AudienceSnapshot",
    "ChatRef",
    "DingTalkProvenanceV1",
    "DiscordProvenanceV1",
    "FrozenJsonMap",
    "FrozenJsonV1",
    "IMessageProvenanceV1",
    "MailAddressV1",
    "MailEnvelopeV1",
    "MailProvenanceV1",
    "MailRecipientV1",
    "MatrixProvenanceV1",
    "NativeAlias",
    "PlatformRefsV1",
    "PlatformScopeV1",
    "PlatformUnknownV1",
    "PrincipalRef",
    "QQProvenanceV1",
    "SlackProvenanceV1",
    "SourceProvenance",
    "TelegramProvenanceV1",
    "WeComAppProvenanceV1",
    "WeComBotProvenanceV1",
    "WeixinProvenanceV1",
    "WhatsAppProvenanceV1",
    "canonical_json_v1",
    "freeze_json_v1",
    "frozen_json_digest_v1",
    "AttachmentBlock",
    "AttachmentHandle",
    "AuthorizedByteStream",
    "ChatContext",
    "ChatMessage",
    "MentionBlock",
    "ReplyReference",
    "RichTextBlock",
    "TextBlock",
    "UnsupportedNativeBlock",
    "IntentCapability",
    "IntentV1",
    "AdapterCloseOutcome",
    "AdapterHealth",
    "AuthorizedChatTarget",
    "CapabilityFactV1",
    "CapabilitySnapshot",
    "CustodyReceipt",
    "HydratedEvent",
    "IngressObservation",
    "IngressSink",
    "IngressUnit",
    "NativeCheckpoint",
    "NativeSubmissionOutcome",
    "NativeTargetResolution",
    "NormalizedIngress",
    "OnboardingAttempt",
    "OnboardingPreflight",
    "OperationDraft",
    "OperationDraftNode",
    "PlatformEventEnvelope",
    "RuntimeSession",
    "SealedProviderMediaRef",
    "VerifiedCallbackRequest",
    "VerifiedPlatformIdentity",
    "ChatAuthorizationResourceV1",
    "InstanceAuthorizationResourceV1",
    "MailDeliveryObservation",
    "MailboxEpochV1",
    "OperationNode",
    "PartSubmission",
    "RequiredAuthorizationV1",
    "ServiceAuthorizationRefV1",
    "SmtpRecipientSubmission",
    "SmtpTransactionReceipt",
    "TargetReceipt",
    "derive_target_receipt",
    "reconcile_part_indexes",
    "retry_part_indexes",
    "HttpAccepted",
    "HttpEffectAttempt",
    "HttpEffectObservation",
    "HttpEffectState",
    "HttpRequestPhase",
    "NativeMediaAuthority",
    "NativeMediaDenied",
    "NativeMediaScope",
    "PlatformTransportEffects",
    "ResourceCloseOutcome",
    "ResourceCloseState",
    "SealedNativeMedia",
    "TransportResourcePort",
    "WebSocketCloseObservation",
    "WebSocketCloseOrigin",
    "WebSocketLocalClose",
    "DaemonInterruptibleHarnessProcess",
    "HarnessDelivery",
    "HarnessLauncher",
    "HarnessResult",
    "HarnessResultStatus",
    "ManagedHarnessProcess",
    "ORIGIN_CHAT_KINDS",
    "ORIGIN_FIELD_MAX_CHARS",
    "ORIGIN_SENDER_FIELDS",
    "OrphanProcessFactory",
    "OrphanProcessPort",
    "OwnedHarnessProcess",
    "ProcessFactsObserved",
    "ProcessLiveness",
    "ProcessLivenessProbeError",
    "ProcessOwnerFactory",
    "StandaloneActorHostFactory",
    "StandaloneActorHostHandle",
    "StreamingHarnessProcess",
    "classify_harness_failure",
    "delivery_prompt",
    "describe_sender",
    "harness_failure_code_error",
    "harness_failure_is_permanent",
    "origin_sender",
    "published_message_origin",
    "published_origin",
    "visible_message_origin",
    "COALESCE_KEPT_PHASES",
    "KNOWN_PHASES",
    "PAYLOAD_LIMIT",
    "PHASE_COMPACTION",
    "PHASE_MESSAGE_SEGMENT",
    "PHASE_RETRY",
    "PHASE_THINKING",
    "PHASE_TOOL_CALL",
    "PHASE_TOOL_RESULT",
    "PHASE_TURN_END",
    "PHASE_TURN_START",
    "PROGRESS_INTENT",
    "PROGRESS_SCHEMA",
    "ProgressEvent",
    "ProgressEventError",
    "SUMMARY_LIMIT",
    "decode_progress_event",
    "encode_progress_event",
    "AGENT_TELEPORT_OPS",
    "ActorOnlineTransition",
    "KeySpace",
    "PresenceProjection",
    "PresenceView",
    "TransportSample",
    "TransportSession",
    "BASE_CHILD_ENVIRONMENT_NAMES", "GENERATED_CHILD_ENVIRONMENT_NAMES", "GIT_ONE_SHOT_TRIPLE",
    "NATIVE_CONFIG_MAPPING_VERSION", "NO_PROXY_ENVIRONMENT_NAMES", "P2_CONTROLLED_ENVIRONMENT_NAMES",
    "PROXY_ENVIRONMENT_NAMES", "SHARED_CREDENTIAL_CONFLICT", "SHARED_CREDENTIAL_DIVERGED",
    "SHARED_CREDENTIAL_INVALID", "SHARED_CREDENTIAL_UNSUPPORTED", "AgentConfigError",
    "AgentRuntimeContext", "AgentRuntimeError", "AgentRuntimeNotice", "AgentRuntimeRoots",
    "ChildEnvironmentLaunch", "CompleteChildEnvironment", "ConfigManifest", "ConfigManifestItem",
    "ConfigProjectionReceipt", "GitAuthorUnresolvedError", "HomeReceipt", "NativeAuthLaunchPort",
    "NativeConfigProjection", "NativeCredentialError", "NativeProjectionItem",
    "SharedCredentialBinding", "apply_runtime_environment_profile", "derive_runtime_roots",
    "derived_proxy_environment", "git_one_shot_is_valid", "native_secrets_root",
    "preflight_codex_credential", "prepare_legacy_claude_native_root",
    "validate_shared_credential_binding", "validate_shared_credential_environment",
    "verify_native_projection", "whitelist_replacement_environment",
    "PROCESS_FORCE_JOIN_SECONDS", "STDERR_TAIL_BYTES", "STDERR_TAIL_LINES",
    "STDERR_TRUNCATION_MARKER", "TURN_IDLE_TIMEOUT_ENV", "TURN_TIMEOUT_ENV", "BaseRunState",
    "BaseTurnProcess", "ConcurrentTurnProcess", "DeliveryEnqueueGate", "HarnessConcurrency",
    "HarnessStartError", "ObservationHealth", "ProgressObservation", "RunCertainty", "RunFacts",
    "RunScope", "RunState", "SessionFileAmbiguous", "SessionFileError", "SessionFileNotFound",
    "SessionFileOutsideCwd", "SteerRejected", "SteerUnknown", "TurnClient", "TurnClientFactory",
    "TurnCompletedObserver", "TurnFailureSpecObserver", "TurnStartedObserver",
    "WorkerAuthorityPolicy", "WorkerChannel", "claude_project_dir_name", "concurrency",
    "is_user_named_session", "mark_user_named_session",
    "resolve_turn_timeout_seconds", "summarize_stderr", "worker_mcp_server_config",
    "AGY_EFFORTS", "ANTHROPIC_BASE_URL_ENV", "CLAUDE_AUTO_COMPACT_WINDOW_ENV",
    "CLAUDE_CONTEXT_WINDOWS", "CLAUDE_CONTEXT_WINDOW_ENV", "CLAUDE_EFFORTS", "CODEX_EFFORTS",
    "DEEPSEEK_ANTHROPIC_BASE_URL", "DEEPSEEK_API_KEY_ENV", "DEEPSEEK_MODEL",
    "DEEPSEEK_OPENAI_BASE_URL", "DEEPSEEK_PROVIDER", "GEMINI_API_KEY_ENV", "GOOGLE_PROVIDER",
    "MODEL_BINDING_FAILURES", "OPENAI_BASE_URL_ENV", "PI_PROJECT_SETTINGS_DIR",
    "PI_SETTINGS_NAME", "PROFILE", "RETIRED_MODEL_NAMES", "AgentProviderCredentialMissing",
    "HarnessModelProviderError", "ModelConnection", "agy_provider_environment",
    "anthropic_base_url", "claude_context_defaults", "claude_provider_environment",
    "codex_provider_configuration", "configuration", "integer", "openai_base_url",
    "pi_effective_model_selection", "pi_model_args", "pi_model_definitions",
    "pi_provider_environment", "require_deepseek_key", "split_effort_args",
    "validate_endpoint", "validate_key", "validate_model_selection", "with_reasoning_effort",
    "ignore_agent_directory_notice",
    "AttachmentKind", "ChatTarget", "FAILURE_KINDS", "FailureKind", "FailureState", "ItemState",
    "OperationFailure", "PlatformMessaging", "SendAttachment", "SendItemReceipt", "SendReceipt",
    "SendRequest", "display_sender", "items_with_state",
]
