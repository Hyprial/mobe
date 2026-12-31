/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.1–§1.6, §2.3):
 * - The edit page is one pure view over `AgentEditViewModel`; create and edit share it. The controller (layer 4)
 *   gathers the cell, its snapshot, the adapters and the draft into `AgentEditSource`, and `buildAgentEditViewModel`
 *   turns that into rows and labels. The view never reads the draft or calls the daemon.
 * - An action the controller cannot back is left out of `AgentEditActions`, and the view then does not render its
 *   control. A view model never carries a pretend success.
 * - Harness runtime words come from the snapshot phase: missing → 未创建, starting → 启动中, ready / in-turn → 就绪,
 *   stopping / stopped → 已停止, failed → 失败 with a numeric exit status only. A missing snapshot can show 在线 only with a matching published target.
 * - The entry picker appears only with two or more harness members; the flow empty hint names the adapter default
 *   route only when an adapter member exists.
 * - Adapter candidates are the free adapters plus the one this member already holds; occupied rows name the agent that
 *   holds an adapter, or 「本 Agent 的另一个成员」 when another member of this draft holds it.
 * - The deny count is the cell document's. The daemon waives the seeded deny rules for the main Agent (#1652), so a
 *   non-zero count is given only when the Agent is known not to be main; otherwise it is null and not shown.
 * - Connection options follow the daemon's routing rule without copying the parser: `user` goes to an adapter member,
 *   `done` / `ask` go to another harness member. The daemon still decides validity on publish.
 * - A saved harness member shows the CLI command that opens its terminal, when its harness has a screen. The daemon
 *   publishes no such capability to the GUI, so `HARNESSES_WITH_SCREEN` lists them. A member not saved in the cell,
 *   and the create page, have nothing to open.
 * - A member the page shows as running (ready or online) whose terminal reports `blocked` says what it waits for,
 *   from the reported kind only; a kind that is missing or unknown says that the reason was not reported.
 * - A terminal without a status has not reached its input box. The daemon's kind says why, and that text stands in
 *   place of the runtime word for every phase except stopped and failed, so the member is never shown as ready.
 * - A running member whose new settings wait for the end of its turn says so, unless it needs the user first.
 * - agy stops once per new member at its own setup and sign-in, which only the user may answer. The report calls that a
 *   question or a sign-in like any later one, so the member card adds what to do on a first start and does not claim
 *   that this is one.
 */
import type { AvatarSubject, MobeLook } from '../../../../components/avatar';
import type { AgentCellGetResult } from '../../../../client/generated/types';
import type { AgentEditTab } from '../../../../state/routes';
import { AGY_FIRST_START, WAITING_TEXT, attachCommand, needsUser } from '../waiting/waiting-text';
import {
  ADAPTER_ROLE,
  adapterRoute,
  connectionTargets,
  edges,
  effectiveEntry,
  harnessRefs,
  HARNESS_ROLE,
  type CellDocument,
  type CellDraft,
  type ConnectionChange,
  type ConnectionDraft,
  type ConnectionTrigger,
} from './cell-draft';
import type { ProviderAccountsApi } from '../../../model';
import type { AgentDirectoryRow } from '../api';
import type { AgentModelConfiguration, AgentModelHarness, HarnessModelPorts } from '../api/model-binding';
import { connectionSummary, diffGroups, type DiffExtra, type DiffGroup } from './cell-diff';
import type { ModelEdits } from './model/publication';

export type AgentEditMode = { readonly kind: 'create' } | { readonly kind: 'edit'; readonly agentId: string; readonly tab?: AgentEditTab; readonly chooseModel?: true };
export type CellSnapshot = NonNullable<AgentCellGetResult['snapshot']>;
export type HarnessRuntime = 'online' | 'uncreated' | 'starting' | 'ready' | 'stopped' | 'failed';
export type { ConnectionTrigger } from './cell-draft';

