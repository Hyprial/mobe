/**
 * Decision record (#2907, 2026-12-25):
 * - An Agent runs in a terminal. While its program stands at its own question it does nothing and handles no message;
 *   messages wait until the user answers in that terminal. This table is the only wording for it: the edit page, the
 *   contacts, the object panel and the chat all read it.
 * - `agent.list` gives the reason of the run state, the cell snapshot gives the kind of the terminal status. Both map to
 *   the same kinds. A blocked terminal without a known kind says that the reason was not reported.
 * - A program that is still starting needs nothing from the user, so no page asks for anything then. The same holds for
 *   new settings that take effect after the turn (`turnEnd`); no kind of the daemon maps to that text.
 * - `model` is no question of a program: nothing runs until the user chose a model on the edit page (#3026).
 * - The command names the member unless it is the Agent's own one, which the daemon opens by default.
 */
export const WAITING_TEXT = {
  permission: '等你确认权限',
  question: '等你回答问题',
  auth: '等你登录',
  trust: '等你在终端里确认是否信任这个文件夹',
  model: '在等选模型',
  starting: '正在启动',
  silent: '还没到输入框，可能在等你确认，请打开终端看看',
  unknown: '在等你处理（原因没有报告）',
  turnEnd: '新设置在这一轮结束后生效，到时程序会重新启动',
} as const;

export type WaitingKind = keyof typeof WAITING_TEXT;

export const AGY_FIRST_START = '。如果是第一次启动，请打开终端，完成 agy 的首次设置和登录';

const KIND_BY_REASON: Readonly<Record<string, WaitingKind>> = {
  'permission-wait': 'permission',
  'question-wait': 'question',
  'auth-wait': 'auth',
  'trust-wait': 'trust',
  'program-starting': 'starting',
  'no-input-yet': 'silent',
  'terminal-blocked': 'unknown',
};

/** What the run state of an `agent.list` row says its program waits for. */
export function waitingKindOf(runState: unknown): WaitingKind | undefined {
  const { state, reason } = (runState ?? {}) as { state?: unknown; reason?: unknown };
  if ((state !== 'blocked' && state !== 'unknown') || typeof reason !== 'string') return undefined;
  return KIND_BY_REASON[reason];
}

export function waitingText(kind: WaitingKind, program?: string | null): string {
  const text = WAITING_TEXT[kind];
  return program === 'agy' && (kind === 'question' || kind === 'auth') ? text + AGY_FIRST_START : text;
}

/** A member that only starts, or restarts after its turn, needs nothing from the user. */
export const needsUser = (text: string | undefined): text is string =>
  text !== undefined && text !== WAITING_TEXT.starting && text !== WAITING_TEXT.turnEnd;

const word = (value: string) => /^[\w.:-]+$/.test(value) ? value : `'${value.replaceAll("'", "'\\''")}'`;

export function attachCommand(actor: string, member: string | null): string {
  return `mobe agent tui attach ${word(actor)}${member === null ? '' : ` --member ${word(member)}`}`;
}
