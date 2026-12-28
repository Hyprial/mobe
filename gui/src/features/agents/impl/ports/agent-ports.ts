/**
 * Decision record (GUI rework P2 layer 4, 2026-12-09; P2-plan §2.1, §2.2, §3.1, F-interfaces §8.3, §8.7-3):
 * - `createAgentPorts` builds the agents module's ports from the connection the capabilities use, out of the existing
 *   `createAgentsApi`, `createAgentAdapterBindingsFromClient` and `createAdapterRoutesApi`. Each port exists only when
 *   the session may call its method (`accessRefusal` is null) and the client has the handler; otherwise it is absent and
 *   the control it backs is not rendered.
 * - Preserve the creation receipt. Actor-only results need a fresh directory check before editing.
 * - An adapter member stores the adapter's name token (`cell.members[ref].adapter`, the name `adapter.routes.list`
 *   takes), so an adapter's id on the page is its `adapter.list` name.
 * - The same client and method access give the same ports object, so effects keyed on the ports run once per
 *   connection; the draft store is the client's (`draftStoreFor`).
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §1.8, §3.1):
 * - The panel's ports come from the same `createAgentsApi`: 启用 is `createRuntimeActionHandler`, present only when both
 *   `agent.start` and `agent.stop` are; delete needs both `agent.destroy.preview` and `agent.destroy`; the library port
 *   is `createLibraryPort`.
 * - Reset (issue #1502, 2026-12-20) needs both `agent.reset.preview` and `agent.reset`, like delete.
 * Decision record (GUI rework P2 layer 6, 2026-12-09; P2-plan §3.4, v2.12):
 * - Model status and configure use the generated handlers and the same method access as the other Agent ports.
 * #2994 (2026-12-25): when a Magpie model was chosen, create asks `doctor.model-catalog` first and sends no
 * `agent.create` while Magpie has a problem. A failed check counts as `unknown`; a refused method skips the check.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import { createAgentsApi, type AgentsApi } from '../api';
import { AgentRequestError } from '../api/agent-writes';
import { callAgentMethod } from '../api/client';
import { createRuntimeActionHandler } from '../api/contract-gateway';
import { createAgentAdapterBindingsFromClient } from '../api/agent-adapter-bindings';
import { createModelBindingPorts, type HarnessModelPorts } from '../api/model-binding';
import { draftStoreFor, type AgentDraftStore } from '../edit/draft-store';
import type { AgentEditPorts } from '../edit/use-agent-edit-controller';
import { createLibraryPort } from '../panel/library-api';
import type { AgentPanelPorts } from '../panel/use-agent-panel-controller';
import { createAdapterRoutesApi } from '../routes/api';

export interface AgentPortInput {
  readonly client: GeneratedClient;
  readonly methodAccess: MethodAccess;
}

export interface AgentPorts {
  readonly edit: AgentEditPorts;
  readonly panel: AgentPanelPorts;
  readonly model: HarnessModelPorts;
  readonly drafts: AgentDraftStore;
}

const portsByClient = new WeakMap<object, Map<MethodAccess, AgentPorts>>();

function buildEditPorts(client: GeneratedClient, access: MethodAccess): AgentEditPorts {
  const api = createAgentsApi(client, access);
  const can = (method: string) => accessRefusal(access, method) === null;
  const ports: { -readonly [K in keyof AgentEditPorts]: AgentEditPorts[K] } = {};
  const { cellGet, cellUpdate, create, rename, start, list } = api;
  if (cellGet && can('agent.cell.get')) ports.cellGet = (name) => cellGet(name);
  if (cellUpdate && can('agent.cell.update')) ports.cellUpdate = (params) => cellUpdate(params);
  if (create && can('agent.create')) {
    ports.create = async ({ name, cwd, checkModels }) => {
      const check = can('doctor.model-catalog') ? client.doctor?.modelCatalog : undefined;
      if (checkModels && typeof check === 'function') {
        const problem = await check({}).then(
          (report) => report.problem ?? (report.catalog === 'unavailable' ? 'unknown' : undefined),
          () => 'unknown' as const,
        );
        if (problem) throw new AgentRequestError('SERVICE_UNAVAILABLE', 'Magpie check', 'not-dispatched', { problem });
      }
      const outcome = await create({ name, cwd });
      const { agentId, uri, cwd: directory, displayName, createdAtMs } = outcome.entity;
      return { agentId, actor: outcome.actor, uri, cwd: directory, displayName, createdAtMs,
        created: outcome.created, orgMembership: outcome.orgMembership };
    };
  }
  if (rename && can('agent.rename')) {
    ports.rename = async (name, displayName) => {
      await rename(name, displayName);
    };
  }
  if (start && can('agent.start')) ports.start = (name, options) => start(name, options);
  if (can('targets') && typeof client.targets === 'function') {
    ports.targets = async () => (await callAgentMethod('targets', client.targets, { kind: 'agent' as const }, access)).targets;
  }
  if (list && can('agent.list')) ports.list = () => list();
  if (typeof client.adapter?.list === 'function' && can('adapter.list')) {
    const bindings = createAgentAdapterBindingsFromClient(client, access);
    ports.adapters = async () => (await bindings.list()).map((row) => ({
      adapterId: row.name,
      name: row.name,
      agent: row.boundAgent,
      online: row.online,
    }));
  }
  if (typeof client.adapter?.routes?.list === 'function' && can('adapter.routes.list')) {
    const routes = createAdapterRoutesApi(client, access);
    ports.routes = async (adapterId) => (await routes.list(adapterId)).routes.map((route) => route.name);
  }
  return ports;
}

function buildPanelPorts(client: GeneratedClient, access: MethodAccess, edit: AgentEditPorts, model: HarnessModelPorts): AgentPanelPorts {
  const api: AgentsApi = createAgentsApi(client, access);
  const can = (method: string) => accessRefusal(access, method) === null;
  const ports: { -readonly [K in keyof AgentPanelPorts]: AgentPanelPorts[K] } = {};
  if (model.readMember) ports.readMember = model.readMember;
  if (edit.targets) ports.targets = edit.targets;
  if (edit.list) ports.list = edit.list;
  if (edit.cellGet) ports.cellGet = edit.cellGet;
  if (edit.rename) ports.rename = edit.rename;
  if (can('agent.start') && can('agent.stop')) {
    const runtime = createRuntimeActionHandler(api);
    if (runtime) ports.runtime = runtime;
  }
  const { previewDestroy, destroy } = api;
  if (previewDestroy && destroy && can('agent.destroy.preview') && can('agent.destroy')) {
    ports.previewDestroy = (name) => previewDestroy(name);
    ports.destroy = (operationId) => destroy(operationId);
  }
  const { previewReset, reset } = api;
  if (previewReset && reset && can('agent.reset.preview') && can('agent.reset')) {
    ports.previewReset = (name) => previewReset(name);
    ports.reset = (operationId) => reset(operationId);
  }
  const library = createLibraryPort(client, access);
  if (library) ports.library = library;
  return ports;
}

/** The agents module's ports for one connection; the same client and access always give the same object. */
export function createAgentPorts(input: AgentPortInput): AgentPorts {
  let byAccess = portsByClient.get(input.client);
  if (!byAccess) {
    byAccess = new Map();
    portsByClient.set(input.client, byAccess);
  }
  let ports = byAccess.get(input.methodAccess);
  if (!ports) {
    const edit = buildEditPorts(input.client, input.methodAccess);
    const choices = input.client.user?.provider?.models;
    const model: HarnessModelPorts = {
      ...createModelBindingPorts(input.client.agent?.model, input.methodAccess),
      ...(typeof choices === 'function' && accessRefusal(input.methodAccess, 'user.provider.models') === null ? {
        readModelChoices: (harness, signal, permission) => choices(
          permission === 'allow-start' ? { harness } : { harness, connectOnly: true }, { signal }),
      } : {}),
    };
    ports = {
      edit,
      panel: buildPanelPorts(input.client, input.methodAccess, edit, model),
      model,
      drafts: draftStoreFor(input.client),
    };
    byAccess.set(input.methodAccess, ports);
  }
  return ports;
}