export const EDIT_TABS: readonly { readonly id: AgentEditTab; readonly label: string }[] = [
  { id: 'basics', label: '身份' },
  { id: 'members', label: '运行' },
  { id: 'flow', label: '平台接入' },
];

export const HARNESS_KINDS: readonly { readonly id: AgentModelHarness; readonly label: string }[] = [
  { id: 'claude', label: 'Claude Code' },
  { id: 'codex', label: 'Codex' },
  { id: 'pi', label: 'Pi' },
  { id: 'jev', label: 'Jev' },
];

export const RUNTIME_LABEL: Readonly<Record<HarnessRuntime, string>> = {
  online: '在线',
  uncreated: '未创建',
  starting: '启动中',
  ready: '就绪',
  stopped: '已停止',
  failed: '失败',
};

export interface AdapterInfo {
  readonly adapterId: string;
  readonly name: string;
  readonly agent: string | null;
  readonly online: boolean;
}

export interface HarnessMemberRow {
  readonly ref: string;
  readonly displayName: string;
  readonly kind: string | null;
  readonly kindLabel: string;
  readonly model: string | null;
  readonly isDefault: boolean;
  readonly isEntry: boolean;
  readonly runtime: HarnessRuntime;
  readonly lastError: string | null;
  readonly waiting?: string;
}

export interface AdapterMemberRow {
  readonly ref: string;
  readonly adapterId: string | null;
  readonly adapterName: string;
  readonly route: string | null;
  readonly online: boolean | null;
}

export interface ConnectionRow {
  readonly index: number;
  readonly from: string;
  readonly to: string;
  readonly on: readonly string[];
  readonly label: string;
}

export interface AdapterCandidate {
  readonly adapterId: string;
  readonly name: string;
}

export interface OccupiedRow {
  readonly adapterId: string;
  readonly name: string;
  readonly holder: string;
}

export type AgentEditEditor =
  | {
      readonly kind: 'harness';
      readonly ref: string;
      readonly displayName: string;
      readonly harness: string | null;
      readonly model: string | null;
      readonly attachCommand: string | null;
      readonly waiting?: string;
      readonly modelSaveBlocked: string | null;
      readonly activeModel: AgentModelConfiguration | null;
      readonly allow: number;
      readonly deny: number | null;
      readonly runtime: HarnessRuntime;
      readonly lastError: string | null;
    }
  | {
      readonly kind: 'adapter';
      readonly ref: string;
      readonly adapterId: string | null;
      readonly route: string | null;
      readonly candidates: readonly AdapterCandidate[];
      readonly occupied: readonly OccupiedRow[];
      readonly routes: readonly string[] | null;
    }
  | {
      readonly kind: 'connection';
      readonly index: number;
      readonly from: string;
      readonly on: ConnectionTrigger;
      readonly to: string;
      readonly route: string | null;
      readonly fromOptions: readonly string[];
      readonly toOptions: readonly string[];
      readonly disabledTriggers: readonly ConnectionTrigger[];
      readonly routes: readonly string[] | null;
    };

export type AgentEditReview =
  | null
  | { readonly kind: 'no-change'; readonly revision: number | null }
  | {
      readonly kind: 'diff';
      readonly from: number | null;
      readonly groups: readonly DiffGroup[];
      readonly overlaps?: readonly string[];
    };

export interface AgentEditPublish {
  readonly state: 'idle' | 'busy' | 'conflict' | 'unknown';
  readonly current?: number;
  readonly message?: string;
  readonly modelRetry?: boolean;
}

