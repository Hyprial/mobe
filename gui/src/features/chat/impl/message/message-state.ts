/**
 * Decision record (message states, #2663, 2026-12-24; design conversation-files-2026-12-24, GUI):
 * - The daemon computes every state; this file only words it. A message without `states` draws nothing new, which is
 *   how the feature stays off until the daemon answers with the field.
 * - A reply says enough, so `replied` draws nothing. In a group each named Agent has its own state.
 * - `saved`, `delivered` and `read` are quiet: in a run of the reader's own messages with the same state, only the
 *   last one draws it. `working` and everything that went wrong draw on every message.
 * - A state or reason of a newer daemon is not guessed at: an unknown state draws nothing, an unknown reason leaves
 *   the state without its reason.
 */
import type { MessageState } from '../../../../state/gui-view-model';

export interface StateLineModel {
  readonly text: string;
  readonly tone: 'quiet' | 'working' | 'problem';
  readonly resend: boolean;
}

const COPY: Readonly<Record<string, Omit<StateLineModel, 'resend'>>> = {
  saved: { text: '已发送', tone: 'quiet' },
  waiting: { text: '等待送达', tone: 'quiet' },
  delivered: { text: '已送达', tone: 'quiet' },
  working: { text: '正在处理', tone: 'working' },
  handled: { text: '已处理', tone: 'quiet' },
  read: { text: '已读', tone: 'quiet' },
  interrupted: { text: '处理中断', tone: 'problem' },
  undeliverable: { text: '送不到', tone: 'problem' },
};

const REASONS: Readonly<Record<string, string>> = {
  offline: '对方不在线',
  'peer-upgrade': '对方需要升级 mobe',
  'roster-unreadable': '本机暂时读不到组织成员名单',
  'agent-stopped': 'Agent 中途停止',
  'agent-failed': 'Agent 处理时出错',
  'mobe-restarted': 'mobe 重启时被打断',
  'no-agent': '对方没有这个 Agent',
  'not-member': '对方已不在组织或对话中',
};

const COLLAPSED = new Set(['saved', 'delivered', 'read']);

function own<T>(table: Readonly<Record<string, T>>, key: string | undefined): T | undefined {
  return key !== undefined && Object.hasOwn(table, key) ? table[key] : undefined;
}

/** The lines under one message; `nameOf` names the Agent of a group state. */
export function stateLines(
  states: readonly MessageState[], nameOf: (agent: string) => string,
): readonly StateLineModel[] {
  return states.flatMap(({ state, reason, agent }) => {
    const copy = own(COPY, state);
    if (!copy) return [];
    const why = own(REASONS, reason);
    return [{
      ...copy,
      text: `${agent ? `${nameOf(agent)} ` : ''}${copy.text}${why ? `：${why}` : ''}`,
      resend: state === 'interrupted',
    }];
  });
}

/** The quiet state a message shares with its neighbours, or null when it must be drawn. */
export function collapsedState(states: readonly MessageState[] | undefined): string | null {
  const [only] = states ?? [];
  return states?.length === 1 && only && !only.agent && !only.reason && COLLAPSED.has(only.state) ? only.state : null;
}
