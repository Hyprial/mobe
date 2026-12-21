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

function api(list: ProviderAccountsApi['list']): ProviderAccountsApi {
  return {
    tools: { inspect: async ({ tool }) => ({ tool, state: 'installed', service: 'running', version: '0.1.6569',
      automatic: false, compatibility: 'supported', platform: 'Darwin/arm64' }) },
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
});