export interface AgentEditViewModel {
  readonly firstStart?: { readonly state: 'starting' | 'failed' | 'check' | 'changed'; readonly message: string };
  readonly status: 'loading' | 'ready' | 'error' | 'gone' | 'unavailable';
  readonly error: string | null;
  readonly mode: 'create' | 'edit';
  readonly title: string;
  readonly tab: AgentEditTab;
  readonly revision: number | null;
  readonly readOnlyStructure: boolean;
  readonly basics: {
    readonly displayName: string;
    readonly responsibility: string | null;
    readonly responsibilityError: string | null;
    readonly avatar: AvatarSubject;
    readonly ownerName: string;
  };
  readonly members: {
    readonly harness: readonly HarnessMemberRow[];
    readonly selfRef: string | null;
    readonly adapters: readonly AdapterMemberRow[];
    readonly entry: { readonly value: string | null; readonly options: readonly string[] } | null;
  };
  readonly flow: { readonly connections: readonly ConnectionRow[]; readonly emptyHint: string };
  readonly run: {
    readonly cwd: string;
    readonly observedCwd: string | null;
    readonly observedCellRevision: number | null;
    readonly cwdVisible: boolean;
    readonly cwdEditable: boolean;
    readonly sessionRef: string | null;
    readonly startAfterCreate: boolean | null;
    readonly runState: string | null;
  };
  readonly editor: AgentEditEditor | null;
  readonly review: AgentEditReview;
  readonly publish: AgentEditPublish;
  readonly creating: boolean;
  readonly dirty: boolean;
  readonly modelSaveBlocked: string | null;
}

export interface AgentEditActions {
  readonly onTab: (tab: AgentEditTab) => void;
  readonly onName?: (value: string) => void;
  readonly onResponsibility?: (value: string) => void;
  readonly onChangeAvatar?: () => void;
  readonly onAddHarness?: () => void;
  readonly onAddAdapter?: () => void;
  readonly onOpenMember?: (ref: string) => void;
  readonly onSetHarnessKind?: (ref: string, kind: string) => void;
  readonly onSetModel?: (ref: string, model: string) => void;
  readonly providerTools?: ProviderAccountsApi['tools'];
  readonly readModelChoices?: HarnessModelPorts['readModelChoices'];
  readonly onSetAdapter?: (ref: string, adapterId: string) => void;
  readonly onSetRoute?: (ref: string, route: string | null) => void;
  readonly onRemoveMember?: (ref: string) => void;
  readonly onSetEntry?: (ref: string) => void;
  readonly onAddConnection?: () => void;
  readonly onOpenConnection?: (index: number) => void;
  readonly onEditConnection?: (index: number, change: ConnectionChange) => void;
  readonly onRemoveConnection?: (index: number) => void;
  readonly onCloseEditor: () => void;
  readonly onCwd?: (value: string) => void;
  readonly onStartAfterCreate?: (on: boolean) => void;
  readonly onReview?: () => void;
  readonly onCreate?: () => void;
  readonly onTryChat?: () => void;
  readonly openingTrial?: boolean;
  readonly onRetryCreate?: () => void;
  readonly onOpenContacts?: () => void;
  readonly onPublish?: () => void;
  readonly onPublishAndStart?: () => void;
  readonly onResumeStart?: () => void;
  readonly onDismissStart?: () => void;
  readonly onBackToEdit: () => void;
  readonly onRefresh: () => void;
  readonly onRetryModel?: () => void;
  readonly onAbandonModel?: () => void;
  readonly onDiscard?: () => void;
  readonly onDelete?: () => void;
  readonly onOpenDevice?: () => void;
  readonly onRetry: () => void;
}

export type EditorTarget = { readonly kind: 'member'; readonly ref: string } | { readonly kind: 'connection'; readonly index: number };

