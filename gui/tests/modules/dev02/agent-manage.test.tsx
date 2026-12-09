/**
 * Retired input (GUI rework F-d1, 2026-12-08): the Agent 设置 jump callback
 * (onNavigateConnections) left with the connections page, and the shared credential
 * port type is imported from its surviving location in the agents feature until the
 * credential views themselves are retired.
 */
import { createTestAgentsApi } from '../../unified-backend/agents-test-client';

import { render, screen, waitFor, within } from '@testing-library/react';
import { vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import {
  type AgentExtensionSeed,
  type AgentExtensionView,
  getAgentExtension,
} from '../../../src/features/agents/impl/agent-extensions';
import { CredentialsTab } from '../../../src/features/agents/impl/detail/CredentialsTab';
import type { SharedCredentialsApi } from '../../../src/features/agents/impl/detail/credential-api-types';

// Radix Select 在 jsdom 打开弹出层需要这些 API 存在（真实浏览器原生提供）。
beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

function extensionOf(
  extensions: AgentExtensionSeed | undefined,
  agentId: string,
): AgentExtensionView {
  return getAgentExtension(extensions, agentId);
}

describe('Agent 详情的管理面板（默认无数据）', () => {
  it('没有 Auth 清单读取端口时只显示 Key，不留空的 Auth 小节', () => {
    render(
      <CredentialsTab
        active
        actor="agent:alice:node:worker"
        expectedAgent={null}
        providerStatus={{ view: { status: 'ready', rows: [] }, reload: () => {} }}
      />,
    );
    expect(screen.getByRole('heading', { name: 'Key' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Auth' })).toBeNull();
    expect(screen.getByText('无 Key 授权。')).toBeTruthy();
  });
});

describe('agent-extensions 视图模型', () => {
  it('缺省扩展全部落在状态未确认', () => {
    const view = extensionOf(undefined, 'agent-anyone');
    expect(view.runtime).toBe('unknown');
    expect(view.providerGrants).toEqual([]);
    expect(view.capabilityGrants).toEqual([]);
    expect(view.preset).toBe(false);
  });

  it('Squire 按 fixture id 识别为预配置', () => {
    expect(extensionOf(undefined, 'agent-squire').preset).toBe(true);
    expect(extensionOf({}, 'agent-squire').preset).toBe(true);
  });
});

describe('凭据页签不混入能力台账', () => {
  it('不渲染能力授权区，也不出现 agent secret 文案', () => {
    const { container } = render(
      <CredentialsTab
        active
        actor="agent:alice:node:worker"
        expectedAgent={null}
        providerStatus={{ view: { status: 'ready', rows: [] }, reload: () => {} }}
      />,
    );
    expect(container.querySelector('[aria-label="能力授权"]')).toBeNull();
    expect(within(container).queryByText(/agent secret/)).toBeNull();
  });
});

describe('Agent 凭据页签的 Key 切换与原生登录', () => {
  function credentialsApi(): SharedCredentialsApi {
    return {
      listKeys: async () => ([
          {
            keyId: 'anthropic-old:ANTHROPIC_API_KEY',
            provider: 'anthropic',
            label: '旧 Key',
            state: 'active',
            createdAt: 1,
            lastUsedAt: null,
            grants: [],
          },
          {
            keyId: 'anthropic-new:ANTHROPIC_API_KEY',
            provider: 'anthropic',
            label: '新 Key',
            state: 'active',
            createdAt: 2,
            lastUsedAt: null,
            grants: [],
          },
        ]),
          listSecretGrants: async () => [],
      addKey: async () => ({ status: 'failed', message: 'unused' }),
      replaceKey: async () => ({ status: 'failed', message: 'unused' }),
      deleteKey: async () => ({ status: 'failed', message: 'unused' }),
      revokeGrant: async () => ({ status: 'failed', message: 'unused' }),
    };
  }

  it('已有授权时切换 Key 保留 grantId 并递增授权 revision', async () => {
    const calls: { method: string; params: Record<string, unknown> }[] = [];
    const api = createTestAgentsApi({
      async request(method, params) {
        calls.push({ method, params });
        if (method === 'agent.secret.grant') {
          return {
            ok: true,
            grant: { ...params, actor: 'worker' },
          };
        }
        throw new Error(`unexpected method ${method}`);
      },
    });
    const reload = vi.fn();
    const user = userEvent.setup();
    render(
      <CredentialsTab
        active
        actor="agent:alice:node:worker"
        preferredHarness="claude"
        expectedAgent={null}
        providerStatus={{
          view: {
            status: 'ready',
            rows: [{
              grantId: 'anthropic',
              provider: 'anthropic',
              state: 'granted',
              code: null,
              owner: null,
              keyId: 'anthropic-old:ANTHROPIC_API_KEY',
              revision: 4,
              expiresAtMs: null,
              unsealable: false,
            }],
          },
          reload,
        }}
        agentsApi={api}
        credentialsApi={credentialsApi()}
      />,
    );

    expect(await screen.findByText('旧 Key（anthropic）')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '编辑凭据' }));
    await user.click(screen.getByLabelText('Key'));
    await user.click(await screen.findByRole('option', { name: /新 Key/ }));
    await user.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(calls).toEqual([
        {
          method: 'agent.secret.grant',
          params: {
            actor: 'agent:alice:node:worker',
            entryId: 'anthropic-new',
            fieldName: 'ANTHROPIC_API_KEY',
            source: 'user-provider',
            grantId: 'anthropic',
            revision: 5,
            environmentNames: ['ANTHROPIC_API_KEY'],
          },
        },
      ]);
    });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑凭据' })).toBeNull());
    expect(screen.queryByText('凭据已保存。')).toBeNull();
    expect(reload).toHaveBeenCalled();
  });

  it('在编辑凭据里写入原生登录文件，不宣称已登录', async () => {
    const calls: { method: string; params: Record<string, unknown> }[] = [];
    const api = createTestAgentsApi({
      async request(method, params) {
        calls.push({ method, params });
        if (method === 'agent.provider.login') {
          return {
            ok: true,
            actor: 'agent:alice:node:worker',
            provider: 'claude',
            files: [{
              path: '/agent/.credentials.json',
              bytes: 3,
              replaced: false,
              unchanged: false,
            }],
          };
        }
        if (method === 'agent.provider.logout') {
          return {
            ok: true,
            actor: 'agent:alice:node:worker',
            provider: 'claude',
            removed: ['.credentials.json'],
            absent: [],
          };
        }
        throw new Error(`unexpected method ${method}`);
      },
    });
    const user = userEvent.setup();
    render(
      <CredentialsTab
        active
        actor="agent:alice:node:worker"
        preferredHarness="claude"
        expectedAgent={null}
        providerStatus={{ view: { status: 'ready', rows: [] }, reload: () => {} }}
        agentsApi={api}
        nativeLoginFiles={async () => [
          { filename: '.credentials.json', contentBase64: 'YWJj' },
        ]}
      />,
    );

    expect(screen.queryByText('暂无 Auth 状态查询。')).toBeNull();
    await user.click(screen.getByRole('button', { name: '编辑凭据' }));
    await user.click(screen.getByRole('button', { name: '选择登录文件' }));
    await user.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toEqual({
      method: 'agent.provider.login',
      params: {
        actor: 'agent:alice:node:worker',
        provider: 'claude',
        files: [{ filename: '.credentials.json', contentBase64: 'YWJj' }],
      },
    });
  });
});
