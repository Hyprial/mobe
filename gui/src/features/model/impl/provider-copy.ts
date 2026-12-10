/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §3–§5):
 * - One table from (code, action) to the sentence the page shows and what the page does with it. The same code
 *   with two causes (MODEL_CONFIGURATION_CONFLICT, TARGET_NOT_FOUND) is told apart by the action, never by the
 *   message text the daemon sent.
 * - `unknown` means the write may or may not have happened: a dispatch of `unknown`, SUBMIT_OUTCOME_UNKNOWN, or a
 *   DAEMON_ERROR on a write. The page latches the add button until a list read succeeds.
 * - The wording passes the unavailable-copy gate: the spec's 「不可用」 for SERVICE_UNAVAILABLE is rewritten as
 *   「没有响应」.
 */
import type { ProviderAction, ProviderDispatch } from './provider-accounts-api';

export const PAGE_COPY = {
  running: '所有 Agent 共用下面的账号和 Key。Key 由本机模型网关保管，mobe 不保存、也不显示 Key。',
  empty: '还没有 provider。添加一个订阅账号或 API Key，Agent 就能调用模型。',
  readFailed: '读取失败，列表状态未知',
  serviceError: '模型账号服务没有响应。',
  serviceErrorTitle: '模型账号服务没有响应',
  serviceErrorHint: '本机模型网关可能没有安装或没有运行，mobe 会在需要时尝试启动它。',
  forbidden: '当前身份不能管理 provider。',
  forbiddenTitle: '没有管理 provider 的权限',
  unknown: '操作结果未知，已暂停重复提交。请刷新列表核对。',
  keySaved: 'Key 已交给本机网关保存',
  removed: '已删除。',
  badProviderName: 'Provider 名只能用字母、数字、点、下划线和连字符，并以字母或数字开头。',
  badCallbackUrl: '回调地址要以 http:// 或 https:// 开头，且不超过 16384 字节。',
  badKey: '请粘贴一把完整的 Key（不含空格或换行）。',
} as const;

export const LOGIN_COPY = {
  starting: '正在开始登录…',
  installing: '正在准备登录组件…',
  waiting: '等待你在浏览器里完成授权…',
  failed: '登录没有完成。可以重新开始，或改用 API Key。',
  canceled: '已取消登录，没有添加账号。',
  stalled: '状态暂时读不到',
  callbackHelp: '浏览器跳到 localhost 打不开？',
  done: (provider: string) => `已登录 ${provider}。新账号已加入列表。`,
  codeCopied: '验证码已复制',
} as const;

export interface ProviderFailure {
  readonly code: string;
  readonly action: ProviderAction;
  readonly dispatch: ProviderDispatch;
}

export type FailureKind = 'inline' | 'refresh' | 'unknown';

export interface FailureCopy {
  readonly kind: FailureKind;
  readonly text: string;
}

const WRITE_ACTIONS: ReadonlySet<ProviderAction> = new Set(['import-key', 'begin-login', 'callback', 'remove']);

const BY_CODE: Readonly<Record<string, string>> = {
  SERVICE_UNAVAILABLE: PAGE_COPY.serviceError,
  CALLER_NOT_AUTHORIZED: PAGE_COPY.forbidden,
  MODEL_AUTH_UNAVAILABLE: '请在模型网关里开启订阅账号发现后再登录。',
  INVALID_ARGUMENT: PAGE_COPY.badKey,
  MODEL_UPSTREAM_ERROR: '模型服务拒绝了这个请求。请核对后重试。',
};

/** What the page says and does after a failed provider request. */
export function failureCopy(failure: ProviderFailure): FailureCopy {
  const { code, action, dispatch } = failure;
  const write = WRITE_ACTIONS.has(action);
  if (write && (dispatch === 'unknown' || code === 'SUBMIT_OUTCOME_UNKNOWN' || code === 'DAEMON_ERROR')) {
    return { kind: 'unknown', text: PAGE_COPY.unknown };
  }
  if (code === 'MODEL_CONFIGURATION_CONFLICT') {
    return action === 'remove'
      ? { kind: 'inline', text: '这是正在使用的最后一把 Key。请先启用另一把，再删除它。' }
      : { kind: 'inline', text: '这个 provider 已经有 Key。要保留旧 Key，请勾选「作为新的一把 Key 添加」。' };
  }
  if (code === 'TARGET_NOT_FOUND') {
    return action === 'remove'
      ? { kind: 'refresh', text: '这个账号或 Key 已经不存在，列表已刷新。' }
      : { kind: 'inline', text: '本机网关不认识这个 provider 名。' };
  }
  if (code === 'INVALID_ARGUMENT' && action === 'callback') return { kind: 'inline', text: PAGE_COPY.badCallbackUrl };
  const text = BY_CODE[code];
  return { kind: 'inline', text: text ?? `请求没有完成（${code}）。请稍后重试。` };
}

/** The subject a runtime refusal toast names for an action. */
export function refusalSubject(action: ProviderAction): string {
  switch (action) {
    case 'import-key': return '添加 Key';
    case 'begin-login':
    case 'poll':
    case 'callback':
    case 'cancel': return '订阅账号登录';
    case 'remove': return '删除账号或 Key';
    case 'list': return '读取 provider 列表';
  }
}