export interface AgentEditSource {
  readonly mode: AgentEditMode;
  readonly status: 'loading' | 'ready' | 'error' | 'gone' | 'unavailable';
  readonly error?: string | null;
  readonly tab: AgentEditTab;
  readonly base: CellDocument | null;
  readonly snapshot: CellSnapshot | null;
  readonly onlineMembers?: readonly string[];
  readonly draft: CellDraft;
  readonly overlaps?: readonly string[];
  readonly agentId: string | null;
  readonly displayName: string;
  readonly baseDisplayName: string | null;
  readonly look: MobeLook | null;
  readonly baseLook?: MobeLook | null;
  readonly image: string | null;
  readonly imageChange?: 'uploaded' | 'removed';
  readonly ownerName: string;
  readonly responsibilitySupported: boolean;
  readonly responsibilityError?: string | null;
  readonly readOnlyStructure: boolean;
  readonly adapters: readonly AdapterInfo[] | null;
  readonly agentDirectory?: readonly AgentDirectoryRow[] | null;
  readonly routes: Readonly<Record<string, readonly string[]>>;
  readonly cwd: string;
  readonly sessionRef?: string | null;
  readonly hasLastSessionId?: boolean | null;
  readonly observedCwd?: string | null;
  readonly observedCell?: CellDocument | null;
  readonly cwdVisible?: boolean;
  readonly baseCwd?: string;
  readonly cwdEditable?: boolean;
  readonly startAfterCreate: boolean;
  readonly runState: string | null;
  readonly editor: EditorTarget | null;
  readonly review: boolean;
  readonly publish: AgentEditPublish;
  readonly creating?: boolean;
  readonly modelEdits?: ModelEdits;
  readonly modelEditor?: {
    readonly selection: AgentModelConfiguration | null;
    readonly active: AgentModelConfiguration | null;
    readonly saveBlocked: string | null;
  };
  readonly modelSaveBlocked?: string | null;
}

function stringField(data: Readonly<Record<string, unknown>> | null, key: string): string | null {
  const value = data?.[key];
  return typeof value === 'string' && value !== '' ? value : null;
}

function ruleCount(data: Readonly<Record<string, unknown>> | null, key: string): number {
  const value = data?.[key];
  return Array.isArray(value) ? value.length : 0;
}

function denyCount(source: AgentEditSource, data: Readonly<Record<string, unknown>> | null): number | null {
  const count = ruleCount(data, 'deny');
  if (count === 0 || source.mode.kind === 'create') return count;
  return directoryAgent(source)?.main === false ? count : null;
}

function directoryAgent(source: AgentEditSource): AgentDirectoryRow | null {
  if (source.agentId === null) return null;
  return source.agentDirectory?.find((agent) => agent.agentId === source.agentId || agent.actor === source.agentId) ?? null;
}

/** Display label of a harness kind; unknown kinds show as written and a missing kind as 本机默认. */
export function harnessKindLabel(kind: string | null): string {
  if (kind === null) return '本机默认';
  return HARNESS_KINDS.find((item) => item.id === kind)?.label ?? kind;
}

/** Maps a snapshot phase to the page's runtime word. */
export function runtimeOf(phase: string | null | undefined): HarnessRuntime {
  switch (phase) {
    case 'starting':
      return 'starting';
    case 'ready':
    case 'in-turn':
      return 'ready';
    case 'stopping':
    case 'stopped':
      return 'stopped';
    case 'failed':
      return 'failed';
    default:
      return 'uncreated';
  }
}

function snapshotMember(snapshot: CellSnapshot | null, ref: string) {
  return snapshot?.members.find((member) => member.name === ref) ?? null;
}

function cardWaitingOf(snapshot: CellSnapshot | null, ref: string, runtime: HarnessRuntime | undefined): string | undefined {
  const waiting = waitingOf(snapshot, ref, runtime);
  const member = snapshotMember(snapshot, ref);
  const setup = member?.kind === 'agy' && ['question', 'auth'].includes(member.terminal?.statusKind ?? '');
  return needsUser(waiting) && setup ? waiting + AGY_FIRST_START : waiting;
}

function waitingOf(snapshot: CellSnapshot | null, ref: string, runtime: HarnessRuntime | undefined): string | undefined {
  const terminal = snapshotMember(snapshot, ref)?.terminal;
  const text: string | undefined = WAITING_TEXT[terminal?.statusKind as keyof typeof WAITING_TEXT];
  const running = runtime === 'ready' || runtime === 'online';
  const later = running && terminal?.waitingForTurnEnd ? WAITING_TEXT.turnEnd : undefined;
  if (terminal?.status === null) return runtime === 'stopped' || runtime === 'failed' ? undefined : text ?? later;
  return running && terminal?.status === 'blocked' ? text ?? WAITING_TEXT.unknown : later;
}

