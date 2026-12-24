/**
 * #1307 / #2565. Ownership and this device come from the live organisation source's own conversion of `org.network`;
 * no row is given `mine` by hand.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { ChatNewView, ChatView, useChatController, useChatNewController, usePeerApplication } from '../../../src/features/chat';
import type { MessageReadApi } from '../../../src/features/chat-channels';
import { OrgDomainProvider, useOrgDomain } from '../../../src/features/org';
import type { GuiRoute } from '../../../src/state/routes';
import { createOrgLiveSourceForPort } from '../../support/org-backend';

const ORG = 'group-demo';
const HERE = `a.${'h'.repeat(22)}1a2b`;
const THERE = `a.${'t'.repeat(22)}7f3a`;
const id = (letter: string) => `a.${letter.repeat(26)}`;
const uri = (owner: string, device: string, agent: string) => `agent:${owner}:${device}:${agent}`;
const row = (targetUri: string, agentId: string, displayName?: string) => ({
  targetKind: 'agent' as const, targetUri, actor: targetUri, deliverable: true, status: 'online', agentId,
  orgs: [ORG], ...(displayName ? { displayName } : {}),
});

const AWAY = uri('alice', THERE, id('b'));
const LOCAL = uri('alice', HERE, id('c'));
const PEER = uri('bob', THERE, id('d'));
const UNNAMED = uri('alice', THERE, id('e'));
const TARGETS = [row(AWAY, id('b'), '小助手'), row(LOCAL, id('c'), '小助手'), row(PEER, id('d'), '接待'), row(UNNAMED, id('e'))];

const OWN = [{ actor: 'helper', agentId: id('c'), uri: LOCAL, owner: 'alice' }];
const AGENTS = { list: async () => OWN } as unknown as NonNullable<GuiCapabilities['agents']>;

const PEOPLE = async () => [{ owner: 'bob', displayName: '小博', nickname: null }] as never;

function orgSource(self: Record<string, unknown> = { deviceId: HERE, owner: 'user:alice' }) {
  return createOrgLiveSourceForPort({
    async request(method: string) {
      if (method === 'org.list') {
        return { leftOrgs: [], orgs: [{ org: ORG, name: 'demo', spaceId: null, role: 'member', devices: 2, state: 'active', current: true }] };
      }
      if (method === 'targets') return { targets: TARGETS, orgDirectoryStatus: { [ORG]: 'ok' } };
      if (method === 'org.network') {
        return { orgs: [ORG], unavailableOrgs: [], dataProblems: [], self, directory: {
          [ORG]: [HERE, THERE].map(deviceId => ({ deviceId, owner: 'user:alice', updatedAt: '2026-12-24T00:00:00Z' })),
        } };
      }
      if (method === 'hosts') return { hosts: [] };
      return {};
    },
  });
}

const read: MessageReadApi = {
  query: async () => [],
  conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
  history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
};

function capabilities(admission = vi.fn()): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(), messageRead: read, chatTargets: async kind => (kind === 'agent' ? TARGETS : []),
    chatSend: {
      send: async () => ({ status: 'not-started', notice: '' }), recover: async () => ({ status: 'idle' }),
      pendingOperationKey: () => null, abandon: () => undefined, clear: () => undefined,
    } as unknown as GuiCapabilities['chatSend'],
    chatSession: { actor: 'user:alice', generation: 'picker' },
    groupAdmin: { admission } as unknown as GuiCapabilities['groupAdmin'],
  };
}

function Picker({ port, navigate }: { readonly port: GuiCapabilities; readonly navigate: (route: GuiRoute) => void }) {
  return <ChatNewView {...useChatNewController({ capabilities: port, navigate, people: PEOPLE })} />;
}

function Direct({ port, targetUri }: { readonly port: GuiCapabilities; readonly targetUri: string }) {
  const chat = useChatController({ capabilities: port, route: { page: 'chat', targetUri }, navigate: vi.fn() });
  const application = usePeerApplication({ capabilities: port, subject: chat.model.subject, people: PEOPLE });
  return <ChatView {...chat} application={application} />;
}

function OrgRead() {
  return useOrgDomain().snapshot.details[ORG] ? <span>org-read</span> : null;
}

const rowOf = (targetUri: string) => document.querySelector<HTMLElement>(`[data-target-id="${targetUri}"]`)!;

describe('chat-new picker', () => {
  it('starts a conversation on a row and offers no application there', async () => {
    const navigate = vi.fn();
    render(<OrgDomainProvider source={orgSource()}><Picker port={capabilities()} navigate={navigate} /></OrgDomainProvider>);
    expect(await screen.findByText('本机')).toBeVisible();
    expect(screen.queryByRole('button', { name: /申请加入服务群/ })).toBeNull();
    fireEvent.click(within(rowOf(PEER)).getByRole('button', { name: /接待/ }));
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: PEER });
  });

  it('names rows without addresses, tells same names apart and lists this device first', async () => {
    render(<OrgDomainProvider source={orgSource()}><Picker port={capabilities()} navigate={vi.fn()} /></OrgDomainProvider>);
    expect(await screen.findByText('本机')).toBeVisible();
    expect(rowOf(LOCAL)).toHaveTextContent('本机');
    expect(rowOf(AWAY)).toHaveTextContent('其他设备 · 7f3a');
    expect(await screen.findByText('小博 的 Agent')).toBeVisible();
    expect(rowOf(UNNAMED)).toHaveTextContent('未知 Agent');
    expect(screen.getAllByRole('listitem')[0]).toHaveAttribute('data-target-id', LOCAL);
    expect(document.body.textContent).not.toMatch(/agent:|user:/);
  });

  it('claims no device or owner while this account is unread', async () => {
    render(<OrgDomainProvider source={orgSource({})}><Picker port={capabilities()} navigate={vi.fn()} /></OrgDomainProvider>);
    expect(await screen.findAllByRole('listitem')).toHaveLength(TARGETS.length);
    expect(screen.queryByText(/本机|其他设备|的 Agent/)).toBeNull();
    expect(document.body.textContent).not.toContain('agent:');
  });
});

describe('chat-new picker without an organisation', () => {
  it('still tells this device from my other devices and other accounts, from agent.list', async () => {
    const source = createOrgLiveSourceForPort({
      async request(method: string) {
        if (method === 'org.list') return { leftOrgs: [], orgs: [] };
        if (method === 'targets') return { targets: [] };
        return {};
      },
    });
    render(<OrgDomainProvider source={source}><Picker port={{ ...capabilities(), agents: AGENTS }} navigate={vi.fn()} /></OrgDomainProvider>);
    expect(await screen.findByText('本机')).toBeVisible();
    expect(rowOf(LOCAL)).toHaveTextContent('本机');
    expect(rowOf(AWAY)).toHaveTextContent('其他设备 · 7f3a');
    expect(await screen.findByText('小博 的 Agent')).toBeVisible();
    expect(screen.getAllByRole('listitem')[0]).toHaveAttribute('data-target-id', LOCAL);
  });
});

describe('application from a direct conversation', () => {
  it('offers it under 更多 for another member’s Agent and submits once', async () => {
    const send = vi.fn().mockResolvedValue({ ok: true, items: [] });
    render(<OrgDomainProvider source={orgSource()}><Direct port={capabilities(send)} targetUri={PEER} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '更多' }));
    fireEvent.click(screen.getByRole('menuitem', { name: '请它接待我加入服务群' }));
    expect(screen.getByText(/接待 Agent · 接待 · 小博/)).toBeVisible();
    fireEvent.change(screen.getByLabelText('完整群名'), { target: { value: 'support' } });
    fireEvent.change(screen.getByLabelText(/群编号/), { target: { value: `g.${'a'.repeat(26)}` } });
    fireEvent.click(screen.getByText('核对申请'));
    fireEvent.click(screen.getByText('确认并发送申请'));
    expect(await screen.findByText(/已提交.*support/)).toBeVisible();
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith(expect.objectContaining({ action: 'apply', org: ORG, recipient: PEER }));
  });

  it.each([['on this device', LOCAL], ['on another device', AWAY]])('offers nothing for my own Agent %s', async (_where, targetUri) => {
    render(<OrgDomainProvider source={orgSource()}><OrgRead /><Direct port={capabilities()} targetUri={targetUri} /></OrgDomainProvider>);
    expect(await screen.findByRole('heading', { name: '小助手' })).toBeInTheDocument();
    expect(await screen.findByText('org-read')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '更多' })).toBeNull();
  });
});
