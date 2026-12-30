/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8, §3.3):
 * - Three blocks, each null when its port is absent: the 自动更新 card (autoupdate.status, labels from
 *   UpgradeStatusSection), 迁移记录 (upgrade.steps.status, labels from UpgradeStepsSection) and the version history
 *   (autoupdate.history). 「升级状态暂未就绪」 is reworded 「升级状态还没准备好」 for the unavailable-copy vocabulary.
 * - History and steps link both ways by step id: a history entry with a stepId that is in the step list points at
 *   that step, and the step shows the version and date of the entry that recorded it.
 * - Automatic upgrade failure warning (upgrade-retry-2026-12-22.md §5, R2): reuses the existing `warning` Problem
 *   field (no new component, colour or layout). Scheduler `lastError` takes priority; when `lastRun.ok === false` and
 *   not skipped, maps known error codes to Chinese explanations, adds retry timing from `retryAt` only when
 *   `autoUpgradeEnabled === true` (falling back to the daily schedule wording if `retryAt` is null or unparseable,
 *   never reading `nextRunAt` here), and reassures that the current version still works only for known codes. Never
 *   exposes raw `error`, paths, URLs, or the code string.
 */
import type { AutoupdateStatusResult } from '../../../../client/generated/types';
import type { UpdateChange } from '../api/device-apis';
import type { HistoryEntry, UpgradeStepsView } from '../api/read-validators';
import { formatDate, formatTimestamp } from '../shared/format';

const STEP_LABELS = { 'mcp-entry-v1': '旧启动参数迁移', 'autoupdate-timer-v1': '旧自动更新定时器退役', other: '其他迁移步骤' } as const;
const STEP_STATES = { pending: '待处理', done: '记录为完成', failed: '记录为失败', unknown: '状态未知' } as const;
const KIND_LABELS = { install: '首次安装', 'auto-update': '自动更新', 'manual-update': '手动更新', migration: '迁移' } as const;
const UPGRADE_FAILURE_REASONS = new Map<string, string>([
  ['UPGRADE_CHECK_FAILED', '无法检查或下载新版本，可能是网络不通。'],
  ['UPGRADE_FAILED', '安装没有完成，可能是下载太慢或中断。'],
  ['UPGRADE_INTERRUPTED', '升级中途被中断。'],
]);
const UNKNOWN_UPGRADE_FAILURE_REASON = '升级没有完成。请运行 mobe doctor 查看原因。';

export type Loaded<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed' }
  | { readonly kind: 'unknown' }
  | { readonly kind: 'not-ready' }
  | { readonly kind: 'ready'; readonly value: T };

export type WriteState = 'idle' | 'saving' | 'unknown' | 'failed' | 'recovery';
export type CheckState =
  | { readonly kind: 'idle' | 'checking' | 'failed' | 'reopen' | 'current' | 'downgrade' }
  | { readonly kind: 'upgrade'; readonly version: string };

export interface UpdatesInput {
  readonly write?: WriteState;
  readonly version?: string;
  readonly versionUnavailable?: boolean;
  readonly check?: CheckState;
  readonly autoupdate: Loaded<AutoupdateStatusResult> | null;
  readonly steps: Loaded<UpgradeStepsView> | null;
  readonly history: Loaded<readonly HistoryEntry[]> | null;
}

export interface Problem {
  readonly title: string;
  readonly text: string;
}

interface Preferences {
  readonly track: NonNullable<AutoupdateStatusResult['track']>;
  readonly tracks: AutoupdateStatusResult['supportedTracks'];
  readonly enabled: boolean;
}

export type AutoupdateModel =
  | { readonly kind: 'loading' }
  | {
      readonly kind: 'ready';
      readonly rows: readonly { readonly label: string; readonly value: string }[];
      readonly preferences: Preferences | null;
      readonly write: WriteState;
      readonly developer: boolean;
      readonly warning: Problem | null;
    }
  | { readonly kind: 'problem'; readonly problem: Problem };

export interface StepRowModel {
  readonly key: string;
  readonly anchor: string;
  readonly label: string;
  readonly state: string;
  readonly attempts: number;
  readonly updatedAt: string;
  readonly recordedIn: string | null;
}

export type StepsModel =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly rows: readonly StepRowModel[]; readonly legacyFiles: number; readonly legacyProcesses: number }
  | { readonly kind: 'problem'; readonly problem: Problem };

export interface HistoryRowModel {
  readonly version: string;
  readonly date: string;
  readonly kind: string;
  readonly stepAnchor: string | null;
}

export type HistoryModel =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly rows: readonly HistoryRowModel[] }
  | { readonly kind: 'problem'; readonly problem: Problem };

export interface UpdatesViewModel {
  readonly version?: string;
  readonly versionUnavailable?: boolean;
  readonly check?: CheckState;
  readonly autoupdate: AutoupdateModel | null;
  readonly steps: StepsModel | null;
  readonly history: HistoryModel | null;
}

export interface UpdatesActions {
  readonly onCheck?: () => void;
  readonly onConfigure?: (change: UpdateChange) => void;
  readonly onRefreshAutoupdate: () => void;
  readonly onRefreshSteps: () => void;
  readonly onRefreshHistory: () => void;
}

export function stepAnchor(key: string): string {
  return `device-step-${key.replace(/[^A-Za-z0-9_-]/g, '-')}`;
}

function scheduleText(value: AutoupdateStatusResult): string {
  return value.schedule.map((slot) => `${String(slot.hour).padStart(2, '0')}:${String(slot.minute).padStart(2, '0')}`).join('、') || '—';
}