function adapterName(adapters: readonly AdapterInfo[] | null, adapterId: string | null): string {
  if (adapterId === null) return '未选择接入';
  return adapters?.find((adapter) => adapter.adapterId === adapterId)?.name ?? adapterId;
}

function connectionTrigger(connection: ConnectionDraft): ConnectionTrigger {
  const first = connection.on[0];
  return first === 'done' || first === 'ask' ? first : 'user';
}

function memberData(draft: CellDraft, ref: string) {
  return draft.members.find((member) => member.ref === ref) ?? null;
}

function adapterHolderName(directory: AgentEditSource['agentDirectory'], holder: string): string {
  const agent = directory?.find(({ actor, uri, agentId }) => holder === actor || holder === uri || holder === agentId);
  if (agent) {
    const name = agent.displayName.trim();
    const actorUriFallback = name === agent.actor && name.startsWith('agent:');
    if (name && name !== agent.uri && !actorUriFallback) return name;
    if (agent.agentId) return agent.agentId;
  }
  const prefixLength = holder.startsWith('agent:') ? 'agent:'.length : 0;
  const start = Math.max(prefixLength, holder.length - 12);
  return start > 0 ? `…${holder.slice(start)}` : holder;
}

function adapterEditor(source: AgentEditSource, ref: string): AgentEditEditor {
  const member = memberData(source.draft, ref);
  const adapterId = stringField(member?.data ?? null, 'adapter');
  const heldHere = new Map<string, string>();
  for (const other of source.draft.members) {
    const id = stringField(other.data, 'adapter');
    if (other.role === ADAPTER_ROLE && other.ref !== ref && id !== null) heldHere.set(id, other.ref);
  }
  const adapters = source.adapters ?? [];
  const candidates = adapters
    .filter((adapter) => adapter.adapterId === adapterId || (!heldHere.has(adapter.adapterId) && (adapter.agent === null || adapter.agent === source.agentId)))
    .map((adapter) => ({ adapterId: adapter.adapterId, name: adapter.name }));
  const occupied = adapters.flatMap((adapter): OccupiedRow[] => {
    if (adapter.adapterId === adapterId) return [];
    if (heldHere.has(adapter.adapterId)) return [{ adapterId: adapter.adapterId, name: adapter.name, holder: '本 Agent 的另一个成员' }];
    if (adapter.agent !== null && adapter.agent !== source.agentId) {
      return [{ adapterId: adapter.adapterId, name: adapter.name, holder: `已绑定给 ${adapterHolderName(source.agentDirectory, adapter.agent)}` }];
    }
    return [];
  });
  return {
    kind: 'adapter',
    ref,
    adapterId,
    route: adapterRoute(source.draft, ref),
    candidates,
    occupied,
    routes: adapterId === null ? null : source.routes[adapterId] ?? null,
  };
}

function connectionEditor(source: AgentEditSource, index: number): AgentEditEditor | null {
  const connection = edges(source.draft)[index];
  if (!connection) return null;
  const on = connectionTrigger(connection);
  const harness = harnessRefs(source.draft);
  const toOptions = connectionTargets(source.draft, connection.from, on);
  const target = memberData(source.draft, connection.to);
  const targetAdapter = target?.role === ADAPTER_ROLE ? stringField(target.data, 'adapter') : null;
  return {
    kind: 'connection',
    index,
    from: connection.from,
    on,
    to: connection.to,
    route: connection.route,
    fromOptions: harness,
    toOptions,
    disabledTriggers: (['user', 'done', 'ask'] as const).filter((trigger) => connectionTargets(source.draft, connection.from, trigger).length === 0),
    routes: targetAdapter === null ? null : source.routes[targetAdapter] ?? null,
  };
}

const HARNESSES_WITH_SCREEN: readonly string[] = ['claude', 'codex', 'pi', 'agy'];

