/**
 * Decision record (GUI deep modules B4, 2026-11-08):
 * - This entry is the only cross-module surface of the agents feature;
 *   implementations live under impl/ and tests may white-box them.
 * - agents.css loads with this entry so page compositions stop importing
 *   styles from inside the implementation tree.
 * - impl/api/mock-style fixtures stay outside this entry; development
 *   compositions import them directly until phase C moves mocks into dev/.
 * - GUI rework P2 layer 4 (2026-12-09): the edit page's view, controller and the module's ports are public here;
 *   the composition in app/routes/agents.tsx is their only consumer.
 * - GUI rework P2 layer 5 (2026-12-09): the Agent object panel's view and controller, and the delete dialog the edit
 *   page shares with it, are public here for the same composition.
 * - GUI rework P2 layer 6 (2026-12-09): the model binding port and state types are public (P2-plan §3.4); the factory
 *   stays inside impl/ports.
 */

import './impl/agents.css';

export { OverviewTab } from './impl/detail/OverviewTab';
export { PlatformBindingsTab } from './impl/detail/PlatformBindingsTab';
export { RelationsTab } from './impl/detail/RelationsTab';
export {
  createLocalAgentGateway,
  type AgentDraft,
  type AgentCredentialPlan,
  type AgentMutationGateway,
  type AgentMutationResult,
} from './impl/AgentMutationGateway';
export {
  createAgentsApi,
  createContractAgentGateway,
  createRuntimeActionHandler,
  directoryRowToExtension,
  directoryRowToView,
  grantRowsToProviderGrants,
  type AgentDirectoryRow,
  type AgentsApi,
} from './impl/api';
export { useAgentDirectory } from './impl/api/use-agent-directory';
export { useAgentRun, useWaitingAgents, useWaitingDirectory, type WaitingAgent } from './impl/waiting/use-waiting-agents';
export { WaitingNotice } from './impl/waiting/WaitingNotice';
export { agentDirectoryOf, followAgentDirectory, type AgentDirectoryStore } from './impl/api/directory/agent-directory-store';
export { mergeOrganizationAgents } from './impl/org-directory';
export {
  createAgentAdapterBindingsFromClient,
  type AgentAdapterBindingRow,
  type AgentAdapterBindingsApi,
} from './impl/api/agent-adapter-bindings';
export {
  agentFailureMessage,
  startFailureMessage,
  toAgentRequestError,
} from './impl/api/agent-writes';
export { prepareAssistantDraft } from './impl/edit/draft-store';
export { AgentEditView, type AgentEditViewProps } from './impl/edit/AgentEditView';
export type { AgentEditActions, AgentEditMode, AgentEditViewModel } from './impl/edit/agent-edit-view-model';
export {
  useAgentEditController,
  type AgentEditAvatar,
  type AgentEditController,
  type AgentEditControllerInput,
  type AgentEditPorts,
  type AgentEditShell,
} from './impl/edit/use-agent-edit-controller';
export { readTrialEntry } from './impl/launch/online-entry';
export { confirmedRow, type CreationResult } from './impl/launch/creation';
export { readDeviceBindings, type DeviceBinding } from './impl/ports/device-bindings';
export { createAgentPorts, type AgentPortInput, type AgentPorts } from './impl/ports/agent-ports';
export { AgentPanelView, type AgentPanelViewProps } from './impl/panel/AgentPanelView';
export type { AgentPanelActions, AgentPanelViewModel } from './impl/panel/agent-panel-view-model';
export {
  useAgentPanelController,
  type AgentPanelController,
  type AgentPanelControllerInput,
  type AgentPanelPorts,
  type AgentPanelShell,
} from './impl/panel/use-agent-panel-controller';
export { DeleteAgentDialog, type DeleteAgentDialogProps } from './impl/panel/DeleteAgentDialog';
export type {
  AgentModelBindingState,
  AgentModelConfiguration,
  AgentModelConfigureRequest,
  AgentModelHarness,
  AgentModelStatus,
  HarnessModelPorts,
} from './impl/api/model-binding';
export {
  getAgentExtension,
  type AgentExtensionSeed,
  type AgentExtensionView,
} from './impl/agent-extensions';
