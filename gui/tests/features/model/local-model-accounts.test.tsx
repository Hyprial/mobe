/**
 * Journey M1–M3 (docs/design/user-journey/agent-config/journey.md, 本机模型账号旅程; #1521):
 * - The shared 本机模型账号 surface lists accounts and keys by provider with their type (账号登录 / Key) and
 *   whether they are enabled. An empty list says 「还没有本机模型账号」 and never claims anything is usable.
 * - An unreachable Magpie is a gateway problem with 「重新检查」, never drawn as an empty list.
 * - Adding starts from choosing a provider; no harness choice appears on this surface.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  EngineSetup,
  LocalModelAccounts,
  ProviderRequestError,
  type ProviderAccountsApi,
  type ProviderEntry,
} from '../../../src/features/model';
import { renderWithNotifications } from '../../support/notify-harness';

const both: ProviderEntry = {
  provider: 'example',
  enabled: true,
  accounts: [{ accountId: 'acct-1', enabled: true }],
  keys: [{ keyId: 'key-1', enabled: false }],
};

const runningMagpie = {
  tool: 'magpie', state: 'installed', service: 'running', version: '0.1.6569',
  automatic: false, compatibility: 'supported', platform: 'Darwin/arm64',
} as const;

function api(list: ProviderAccountsApi['list']): ProviderAccountsApi {
  return {
    tools: { inspect: async ({ tool }) => ({ ...runningMagpie, tool }) },
    list,
    importKey: vi.fn(async () => undefined),
    beginLogin: vi.fn(async () => ({ operationId: 'op', state: 'waiting' as const, userCode: 'C', verificationUrl: null })),
    catalog: vi.fn(async () => ({
      capabilities: [],
      choices: [
        { provider: 'openai', label: 'OpenAI', kind: 'api-key' as const },
        { provider: 'codex', label: 'OpenAI', kind: 'subscription' as const },
      ],
    })),
  };
}

async function allowRead(list: ProviderAccountsApi['list'], previous = 0) {
  const allow = await screen.findByRole('button', { name: '允许并读取服务商' });
  expect(list).toHaveBeenCalledTimes(previous);
  await userEvent.click(allow);
}

const HARNESS_WORDS = /AI 引擎|接入 AI|Claude Code|Antigravity|harness/i;

describe('本机模型账号 (M1–M3)', () => {
  it('says there is no local model account yet without claiming anything is usable', async () => {
    renderWithNotifications(<LocalModelAccounts api={api(vi.fn(async () => []))} />);
    expect(await screen.findByText('还没有本机模型账号')).toBeVisible();
    expect(document.body).not.toHaveTextContent(/可用|provider/);
    expect(document.body).not.toHaveTextContent(HARNESS_WORDS);
  });

  it('lists accounts and keys by provider with type and enabled state', async () => {
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api(vi.fn(async () => [both]))} />);
    const head = await screen.findByRole('button', { name: /example/ });
    expect(head).toHaveTextContent('账号登录 1 · Key 1');
    expect(head).toHaveTextContent('已启用');
    await user.click(head);
    const accounts = screen.getByRole('region', { name: '账号登录（1）' });
    expect(within(accounts).getByText('已启用')).toBeVisible();
    const keys = screen.getByRole('region', { name: /API Key/ });
    expect(within(keys).getByText('已停用')).toBeVisible();
    expect(document.body).not.toHaveTextContent(/可用|订阅账号/);
  });

  it('reports an unreachable gateway with 重新检查 and never as an empty list', async () => {
    const user = userEvent.setup();
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'not-dispatched'))
      .mockResolvedValue([]);
    renderWithNotifications(<LocalModelAccounts api={api(list)} />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('模型网关 Magpie 没有响应');
    expect(alert).toHaveTextContent('不代表没有账号');
    expect(screen.queryByText('还没有本机模型账号')).toBeNull();
    await user.click(within(alert).getByRole('button', { name: '重新检查' }));
    expect(await screen.findByText('还没有本机模型账号')).toBeVisible();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it('starts adding from the provider and offers 账号登录 or API Key, never a harness', async () => {
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api(vi.fn(async () => []))} />);
    await screen.findByText('还没有本机模型账号');
    await user.click(screen.getByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    expect(within(dialog).getByRole('region', { name: '账号登录' })).toBeVisible();
    expect(within(dialog).getByRole('region', { name: 'API Key' })).toBeVisible();
    expect(within(dialog).queryByRole('radio')).toBeNull();
    expect(dialog).not.toHaveTextContent(HARNESS_WORDS);
    await waitFor(() => expect(within(dialog).getAllByRole('button', { name: /OpenAI/ }).length).toBeGreaterThan(0));
  });

  it.each([
    ['unregistered', 'Magpie 服务未注册', '重试注册并读取账号'],
    ['stopped', 'Magpie 服务未启动', '重试启动并读取账号'],
  ] as const)('rechecks the %s service only on request and returns to account setup', async (service, title, retry) => {
    const user = userEvent.setup();
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'service-unavailable'))
      .mockResolvedValue([]);
    const inspect = vi.fn(async () => ({
      tool: 'magpie' as const, state: 'installed' as const, service, compatibility: 'unknown' as const,
      version: '0.1.6569', automatic: false, platform: 'Darwin/arm64',
    }));
    const port = { ...api(list), tools: { inspect } };
    renderWithNotifications(<LocalModelAccounts api={port} setup="api-key" />);
    await allowRead(list);
    expect(await screen.findByText(title)).toBeVisible();
    expect(inspect).toHaveBeenCalledWith({ tool: 'magpie' });
    expect(list).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: retry }));
    await allowRead(list, 1);
    expect(await screen.findByRole('dialog', { name: '选择模型服务商' })).toBeVisible();
    expect(screen.queryByText(title)).toBeNull();
    expect(list).toHaveBeenCalledTimes(2);
    expect(inspect).toHaveBeenCalledTimes(3);
    expect(port.importKey).not.toHaveBeenCalled();
  });

  it('distinguishes denied access from a stopped service without assuming which key failed', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'authorization-rejected'));
    renderWithNotifications(<LocalModelAccounts api={api(list)} />);
    expect(await screen.findByText('Magpie 拒绝了访问请求')).toBeVisible();
    expect(screen.getByRole('alert')).not.toHaveTextContent('管理密钥');
    expect(screen.queryByText(/重试注册/)).toBeNull();
  });

  it('says that Magpie gave no usable answer and offers a check, for any gateway-response', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-response'));
    renderWithNotifications(<LocalModelAccounts api={api(list)} />);
    expect(await screen.findByText('没能从 Magpie 读到可用的回答')).toBeVisible();
    expect(screen.getByRole('alert')).toHaveTextContent('请重新检查。如果一直这样，请重启 Magpie，或更新 Magpie 后再试。');
    expect(screen.getByRole('button', { name: '重新检查' })).toBeEnabled();
    expect(screen.queryByText(/没有响应/)).toBeNull();
  });

  it.each([
    ['gateway-timeout', '读取 Magpie 超时'],
    ['service-missing', '找不到 Magpie'],
    ['service-manager-unavailable', '请先打开 Magpie'],
  ])('keeps %s distinct and avoids an unrelated tool probe', async (reason, title) => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', reason));
    const inspect = vi.fn().mockResolvedValue(runningMagpie);
    renderWithNotifications(<LocalModelAccounts api={{ ...api(list), tools: { inspect } }} />);
    expect(await screen.findByText(title)).toBeVisible();
    expect(inspect).toHaveBeenCalledExactlyOnceWith({ tool: 'magpie' });
    expect(screen.queryByText(/重试注册|重试启动/)).toBeNull();
  });

  it.each(['gateway-identity', 'service-unavailable', 'service-missing'])(
    'opens the existing Magpie check from %s without installing or reading accounts again until asked', async reason => {
      const user = userEvent.setup();
      const list = vi.fn<ProviderAccountsApi['list']>()
        .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', reason))
        .mockResolvedValue([both]);
      const inspect = vi.fn().mockResolvedValue({
        tool: 'magpie', state: 'missing', automatic: true, service: 'unknown', compatibility: 'unknown', platform: 'Darwin/arm64',
      });
      const tools = { inspect, install: vi.fn(), operation: vi.fn(), cancel: vi.fn() };
      const port = { ...api(list), tools };
      renderWithNotifications(<LocalModelAccounts api={port} />);
      await allowRead(list);
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent('未安装');
      if (reason === 'gateway-identity') expect(alert).toHaveTextContent('未能核对网关身份');
      expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
      expect(screen.queryByText('还没有本机模型账号')).toBeNull();
      await user.click(screen.getByRole('button', { name: '第三方依赖' }));
      const dialog = await screen.findByRole('dialog', { name: '第三方依赖' });
      const auto = await within(dialog).findByRole('button', { name: '自动安装' });
      expect(inspect.mock.calls.map(([params]) => params.tool)).toEqual(reason === 'service-missing'
        ? ['magpie', 'magpie'] : ['magpie', 'magpie', 'magpie']);
      expect(dialog).not.toHaveTextContent(HARNESS_WORDS);
      await user.click(auto);
      expect(within(dialog).getByRole('button', { name: '确认下载安装' })).toBeVisible();
      await user.keyboard('{Escape}');
      expect(screen.queryByRole('dialog')).toBeNull();
      expect(tools.install).not.toHaveBeenCalled();
      expect(list).toHaveBeenCalledTimes(1);
      expect(port.importKey).not.toHaveBeenCalled();
      await user.click(screen.getByRole('button', { name: '重新检查' }));
      await allowRead(list, 1);
      expect(await screen.findByRole('button', { name: /example/ })).toBeVisible();
      expect(screen.getByRole('button', { name: '添加' })).toBeEnabled();
      expect(screen.queryByRole('button', { name: '第三方依赖' })).toBeNull();
      expect(list).toHaveBeenCalledTimes(2);
    },
  );

  it('does not suggest starting a different gateway when its identity cannot be confirmed', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-identity'));
    const inspect = vi.fn().mockResolvedValue({ tool: 'magpie', state: 'installed', service: 'stopped' });
    renderWithNotifications(<LocalModelAccounts api={{ ...api(list), tools: { inspect } }} />);
    await allowRead(list);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('未能核对网关身份');
    expect(alert).not.toHaveTextContent(/未安装|未注册|未启动|拒绝|重试启动/);
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('retains the identity warning without offering an unavailable tool or an empty account list', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-identity'));
    const { tools, ...noTools } = api(list);
    renderWithNotifications(<LocalModelAccounts api={noTools} />);
    await allowRead(list);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('未能核对网关身份');
    expect(alert).not.toHaveTextContent(/未安装|未注册|未启动|检测失败/);
    expect(screen.queryByRole('button', { name: '第三方依赖' })).toBeNull();
    expect(screen.queryByText('还没有本机模型账号')).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
  });

  it.each(['failed', 'wrong tool'])('treats a %s inspection as unknown and offers a manual check', async state => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-offline'));
    const inspect = vi.fn().mockResolvedValue(state === 'failed'
      ? { tool: 'magpie', state } : { tool: 'codex', state: 'missing' });
    renderWithNotifications(<LocalModelAccounts api={{ ...api(list), tools: { inspect } }} />);
    await allowRead(list);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Magpie 检测失败');
    expect(alert).not.toHaveTextContent(/未安装|未注册|未启动/);
    expect(screen.getByRole('button', { name: '第三方依赖' })).toBeVisible();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
  });

  it('keeps the previous list read-only without guessing the service state when inspection fails', async () => {
    const user = userEvent.setup();
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([both])
      .mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-offline'));
    const inspect = vi.fn().mockResolvedValueOnce(runningMagpie)
      .mockRejectedValue(new Error('private diagnostic'));
    renderWithNotifications(<LocalModelAccounts api={{ ...api(list), tools: { inspect } }} />);
    await screen.findByRole('button', { name: /example/ });
    await user.click(screen.getByRole('button', { name: '刷新' }));
    await allowRead(list, 1);
    expect(await screen.findByRole('alert')).toHaveTextContent('当前显示上次读取结果');
    expect(screen.getByRole('alert')).toHaveTextContent('Magpie 检测失败');
    expect(screen.getByRole('button', { name: /example/ })).toBeVisible();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(inspect).toHaveBeenCalledTimes(3);
    expect(document.body).not.toHaveTextContent(/private diagnostic|未注册|未启动/);
  });

  it('keeps credentials closed until the catalog recovers on a separate retry', async () => {
    const user = userEvent.setup();
    const port = api(vi.fn(async () => []));
    vi.mocked(port.catalog!).mockRejectedValueOnce(new ProviderRequestError(
      'SERVICE_UNAVAILABLE', 'catalog', 'dispatched', 'user.provider.catalog', 'management-unavailable'));
    renderWithNotifications(<LocalModelAccounts api={port} setup="api-key" />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('无法核对 Magpie 管理密钥');
    expect(alert).not.toHaveTextContent('创建');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('还没有本机模型账号')).toBeNull();
    await user.click(within(alert).getByRole('button', { name: '重新检查' }));
    expect(await screen.findByRole('dialog', { name: '选择模型服务商' })).toBeVisible();
    expect(port.importKey).not.toHaveBeenCalled();
  });

  it('checks Codex and Magpie, waits for approval, and resumes API Key entry after registration', async () => {
    const user = userEvent.setup();
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'service-unavailable'))
      .mockResolvedValue([]);
    const inspect = vi.fn<NonNullable<ProviderAccountsApi['tools']>['inspect']>(async ({ tool }) => ({
      tool, state: 'installed', service: tool === 'magpie' ? 'unregistered' : 'on-demand', compatibility: 'unknown',
      version: tool === 'magpie' ? '0.1.6569' : '0.174.0', automatic: false, platform: 'Darwin/arm64',
    }));
    const port = { ...api(list), tools: { inspect } };
    renderWithNotifications(<EngineSetup api={port} initialEngine="codex" fixed />);
    const allow = await screen.findByRole('button', { name: '允许并读取服务商' });
    expect(inspect).toHaveBeenCalledWith({ tool: 'magpie' });
    expect(inspect).toHaveBeenCalledWith({ tool: 'codex' });
    expect(list).not.toHaveBeenCalled();
    await user.click(allow);
    await user.click(await screen.findByRole('button', { name: '重试注册并读取账号' }));
    await allowRead(list, 1);
    const input = await screen.findByLabelText('API Key', { selector: 'input[type="password"]' });
    expect(input).toHaveValue('');
    expect(list).toHaveBeenCalledTimes(2);
    expect(port.importKey).not.toHaveBeenCalled();
  });
});