function memberCommand(source: AgentEditSource, ref: string, kind: string | null): string | null {
  const agent = directoryAgent(source);
  const saved = source.base?.members.some((member) => member.ref === ref);
  if (agent === null || !saved || kind === null || !HARNESSES_WITH_SCREEN.includes(kind)) return null;
  return attachCommand(agent.actor, ref === agent.uri ? null : ref);
}

function editorOf(source: AgentEditSource, harness: readonly HarnessMemberRow[]): AgentEditEditor | null {
  const target = source.editor;
  if (target === null) return null;
  if (target.kind === 'connection') return connectionEditor(source, target.index);
  const member = memberData(source.draft, target.ref);
  if (member === null) return null;
  if (member.role === ADAPTER_ROLE) return adapterEditor(source, member.ref);
  const row = harness.find((item) => item.ref === member.ref);
  const kind = source.modelEditor?.selection?.harness ?? stringField(member.data, 'kind');
  return {
    kind: 'harness',
    ref: member.ref,
    displayName: row?.isDefault ? `${row.displayName} · ${row.kindLabel}` : `${member.ref} · harness`,
    harness: kind,
    model: source.modelEditor?.selection?.model ?? stringField(member.data, 'model'),
    attachCommand: memberCommand(source, member.ref, kind),
    waiting: cardWaitingOf(source.snapshot, member.ref, row?.runtime),
    activeModel: source.modelEditor?.active ?? null,
    modelSaveBlocked: source.modelEditor?.saveBlocked ?? null,
    allow: ruleCount(member.data, 'allow'),
    deny: denyCount(source, member.data),
    runtime: row?.runtime ?? 'uncreated',
    lastError: row?.lastError ?? null,
  };
}

function reviewOf(source: AgentEditSource): AgentEditReview {
  if (!source.review) return null;
  const groups = diffGroups(source.base, source.draft, diffExtra(source), {
    adapter: (adapterId: string) => adapterName(source.adapters, adapterId),
  });
  const revision = source.base?.revision ?? null;
  if (groups.length === 0) return { kind: 'no-change', revision };
  return { kind: 'diff', from: revision, groups, overlaps: source.overlaps };
}

function diffExtra(source: AgentEditSource): DiffExtra {
  const selfRef = directoryAgent(source)?.uri ?? null;
  const directory = directoryAgent(source);
  const baseLook = source.baseLook ?? null;
  const create = source.mode.kind === 'create';
  return {
    name: [source.baseDisplayName ?? '', source.displayName],
    look: baseLook !== null && source.look !== null ? [baseLook, source.look] : undefined,
    image: source.imageChange,
    cwd: create || (source.cwdEditable ?? false)
      ? [create ? '' : source.baseCwd ?? '', source.cwd.trim()]
      : undefined,
    session: !create && source.cwdEditable && source.cwd.trim() !== (source.baseCwd ?? '').trim()
      ? {
        label: '启动方式',
        value: source.sessionRef
          ? `恢复现有会话 · ${source.sessionRef}`
          : directory?.hasLastSessionId === true ? '恢复保留会话 · 启动时由 daemon 核实' : '普通启动（新会话）',
      }
      : undefined,
    models: Object.entries(source.modelEdits ?? {}).flatMap(([ref, selection]) => selection ? [{
      label: ref === selfRef ? '默认 harness 的模型' : `成员 ${ref} 的模型`,
      value: `${harnessKindLabel(selection.harness)} · ${selection.model.trim() || '未填写'}`,
    }] : []),
  };
}

