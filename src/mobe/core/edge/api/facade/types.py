"""Public type surface of the ``daemon`` lazy facade.

Decision: codeline-budget split 2026-11-07.  The facade keeps its export table
and ``__getattr__`` (the boundary gate requires them in that module) but no
longer carries the declaration-only imports: they live here and are re-exported
explicitly under ``TYPE_CHECKING``.  Nothing in this module is imported at
runtime, so the lazy export table remains the only runtime binding.

Names whose module path or public spelling carries the model-vendor vocabulary
stay imported in the facade itself: the terminology lint exempts that file only,
and copying those lines here would reintroduce non-whitelisted hits.  The same
holds for the two user-profile names, which the static analyser cannot follow
through a second hop.

Every import keeps its explicit ``X as X`` alias (that redundant alias is what
makes a re-export visible to ruff and to static analysers)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobe.kernel import DaemonOwnershipBusy as DaemonOwnershipBusy
    from mobe.core.app.autoupdate import AUTOUPDATE_CHILD_ENV as AUTOUPDATE_CHILD_ENV
    from mobe.core.app.bootstrap.adapter_registration import (
        AdapterConfigConflictError as AdapterConfigConflictError,
        AdapterExistsError as AdapterExistsError,
        AdapterNotFoundError as AdapterNotFoundError,
    )
    from mobe.core.app.operations.service import (
        ServiceConfig as ServiceConfig,
        ServiceManager as ServiceManager,
        ServiceOwnershipError as ServiceOwnershipError,
    )
    from mobe.core.app.bootstrap.user_bus import (
        USER_BUS_ADDRESS_UNREACHABLE_REASON as USER_BUS_ADDRESS_UNREACHABLE_REASON,
        USER_BUS_UNAVAILABLE_REASON as USER_BUS_UNAVAILABLE_REASON,
    )
    from mobe.core.app.configuration.network_profile import DEFAULT_PROFILE as DEFAULT_PROFILE
    from mobe.core.app.application import DaemonApplication as DaemonApplication
    from mobe.core.edge.services.forwarding.membership.maintenance import TailnetMaintenance as TailnetMaintenance
    from mobe.core.edge.services.tailnet import OfflineMembership as OfflineMembership
    from mobe.core.app.application.start_backoff import read_start_failures as read_start_failures
    from mobe.core.edge.services.tailnet import read_degraded_redemption as read_degraded_redemption
    from mobe.kernel import (
        DaemonStateOwnershipFence as DaemonStateOwnershipFence,
        wait_for_state_ownership as wait_for_state_ownership,
    )
    from mobe.core.runtime.agent.desired_state.store import DesiredStateStore as DesiredStateStore
    from mobe.core.app.configuration.impl.forwarding_config import (
        FORWARDING_SETTINGS_KEY as FORWARDING_SETTINGS_KEY,
        ForwardingConfigurationError as ForwardingConfigurationError,
    )
    from mobe.core.edge.adapters.platform.lark.state.records import IDENTITY_KINDS as IDENTITY_KINDS
    from mobe.core.edge.adapters.platform.lark.credentials.onboarding import (
        LARK_ONBOARDING_REQUIRED_EVENTS as LARK_ONBOARDING_REQUIRED_EVENTS,
        LarkOnboardingError as LarkOnboardingError,
    )
    from mobe.core.edge.adapters.platform.lark.media.media import MediaFetchError as MediaFetchError
    from mobe.core.app.configuration.network_profile import NetworkProfile as NetworkProfile
    from mobe.core.domain.cells.kinds.org.store import (
        OrgContextStore as OrgContextStore,
        OrgStoreError as OrgStoreError,
    )
    from mobe.core.app.configuration.network_profile import PROFILE_FILENAME as PROFILE_FILENAME
    from mobe.core.domain.pac.storage.store import PacGraphStore as PacGraphStore
    from mobe.core.domain.pac.graphs.reactor import PacReactor as PacReactor
    from mobe.core.domain.pac.graphs.projection import Projection as Projection
    from mobe.core.app.autoupdate.alert import (
        RestartProcessObservation as RestartProcessObservation,
        RestartProcessState as RestartProcessState,
    )
    from mobe.core.app.bootstrap.adapter_registration import RouteInput as RouteInput
    from mobe.core.app.autoupdate import SCHEDULE as SCHEDULE
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import SENSITIVE_CAPABILITY_NOTES as SENSITIVE_CAPABILITY_NOTES
    from mobe.kernel import (
        START_ADMISSION_WIDTH_DEFAULT as START_ADMISSION_WIDTH_DEFAULT,
        START_TIMEOUT_SECONDS_DEFAULT as START_TIMEOUT_SECONDS_DEFAULT,
    )
    from mobe.core.edge.adapters.transport.network.tailcat import TailcatSidecarError as TailcatSidecarError
    from mobe.core.app.autoupdate.alert import (
        UPGRADE_ALREADY_CURRENT as UPGRADE_ALREADY_CURRENT,
        UPGRADE_AWAITING_RESTART as UPGRADE_AWAITING_RESTART,
        UPGRADE_DECLINED_DOWNGRADE as UPGRADE_DECLINED_DOWNGRADE,
        UPGRADE_FAILED as UPGRADE_FAILED,
        UPGRADE_INSTALLED as UPGRADE_INSTALLED,
        UPGRADE_UNCONFIRMED as UPGRADE_UNCONFIRMED,
    )
    from mobe.core.edge.adapters.platform.lark.credentials.onboarding import UserActionRequiredError as UserActionRequiredError
    from mobe.core.edge.services.orgfs_web.webserver.interface import WebServiceConfig as WebServiceConfig
    from mobe.core.domain.pac.contracts.workflow import (
        WorkflowSchemaError as WorkflowSchemaError,
        WorkflowSpec as WorkflowSpec,
    )
    from mobe.core.app.bootstrap.adapter_registration import add_lark_gateway as add_lark_gateway
    from mobe.core.app.application.netendpoints.endpoints import _lock_wait_timeout as application_lock_wait_timeout
    from mobe.core.domain.messaging.dispatch.matrix import candidate_json as candidate_json
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import capability_scopes as capability_scopes
    from mobe.core.edge.services.orgfs_web.webserver.interface import check_config as check_config
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import configured_app_id as configured_app_id
    from mobe.core.edge.adapters.platform.lark.credentials.identities import configured_identity_gateway as configured_identity_gateway
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import configured_scope_client as configured_scope_client
    import mobe.core.edge.adapters.platform.lark.contracts.lifecycle as contracts_lifecycle
    import mobe.core.edge.adapters.platform.lark.credentials.reauth as credentials_reauth
    from mobe.core.app.configuration.impl.forwarding_config import daemon_forwarding_environment as daemon_forwarding_environment
    from mobe.core.runtime.harness.capabilities import declare as declare
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import (
        developer_console_permission_url as developer_console_permission_url,
        diagnose_scopes as diagnose_scopes,
    )
    from mobe.core.domain.messaging.dispatch.matrix import dispatch_reminders as dispatch_reminders
    from mobe.core.domain.cells.kinds.org.document import document_summary as document_summary
    from mobe.core.edge.adapters.platform.rollback import downgrade_adapter_state_result as downgrade_adapter_state_result
    from mobe.core.domain.messaging.dispatch.matrix import ensure_dispatch_policy as ensure_dispatch_policy
    from mobe.core.app.bootstrap.adapter_registration import ensure_lark_gateway_addable as ensure_lark_gateway_addable
    from mobe.core.domain.pac.graphs.subscription import events_since as events_since
    from mobe.kernel import IPC_MESSAGE_READ_BODY as IPC_MESSAGE_READ_BODY
    from mobe.core.edge.adapters.platform.lark.media.media import fetch_media as fetch_media
    from mobe.core.domain.pac.graphs.events import follow_lifetime as follow_lifetime
    from mobe.core.app.autoupdate.alert import latest_start_failure as latest_start_failure
    from mobe.core.domain.pac.contracts.workflow import load_workflow_text as load_workflow_text
    from mobe.kernel import node_owner_or_none as node_owner_or_none
    from mobe.core.edge.adapters.platform.lark.credentials.identities import open_identity_store as open_identity_store
    from mobe.core.edge.api.mcp.channel.ownership import _owner_process_status as owner_process_status
    from mobe.core.domain.cells.kinds.org.document import (
        parse_document as parse_document,
        validate_document as validate_document,
    )
    from mobe.core.edge.adapters.platform.lark.media.media import parse_media_ref as parse_media_ref
    from mobe.core.domain.pac.graphs.reactor import planned_to_json as planned_to_json
    from mobe.core.app.processes.process_diagnostics import process_cpu_seconds as process_cpu_seconds
    from mobe.core.app.autoupdate import read_last_run as read_last_run
    from mobe.core.edge.api.mcp.channel.ownership import _read_process_identity as read_process_identity
    from mobe.core.app.configuration.network_profile import read_profile as read_profile
    from mobe.core.edge.adapters.platform.lark.credentials.onboarding import reauthorize_lark_app as reauthorize_lark_app
    from mobe.core.app.bootstrap.adapter_registration import remove_lark_gateway as remove_lark_gateway
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import request_scope_authorization as request_scope_authorization
    from mobe.core.domain.messaging.dispatch.matrix import (
        diagnose as diagnose,
        probe_capabilities as probe_capabilities,
        recorded_candidate_json as recorded_candidate_json,
        resolve as resolve,
    )
    from mobe.core.edge.adapters.platform.lark.credentials.onboarding import resolve_lark_app_credential as resolve_lark_app_credential
    from mobe.kernel import resolve_node_owner as resolve_node_owner
    from mobe.core.app.configuration.network_profile import resolve_profile as resolve_profile
    from mobe.core.app.autoupdate.alert import restart_failure_detail as restart_failure_detail
    from mobe.kernel import restore_followup_budget_seconds as restore_followup_budget_seconds
    from mobe.core.app.autoupdate.alert import run_self_check as run_self_check
    from mobe.core.edge.api.mcp.entry import main as run_mcp_entry
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import scope_apply_url as scope_apply_url
    from mobe.core.domain.cells.kinds.org.document import serialize_document as serialize_document
    from mobe.core.edge.services.orgfs_web.webserver.interface import serve as serve
    from mobe.kernel import SUMMARY_MAX_BYTES as SUMMARY_MAX_BYTES
    from mobe.core.domain.messaging.inbox.contracts.summary import summary_from_text as summary_from_text
    from mobe.core.app.autoupdate.alert import start_failure_line as start_failure_line
    from mobe.core.edge.adapters.platform.lark.credentials.identities import sync_identities as sync_identities
    from mobe.core.edge.adapters.transport.network.peer_reachability import tcp_probe as tcp_probe
    import mobe.core.app.updates as updates
    from mobe.core.edge.adapters.platform.lark.credentials.scopes import valid_scope_name as valid_scope_name
    from mobe.core.app.configuration.network_profile import validate_profile as validate_profile
    import mobe.core.domain.pac.views.missions as views_missions
    import mobe.core.domain.pac.views.overview as views_overview
    from mobe.core.edge.adapters.transport.network.tailcat import verify_tailcat_sidecar as verify_tailcat_sidecar
    from mobe.core.edge.services.orgfs_web.web import with_human_web_urls as with_human_web_urls
    from mobe.core.domain.messaging.dispatch.matrix import workflow_reminders as workflow_reminders
    from mobe.core.app.autoupdate.alert import write_failure_marker as write_failure_marker
    from mobe.core.app.configuration.impl.forwarding_config import write_forwarding_mode as write_forwarding_mode
    from mobe.core.app.application.model_binding.configure.settings import write_model_binding_operation_limit as write_model_binding_operation_limit
    from mobe.core.app.autoupdate import write_last_run as write_last_run
    from mobe.core.domain.cells.kinds.org.orgfs_migration import write_org_fetch_source as write_org_fetch_source
    from mobe.core.app.configuration.network_profile import write_profile as write_profile
    from mobe.core.domain.messaging.dispatch.matrix import write_workflow_reminder as write_workflow_reminder

__all__ = [
    'AUTOUPDATE_CHILD_ENV',
    'AdapterConfigConflictError',
    'AdapterExistsError',
    'AdapterNotFoundError',
    'DEFAULT_PROFILE',
    'DaemonApplication',
    'DaemonOwnershipBusy',
    'DaemonStateOwnershipFence',
    'DesiredStateStore',
    'FORWARDING_SETTINGS_KEY',
    'ForwardingConfigurationError',
    'IDENTITY_KINDS',
    'IPC_MESSAGE_READ_BODY',
    'LARK_ONBOARDING_REQUIRED_EVENTS',
    'LarkOnboardingError',
    'MediaFetchError',
    'NetworkProfile',
    'OfflineMembership',
    'OrgContextStore',
    'OrgStoreError',
    'PROFILE_FILENAME',
    'PacGraphStore',
    'PacReactor',
    'Projection',
    'RestartProcessObservation',
    'RestartProcessState',
    'RouteInput',
    'SCHEDULE',
    'SENSITIVE_CAPABILITY_NOTES',
    'START_ADMISSION_WIDTH_DEFAULT',
    'START_TIMEOUT_SECONDS_DEFAULT',
    'SUMMARY_MAX_BYTES',
    'ServiceConfig',
    'ServiceManager',
    'ServiceOwnershipError',
    'TailcatSidecarError',
    'TailnetMaintenance',
    'UPGRADE_ALREADY_CURRENT',
    'UPGRADE_AWAITING_RESTART',
    'UPGRADE_DECLINED_DOWNGRADE',
    'UPGRADE_FAILED',
    'UPGRADE_INSTALLED',
    'UPGRADE_UNCONFIRMED',
    'USER_BUS_ADDRESS_UNREACHABLE_REASON',
    'USER_BUS_UNAVAILABLE_REASON',
    'UserActionRequiredError',
    'WebServiceConfig',
    'WorkflowSchemaError',
    'WorkflowSpec',
    'add_lark_gateway',
    'application_lock_wait_timeout',
    'candidate_json',
    'capability_scopes',
    'check_config',
    'configured_app_id',
    'configured_identity_gateway',
    'configured_scope_client',
    'contracts_lifecycle',
    'credentials_reauth',
    'daemon_forwarding_environment',
    'declare',
    'developer_console_permission_url',
    'diagnose',
    'diagnose_scopes',
    'dispatch_reminders',
    'document_summary',
    'downgrade_adapter_state_result',
    'ensure_dispatch_policy',
    'ensure_lark_gateway_addable',
    'events_since',
    'fetch_media',
    'follow_lifetime',
    'latest_start_failure',
    'load_workflow_text',
    'node_owner_or_none',
    'open_identity_store',
    'owner_process_status',
    'parse_document',
    'parse_media_ref',
    'planned_to_json',
    'probe_capabilities',
    'process_cpu_seconds',
    'read_degraded_redemption',
    'read_last_run',
    'read_process_identity',
    'read_profile',
    'read_start_failures',
    'reauthorize_lark_app',
    'recorded_candidate_json',
    'remove_lark_gateway',
    'request_scope_authorization',
    'resolve',
    'resolve_lark_app_credential',
    'resolve_node_owner',
    'resolve_profile',
    'restart_failure_detail',
    'restore_followup_budget_seconds',
    'run_mcp_entry',
    'run_self_check',
    'scope_apply_url',
    'serialize_document',
    'serve',
    'start_failure_line',
    'summary_from_text',
    'sync_identities',
    'tcp_probe',
    'updates',
    'valid_scope_name',
    'validate_document',
    'validate_profile',
    'verify_tailcat_sidecar',
    'views_missions',
    'views_overview',
    'wait_for_state_ownership',
    'with_human_web_urls',
    'workflow_reminders',
    'write_failure_marker',
    'write_forwarding_mode',
    'write_last_run',
    'write_model_binding_operation_limit',
    'write_org_fetch_source',
    'write_profile',
    'write_workflow_reminder',
]
