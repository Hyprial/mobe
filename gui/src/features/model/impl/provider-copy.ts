/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent & login fix, 2026-12-12; P4 catalog & switch, 2026-12-12):
 * - One table from (code, action) to the sentence the page shows and what the page does with it. The same code
 *   with two causes (MODEL_CONFIGURATION_CONFLICT, TARGET_NOT_FOUND) is told apart by the action, never by the
 *   message text the daemon sent.
 * - `unknown` means the write may or may not have happened: a dispatch of `unknown`, SUBMIT_OUTCOME_UNKNOWN, or a
 *   DAEMON_ERROR on a write (including `set-enabled`). The page latches writes until a list read succeeds.
 *   One sentence serves every write, so it names the list refresh that unlocks the buttons.
 * - UNSUPPORTED_CAPABILITY on `set-enabled` and `update` means this Magpie lacks the field or the interface
 *   (#2978). mobe never judges Magpie by its version.
 * - `set-enabled` keeps refusal (UNSUPPORTED_CAPABILITY / method refusal), managed or last-key conflict
 *   (MODEL_CONFIGURATION_CONFLICT -> refresh), missing target (TARGET_NOT_FOUND -> refresh) and uncertain outcomes
 *   distinct.
 * - MODEL_CONFIGURATION_CONFLICT on import-key only arises from create-only (`new: true`) when the provider ID
 *   already exists; the advice drops the removed checkbox and directs the operator to refresh and append on the
 *   existing provider row.
 * - Local cancel acknowledgment is kept distinct from a daemon-confirmed `canceled` flow state.
 * - For the unavailable-copy gate, the spec's 「不可用」 for SERVICE_UNAVAILABLE is rewritten as
 *   「没有响应」.
 */
import type { UserProviderToolsInspectResult } from '../../../client/generated/types';
import type { ProviderAction, ProviderDispatch, ProviderRequestError } from './provider-accounts-api';
import type { GatewayRecovery } from './provider-keys-view-model';

export const PAGE_COPY = {
  running: '所有 Agent 共用下面的账号和 Key。Key 由本机模型网关保管，mobe 不保存、也不显示 Key。',
  emptyTitle: '还没有本机模型账号',
  empty: '添加一个账号登录或 API Key。账号和 Key 属于这台设备，本机所有 Agent 共用。',
  loading: '正在读取本机模型账号',
  readFailed: '读取失败，列表状态未知',
  serviceError: '模型网关 Magpie 没有响应。',
  serviceErrorTitle: '模型网关 Magpie 没有响应',
  recheck: '重新检查',
  serviceErrorHint: '这是本机模型网关的问题，不代表没有账号。Magpie 可能没有安装或没有运行，mobe 会在需要时尝试启动它，也可以在「第三方依赖」里核对。',
  forbidden: '当前身份不能管理本机模型账号。',
  forbiddenTitle: '没有管理本机模型账号的权限',
  unknown: '这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。',
  changeUnsupported: '这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。',
  keySaved: 'Key 已交给本机网关保存',
  removed: '已删除。',
  enabledSaved: '已启用。',
  disabledSaved: '已停用。',
  actionDisallowed: '当前服务商不允许此操作。',
  switchStateUnconfirmed: '状态未确认：刷新后的列表仍显示原状态，请刷新列表核对。',
  switchTargetChanged: '状态未确认：该目标在最新列表中已不存在，请刷新列表核对。',
  badProviderName: 'Provider 名只能用字母、数字、点、下划线和连字符，并以字母或数字开头。',
  badCallbackUrl: '回调地址要以 http:// 或 https:// 开头，且不超过 16384 字节。',
  badKey: '请粘贴一把完整的 Key（不含空格或换行）。',
  providerNameHint: '填本机模型网关里的 provider 名，例如 openai。',
  pinnedProviderHint: '正在为这个已有 provider 添加凭据。',
  appendKeyHint: '原有 Key 会保留。若该 provider 在网关中已被移除，保存可能会按同名预设新建；重复 Key 不会新增条目。',
  existingProviderKeyHint: '列表中已有这个 provider，保存会保留原有 Key 并追加这把新 Key；若该 provider 在网关中已被移除，可能会按同名预设新建；重复 Key 不会新增条目。',
  createProviderKeyHint: '将新建这个 provider 并保存第一把 Key；若网关中已存在同名 provider，本次提交会被拒绝。',
  subscriptionHint: '下一步会给出登录网址或验证码，按提示在浏览器里完成授权即可。',
} as const;

export const READ_PARAMETER_REFUSAL = '后台未接受这次读取参数，请核对客户端与后台版本';

export function gatewayRecovery(reason: ProviderRequestError['reason'], tool?: UserProviderToolsInspectResult | null): GatewayRecovery | undefined {
  const retry = PAGE_COPY.recheck;
  const identity = reason === 'gateway-identity';
  const identityHint = '请核对本机 Magpie 实例和当前系统用户，再重新检查。';
  const warning = identity ? '未能核对网关身份。' + identityHint : '';
  switch (reason) {
    case 'authorization-rejected':
      return { title: 'Magpie 拒绝了访问请求', hint: '请核对本机 Magpie 的访问权限后重试。无需重新填写模型 API Key。', retry };
    case 'management-unavailable':
      return { title: '无法核对 Magpie 管理密钥', hint: '请检查本机 Magpie 中 mobe 的管理授权及密钥状态，然后重试。', retry };
    case 'service-manager-unavailable':
      return { title: '请先打开 Magpie', hint: '在这台设备上，mobe 不能替你启动 Magpie。请打开 Magpie 应用，或在终端运行 magpie serve 并保持打开，然后重新检查。想在每次登录时自动打开应用，可运行 magpie autostart on。', retry };
    case 'gateway-timeout':
      return { title: '读取 Magpie 超时', hint: '请稍后重试。如果仍然超时，请在「第三方依赖」里检查 Magpie 的运行状态。', retry };
    case 'gateway-response':
      return { title: '没能从 Magpie 读到可用的回答', hint: '请重新检查。如果一直这样，请重启 Magpie，或更新 Magpie 后再试。', retry };
    case 'service-missing':
      return { title: '找不到 Magpie', hint: '请在「第三方依赖」中核对安装路径。若未安装，请按指引安装后重新检查。', retry, checkTools: true };
    case 'gateway-identity':
    case 'gateway-offline':
    case 'service-unavailable':
      if (tool !== undefined && (tool?.tool !== 'magpie' || tool.state === 'failed')) {
        return { title: 'Magpie 检测失败', hint: warning + '暂时无法确认安装状态。请在「第三方依赖」中重新检查。', retry, checkTools: true };
      }
      if (tool?.state === 'missing') {
        return { title: 'Magpie 未安装', hint: warning + '请在「第三方依赖」中安装 Magpie，完成后重新检查。', retry, checkTools: true };
      }
      if (identity) {
        return { title: '未能核对网关身份', hint: identityHint, retry, checkTools: true };
      }
      if (tool?.state !== 'installed') return undefined;
      if (reason === 'gateway-offline') {
        const title = tool.service === 'unregistered' ? 'Magpie 服务未注册'
          : tool.service === 'stopped' ? 'Magpie 服务未启动' : '未能连接本机 Magpie';
        return { title, hint: '请重新检查。如果需要注册或启动服务，mobe 会先征求你的同意。', retry };
      }
      if (tool.service === 'unregistered') {
        return {
          title: 'Magpie 服务未注册',
          hint: '已检测到本机 Magpie。重试时，mobe 会尝试为当前用户注册并启动服务，再读取模型账号。',
          retry: '重试注册并读取账号',
        };
      }
      if (tool.service === 'stopped') {
        return {
          title: 'Magpie 服务未启动',
          hint: '重试时，mobe 会尝试启动本机 Magpie 服务，再读取模型账号。',
          retry: '重试启动并读取账号',
        };
      }
  }
  return undefined;
}

export const LOGIN_COPY = {
  starting: '正在开始登录…',
  installing: '正在准备登录组件…',
  waiting: '等待你在浏览器里完成授权…',
  failed: '登录没有完成。可以重新开始，或改用 API Key。',
  canceled: '已取消登录，没有添加账号。',
  cancelRequested: '已停止等待，请刷新列表核对登录状态。',
  stalled: '状态暂时读不到',
  callbackHelp: '浏览器跳到 localhost 打不开？',
  callbackPrivacy: '一次性登录码只转给本机的 Magpie，不保存、不进日志',
  claudeLocal: '请在装了 Magpie 的那台电脑上完成登录',
  claudeCommand: 'magpie accounts add claude',
  signinLost: '这次登录已过期，或认不出是哪个程序的登录。请重新开始登录，或在终端里登录。',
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

const WRITE_ACTIONS: ReadonlySet<ProviderAction> = new Set(['import-key', 'begin-login', 'callback', 'remove', 'set-enabled', 'update']);

const BY_CODE: Readonly<Record<string, string>> = {
  SERVICE_UNAVAILABLE: PAGE_COPY.serviceError,
  CALLER_NOT_AUTHORIZED: PAGE_COPY.forbidden,
  LOCAL_OPERATOR_REQUIRED: PAGE_COPY.forbidden,
  MODEL_AUTH_UNAVAILABLE: '请在模型网关里开启订阅账号发现后再登录。',
  INVALID_ARGUMENT: PAGE_COPY.badKey,
  MODEL_UPSTREAM_ERROR: '模型服务拒绝了这个请求。请核对后重试。',
  UNSUPPORTED_CAPABILITY: PAGE_COPY.changeUnsupported,
};

/** What the page says and does after a failed provider request. */
export function failureCopy(failure: ProviderFailure): FailureCopy {
  const { code, action, dispatch } = failure;
  const write = WRITE_ACTIONS.has(action);
  if (write && (dispatch === 'unknown' || code === 'SUBMIT_OUTCOME_UNKNOWN' || code === 'DAEMON_ERROR')) {
    return { kind: 'unknown', text: PAGE_COPY.unknown };
  }
  if (code === 'MODEL_CONFIGURATION_CONFLICT') {
    if (action === 'callback') return { kind: 'inline', text: `${LOGIN_COPY.claudeLocal}：运行 ${LOGIN_COPY.claudeCommand}` };
    if (action === 'update') return { kind: 'refresh', text: '供应商状态已变化，请核对最新配置。' };
    if (action === 'remove') {
      return { kind: 'inline', text: '这是正在使用的最后一把 Key。请先启用另一把，再删除它。' };
    }
    if (action === 'set-enabled') {
      return { kind: 'refresh', text: '当前服务商不允许更改此项状态，或这是正在使用的最后一把 Key。列表已刷新。' };
    }
    if (action === 'begin-login') {
      return { kind: 'inline', text: PAGE_COPY.actionDisallowed };
    }
    return { kind: 'inline', text: '这个 provider 已存在，未重复新建。请刷新列表后，在已有 provider 下点击「再添加一把 Key」追加。' };
  }
  if (code === 'TARGET_NOT_FOUND') {
    if (action === 'callback') return { kind: 'inline', text: LOGIN_COPY.signinLost };
    if (action === 'update') return { kind: 'refresh', text: '找不到这个供应商，请刷新列表。' };
    if (action === 'remove') {
      return { kind: 'refresh', text: '这个账号或 Key 已经不存在，列表已刷新。' };
    }
    if (action === 'set-enabled') {
      return { kind: 'refresh', text: '这个服务商或 Key 已经不存在，列表已刷新。' };
    }
    return { kind: 'inline', text: '本机网关不认识这个 provider 名。' };
  }
  if (code === 'INVALID_ARGUMENT' && action === 'callback') return { kind: 'inline', text: PAGE_COPY.badCallbackUrl };
  if (code === 'INVALID_ARGUMENT' && action === 'update') return { kind: 'inline', text: '请核对所选模型和回退顺序。' };
  if (code === 'INVALID_ARGUMENT' && action === 'set-enabled') return { kind: 'inline', text: '切换目标参数无效，请刷新列表后重试。' };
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
    case 'cancel': return '账号登录';
    case 'remove': return '删除账号或 Key';
    case 'catalog': return '读取预设服务商目录';
    case 'set-enabled': return '切换启用状态';
    case 'update': return '更改供应商配置';
    case 'list': return '读取 provider 列表';
  }
}
