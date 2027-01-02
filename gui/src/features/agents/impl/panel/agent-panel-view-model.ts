/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §2.3, owner decisions #5, #11, #12):
 * - The Agent object panel is one pure view over `AgentPanelViewModel`; the controller gathers the `agent.list` row, the
 *   cell, the library page and the dialog states into `AgentPanelSource`, and `buildAgentPanelViewModel` turns that into
 *   rows and labels.
 * - `agent.list` is this daemon's own registry, so a running row reads 「运行中 · 本机」; a stopped one 「已停止」; a row
 *   whose run state the daemon does not report reads 「状态未知」. While the program stands at its own question or is
 *   still starting, the line says that instead, with the text every page shares (#2907).
 * - A row the daemon reports with `restoreStatus: new-session` says that the earlier conversation was not resumed.
 * - While a start or stop is in flight the switch shows the requested state and is disabled; when it settles the switch
 *   follows the reread row, so a failure bounces it back.
 * - Rows: 成员 counts the cell's harness and adapter members; 工作目录 is the row's `cwd`, read-only (decision #12);
 *   职责 is the cell's `responsibility` parameter and appears only when set (decision #11); 凭据 is the static
 *   「网关账号」; 平台接入 names the adapter tokens the cell's adapter members hold, or 「未绑定」. A row whose source is
 *   missing (no cell port, no `cwd`) is not rendered.
 * - Tabs: 资料库 exists only with the library port (decision #5); with 设置 alone there is no tab strip. The panel opens
 *   on 设置, the tab every agent has.
 * - Library rows show the title, the source (OrgFS / 工作目录 / 网页) and a relative time; nothing in the GUI formats
 *   relative times yet, so `relativeTime` lives here until a shared one exists.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - A `refused` library state keeps the 资料库 tab visible while projecting `library: null` and keeping the active tab
 *   on 设置, so declining `agent.library.list` never synthesizes an empty library list.
 * Decision record (issue #1502, 2026-12-20; journey #1469 E4):
 * - `enabled.reason` is said under the switch: the reason a start attempt returned, else, while the Agent is not
 *   running, what the published cell alone rules out (`launchBlocker`). A cell-only reason also disables the switch,
 *   because no click can get past it; a running Agent keeps the switch so it can be stopped. Without a cell reason, a
 *   stopped Agent whose harness is not chosen yet says 「给 <名> 选一个 harness」 (`harnessChoiceHint`) without
 *   disabling the switch.
 * - `main` is the row's `main` marker: the main Agent has no 删除 (the view leaves it out); 重置 is for every Agent.
 */
import type { MethodRefusal } from '../../../../client';
import type { AvatarActivity, AvatarSubject, MobeLook } from '../../../../components/avatar';
import { AGENT_STATUS_LABELS } from '../../../../state/agent-selectors';
import type { AgentCellGetResult } from '../../../../client/generated/types';
import type { AgentDirectoryRow } from '../api';
import { ADAPTER_ROLE, HARNESS_ROLE, draftFromCell } from '../edit/cell-draft';
import { harnessChoiceHint, launchBlocker } from '../launch/prepare';
import { waitingText } from '../waiting/waiting-text';
import type { LibraryItem } from './library-api';

export type AgentPanelTab = 'library' | 'settings';
export type AgentPanelStatus = 'loading' | 'ready' | 'error' | 'unavailable' | 'gone';

export const PANEL_TABS: readonly { readonly id: AgentPanelTab; readonly label: string }[] = [
  { id: 'library', label: '资料库' },
  { id: 'settings', label: '设置' },
];

export const LIBRARY_SOURCE_LABEL: Readonly<Record<LibraryItem['source'], string>> = {
  orgfs: 'OrgFS',
  workspace: '工作目录',
  web: '网页',
};

export const CREDENTIAL_LABEL = '网关账号';

export interface LibraryState {
  readonly status: 'loading' | 'ready' | 'error' | 'refused';
  readonly items: readonly LibraryItem[];
  readonly message: string | null;
  readonly refusal?: MethodRefusal;
}

export interface AgentPanelSource {
  readonly status: AgentPanelStatus;
  readonly error: string | null;
  readonly agentId: string;
  readonly row: AgentDirectoryRow | null;
  readonly cell: AgentCellGetResult['cell'] | null;
  readonly avatar: { readonly look: MobeLook | null; readonly image: string | null };
  readonly tab: AgentPanelTab;
  readonly library: LibraryState | null;
  readonly toggling: boolean | null;
  readonly launchReason?: string | null;
  readonly onlineEntry?: string | null;
  readonly rename: { readonly value: string; readonly busy: boolean } | null;
  readonly now: number;
}

export interface LibraryRow {
  readonly id: string;
  readonly title: string;
  readonly source: string;
  readonly updated: string;
}

export interface AgentPanelRows {
  readonly members: string | null;
  readonly cwd: string | null;
  readonly responsibility: string | null;
  readonly credential: string;
  readonly platforms: string | null;
}

export interface AgentPanelViewModel {
  readonly status: AgentPanelStatus;
  readonly error: string | null;
  readonly title: string;
  readonly main: boolean;
  readonly running: boolean | null;
  readonly avatar: AvatarSubject;
  readonly activity: AvatarActivity;
  readonly statusLine: string;
  readonly tab: AgentPanelTab;
  readonly tabs: readonly AgentPanelTab[];
  readonly enabled: {
    readonly checked: boolean;
    readonly busy: boolean;
    readonly blocked: boolean;
    readonly reason: string | null;
  };
  readonly rows: AgentPanelRows;
  readonly library: { readonly status: 'loading' | 'ready' | 'empty' | 'error'; readonly items: readonly LibraryRow[]; readonly message: string | null } | null;
  readonly rename: { readonly value: string; readonly busy: boolean } | null;
}

export interface AgentPanelActions {
  readonly onTab: (tab: AgentPanelTab) => void;
  readonly onEdit?: () => void;
  readonly onToggle?: (on: boolean) => void;
  readonly onOpenMembers?: () => void;
  readonly onOpenLibraryMembers?: () => void;
  readonly onOpenCredential?: () => void;
  readonly onOpenRecap?: () => void;
  readonly onRenameOpen?: () => void;
  readonly onRenameChange: (value: string) => void;
  readonly onRenameSave: () => void;
  readonly onRenameCancel: () => void;
  readonly onDeleteOpen?: () => void;
  readonly onResetOpen?: () => void;
  readonly onCopyCwd?: () => void;
  readonly onRetry: () => void;
  readonly onClose: () => void;
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** A short Chinese relative time for a past moment: 刚刚, N 分钟前, N 小时前, N 天前, or the date. */
export function relativeTime(atMs: number, now: number): string {
  const elapsed = now - atMs;
  if (elapsed < MINUTE) return '刚刚';
  if (elapsed < HOUR) return `${Math.floor(elapsed / MINUTE)} 分钟前`;
  if (elapsed < DAY) return `${Math.floor(elapsed / HOUR)} 小时前`;
  if (elapsed < 30 * DAY) return `${Math.floor(elapsed / DAY)} 天前`;
  const date = new Date(atMs);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function memberSummary(cell: AgentPanelSource['cell']): string | null {
  if (!cell) return null;
  const harness = cell.members.filter((member) => member.role === HARNESS_ROLE).length;
  const adapters = cell.members.filter((member) => member.role === ADAPTER_ROLE).length;
  const parts = [
    ...(harness > 0 ? [`${harness} 个 harness`] : []),
    ...(adapters > 0 ? [`${adapters} 个平台接入`] : []),
  ];
  return parts.length > 0 ? parts.join(' · ') : '还没有成员';
}

function platformSummary(cell: AgentPanelSource['cell']): string | null {
  if (!cell) return null;
  const names = draftFromCell(cell).members
    .filter((member) => member.role === ADAPTER_ROLE)
    .map((member) => member.data?.adapter)
    .filter((name): name is string => typeof name === 'string' && name.length > 0);
  return names.length > 0 ? names.join('、') : '未绑定';
}

function responsibilityOf(cell: AgentPanelSource['cell']): string | null {
  if (!cell) return null;
  const text = draftFromCell(cell).responsibility;
  return text && text.trim() ? text : null;
}

function runningOf(row: AgentDirectoryRow | null): boolean | null {
  if (!row) return null;
  if (row.runState.runtime === 'online') return true;
  if (row.runState.runtime === 'offline') return false;
  return null;
}

function statusLineOf(running: boolean | null, row: AgentDirectoryRow | null): string {
  if (row?.runState.waiting) return waitingText(row.runState.waiting, row.harness);
  if (running === true) return '运行中 · 本机';
  if (running === false) return row?.runState.noProcess ? '未运行' : '已停止';
  return '状态未知';
}

const OLD_PROGRAMS: Readonly<Record<string, string>> = {
  ended: '更新 mobe 时，旧版打开的程序已经结束；如果当时正在回答，那次没答完的回答丢了。消息都还在',
  'not-ended': '还不能确认旧版打开的程序已经结束，所以没有启动新的。消息都还在；发消息给它、手动启动或重启 mobe 时会再试一次，一直不行就重启电脑',
  unknown: '认不出这个程序是不是更新 mobe 之前打开的，所以没有动它。如果它收不到新消息，请停止这个 Agent 再启动',
};

function sessionNoteOf(row: AgentDirectoryRow | null): string {
  const session = row?.newSession ? ' · 没有可以接续的会话，已新开' : '';
  const refused = (row?.sessionInUse ?? [])
    .map(({ member, usedBy }) => ` · 成员 ${member} 没有启动：会话正被成员 ${usedBy} 使用`).join('');
  const old = (row?.oldPrograms ?? [])
    .map(({ member, result }) => ` · 成员 ${member}：${OLD_PROGRAMS[result] ?? result}`).join('');
  return session + refused + old;
}

function libraryOf(library: LibraryState | null, now: number): AgentPanelViewModel['library'] {
  if (!library || library.status === 'refused') return null;
  const items = library.items.map((item) => ({
    id: item.id,
    title: item.title,
    source: LIBRARY_SOURCE_LABEL[item.source] ?? item.source,
    updated: relativeTime(item.updatedAtMs, now),
  }));
  const status = library.status === 'ready' && items.length === 0 ? 'empty' : library.status;
  return { status, items, message: library.message };
}

function enabledOf(source: AgentPanelSource, running: boolean | null, title: string): AgentPanelViewModel['enabled'] {
  const stopped = running !== true && source.cell ? source.cell : null;
  const blocker = stopped ? launchBlocker(stopped) : null;
  const hint = stopped && !blocker ? harnessChoiceHint(stopped, source.row?.preferredHarness, title) : null;
  return {
    checked: running === true,
    busy: source.toggling !== null,
    blocked: blocker !== null,
    reason: source.launchReason ?? blocker ?? hint,
  };
}

/** The panel's view model; pure, so the same source always gives the same rows and labels. */
export function buildAgentPanelViewModel(source: AgentPanelSource): AgentPanelViewModel {
  const title = source.row?.displayName || source.row?.actor || source.agentId;
  const running = source.onlineEntry ? true : runningOf(source.row);
  const deleting = source.row?.deleting === true;
  const tabs: readonly AgentPanelTab[] = source.library ? ['library', 'settings'] : ['settings'];
  const tab = source.library?.status === 'refused' ? 'settings' : (tabs.includes(source.tab) ? source.tab : 'settings');
  return {
    status: source.status,
    error: source.error,
    title,
    main: source.row?.main === true,
    running,
    avatar: { kind: 'agent', name: title, look: source.avatar.look, image: source.avatar.image },
    activity: running === false ? 'stopped' : 'idle',
    statusLine: deleting ? AGENT_STATUS_LABELS.deleting
      : (source.onlineEntry && !source.row?.runState.waiting ? `入口成员 ${source.onlineEntry} 在线` : statusLineOf(running, source.row)) + sessionNoteOf(source.row),
    tab,
    tabs,
    enabled: enabledOf(source, running, title),
    rows: {
      members: memberSummary(source.cell),
      cwd: source.row?.cwd ?? null,
      responsibility: responsibilityOf(source.cell),
      credential: CREDENTIAL_LABEL,
      platforms: platformSummary(source.cell),
    },
    library: libraryOf(source.library, source.now),
    rename: source.rename,
  };
}
