/**
 * Decision record (GUI rework P2 layer 4, 2026-12-09; P2-plan §1.1, §1.5, §1.6, §2.4, §3.1, owner decisions #9–#12):
 * - The controller holds the page's state, persists the unpublished work in the draft store on every change and hands
 *   `buildAgentEditViewModel` an `AgentEditSource`. It depends only on `AgentEditPorts`; each port is present only when
 *   the session may call its method, and an action whose port is absent is left out so the view does not render it.
 * - The route's agent id is whatever names the agent to the daemon: `agentId` when `agent.list` / `agent.create` return
 *   one, the actor otherwise (the daemon resolves both through `resolve_local_actor`). Adapter rows name the agent
 *   holding them by actor, so a row held by this agent's actor counts as held by this agent.
 * - Edit load reads `agent.cell.get` and `agent.list` together. A stored draft made against the same revision is reused;
 *   one made against an older base is rebased onto the new cell; otherwise the draft starts from the cell.
 *   `AGENT_NOT_FOUND` shows the page's 「已不存在」 state.
 * - Publish checks the responsibility length first (500, the daemon's limit, which it reports without data), then sends
 *   `agent.cell.update` with the full params and renames only when the name changed. The success toast names the new
 *   stored `revision`: in the contract example `appliedRevision` is the revision the runtime applied (the old one), so
 *   the plan's 「r<appliedRevision>」 would repeat the base revision the review sheet already showed.
 * - A revision conflict keeps the draft, warns with the daemon's revision and a 刷新 action, and puts the sheet in its
 *   conflict state. The action calls the current refresh through a ref. Create refusals use error notices and partial
 *   success uses a warning, so neither receives the shell's success badge.
 *   A cell at expected+1 whose content equals the draft confirms the cell write. Other readbacks rebase onto the new
 *   cell and list overlapping changes in the review. Unsettled renames require a fresh directory row before retry.
 *   A refused rename keeps the draft name and any acknowledged cell revision. `USER_AGENT_IMMUTABLE` makes structure read-only.
 * - Create sends the typed name as `name` and the work directory (C5 `displayName` has not landed; BLOCKED on C5). When
 *   the draft holds members, connections or a responsibility, it then reads the new cell and publishes the draft against
 *   it; the avatar draft is saved by the composition. A failure in either step moves the draft to the new agent's key and
 *   opens its edit page with the reason (decision #9). A created agent always lands on its edit page. An unknown create
 *   outcome is retained with its draft. The user can check contacts, explicitly send a new request, or discard the draft.
 * - Start after create runs only when the draft has a harness member and the start port exists (decision #10); the toast
 *   says 正在启动 only after the start call succeeded. The work directory is editable only while creating (decision #12).
 * - Harness model drafts are separate from cell structure. Publish the member structure first, then let configure
 *   validate and write each changed intent. Keep the model ID and the daemon's durable operation ID for readback.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { MobeLook } from '../../../../components/avatar';
import type { NotifyInput } from '../../../../components/notifications';
import type {
  AgentCellGetResult,
  AgentCellUpdateParams,
  AgentCellUpdateResult,
} from '../../../../client/generated/types';
import type { AgentEditTab, GuiRoute } from '../../../../state/routes';
import { UNKNOWN_AGENT_HOST, type AgentDirectoryRow } from '../api';
import {
  CELL_GET_DECLARED_ERROR_TEXT,
  CREATE_DECLARED_ERROR_TEXT,
  RENAME_DECLARED_ERROR_TEXT,
  RESPONSIBILITY_MAX_LENGTH,
  RESPONSIBILITY_TOO_LONG_TEXT,
  cellUpdateFailureMessage,
  methodFailureMessage,
  startFailureMessage,
  toAgentRequestError,
  type AgentRequestError,
  type AgentStartOutcome,
} from '../api/agent-writes';
import {
  modelControlsAvailable,
  modelReadFailureText,
  selectionOf,
  usableModelCellRevision,
  type AgentModelConfiguration,
  type AgentModelConfigureRequest,
  type AgentModelHarness,
  type AgentModelMode,
  type AgentModelStatus,
  type HarnessModelPorts,
} from '../api/model-binding';
import {
  ADAPTER_ROLE,
  HARNESS_ROLE,
  addConnection,
  addMember,
  cellUpdateParams,
  draftFromCell,
  draftUnchanged,
  edges,
  emptyDraft,
  harnessRefs,
  rebaseDraft,
  reviseConnection,
  removeConnection,
  removeMember,
  setAdapterRoute,
  setEntry,
  setMemberData,
  setResponsibility,
  uniqueRef,
  type CellDocument,
  type CellDraft,
} from './cell-draft';
import { clearPendingModel, draftKey, type AgentDraftStore, type AgentEditDraft } from './draft-store';
import {
  MODEL_CELL_UNAVAILABLE,
  MODEL_ID_REQUIRED,
  MODEL_READBACK_REQUIRED,
  configurePendingModel,
  publishModelEdits,
  type ModelEdits,
  type ModelPublication,
} from './model/publication';
import { MODEL_RECOVERY_CONFLICT, modelRecovery } from './model/recovery';
import {
  buildAgentEditViewModel,
  type AdapterInfo,
  type AgentEditActions,
  type AgentEditMode,
  type AgentEditPublish,
  type AgentEditSource,
  type AgentEditViewModel,
  type CellSnapshot,
  type EditorTarget,
} from './agent-edit-view-model';

export interface CreatedAgent {
  readonly agentId: string;
  readonly actor: string;
}

export interface AgentEditPorts {
  readonly cellGet?: (name: string) => Promise<AgentCellGetResult>;
  readonly cellUpdate?: (params: AgentCellUpdateParams) => Promise<AgentCellUpdateResult>;
  readonly create?: (input: { readonly name: string; readonly cwd: string | null }) => Promise<CreatedAgent>;
  readonly rename?: (name: string, displayName: string) => Promise<void>;
  readonly start?: (name: string) => Promise<AgentStartOutcome>;
  readonly list?: () => Promise<readonly AgentDirectoryRow[]>;
  readonly adapters?: () => Promise<readonly AdapterInfo[]>;
  readonly routes?: (adapterId: string) => Promise<readonly string[]>;
}

export interface AgentEditShell {
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string, action?: { readonly label: string; readonly onSelect: () => void }) => void;
  readonly notify: (input: NotifyInput) => void;
}

export interface AgentEditAvatar {
  readonly look: MobeLook | null;
  readonly image: string | null;
  readonly imageChange?: 'uploaded' | 'removed';
}

export interface AgentEditControllerInput {
  readonly mode: AgentEditMode;
  readonly ports: AgentEditPorts | undefined;
  readonly modelPorts?: HarnessModelPorts;
  readonly drafts: AgentDraftStore | undefined;
  readonly shell: AgentEditShell;
  readonly ownerName: string;
  readonly avatar: AgentEditAvatar;
  readonly onChangeAvatar?: () => void;
  readonly saveCreatedAvatar?: (agentId: string) => Promise<string | null>;
  readonly onDelete?: () => void;
  readonly onOpenDevice?: () => void;
  readonly onOpenContacts?: () => void;
}

export interface AgentEditController {
  readonly model: AgentEditViewModel;
  readonly actions: AgentEditActions;
}

interface EditState {
  readonly status: AgentEditSource['status'];
  readonly error: string | null;
  readonly tab: AgentEditTab;
  readonly base: CellDocument | null;
  readonly snapshot: CellSnapshot | null;
  readonly draft: CellDraft;
  readonly overlaps: readonly string[];
  readonly displayName: string;
  readonly baseDisplayName: string | null;
  readonly pendingRename: string | null;
  readonly modelEdits: ModelEdits;
  readonly pendingModel: AgentModelConfigureRequest | null;
  readonly modelStatus: Readonly<Partial<Record<string, AgentModelStatus>>>;
  readonly actor: string | null;
  readonly cwd: string;
  readonly startAfterCreate: boolean;
  readonly runState: string | null;
  readonly adapters: readonly AdapterInfo[] | null;
  readonly agentDirectory: readonly AgentDirectoryRow[] | null;
  readonly routes: Readonly<Record<string, readonly string[]>>;
  readonly editor: EditorTarget | null;
  readonly review: boolean;
  readonly publish: AgentEditPublish;
  readonly creating: boolean;
  readonly responsibilityError: string | null;
  readonly readOnlyStructure: boolean;
}

const EMPTY_CELL: CellDocument = { cellId: '', members: [], params: {}, revision: 0 };
const IDLE: AgentEditPublish = { state: 'idle' };
const NO_FREE_ADAPTER = '没有空闲的平台接入：每个接入只能绑给一个 Agent';
const NEED_MORE_MEMBERS = '先在「成员」里再加一个 harness 成员或一个平台接入';
const CELL_NOT_WRITTEN = '成员、连接与职责没有写入。';
const EMPTY_NAME_TEXT = '名字不能为空，未发布改动。';
const RENAME_UNKNOWN: AgentEditPublish = { state: 'unknown', message: RENAME_DECLARED_ERROR_TEXT.AGENT_ERROR };

function directoryRow(rows: readonly AgentDirectoryRow[] | null, agentId: string): AgentDirectoryRow | null {
  return rows?.find((row) => row.agentId === agentId || row.actor === agentId) ?? null;
}

function pendingName(state: EditState): string | null {
  const name = state.displayName.trim();
  return state.baseDisplayName !== null && name !== state.baseDisplayName ? name : null;
}

function initialState(mode: AgentEditMode, drafts: AgentDraftStore | undefined, canCreate: boolean): EditState {
  const stored = mode.kind === 'create' ? drafts?.get('create') : undefined;
  return {
    status: mode.kind === 'create' ? (canCreate ? 'ready' : 'unavailable') : 'loading',
    error: null,
    tab: (mode.kind === 'edit' ? mode.tab : undefined) ?? stored?.tab ?? 'basics',
    base: null,
    snapshot: null,
    draft: stored?.draft ?? emptyDraft(),
    overlaps: [],
    displayName: stored?.displayName ?? '',
    baseDisplayName: null,
    pendingRename: null,
    modelEdits: stored?.modelEdits ?? {},
    pendingModel: null,
    modelStatus: {},
    actor: null,
    cwd: stored?.cwd ?? '',
    startAfterCreate: stored?.startAfterCreate ?? true,
    runState: null,
    adapters: null,
    agentDirectory: null,
    routes: {},
    editor: null,
    review: false,
    publish: stored?.createUnknown ? { state: 'unknown' } : IDLE,
    creating: false,
    responsibilityError: null,
    readOnlyStructure: false,
  };
}

function retainedDraft(state: EditState): AgentEditDraft {
  return {
    base: state.base, draft: state.draft, displayName: state.displayName,
    ...(state.pendingRename === null ? {} : { pendingRename: state.pendingRename }),
    ...(state.pendingModel === null ? {} : { pendingModel: state.pendingModel }),
    ...(Object.keys(state.modelEdits).length === 0 ? {} : { modelEdits: state.modelEdits }),
    ...(state.overlaps.length > 0 ? { overlaps: state.overlaps } : {}),
    ...(state.base === null && state.publish.state === 'unknown' ? { createUnknown: true } : {}),
    cwd: state.cwd, startAfterCreate: state.startAfterCreate, tab: state.tab,
  };
}

function isModelHarness(value: unknown): value is AgentModelHarness {
  return value === 'claude' || value === 'codex' || value === 'pi' || value === 'jev';
}

function modelSelection(state: EditState, ref: string): AgentModelConfiguration | null {
  const edit = state.modelEdits[ref];
  if (edit) return edit;
  const observed = state.modelStatus[ref]?.binding?.configuration;
  if (observed) return selectionOf(observed);
  const member = state.draft.members.find((row) => row.ref === ref && row.role === HARNESS_ROLE);
  if (!member || !isModelHarness(member.data?.kind)) return null;
  return { harness: member.data.kind, mode: 'headless', model: typeof member.data.model === 'string' ? member.data.model : '' };
}

function modelSaveBlock(state: EditState, ref: string): string | null {
  const status = state.modelStatus[ref];
  return status && !usableModelCellRevision(status.cell.revision) ? MODEL_CELL_UNAVAILABLE : null;
}

function pendingModelSaveBlock(state: EditState): string | null {
  return Object.keys(state.modelEdits).some((ref) => modelSaveBlock(state, ref) !== null) ? MODEL_CELL_UNAVAILABLE : null;
}

function withoutModelEdit(edits: ModelEdits, ref: string): ModelEdits {
  const next = { ...edits };
  delete next[ref];
  return next;
}

function modelProblem(outcome: ModelPublication, previousRevision: number): { update: Partial<EditState>; notice: NotifyInput } | null {
  if (!outcome.problem) return null;
  const { member, text, conflict, readOnly, status } = outcome.problem;
  const unsettled = Boolean(outcome.pending);
  const saved = outcome.cell.revision !== previousRevision;
  return {
    update: {
      publish: unsettled ? { state: 'unknown', message: text } : conflict ? { state: 'conflict', message: text } : IDLE,
      review: unsettled || Boolean(conflict), tab: 'members',
      editor: unsettled || conflict || readOnly ? null : { kind: 'member', ref: member },
      ...(readOnly ? { readOnlyStructure: true } : {}),
      modelStatus: status ? { [member]: status } : {},
    },
    notice: {
      tone: unsettled || conflict || status || saved ? 'warning' : 'error',
      text: saved ? `cell 已发布到 r${outcome.cell.revision}。${text}` : text,
    },
  };
}

function tooLong(draft: CellDraft): boolean {
  return (draft.responsibility ?? '').length > RESPONSIBILITY_MAX_LENGTH;
}

function revisionConflict(error: AgentRequestError): number | null {
  if (error.dispatch === 'unknown' || error.code !== 'INVALID_ARGUMENT') return null;
  const data = error.data as { expected?: unknown; current?: unknown } | null;
  const current = data?.current;
  return typeof data?.expected === 'number' && typeof current === 'number' ? current : null;
}

function runStateOf(row: AgentDirectoryRow | null): string | null {
  if (row === null) return null;
  if (row.runState.runtime === 'online') return row.host && row.host !== UNKNOWN_AGENT_HOST ? `运行中 · ${row.host}` : '运行中';
  if (row.runState.runtime === 'offline') return '已停止';
  return null;
}

function adapterOf(draft: CellDraft, ref: string): string | null {
  const value = draft.members.find((member) => member.ref === ref)?.data?.adapter;
  return typeof value === 'string' && value !== '' ? value : null;
}

/** The edit and create page's controller: state, draft persistence and the daemon calls behind each action. */
export function useAgentEditController(input: AgentEditControllerInput): AgentEditController {
  const { mode, ports, drafts } = input;
  const agentId = mode.kind === 'edit' ? mode.agentId : null;
  const modeTab = mode.kind === 'edit' ? mode.tab : undefined;
  const creating = mode.kind === 'create';
  const key = draftKey(agentId);
  const [state, setState] = useState<EditState>(() => initialState(mode, drafts, Boolean(ports?.create)));
  const stateRef = useRef(state);
  stateRef.current = state;
  const inputRef = useRef(input);
  inputRef.current = input;
  const loadSeq = useRef(0);
  const active = useRef(false);
  const refreshing = useRef<number | null>(null);
  const publishing = useRef(false);
  const pendingExpected = useRef<number | null>(null);
  const requestedRoutes = useRef(new Set<string>());
  const refreshRef = useRef<() => void>(() => {});

  const patch = useCallback((change: Partial<EditState> | ((s: EditState) => Partial<EditState>)) => {
    setState((s) => ({ ...s, ...(typeof change === 'function' ? change(s) : change) }));
  }, []);
  const updateDraft = useCallback((change: (draft: CellDraft) => CellDraft) => {
    setState((s) => ({ ...s, draft: change(s.draft) }));
  }, []);

  const load = useCallback(async () => {
    const read = inputRef.current.ports;
    if (agentId === null || !active.current) return;
    if (!read?.cellGet) {
      patch({ status: 'unavailable' });
      return;
    }
    const seq = ++loadSeq.current;
    patch((s) => ({ status: s.base ? s.status : 'loading', error: null }));
    let got: AgentCellGetResult;
    let rows: readonly AgentDirectoryRow[] | null;
    try {
      [got, rows] = await Promise.all([read.cellGet(agentId), read.list ? read.list().catch(() => null) : null]);
    } catch (error) {
      if (seq !== loadSeq.current) return;
      const failure = toAgentRequestError(error);
      if (failure.code === 'AGENT_NOT_FOUND') patch({ status: 'gone' });
      else patch({ status: 'error', error: methodFailureMessage(CELL_GET_DECLARED_ERROR_TEXT, failure).text });
      return;
    }
    if (seq !== loadSeq.current) return;
    const row = directoryRow(rows, agentId);
    const stored = inputRef.current.drafts?.get(key);
    const rebased = stored && stored.base?.revision !== got.cell.revision
      ? rebaseDraft(stored.base ?? EMPTY_CELL, stored.draft, got.cell)
      : null;
    const draft = rebased?.draft ?? stored?.draft ?? draftFromCell(got.cell);
    const overlaps = [...new Set([...(stored?.overlaps ?? []), ...(rebased?.overlaps ?? [])])];
    const baseDisplayName = row ? row.displayName : null;
    patch((s) => ({
      status: 'ready',
      error: null,
      base: got.cell,
      snapshot: got.snapshot,
      draft,
      overlaps,
      displayName: stored?.displayName ?? baseDisplayName ?? '',
      baseDisplayName,
      pendingRename: row === null ? stored?.pendingRename ?? null : null,
      ...(stored?.pendingRename && row === null ? { review: true, publish: RENAME_UNKNOWN } : {}),
      modelEdits: stored?.modelEdits ?? {},
      modelStatus: {},
      pendingModel: stored?.pendingModel ?? null,
      ...(stored?.pendingModel ? { review: true, publish: { state: 'unknown', message: MODEL_READBACK_REQUIRED } } : {}),
      actor: row?.actor ?? null,
      agentDirectory: rows,
      cwd: row?.cwd ?? '',
      runState: runStateOf(row),
      tab: s.base === null ? modeTab ?? stored?.tab ?? s.tab : s.tab,
    }));
  }, [agentId, key, modeTab, patch]);

  useEffect(() => {
    active.current = true;
    void load();
    return () => {
      active.current = false;
      loadSeq.current += 1;
      refreshing.current = null;
    };
  }, [load]);

  useEffect(() => {
    const listAdapters = ports?.adapters;
    if (!listAdapters) return;
    let live = true;
    listAdapters()
      .then((adapters) => { if (live) patch({ adapters }); })
      .catch(() => { if (live) patch({ adapters: null }); });
    if (creating && ports.list) {
      ports.list()
        .then((agentDirectory) => { if (live) patch({ agentDirectory }); })
        .catch(() => { if (live) patch({ agentDirectory: null }); });
    }
    return () => { live = false; };
  }, [creating, ports, patch]);

  useEffect(() => {
    const listRoutes = ports?.routes;
    if (!listRoutes) return;
    for (const member of state.draft.members) {
      const adapterId = member.role === ADAPTER_ROLE ? adapterOf(state.draft, member.ref) : null;
      if (adapterId === null || requestedRoutes.current.has(adapterId)) continue;
      requestedRoutes.current.add(adapterId);
      listRoutes(adapterId)
        .then((names) => patch((s) => ({ routes: { ...s.routes, [adapterId]: names } })))
        .catch(() => {});
    }
  }, [ports, state.draft, patch]);

  const readModel = input.modelPorts?.readMember;
  const memberInEditor = state.editor?.kind === 'member' ? state.editor.ref : null;
  const savedHarnessInEditor = state.base?.members.some(({ ref, role }) => ref === memberInEditor && role === HARNESS_ROLE);
  const cellRevision = state.base?.revision;
  useEffect(() => {
    if (!readModel || !agentId || !memberInEditor || !savedHarnessInEditor) return;
    let live = true;
    readModel({ name: agentId, member: memberInEditor }).then((status) => {
      if (live) patch((s) => ({ modelStatus: { ...s.modelStatus, [memberInEditor]: status } }));
    }).catch((error: unknown) => {
      if (live) inputRef.current.shell.notify({ tone: 'warning', text: modelReadFailureText(error) });
    });
    return () => { live = false; };
  }, [agentId, cellRevision, memberInEditor, patch, readModel, savedHarnessInEditor]);

  useEffect(() => {
    if (drafts && state.status === 'ready') drafts.set(key, retainedDraft(state));
  }, [drafts, key, state]);

  const rejectTooLong = useCallback((): boolean => {
    if (!tooLong(stateRef.current.draft)) return false;
    patch({ responsibilityError: RESPONSIBILITY_TOO_LONG_TEXT, review: false, tab: 'basics' });
    return true;
  }, [patch]);

  const publishFailed = useCallback((failure: AgentRequestError, expected: number) => {
    const shell = inputRef.current.shell;
    const current = revisionConflict(failure);
    if (current !== null) {
      const message = cellUpdateFailureMessage(failure).text;
      patch({ publish: { state: 'conflict', current, message } });
      shell.notify({ tone: 'warning', text: message, action: { label: '刷新', onSelect: () => refreshRef.current() } });
      return;
    }
    if (failure.dispatch === 'unknown') {
      pendingExpected.current = expected;
      patch({ publish: { state: 'unknown' }, review: true });
      return;
    }
    patch({ publish: IDLE, ...(failure.code === 'USER_AGENT_IMMUTABLE' ? { readOnlyStructure: true, review: false, editor: null } : {}) });
    shell.notify({ tone: 'error', text: cellUpdateFailureMessage(failure).text });
  }, [patch]);

  const modelInputsValid = useCallback((s: EditState) => {
    if (pendingModelSaveBlock(s)) return false;
    if (Object.keys(s.modelEdits).length > 0 && !modelControlsAvailable(inputRef.current.modelPorts)) {
      inputRef.current.shell.notify({ tone: 'warning', text: '本次会话无法提交模型设置。' });
      return false;
    }
    const blank = Object.entries(s.modelEdits).find(([, selection]) => selection && !selection.model.trim());
    if (!blank) return true;
    patch({ review: false, tab: 'members', editor: { kind: 'member', ref: blank[0] } });
    inputRef.current.shell.notify({ tone: 'warning', text: MODEL_ID_REQUIRED });
    return false;
  }, [patch]);

  const publish = useCallback(async () => {
    const { ports: write, modelPorts, shell, drafts: store } = inputRef.current;
    const s = stateRef.current;
    if (!active.current || agentId === null || s.base === null || !write?.cellUpdate || publishing.current || s.publish.state !== 'idle') return;
    if (rejectTooLong() || !modelInputsValid(s)) return;
    const renameTo = write.rename ? pendingName(s) : null;
    if (renameTo === '') {
      patch({ review: false, tab: 'basics' });
      shell.notify({ tone: 'warning', text: EMPTY_NAME_TEXT });
      return;
    }
    const cellChanged = !draftUnchanged(s.base, s.draft);
    if (cellChanged && s.readOnlyStructure) return;
    const modelsChanged = Object.keys(s.modelEdits).length > 0;
    if (!cellChanged && !modelsChanged && renameTo === null) {
      patch({ review: false });
      return;
    }
    const seq = loadSeq.current;
    publishing.current = true;
    patch({ publish: { state: 'busy' } });
    try {
      let base = s.base;
      if (cellChanged) {
        const params = cellUpdateParams(agentId, base, s.draft);
        try {
          const { revision } = await write.cellUpdate(params);
          base = { cellId: base.cellId, revision, members: params.members, params: params.params };
        } catch (error) {
          if (seq === loadSeq.current) publishFailed(toAgentRequestError(error), s.base.revision);
          return;
        }
      }
      if (seq !== loadSeq.current) return;
      if (modelsChanged) {
        const track = (cell: CellDocument, modelEdits: ModelEdits, request?: AgentModelConfigureRequest) => {
          const progress = { base: cell, draft: draftFromCell(cell), overlaps: [], modelEdits, pendingModel: request ?? null };
          store?.set(key, retainedDraft({ ...s, ...progress }));
          patch(progress);
        };
        if (cellChanged) track(base, s.modelEdits);
        const outcome = await publishModelEdits(agentId, base, s.modelEdits, modelPorts, write.cellGet,
          () => seq === loadSeq.current, track, (request) => clearPendingModel(store, key, request));
        if (seq !== loadSeq.current) return;
        base = outcome.cell;
        track(base, outcome.edits, outcome.pending);
        const problem = modelProblem(outcome, s.base.revision);
        if (problem) {
          patch(problem.update);
          shell.notify(problem.notice);
          return;
        }
      }
      if (renameTo !== null && write.rename) {
        try {
          await write.rename(agentId, renameTo);
        } catch (error) {
          if (seq !== loadSeq.current) return;
          const failure = toAgentRequestError(error);
          const uncertain = failure.dispatch === 'unknown' || failure.code === 'AGENT_ERROR';
          const text = methodFailureMessage(RENAME_DECLARED_ERROR_TEXT, failure).text;
          patch({
            base, draft: draftFromCell(base), overlaps: [], pendingRename: uncertain ? renameTo : null,
            review: uncertain, publish: uncertain ? RENAME_UNKNOWN : IDLE, tab: 'basics',
          });
          shell.notify({
            tone: uncertain || cellChanged || modelsChanged ? 'warning' : 'error',
            text: cellChanged || modelsChanged ? `cell 已发布到 r${base.revision}。${text}` : text,
          });
          return;
        }
      }
      if (seq !== loadSeq.current) return;
      inputRef.current.drafts?.clear(key);
      patch({ review: false, publish: IDLE, editor: null, responsibilityError: null, modelStatus: {} });
      shell.toast(cellChanged || modelsChanged ? `已发布 · cell 版本 r${base.revision}` : '已发布');
      await load();
    } finally {
      publishing.current = false;
    }
  }, [agentId, key, load, modelInputsValid, patch, publishFailed, rejectTooLong]);

  const refresh = useCallback(async () => {
    const read = inputRef.current.ports;
    const s = stateRef.current;
    if (!active.current || agentId === null || !read?.cellGet || s.base === null || refreshing.current !== null || publishing.current) return;
    if (s.publish.state !== 'unknown' && s.publish.state !== 'conflict') return;
    const seq = ++loadSeq.current;
    refreshing.current = seq;
    const { shell } = inputRef.current;
    try {
      if (s.pendingModel !== null) {
        const request = s.pendingModel;
        const { name, member, operationId } = request;
        const { modelPorts, drafts: store } = inputRef.current;
        const readMember = modelPorts?.readMember;
        let status: AgentModelStatus;
        try {
          if (!readMember) throw new Error('model status port absent');
          status = await readMember({ name, member, operationId });
        } catch (error) {
          if (seq === loadSeq.current) patch({ publish: { state: 'unknown', message: modelReadFailureText(error) } });
          return;
        }
        if (seq !== loadSeq.current) return;
        const recovery = modelRecovery(status, request);
        const conflict = (message: string) => {
          clearPendingModel(store, key, request);
          patch({ pendingModel: null, modelStatus: {}, publish: { state: 'conflict', message } });
        };
        if (recovery.kind !== 'settled') {
          if (recovery.kind === 'conflict') conflict(recovery.message);
          else patch({ publish: { state: 'unknown', message: recovery.message, modelRetry: recovery.kind === 'retry' } });
          return;
        }
        if (!usableModelCellRevision(status.cell.revision)) {
          conflict(MODEL_CELL_UNAVAILABLE);
          return;
        }
        const got = await read.cellGet(agentId);
        if (seq !== loadSeq.current) return;
        if (got.cell.revision !== status.cell.revision) {
          conflict(MODEL_RECOVERY_CONFLICT);
          return;
        }
        const { confirmed } = recovery;
        const modelEdits = confirmed ? withoutModelEdit(s.modelEdits, member) : s.modelEdits;
        const { draft, overlaps } = rebaseDraft(s.base, s.draft, got.cell);
        const remaining = Object.keys(modelEdits).length > 0 || pendingName(s) !== null || !draftUnchanged(got.cell, draft);
        const next = {
          base: got.cell, snapshot: got.snapshot, draft, overlaps, modelEdits, pendingModel: null,
          modelStatus: { ...s.modelStatus, [member]: status }, review: remaining, publish: IDLE,
        };
        inputRef.current.drafts?.set(key, retainedDraft({ ...s, ...next }));
        patch(next);
        if (!confirmed) shell.notify({ tone: 'warning', text: '该次模型设置已结束，当前绑定与草稿不同。请重新确认。' });
        else if (!remaining) shell.toast(`已发布 · cell 版本 r${got.cell.revision}`);
        return;
      }
      if (s.pendingRename !== null) {
        const rows = await read.list?.().catch(() => null);
        if (seq !== loadSeq.current) return;
        const row = directoryRow(rows ?? null, agentId);
        if (row === null) {
          shell.notify({ tone: 'warning', text: '暂时无法核对当前名称，请刷新后再试。' });
          return;
        }
        const landed = row.displayName === s.pendingRename;
        patch({ baseDisplayName: row.displayName, pendingRename: null, publish: IDLE, review: !landed });
        if (landed) shell.toast('已核实名字已更新');
        return;
      }
      const got = await read.cellGet(agentId);
      if (seq !== loadSeq.current) return;
      const expected = pendingExpected.current;
      pendingExpected.current = null;
      if (s.publish.state === 'unknown' && expected !== null && got.cell.revision === expected + 1 && draftUnchanged(got.cell, s.draft)) {
        const renamePending = pendingName(s) !== null;
        const modelsPending = Object.keys(s.modelEdits).length > 0;
        patch({ base: got.cell, snapshot: got.snapshot, draft: draftFromCell(got.cell), overlaps: [], modelStatus: {}, review: renamePending || modelsPending, publish: IDLE });
        if (modelsPending) shell.notify({ tone: 'warning', text: `cell 已发布到 r${got.cell.revision}。模型设置尚未保存，请重新确认。` });
        else if (renamePending) shell.notify({ tone: 'warning', text: `cell 已发布到 r${got.cell.revision}。名字尚未保存，请重新确认。` });
        else shell.toast(`已发布 · cell 版本 r${got.cell.revision}`);
        return;
      }
      const { draft, overlaps } = rebaseDraft(s.base, s.draft, got.cell);
      patch({ base: got.cell, snapshot: got.snapshot, draft, overlaps: [...new Set([...s.overlaps, ...overlaps])], modelStatus: {}, review: true, publish: IDLE });
    } catch (error) {
      if (seq !== loadSeq.current) return;
      shell.notify({ tone: 'error', text: methodFailureMessage(CELL_GET_DECLARED_ERROR_TEXT, toAgentRequestError(error)).text });
    } finally {
      if (refreshing.current === seq) refreshing.current = null;
    }
  }, [agentId, key, patch]);
  refreshRef.current = () => { void refresh(); };

  const retryModel = async () => {
    const s = stateRef.current;
    const { ports: write, modelPorts, drafts: store, shell } = inputRef.current;
    const request = s.pendingModel;
    const configure = modelPorts?.configureMember;
    if (!active.current || !s.publish.modelRetry || !request || !s.base || !configure || !write?.cellGet
        || refreshing.current !== null || publishing.current) return;
    const seq = loadSeq.current;
    const live = () => seq === loadSeq.current;
    publishing.current = true;
    patch({ publish: { state: 'busy' } });
    try {
      const outcome = await configurePendingModel(request, s.base, s.modelEdits, configure, write.cellGet,
        live, (refused) => clearPendingModel(store, key, refused));
      if (!live()) return;
      const { draft, overlaps } = rebaseDraft(s.base, s.draft, outcome.cell);
      const progress = { base: outcome.cell, draft, overlaps, modelEdits: outcome.edits, pendingModel: outcome.pending ?? null };
      store?.set(key, retainedDraft({ ...s, ...progress }));
      const problem = modelProblem(outcome, s.base.revision);
      if (problem) {
        patch({ ...progress, ...problem.update });
        shell.notify(problem.notice);
        return;
      }
      const review = Object.keys(outcome.edits).length > 0 || pendingName(s) !== null || !draftUnchanged(outcome.cell, draft);
      patch({ ...progress, review, publish: IDLE, modelStatus: {} });
      if (!review) shell.toast(`已发布 · cell 版本 r${outcome.cell.revision}`);
      await load();
    } finally {
      publishing.current = false;
    }
  };

  const abandonModel = () => {
    const s = stateRef.current;
    if (!active.current || !s.publish.modelRetry || !s.pendingModel || refreshing.current !== null || publishing.current) return;
    clearPendingModel(inputRef.current.drafts, key, s.pendingModel);
    patch({ pendingModel: null, publish: IDLE, modelStatus: {}, review: false, tab: 'members' });
  };

  const create = useCallback(async (retry = false) => {
    const current = inputRef.current;
    const write = current.ports;
    const s = stateRef.current;
    const name = s.displayName.trim();
    if (!active.current || !creating || name === '' || !write?.create || publishing.current) return;
    if (retry !== (s.publish.state === 'unknown')) return;
    if (rejectTooLong() || !modelInputsValid(s)) return;
    const seq = loadSeq.current;
    const live = () => seq === loadSeq.current;
    publishing.current = true;
    patch({ creating: true });
    try {
      let created: CreatedAgent;
      try {
        created = await write.create({ name, cwd: s.cwd.trim() || null });
      } catch (error) {
        const failure = methodFailureMessage(CREATE_DECLARED_ERROR_TEXT, toAgentRequestError(error));
        const publish: AgentEditPublish = retry || failure.dispatch === 'unknown' ? { state: 'unknown' } : IDLE;
        if (publish.state === 'unknown') current.drafts?.set('create', retainedDraft({ ...s, publish }));
        if (!live()) return;
        patch((latest) => publish.state === 'unknown'
          ? { ...s, adapters: latest.adapters, agentDirectory: latest.agentDirectory, publish }
          : { creating: false });
        const open = inputRef.current.onOpenContacts;
        current.shell.notify({
          tone: 'error',
          text: failure.dispatch === 'unknown' ? '创建结果未知' : failure.text,
          ...(failure.dispatch === 'unknown' && open ? { action: { label: '去通讯录查看', onSelect: open } } : {}),
        });
        return;
      }
      current.drafts?.clear('create');
      const createdKey = draftKey(created.agentId);
      const failures: string[] = [];
      let base: CellDocument | null = null;
      let draft = s.draft;
      const stash = (modelEdits: ModelEdits, pendingModel?: AgentModelConfigureRequest) => {
        current.drafts?.set(createdKey, retainedDraft({
          ...s, base, draft, displayName: name, cwd: '', startAfterCreate: false, modelEdits, pendingModel: pendingModel ?? null,
        }));
      };
      const structureChanged = !draftUnchanged(null, draft);
      if (structureChanged) stash(s.modelEdits);
      if (!live()) return;
      if (structureChanged) {
        if (!write.cellGet || !write.cellUpdate) {
          failures.push(CELL_NOT_WRITTEN);
        } else {
          try {
            const got = await write.cellGet(created.agentId);
            if (!live()) return;
            base = got.cell;
            draft = rebaseDraft(EMPTY_CELL, draft, base).draft;
            const params = cellUpdateParams(created.agentId, base, draft);
            const { revision } = await write.cellUpdate(params);
            base = { cellId: base.cellId, revision, members: params.members, params: params.params };
            draft = draftFromCell(base);
          } catch (error) {
            failures.push(cellUpdateFailureMessage(toAgentRequestError(error)).text);
          }
          stash(s.modelEdits);
        }
      }
      if (!live()) return;
      if (failures.length === 0 && base && Object.keys(s.modelEdits).length > 0) {
        const track = (cell: CellDocument, modelEdits: ModelEdits, request?: AgentModelConfigureRequest) => {
          base = cell;
          draft = draftFromCell(cell);
          stash(modelEdits, request);
        };
        const outcome = await publishModelEdits(created.agentId, base, s.modelEdits, current.modelPorts, write.cellGet, live,
          track, (request) => clearPendingModel(current.drafts, createdKey, request));
        if (!live()) return;
        track(outcome.cell, outcome.edits, outcome.pending);
        if (outcome.problem) failures.push(outcome.problem.text);
      }
      if (failures.length === 0) current.drafts?.clear(createdKey);
      const avatarFailure = current.saveCreatedAvatar ? await current.saveCreatedAvatar(created.agentId) : null;
      if (!live()) return;
      if (avatarFailure !== null) failures.push(avatarFailure);
      let started = false;
      if (failures.length === 0 && s.startAfterCreate && harnessRefs(draft).length > 0 && write.start) {
        try {
          const result = await write.start(created.agentId);
          if (!live()) return;
          started = result.accepted;
          if (!started) current.shell.notify({ tone: 'warning', text: '启动未受理。' });
        } catch (error) {
          if (!live()) return;
          const failure = startFailureMessage(toAgentRequestError(error));
          current.shell.notify({ tone: failure.dispatch === 'unknown' ? 'warning' : 'error', text: failure.text });
        }
      }
      setState(initialState({ kind: 'create' }, undefined, true));
      const shell = inputRef.current.shell;
      shell.navigate({ page: 'agent-edit', agentId: created.agentId, focusTitle: true });
      if (failures.length > 0) shell.notify({ tone: 'warning', text: `已创建 ${name}，但${failures.join('')}` });
      else shell.toast(started ? `已创建 ${name}，正在启动` : `已创建 ${name}`);
    } finally {
      publishing.current = false;
    }
  }, [creating, modelInputsValid, patch, rejectTooLong]);

  const discard = useCallback(() => {
    const s = stateRef.current;
    if (s.base === null || s.pendingModel !== null || publishing.current) return;
    inputRef.current.drafts?.clear(key);
    patch({
      draft: draftFromCell(s.base),
      overlaps: [],
      modelEdits: {},
      displayName: s.baseDisplayName ?? '',
      review: false,
      editor: null,
      responsibilityError: null,
      publish: IDLE,
    });
    inputRef.current.shell.toast('已放弃改动');
  }, [key, patch]);

  const addAdapter = useCallback(() => {
    const s = stateRef.current;
    const held = new Set(s.draft.members.map((member) => adapterOf(s.draft, member.ref)).filter((id) => id !== null));
    const mine = (holder: string | null) => holder === null || holder === agentId || holder === s.actor;
    const free = (s.adapters ?? []).filter((adapter) => !held.has(adapter.adapterId) && mine(adapter.agent));
    if (free.length === 0) {
      inputRef.current.shell.notify({ tone: 'warning', text: NO_FREE_ADAPTER });
      return;
    }
    const ref = uniqueRef(s.draft, 'adapter');
    patch({ draft: addMember(s.draft, { ref, role: ADAPTER_ROLE, data: {} }), editor: { kind: 'member', ref } });
  }, [agentId, patch]);

  const addEdge = useCallback(() => {
    const s = stateRef.current;
    const harness = harnessRefs(s.draft);
    const adapters = s.draft.members.filter((member) => member.role === ADAPTER_ROLE).map((member) => member.ref);
    const from = harness[0];
    const to = adapters[0] ?? harness[1];
    if (from === undefined || to === undefined) {
      inputRef.current.shell.notify({ tone: 'warning', text: NEED_MORE_MEMBERS });
      return;
    }
    const draft = addConnection(s.draft, { from, to, on: [adapters[0] !== undefined ? 'user' : 'done'], route: null });
    patch({ draft, editor: { kind: 'connection', index: edges(draft).length - 1 } });
  }, [patch]);

  const structureWritable = creating ? Boolean(ports?.cellGet && ports.cellUpdate) : Boolean(ports?.cellUpdate);
  const modelsWritable = structureWritable && Boolean(ports?.cellGet) && !state.readOnlyStructure && modelControlsAvailable(input.modelPorts);
  const updateModel = (ref: string, revise: (selection: AgentModelConfiguration | null) => AgentModelConfiguration | null) => {
    if (publishing.current) return;
    patch((s) => {
      if (s.publish.state !== 'idle' || !harnessRefs(s.draft).includes(ref)) return {};
      const next = revise(modelSelection(s, ref));
      return next ? { modelEdits: { ...s.modelEdits, [ref]: next } } : {};
    });
  };
  const observedBinding = memberInEditor === null ? null : state.modelStatus[memberInEditor]?.binding ?? null;
  const canEditSelectedModel = memberInEditor !== null && (!savedHarnessInEditor || state.modelStatus[memberInEditor] !== undefined);
  const actor = state.actor;
  const adapters = state.adapters === null || actor === null || agentId === null
    ? state.adapters
    : state.adapters.map((adapter) => (adapter.agent === actor ? { ...adapter, agent: agentId } : adapter));

  const source: AgentEditSource = {
    mode,
    status: state.status,
    error: state.error,
    tab: state.tab,
    base: state.base,
    snapshot: state.snapshot,
    draft: state.draft,
    overlaps: state.overlaps,
    agentId,
    displayName: state.displayName,
    baseDisplayName: creating ? null : state.baseDisplayName,
    look: input.avatar.look,
    image: input.avatar.image,
    ...(input.avatar.imageChange ? { imageChange: input.avatar.imageChange } : {}),
    ownerName: input.ownerName,
    responsibilitySupported: structureWritable,
    responsibilityError: state.responsibilityError,
    readOnlyStructure: state.readOnlyStructure,
    adapters,
    agentDirectory: state.agentDirectory,
    routes: state.routes,
    cwd: state.cwd,
    startAfterCreate: state.startAfterCreate,
    runState: state.runState,
    editor: state.editor,
    review: state.review,
    publish: state.publish,
    creating: state.creating,
    modelEdits: state.modelEdits,
    modelSaveBlocked: pendingModelSaveBlock(state),
    ...(memberInEditor !== null ? { modelEditor: {
      selection: modelSelection(state, memberInEditor),
      active: observedBinding ? selectionOf(observedBinding.configuration) : null,
      saveBlocked: modelsWritable ? modelSaveBlock(state, memberInEditor) : null,
    } } : {}),
  };

  const canRename = creating || Boolean(ports?.rename && ports.cellUpdate && state.baseDisplayName !== null && !state.readOnlyStructure);
  const actions: AgentEditActions = {
    onTab: (tab) => patch({ tab }),
    ...(canRename ? { onName: (value: string) => patch({ displayName: value }) } : {}),
    ...(structureWritable && !state.readOnlyStructure ? {
      onResponsibility: (value: string) => setState((s) => ({ ...s, draft: setResponsibility(s.draft, value), responsibilityError: null })),
    } : {}),
    ...(input.onChangeAvatar ? { onChangeAvatar: input.onChangeAvatar } : {}),
    ...(modelsWritable ? {
      onAddHarness: () => {
        if (publishing.current) return;
        patch((s) => {
          if (s.publish.state !== 'idle') return {};
          const ref = uniqueRef(s.draft, 'harness');
          return {
            draft: addMember(s.draft, { ref, role: HARNESS_ROLE, data: null }),
            editor: { kind: 'member', ref },
            modelEdits: { ...s.modelEdits, [ref]: { harness: 'claude', mode: 'headless', model: '' } },
          };
        });
      },
      ...(canEditSelectedModel ? {
        onSetHarnessKind: (ref: string, harness: string) => {
          if (!isModelHarness(harness)) return;
          updateModel(ref, (selection) => {
            const model = selection?.model ?? '';
            return harness === 'jev' ? { harness, model, mode: 'headless' } : { harness, model, mode: selection?.mode ?? 'headless' };
          });
        },
        onSetModelMode: (ref: string, mode: AgentModelMode) => updateModel(ref, (selection) => (
          selection && selection.harness !== 'jev' ? { ...selection, mode } : selection
        )),
        onSetModel: (ref: string, model: string) => updateModel(ref, (selection) => selection ? { ...selection, model } : null),
      } : {}),
    } : {}),
    ...(structureWritable && !state.readOnlyStructure ? {
      ...(ports?.adapters ? { onAddAdapter: addAdapter } : {}),
      onOpenMember: (ref) => patch({ editor: { kind: 'member', ref } }),
      onSetAdapter: (ref, adapterId) => updateDraft((draft) => setMemberData(draft, ref, { adapter: adapterId })),
      ...(ports?.routes ? {
        onSetRoute: (ref: string, route: string | null) => updateDraft((draft) => setAdapterRoute(draft, ref, route)),
      } : {}),
      onRemoveMember: (ref) => patch((s) => ({
        draft: removeMember(s.draft, ref), modelEdits: withoutModelEdit(s.modelEdits, ref), editor: null,
      })),
      onSetEntry: (ref) => updateDraft((draft) => setEntry(draft, ref)),
      onAddConnection: addEdge,
      onOpenConnection: (index) => patch({ editor: { kind: 'connection', index } }),
      onEditConnection: (index, change) => updateDraft((draft) => reviseConnection(draft, index, change)),
      onRemoveConnection: (index) => setState((s) => ({ ...s, draft: removeConnection(s.draft, index), editor: null })),
    } : {}),
    onCloseEditor: () => patch({ editor: null }),
    ...(creating ? {
      onCwd: (value: string) => patch({ cwd: value }),
      onStartAfterCreate: (on: boolean) => patch({ startAfterCreate: on }),
    } : {}),
    ...(!creating && ports?.cellUpdate ? {
      ...(!state.readOnlyStructure ? {
        onReview: () => patch({ review: true, editor: null }),
        onPublish: () => { void publish(); },
      } : {}),
      onDiscard: discard,
    } : {}),
    ...(creating && ports?.create ? state.publish.state === 'unknown' ? {
      onRetryCreate: () => { void create(true); },
      onOpenContacts: input.onOpenContacts,
      onDiscard: () => {
        if (publishing.current || stateRef.current.publish.state !== 'unknown') return;
        drafts?.clear(key);
        setState({ ...initialState(mode, undefined, true), adapters: state.adapters, agentDirectory: state.agentDirectory });
      },
    } : { onCreate: () => { void create(); } } : {}),
    onBackToEdit: () => {
      const { publish } = stateRef.current;
      if (publish.state === 'busy' || publish.state === 'unknown') return;
      if (refreshing.current !== null) {
        loadSeq.current += 1;
        refreshing.current = null;
      }
      patch({ review: false, publish: IDLE });
    },
    onRefresh: () => refreshRef.current(),
    ...(state.publish.modelRetry && state.pendingModel ? {
      ...(input.modelPorts?.configureMember ? { onRetryModel: () => { void retryModel(); } } : {}),
      onAbandonModel: abandonModel,
    } : {}),
    ...(input.onDelete ? { onDelete: input.onDelete } : {}),
    ...(input.onOpenDevice ? { onOpenDevice: input.onOpenDevice } : {}),
    onRetry: () => { void load(); },
  };

  return { model: buildAgentEditViewModel(source), actions };
}