function autoupdateWarning(value: AutoupdateStatusResult): Problem | null {
  if (value.lastError) {
    return { title: '调度异常', text: '请刷新核对，尚不能确认升级完成。' };
  }
  if (!value.lastRun || value.lastRun.ok !== false || value.lastRun.skipped === true) {
    return null;
  }
  const code = typeof value.lastRun.code === 'string' ? value.lastRun.code : null;
  const knownReason = code !== null ? UPGRADE_FAILURE_REASONS.get(code) : undefined;
  const parts: string[] = [knownReason ?? UNKNOWN_UPGRADE_FAILURE_REASON];
  if (value.autoUpgradeEnabled === true) {
    const retryTime = value.retryAt ? formatTimestamp(value.retryAt) : '—';
    parts.push(retryTime !== '—' ? `将在 ${retryTime} 再试一次。` : '下次按每日计划再试。');
  }
  if (knownReason !== undefined) {
    parts.push('当前版本可以继续使用。');
  }
  return { title: '上次自动升级没有成功', text: parts.join('') };
}

function autoupdateModel(state: Loaded<AutoupdateStatusResult>, write?: WriteState): AutoupdateModel {
  if (state.kind === 'loading') return { kind: 'loading' };
  if (state.kind === 'not-ready') return { kind: 'problem', problem: { title: '升级状态还没准备好', text: '请稍后刷新。' } };
  if (state.kind === 'failed') return { kind: 'problem', problem: { title: '升级状态查询失败', text: '请检查本机服务后刷新。' } };
  if (state.kind === 'unknown') return { kind: 'problem', problem: { title: '查询结果未知', text: '请刷新核对。' } };
  const value = state.value;
  const scheduler = value.active ? '执行中' : value.pending ? '等待执行' : value.running ? '空闲' : '未运行';
  const developer = value.installKind?.startsWith('developer-') === true;
  const preferences = write && value.installKind === 'script' && value.track
    && value.supportedTracks?.includes(value.track) && typeof value.autoUpgradeEnabled === 'boolean'
    ? { track: value.track, tracks: value.supportedTracks, enabled: value.autoUpgradeEnabled }
    : null;
  const rows = [
    { label: '升级调度', value: scheduler },
    ...(!preferences ? [
      { label: '自动升级', value: value.autoUpgradeEnabled === null ? '未确认' : value.autoUpgradeEnabled ? '开启' : '关闭' },
      ...(value.track ? [{ label: '更新轨道', value: value.track }] : []),
    ] : []),
    { label: '每日计划', value: scheduleText(value) },
    { label: '下次计划', value: formatTimestamp(value.nextRunAt) },
    { label: '上次触发', value: formatTimestamp(value.lastTriggeredAt) },
    { label: '上次退出码', value: value.lastExitCode === null ? '—' : String(value.lastExitCode) },
    ...(value.lastSkipReason ? [{ label: '上次调度', value: '已跳过' }] : []),
    ...(value.lastRun ? [{ label: '上次执行', value: value.lastRun.ok === true ? '成功' : value.lastRun.ok === false ? '失败' : '未确认' }] : []),
  ];
  return {
    kind: 'ready', rows, preferences, developer, write: write ?? 'idle',
    warning: autoupdateWarning(value),
  };
}

function stepsModel(state: Loaded<UpgradeStepsView>, history: readonly HistoryEntry[]): StepsModel {
  if (state.kind === 'loading') return { kind: 'loading' };
  if (state.kind !== 'ready') {
    return {
      kind: 'problem',
      problem: { title: state.kind === 'unknown' ? '迁移记录查询结果未知' : '迁移记录读取失败', text: '未取得可用记录，请手动查询。' },
    };
  }
  return {
    kind: 'ready',
    rows: state.value.steps.map((step) => {
      const entry = history.find((item) => item.stepId === step.key);
      return {
        key: step.key,
        anchor: stepAnchor(step.key),
        label: STEP_LABELS[step.id],
        state: STEP_STATES[step.state],
        attempts: step.attempts,
        updatedAt: formatTimestamp(step.updatedAt),
        recordedIn: entry ? `${entry.version} · ${formatDate(entry.atMs)}` : null,
      };
    }),
    legacyFiles: state.value.legacyFileCount,
    legacyProcesses: state.value.legacyProcessCount,
  };
}

function historyModel(state: Loaded<readonly HistoryEntry[]>, stepKeys: ReadonlySet<string>): HistoryModel {
  if (state.kind === 'loading') return { kind: 'loading' };
  if (state.kind !== 'ready') {
    return {
      kind: 'problem',
      problem: { title: state.kind === 'unknown' ? '版本记录查询结果未知' : '版本记录读取失败', text: '请稍后刷新。' },
    };
  }
  return {
    kind: 'ready',
    rows: state.value.map((entry) => ({
      version: entry.version,
      date: formatDate(entry.atMs),
      kind: KIND_LABELS[entry.kind],
      stepAnchor: entry.stepId !== null && stepKeys.has(entry.stepId) ? stepAnchor(entry.stepId) : null,
    })),
  };
}

export function toUpdatesViewModel(input: UpdatesInput): UpdatesViewModel {
  const history = input.history?.kind === 'ready' ? input.history.value : [];
  const stepKeys = new Set(input.steps?.kind === 'ready' ? input.steps.value.steps.map((step) => step.key) : []);
  return {
    version: input.version,
    versionUnavailable: input.versionUnavailable,
    check: input.check,
    autoupdate: input.autoupdate === null ? null : autoupdateModel(input.autoupdate, input.write),
    steps: input.steps === null ? null : stepsModel(input.steps, history),
    history: input.history === null ? null : historyModel(input.history, stepKeys),
  };
}
