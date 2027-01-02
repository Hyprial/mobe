/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §1.8, §2.3, §3.1):
 * - The controller depends only on `AgentPanelPorts`; a port is present only when the session may call its method, and
 *   an action whose port is absent is left out so the view does not render its control. Navigation targets (编辑, 成员,
 *   网关账号, recap) come from the composition, which knows which pages are available.
 * - Load reads `agent.list` and, when the port exists, `agent.cell.get` together. Without the list port the panel is
 *   unavailable. A list failure shows the declared text with 重试. An agent missing from the list, or `AGENT_NOT_FOUND`
 *   from the cell read, means it was deleted: the panel closes itself and toasts. Any other cell failure only leaves out
 *   the rows that need the cell.
 * - (#2907) `liveRun` is the run state the page's directory last reported. When it differs from the loaded row the panel
 *   reads once more, so its state line follows a program that stops at a question or goes on.
 * - After dispatch, only the latest panel read can release the switch, including a read triggered by liveRun.
 * - Rereads after a start, stop or rename keep the panel on screen; only the first read shows 加载.
 * - 启用 uses `createRuntimeActionHandler`'s wording and tone. Only a dispatched attempt rereads the row; the switch
 *   follows the reread row afterwards. Failed and unknown dispatch outcomes never receive the shell's success badge.
 * - Rename: an empty name warns 「名字不能为空」 and sends nothing; a refusal notifies with an error and keeps the dialog.
 * - Delete: the shared `DeleteAgentDialog`; after a deletion the panel closes, toasts 「已删除 <名>」 and calls the
 *   composition's `onDeleted` (which leaves the agent's edit page when it is open).
 * - The library's first page loads with the panel when the port exists; its failure stays inside the 资料库 tab.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - When `ports.library` carries a catalog refusal (or rejects with a pre-dispatch refusal), zero declined calls are
 *   issued, the 资料库 tab stays visible, activating it notifies via `notifyUnavailable` (or `unavailableNotice`),
 *   and the panel never synthesizes an empty library list.
 * Decision record (issue #1502, 2026-12-20; journey #1469 E4):
 * - A start that cannot be sent (unread members, a `prepareLaunch` reason) keeps its reason in `launchReason`, said
 *   under the switch by the view, never as a toast. The next attempt clears it first.
 * - Reset: `ResetAgentDialog` from the `previewReset`/`reset` ports, offered for every Agent when both exist. After a
 *   reset the panel stays open, toasts 「已重置 <名>」 and rereads the row and cell. Delete is not offered for the main
 *   Agent (`row.main`).
 * - 「复制工作目录」 (t1rd review, 2026-12-21) writes the row's `cwd` with the browser clipboard and toasts
 *   「已复制工作目录」; a missing or refused clipboard warns 「未能复制工作目录」 instead of claiming success.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { methodRefusal } from '../../../../client';
import type { MobeLook } from '../../../../components/avatar';
import { unavailableNotice, type NotifyInput, type UnavailableDetail } from '../../../../components/notifications';
import type {
  AgentCellGetResult,
  AgentDestroyPreviewResult,
  AgentResetPreviewResult,
} from '../../../../client/generated/types';
import type { AgentDirectoryRow } from '../api';
import {
  LIBRARY_DECLARED_ERROR_TEXT,
  LIST_DECLARED_ERROR_TEXT,
  RENAME_DECLARED_ERROR_TEXT,
  methodFailureMessage,
  toAgentRequestError,
} from '../api/agent-writes';
import { onlineEntry, type ReadTargets, type FollowsRun } from '../launch/online-entry';
import { prepareLaunch, useDirectoryApproval } from '../launch/prepare';
import type { HarnessModelPorts } from '../api/model-binding';
import type { RuntimeActionHandler } from '../api/contract-gateway';
import type { DeleteAgentDialogProps } from './DeleteAgentDialog';
import type { LibraryPort } from './library-api';
import type { ResetAgentDialogProps } from './reset/ResetAgentDialog';
import {
  buildAgentPanelViewModel,
  type AgentPanelActions,
  type AgentPanelStatus,
  type AgentPanelTab,
  type AgentPanelViewModel,
  type LibraryState,
} from './agent-panel-view-model';

export interface AgentPanelPorts extends Pick<HarnessModelPorts, 'readMember'> {
  readonly list?: () => Promise<readonly AgentDirectoryRow[]>;
  readonly cellGet?: (name: string) => Promise<AgentCellGetResult>;
  readonly runtime?: RuntimeActionHandler;
  readonly targets?: ReadTargets;
  readonly rename?: (name: string, displayName: string) => Promise<void>;
  readonly previewDestroy?: (name: string) => Promise<AgentDestroyPreviewResult>;
  readonly destroy?: (operationId: string) => Promise<unknown>;
  readonly previewReset?: (name: string) => Promise<AgentResetPreviewResult>;
  readonly reset?: (operationId: string) => Promise<unknown>;
  readonly library?: LibraryPort;
}

export interface AgentPanelShell {
  readonly toast: (message: string) => void;
  readonly notify: (input: NotifyInput) => void;
  readonly notifyUnavailable?: (subject: string, detail?: UnavailableDetail) => void;
  readonly close: () => void;
}

export interface AgentPanelControllerInput extends FollowsRun {
  readonly sessionIdentity?: string | null;
  readonly agentId: string;
  readonly ports: AgentPanelPorts | undefined;
  readonly shell: AgentPanelShell;
  readonly avatar: { readonly look: MobeLook | null; readonly image: string | null };
  readonly onEdit?: () => void;
  readonly onOpenMembers?: () => void;
  readonly onOpenCredential?: () => void;
  readonly onOpenRecap?: () => void;
  readonly onDeleted?: () => void;
  readonly onRuntimeChange?: () => void;
  readonly now?: () => number;
}

export interface AgentPanelController {
  readonly directoryDialog: ReturnType<typeof useDirectoryApproval>['dialog'];
  readonly model: AgentPanelViewModel;
  readonly actions: AgentPanelActions;
  readonly deleteDialog: DeleteAgentDialogProps | null;
  readonly resetDialog: ResetAgentDialogProps | null;
}

export const GONE_TEXT = '这个 Agent 已被删除';
export const EMPTY_NAME_TEXT = '名字不能为空';

interface Loaded {
  readonly status: AgentPanelStatus;
  readonly error: string | null;
  readonly row: AgentDirectoryRow | null;
  readonly onlineEntry?: string | null;
  readonly cell: AgentCellGetResult['cell'] | null;
}

const LOADING: Loaded = { status: 'loading', error: null, row: null, cell: null };

function matches(row: AgentDirectoryRow, agentId: string): boolean {
  return row.agentId === agentId || row.actor === agentId;
}

function initialLibraryState(port: LibraryPort | undefined): LibraryState | null {
  if (!port) return null;
  if (port.refusal) return { status: 'refused', items: [], message: null, refusal: port.refusal };
  return { status: 'loading', items: [], message: null };
}

export function useAgentPanelController(input: AgentPanelControllerInput): AgentPanelController {
  const { agentId, ports, shell, sessionIdentity, onRuntimeChange } = input;
  const now = input.now ?? Date.now;
  const [loaded, setLoaded] = useState<Loaded>(ports?.list ? LOADING : { ...LOADING, status: 'unavailable' });
  const [tab, setTab] = useState<AgentPanelTab>('settings');
  const librarySource = useMemo(() => ({ agentId, sessionIdentity, port: ports?.library }), [agentId, sessionIdentity, ports?.library]);
  const [libraryRead, setLibraryRead] = useState<{ source: typeof librarySource; state: LibraryState } | null>(null);
  const library = libraryRead?.source === librarySource ? libraryRead.state : initialLibraryState(librarySource.port);
  const openLibraryMembers = useCallback(() => {
    if (library?.status === 'ready' && library.items.length === 0) input.onOpenMembers?.();
  }, [input.onOpenMembers, library?.status]);
  const [toggling, setToggling] = useState<boolean | null>(null);
  const [launchReason, setLaunchReason] = useState<string | null>(null);
  const [rename, setRename] = useState<{ value: string; busy: boolean } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [resetting, setResetting] = useState(false);
  const lifecycle = useRef(0);
  const { dialog: directoryDialog, approve } = useDirectoryApproval(agentId);
  const readSeq = useRef(0);
  const togglePending = useRef<'dispatch' | 'read' | null>(null);
  const renamePending = useRef(false);
  const shellRef = useRef(shell);
  shellRef.current = shell;
  const tabRef = useRef(tab);
  tabRef.current = tab;

  const reportUnavailable = useCallback((subject: string, detail?: UnavailableDetail) => {
    const current = shellRef.current;
    if (current.notifyUnavailable) current.notifyUnavailable(subject, detail);
    else current.notify(unavailableNotice(subject, detail));
  }, []);

  const read = useCallback(async (): Promise<Loaded> => {
    if (!ports?.list) return { ...LOADING, status: 'unavailable' };
    const [rows, cell] = await Promise.allSettled([ports.list(), ports.cellGet ? ports.cellGet(agentId) : Promise.resolve(null)]);
    if (cell.status === 'rejected' && toAgentRequestError(cell.reason).code === 'AGENT_NOT_FOUND') {
      return { ...LOADING, status: 'gone' };
    }
    if (rows.status === 'rejected') {
      return { ...LOADING, status: 'error', error: methodFailureMessage(LIST_DECLARED_ERROR_TEXT, toAgentRequestError(rows.reason)).text };
    }
    const row = rows.value.find((candidate) => matches(candidate, agentId)) ?? null;
    if (!row) return { ...LOADING, status: 'gone' };
    const document = cell.status === 'fulfilled' && cell.value ? cell.value.cell : null;
    return { status: 'ready', error: null, row, cell: document,
      onlineEntry: document ? await onlineEntry(row, document, ports.targets) : null };
  }, [ports, agentId, sessionIdentity]);

  const reload = useCallback(async () => {
    const seq = ++readSeq.current;
    try {
      const next = await read();
      if (seq === readSeq.current) setLoaded(next);
    } finally {
      if (seq === readSeq.current && togglePending.current === 'read') {
        togglePending.current = null;
        setToggling(null);
      }
    }
  }, [read]);

  const retry = useCallback(() => {
    setLoaded({ ...LOADING, status: ports?.list ? 'loading' : 'unavailable' });
    void reload();
  }, [ports, reload]);

  useEffect(() => {
    setLoaded({ ...LOADING, status: ports?.list ? 'loading' : 'unavailable' });
    void reload();
    return () => { readSeq.current += 1; };
  }, [reload]);

  const liveRun = input.liveRun;
  const loadedRun = loaded.row ? JSON.stringify(loaded.row.runState) : undefined;
  useEffect(() => {
    if (liveRun !== undefined && loadedRun !== undefined && liveRun !== loadedRun) void reload();
  }, [liveRun, loadedRun, reload]);

  useEffect(() => {
    setToggling(null);
    setLaunchReason(null);
    return () => {
      lifecycle.current += 1;
      togglePending.current = null;
      renamePending.current = false;
    };
  }, [agentId, sessionIdentity]);

  useEffect(() => {
    const { port, agentId: target } = librarySource;
    setLibraryRead(null);
    if (!port || port.refusal) {
      setTab((current) => (current === 'library' ? 'settings' : current));
      return undefined;
    }
    const setLibrary = (state: LibraryState) => setLibraryRead({ source: librarySource, state });
    let active = true;
    void port(target).then(
      (page) => { if (active) setLibrary({ status: 'ready', items: page.items, message: null }); },
      (error) => {
        if (!active) return;
        const refusal = methodRefusal(error);
        if (refusal) {
          setLibrary({ status: 'refused', items: [], message: null, refusal });
          if (tabRef.current === 'library') {
            setTab('settings');
            reportUnavailable('资料库', refusal);
          }
          return;
        }
        const request = toAgentRequestError(error);
        const message = request.code === 'AGENT_RESPONSE_INVALID'
          ? '资料库返回的信息不完整，请稍后重试。' : methodFailureMessage(LIBRARY_DECLARED_ERROR_TEXT, request).text;
        setLibrary({ status: 'error', items: [], message });
      },
    );
    return () => { active = false; };
  }, [librarySource, reportUnavailable]);

  useEffect(() => {
    if (loaded.status !== 'gone') return;
    shellRef.current.close();
    shellRef.current.notify({ tone: 'warning', text: GONE_TEXT });
  }, [loaded.status]);

  const model = buildAgentPanelViewModel({
    status: loaded.status,
    error: loaded.error,
    agentId,
    row: loaded.row,
    cell: loaded.cell,
    onlineEntry: loaded.onlineEntry ?? null,
    avatar: input.avatar,
    tab,
    library,
    toggling,
    launchReason,
    rename,
    now: now(),
  });
  const title = model.title;

  const runtime = ports?.runtime;
  const toggle = useCallback(async (on: boolean) => {
    if (!runtime || togglePending.current) return;
    const current = lifecycle.current;
    togglePending.current = 'dispatch';
    let reread = false;
    setToggling(on);
    setLaunchReason(null);
    try {
      let launch;
      if (on) {
        if (!ports?.cellGet || !loaded.row || !loaded.cell) {
          setLaunchReason('未能读取 harness 信息，请刷新后再启用。');
          return;
        }
        launch = await prepareLaunch({ agent: loaded.row, name: agentId, cell: loaded.cell,
          readMember: ports.readMember, readCell: ports.cellGet, approve, active: () => current === lifecycle.current });
        if (current !== lifecycle.current) return;
        if ('reason' in launch) {
          setLaunchReason(launch.reason);
          reread = true;
          return;
        }
      }
      const outcome = launch ? await runtime('start', agentId, launch.options) : await runtime('stop', agentId);
      if (outcome.dispatched) onRuntimeChange?.();
      if (current !== lifecycle.current) return;
      if (outcome.refusal) shellRef.current.notify(unavailableNotice(on ? '启动 Agent' : '停止 Agent', outcome.refusal));
      else if (outcome.text && outcome.tone === 'error') {
        shellRef.current.notify({ tone: outcome.awaitingObservation ? 'warning' : 'error', text: outcome.text });
      } else if (outcome.text) shellRef.current.toast(outcome.text);
      reread = outcome.dispatched;
    } finally {
      if (current === lifecycle.current) {
        if (reread) {
          togglePending.current = 'read';
          await reload();
        } else {
          togglePending.current = null;
          setToggling(null);
        }
      }
    }
  }, [runtime, agentId, approve, loaded, ports, reload, onRuntimeChange]);

  const renamePort = ports?.rename;
  const saveRename = useCallback(async () => {
    if (!renamePort || !rename || renamePending.current) return;
    const value = rename.value.trim();
    if (!value) {
      shellRef.current.notify({ tone: 'warning', text: EMPTY_NAME_TEXT });
      return;
    }
    const current = lifecycle.current;
    renamePending.current = true;
    setRename({ value: rename.value, busy: true });
    try {
      await renamePort(agentId, value);
      if (current !== lifecycle.current) return;
      setRename(null);
      shellRef.current.toast(`已改名为 ${value}`);
      await reload();
    } catch (error) {
      if (current !== lifecycle.current) return;
      setRename({ value: rename.value, busy: false });
      const request = toAgentRequestError(error);
      const failure = methodFailureMessage(RENAME_DECLARED_ERROR_TEXT, request);
      shellRef.current.notify({ tone: failure.dispatch === 'unknown' || request.code === 'AGENT_ERROR' ? 'warning' : 'error', text: failure.text });
    } finally {
      if (current === lifecycle.current) renamePending.current = false;
    }
  }, [renamePort, rename, agentId, reload]);

  const previewDestroy = ports?.previewDestroy;
  const destroy = ports?.destroy;
  const onDeleted = input.onDeleted;
  const loadPreview = useMemo(
    () => (previewDestroy ? () => previewDestroy(agentId) : null),
    [previewDestroy, agentId],
  );
  const deleteDialog: DeleteAgentDialogProps | null = deleting && loadPreview && destroy ? {
    name: title,
    load: loadPreview,
    confirm: destroy,
    now,
    onDeleted: () => {
      setDeleting(false);
      shellRef.current.close();
      shellRef.current.toast(`已删除 ${title}`);
      onDeleted?.();
    },
    onCancel: () => setDeleting(false),
  } : null;

  const previewReset = ports?.previewReset;
  const resetPort = ports?.reset;
  const loadResetPreview = useMemo(
    () => (previewReset ? () => previewReset(agentId) : null),
    [previewReset, agentId],
  );
  const resetDialog: ResetAgentDialogProps | null = resetting && loadResetPreview && resetPort ? {
    name: title,
    running: model.running,
    load: loadResetPreview,
    confirm: resetPort,
    now,
    onReset: () => {
      setResetting(false);
      shellRef.current.toast(`已重置 ${title}`);
      void reload();
    },
    onCancel: () => setResetting(false),
  } : null;

  const selectTab = useCallback((next: AgentPanelTab) => {
    if (next === 'library' && library?.status === 'refused') {
      reportUnavailable('资料库', library.refusal ?? { source: 'agent.library.list' });
      return;
    }
    setTab(next);
  }, [library, reportUnavailable]);

  const ready = loaded.status === 'ready';
  const cwd = loaded.row?.cwd ?? null;
  const copyCwd = useCallback(async () => {
    if (!cwd) return;
    const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard;
    const copied = clipboard?.writeText
      ? await clipboard.writeText(cwd).then(() => true, () => false)
      : false;
    if (copied) shellRef.current.toast('已复制工作目录');
    else shellRef.current.notify({ tone: 'warning', text: '未能复制工作目录' });
  }, [cwd]);
  const actions: AgentPanelActions = {
    onTab: selectTab,
    ...(input.onEdit ? { onEdit: input.onEdit } : {}),
    ...(runtime && ready ? { onToggle: (on: boolean) => { if (toggling === null) void toggle(on); } } : {}),
    ...(input.onOpenMembers && loaded.cell ? { onOpenMembers: input.onOpenMembers } : {}),
    ...(input.onOpenMembers && loaded.cell ? { onOpenLibraryMembers: openLibraryMembers } : {}),
    ...(input.onOpenCredential ? { onOpenCredential: input.onOpenCredential } : {}),
    ...(input.onOpenRecap ? { onOpenRecap: input.onOpenRecap } : {}),
    ...(renamePort && ready ? { onRenameOpen: () => setRename({ value: title, busy: false }) } : {}),
    onRenameChange: (value) => setRename((current) => (current ? { ...current, value } : current)),
    onRenameSave: () => void saveRename(),
    onRenameCancel: () => setRename((current) => (current?.busy ? current : null)),
    ...(previewDestroy && destroy && ready && !model.main ? { onDeleteOpen: () => setDeleting(true) } : {}),
    ...(previewReset && resetPort && ready ? { onResetOpen: () => setResetting(true) } : {}),
    ...(cwd && ready ? { onCopyCwd: () => void copyCwd() } : {}),
    onRetry: retry,
    onClose: () => shellRef.current.close(),
  };

  return { model, actions, deleteDialog, resetDialog, directoryDialog };
}