/** Builds the edit page's view model from what the controller holds. Pure; no daemon calls. */
export function buildAgentEditViewModel(source: AgentEditSource): AgentEditViewModel {
  const { draft, snapshot } = source;
  const entry = effectiveEntry(draft);
  const selfRef = directoryAgent(source)?.uri ?? null;
  const harness = draft.members
    .filter((member) => member.role === HARNESS_ROLE)
    .map((member): HarnessMemberRow => {
      const live = snapshotMember(snapshot, member.ref);
      const phase = runtimeOf(live?.phase);
      const runtime = phase === 'uncreated' && source.onlineMembers?.includes(member.ref) ? 'online' : phase;
      const selection = source.modelEdits?.[member.ref];
      const kind = selection?.harness ?? stringField(member.data, 'kind');
      const isDefault = member.ref === selfRef || (source.mode.kind === 'create' && harnessRefs(draft)[0] === member.ref);
      return {
        ref: member.ref,
        displayName: isDefault ? '默认 harness' : member.ref,
        kind,
        kindLabel: harnessKindLabel(kind),
        model: selection ? (selection.model.trim() || null) : stringField(member.data, 'model'),
        isDefault,
        isEntry: member.ref === entry,
        runtime,
        lastError: runtime === 'failed' && typeof live?.lastError === 'string' && /^exit [0-9]{1,3}$/.test(live.lastError)
          ? live.lastError : null,
        waiting: waitingOf(snapshot, member.ref, runtime),
      };
    });
  const adapters = draft.members
    .filter((member) => member.role === ADAPTER_ROLE)
    .map((member): AdapterMemberRow => {
      const adapterId = stringField(member.data, 'adapter');
      const info = source.adapters?.find((adapter) => adapter.adapterId === adapterId) ?? null;
      return {
        ref: member.ref,
        adapterId,
        adapterName: adapterName(source.adapters, adapterId),
        route: adapterRoute(draft, member.ref),
        online: info === null ? null : info.online,
      };
    });
  const refs = harnessRefs(draft);
  const connections = edges(draft).map((connection, index): ConnectionRow => ({
    index,
    from: connection.from,
    to: connection.to,
    on: connection.on,
    label: connectionSummary(connection),
  }));
  const create = source.mode.kind === 'create';
  const name = source.baseDisplayName ?? source.displayName;
  const review = reviewOf(source);
  return {
    status: source.status,
    error: source.error ?? null,
    mode: source.mode.kind,
    title: create ? '创建 Agent' : `编辑 ${name || (source.mode.kind === 'edit' ? source.mode.agentId : '')}`,
    tab: source.tab,
    revision: source.base?.revision ?? null,
    readOnlyStructure: source.readOnlyStructure,
    basics: {
      displayName: source.displayName,
      responsibility: source.responsibilitySupported ? draft.responsibility ?? '' : null,
      responsibilityError: source.responsibilityError ?? null,
      avatar: { kind: 'agent', name: source.displayName || 'Agent', look: source.look, image: source.image },
      ownerName: source.ownerName,
    },
    members: {
      harness,
      selfRef,
      adapters,
      entry: refs.length >= 2 ? { value: entry, options: refs } : null,
    },
    flow: {
      connections,
      emptyHint: adapters.length > 0 ? '推送走接入的默认路由' : '只在 mobe 里回复',
    },
    run: {
      cwd: source.cwd,
      observedCwd: source.observedCwd ?? null,
      observedCellRevision: source.observedCell?.revision ?? null,
      cwdVisible: source.cwdVisible ?? true,
      cwdEditable: source.cwdEditable ?? create,
      sessionRef: create ? null : source.sessionRef ?? null,
      startAfterCreate: create && refs.length > 0 ? source.startAfterCreate : null,
      runState: create ? null : source.runState,
    },
    editor: editorOf(source, harness),
    review,
    publish: source.publish,
    creating: source.creating ?? false,
    modelSaveBlocked: source.modelSaveBlocked ?? null,
    dirty: review === null ? !draftIsEmpty(source) : review.kind === 'diff',
  };
}

function draftIsEmpty(source: AgentEditSource): boolean {
  if (source.mode.kind === 'create') {
    return source.displayName.trim() === '' && source.draft.members.length === 0 && source.cwd.trim() === '';
  }
  return reviewOf({ ...source, review: true })?.kind !== 'diff';
}
