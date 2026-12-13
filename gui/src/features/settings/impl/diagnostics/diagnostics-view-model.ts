/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8, owner ruling 25):
 * - Runs diagnostics from the existing reads only: the top.snapshot readout and the paged log.page summary.
 *   The labels come from DiagnosticSection and LogsSection; 「日志目录不可用」 is reworded 「找不到日志目录」 so it
 *   reads without the unavailable-copy vocabulary.
 * - Each block is null when its port is absent. A cursor the daemon no longer accepts (LOG_CURSOR_INVALID) is
 *   「日志快照已失效」 and restarts from the first page; an unknown dispatch is never shown as an empty page.
 */
import type { LogPageResult } from '../../../../client/generated/types';
import type { DiagnosticSnapshot } from '../api/read-validators';
import { formatTimestamp } from '../shared/format';

const EVENTS: Record<string, string> = {
  'daemon.started': '服务启动',
  'daemon.stopped': '服务停止',
  'worker.exited': 'Worker 退出',
  'dead-letter': '死信',
  other: '其他事件（详情已隐藏）',
};
const LEVELS: Record<string, string> = { debug: '调试', info: '信息', warn: '提醒', error: '错误' };
const COMPONENTS: Record<string, string> = { daemon: '服务', adapter: '平台接入', worker: 'Worker', other: '其他组件' };
const REASONS: Record<string, string> = {
  'logs-unavailable': '找不到日志目录',
  'discovery-limit': '文件发现达到上限',
  'unsafe-path': '已排除不安全路径',
  'unreadable-file': '部分文件无法读取',
  'invalid-record': '存在损坏或超长记录',
  'scan-limit': '单页扫描达到上限',
};

export type SnapshotState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed' }
  | { readonly kind: 'unknown' }
  | { readonly kind: 'ready'; readonly snapshot: DiagnosticSnapshot };

export type LogsState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed' }
  | { readonly kind: 'unknown' }
  | { readonly kind: 'expired' }
  | { readonly kind: 'ready'; readonly page: LogPageResult; readonly cursors: readonly (string | undefined)[] };

export type SnapshotModel =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly rows: readonly { readonly label: string; readonly value: string }[] }
  | { readonly kind: 'failed' | 'unknown'; readonly title: string };

export interface LogRowModel {
  readonly timestamp: string;
  readonly time: string;
  readonly level: string;
  readonly component: string;
  readonly event: string;
}

export type LogsModel =
  | { readonly kind: 'loading' }
  | {
    readonly kind: 'ready';
    readonly partial: string | null;
    readonly rows: readonly LogRowModel[];
    readonly pageNumber: number;
    readonly paged: boolean;
    readonly canPrevious: boolean;
    readonly canNext: boolean;
  }
  | { readonly kind: 'failed' | 'unknown' | 'expired'; readonly title: string; readonly text: string };

export interface DiagnosticsViewModel {
  readonly snapshot: SnapshotModel | null;
  readonly logs: LogsModel | null;
}

export interface DiagnosticsActions {
  readonly onRefreshSnapshot: () => void;
  readonly onRefreshLogs: () => void;
  readonly onPreviousPage: () => void;
  readonly onNextPage: () => void;
}

function snapshotModel(state: SnapshotState): SnapshotModel {
  if (state.kind === 'loading') return { kind: 'loading' };
  if (state.kind === 'failed') return { kind: 'failed', title: '运行诊断查询失败' };
  if (state.kind === 'unknown') return { kind: 'unknown', title: '运行诊断结果未知' };
  return {
    kind: 'ready',
    rows: [
      { label: '观测时间', value: formatTimestamp(state.snapshot.observedAtMs) },
      { label: 'Agent 观测条目', value: String(state.snapshot.actorCount) },
      { label: '滞留收件人条目', value: String(state.snapshot.strandedCount) },
    ],
  };
}

function logsModel(state: LogsState): LogsModel {
  if (state.kind === 'loading') return { kind: 'loading' };
  if (state.kind === 'expired') {
    return { kind: 'expired', title: '日志快照已失效', text: '日志可能已轮转或快照已过期，请重新查询。' };
  }
  if (state.kind === 'failed' || state.kind === 'unknown') {
    return {
      kind: state.kind,
      title: state.kind === 'unknown' ? '日志查询结果未知' : '日志查询失败',
      text: '未取得本页摘要，请手动重新查询。',
    };
  }
  const { page, cursors } = state;
  return {
    kind: 'ready',
    partial: page.partial
      ? `${page.partialReasons.map((reason) => REASONS[reason] ?? reason).join('；')}。本页跳过 ${page.skippedLines} 条记录。`
      : null,
    rows: page.entries.map((entry) => ({
      timestamp: entry.timestamp,
      time: formatTimestamp(entry.timestamp),
      level: LEVELS[entry.level] ?? entry.level,
      component: COMPONENTS[entry.component] ?? COMPONENTS.other!,
      event: EVENTS[entry.event] ?? EVENTS.other!,
    })),
    pageNumber: cursors.length,
    paged: cursors.length > 1 || Boolean(page.nextCursor),
    canPrevious: cursors.length > 1,
    canNext: Boolean(page.nextCursor),
  };
}

export function toDiagnosticsViewModel(snapshot: SnapshotState | null, logs: LogsState | null): DiagnosticsViewModel {
  return {
    snapshot: snapshot === null ? null : snapshotModel(snapshot),
    logs: logs === null ? null : logsModel(logs),
  };
}
