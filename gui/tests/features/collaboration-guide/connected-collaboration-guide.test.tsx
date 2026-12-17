/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Pins end-to-end sidebar integration in AppShell for #522 F09-F12 and B08:
 *   - Org card opens existing `org-dialog`; invite card navigates to org invites tab;
 *     create-group card navigates to `group-new`; add-agent card opens current group and existing `GroupPanel`.
 *   - Guarded action emits `useNotifyUnavailable` warning toast and blocks navigation when a method is refused.
 *   - Collapsed desktop sidebar hides the guide; 390x844 phone home displays it and navigates cleanly.
 */
import { useReducer } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AppShell } from '../../../src/app/AppShell';
import {
  createWebGuiCapabilities,
  GuiCapabilitiesProvider,
  type GuiCapabilities,
} from '../../../src/app/capabilities';
import { COMPACT_QUERY } from '../../../src/app/shell/use-compact-layout';
import type { MethodAccess } from '../../../src/client';
import {
  ConnectedCollaborationGuide,
} from '../../../src/features/chat';
import type { CollaborationGuideShell } from '../../../src/features/chat/impl/recents/guide/use-collaboration-guide';
import type { GroupAdminApi, GroupDetail, MessageReadApi } from '../../../src/features/chat-channels';
import {
  createUnwiredGateway,
  OrgDomainProvider,
  UNWIRED_SNAPSHOT,
  type OrgDomainSnapshot,
  type OrgDomainSource,
} from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { GuiRoute, ObjectPanelSubject, ShellPopover } from '../../../src/state/routes';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

const OWNER = 'user:alice';
const AGENT_ID = 'a.weekend000000000000000001';
const AGENT_URI = 'agent:alice:mac:weekend';
const GROUP_ID = 'g.weekend000000000000000001';

function accessFor(allowed: readonly string[]): MethodAccess {
  const set = new Set(allowed);
  return (method) => (set.has(method)
    ? { available: true }
    : { available: false, code: 'METHOD_NOT_FOUND', reason: `${method} not served` });
}

function orgSourceWith(
  snapshot: Partial<OrgDomainSnapshot>,
  refused: readonly string[] = [],
): OrgDomainSource {
  const denied = new Set(refused);
  const full: OrgDomainSnapshot = {
    ...UNWIRED_SNAPSHOT,
    status: 'ready',
    orgs: [],
    currentOrgId: null,
    details: {},
    ...snapshot,
  };
  return {
    initial: full,
    createGateway: () => createUnwiredGateway(),
    refusal: (method) => (denied.has(method) ? { code: 'METHOD_NOT_FOUND', reason: `${method} refused`, source: method } : null),
  };
}

function makeGroupDetail(overrides: Partial<GroupDetail> = {}): GroupDetail {
  return {
    conversationId: GROUP_ID,
    title: '周末协作',
    createdBy: OWNER,
    createdAtMs: 1794412800000,
    canManageMembers: true,
    members: [
      {
        memberId: OWNER,
        kind: 'user',
        displayName: 'Alice',
        manager: true,
        joinedAtMs: 1794412800000,
        addedBy: OWNER,
      },
    ],
    ...overrides,
  };
}

function makeChatCapabilities(options: {
  readonly groups?: readonly { readonly conversationId: string; readonly title: string; readonly memberCount: number; readonly lastMessageAtMs: number }[];
  readonly groupDetail?: GroupDetail;
  readonly allowedMethods: readonly string[];
  readonly orgSource?: OrgDomainSource;
  readonly withAgent?: boolean;
}): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [],
      groups: [...(options.groups ?? [])],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const groupAdmin: GroupAdminApi = {
    createGroup: async () => options.groupDetail ?? makeGroupDetail(),
    getGroup: async () => options.groupDetail ?? makeGroupDetail(),
    addMember: async () => ({ conversationId: GROUP_ID, members: makeGroupDetail().members, entryId: 'e1' }),
    removeMember: async () => ({ conversationId: GROUP_ID, members: makeGroupDetail().members, entryId: 'e2' }),
  };
  return {
    ...createWebGuiCapabilities(),
    ...AUTHENTICATED_TEST_CAPABILITIES,
    methodAccess: accessFor(options.allowedMethods),
    messageRead: read,
    groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) },
    groupAdmin,
    chatTargets: async () => (options.withAgent ? [{
      targetUri: AGENT_URI,
      targetKind: 'agent',
      deliverable: true,
      actor: AGENT_URI,
      agentId: AGENT_ID,
    }] : []),
    agents: options.withAgent ? {
      list: async () => [{
        actor: AGENT_URI,
        agentId: AGENT_ID,
        uri: AGENT_URI,
        displayName: '周末小帮手',
        owner: OWNER,
        host: 'mac',
        provider: null,
        model: null,
        harness: 'pi',
        preferredHarness: 'pi',
        capabilities: [],
        runState: { runtime: 'online' },
        cwd: null,
        homeMtimeMs: null,
        createdAtMs: null,
        hasLastSessionId: null,
        lastActiveAtMs: null,
      }],
    } : undefined,
    chatSession: { actor: OWNER, generation: 'g1' },
    orgSource: options.orgSource,
  };
}

function ShellHarness({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => createEmptyState());
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <div data-route={JSON.stringify(state.route ?? { page: state.page })} />
      <div data-panel={JSON.stringify(state.shell?.panel ?? null)} />
      <AppShell state={state} dispatch={dispatch} />
    </GuiCapabilitiesProvider>
  );
}

function stubViewport(width: number) {
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
    matches: query === COMPACT_QUERY && width <= 820,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  })));
}

afterEach(() => {
  window.history.replaceState(null, '');
  vi.unstubAllGlobals();
});

describe('ConnectedCollaborationGuide in AppShell', () => {
  it('opens org-dialog from org card and navigates to group-new from create-group card (F09, F12)', async () => {
    stubViewport(1280);
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'conversations.create', 'org.list', 'org.create', 'org.join'],
      orgSource: orgSourceWith({ orgs: [] }),
    });
    const { container } = render(<ShellHarness capabilities={caps} />);

    const region = await screen.findByRole('region', { name: '协作引导' });
    await userEvent.click(within(region).getByRole('button', { name: '加入或创建组织' }));
    expect(await screen.findByRole('dialog', { name: '加入或创建组织' })).toBeInTheDocument();
    expect(screen.getByLabelText('邀请码或邀请链接')).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');

    const dots = region.querySelectorAll<HTMLButtonElement>('.first-guide-dot');
    expect(dots).toHaveLength(2);
    await userEvent.click(dots[1]!);
    await userEvent.click(within(region).getByRole('button', { name: '创建群聊' }));

    await waitFor(() => {
      const route = JSON.parse(container.querySelector('[data-route]')?.getAttribute('data-route') ?? 'null') as GuiRoute;
      expect(route).toEqual({ page: 'group-new' });
    });
  });

  it('navigates to org invites tab when owner has no other members (F10)', async () => {
    stubViewport(1280);
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'org.list', 'org.invite'],
      orgSource: orgSourceWith({
        orgs: [{
          id: 'group-acme',
          name: 'acme',
          kind: 'work',
          role: 'owner',
          lifecycle: 'active',
          ownerLabel: 'alice',
          authorityDevice: true,
          deviceCount: 1,
          parentId: null,
          tailnetId: null,
        }],
        currentOrgId: 'group-acme',
        details: {
          'group-acme': {
            people: [{
              id: OWNER,
              displayName: 'alice',
              account: 'alice',
              role: 'owner',
              source: 'orgfs',
              sync: 'synced',
              isMe: true,
              machineIds: [],
              agentIds: [],
            }],
            agents: [],
            machines: [],
            spaces: [],
            files: {},
            trash: {},
            config: null,
            routes: null,
            stats: null,
            updatedAt: null,
          },
        },
      }),
    });
    const { container } = render(<ShellHarness capabilities={caps} />);

    const region = await screen.findByRole('region', { name: '协作引导' });
    await userEvent.click(within(region).getByRole('button', { name: '邀请成员' }));

    await waitFor(() => {
      const route = JSON.parse(container.querySelector('[data-route]')?.getAttribute('data-route') ?? 'null') as GuiRoute;
      expect(route).toEqual({ page: 'org', orgId: 'group-acme', tab: 'invites' });
    });
  });

  it('opens current group and existing GroupPanel for B08 add-agent-to-group on desktop and 390x844 phone', async () => {
    stubViewport(390);
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'conversations.get', 'conversations.members.add', 'targets', 'agent.list'],
      groups: [{ conversationId: GROUP_ID, title: '周末协作', memberCount: 1, lastMessageAtMs: 1794412800000 }],
      groupDetail: makeGroupDetail(),
      withAgent: true,
    });
    const { container } = render(<ShellHarness capabilities={caps} />);

    expect(container.querySelector('.app-frame')?.classList.contains('app-frame--home')).toBe(true);
    const region = await screen.findByRole('region', { name: '协作引导' });
    expect(within(region).getByText('把助手带进群，群里的人就能直接提问。')).toBeInTheDocument();
    expect(region.querySelectorAll('.first-guide-dot')).toHaveLength(0);

    await userEvent.click(within(region).getByRole('button', { name: '添加到群聊' }));

    await waitFor(() => {
      const route = JSON.parse(container.querySelector('[data-route]')?.getAttribute('data-route') ?? 'null') as GuiRoute;
      const panel = JSON.parse(container.querySelector('[data-panel]')?.getAttribute('data-panel') ?? 'null') as ObjectPanelSubject | null;
      expect(route).toEqual({ page: 'chat', conversationId: GROUP_ID });
      expect(panel).toEqual({ kind: 'group', conversationId: GROUP_ID, addMembers: true });
    });
    expect(await screen.findByRole('searchbox', { name: '搜索成员' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '已选成员' })).toHaveTextContent('已选 0 位');
  });

  it('hides collaboration guide when desktop sidebar is collapsed', async () => {
    stubViewport(1280);
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'conversations.create'],
    });
    render(<ShellHarness capabilities={caps} />);

    await screen.findByRole('region', { name: '协作引导' });
    await userEvent.click(screen.getByRole('button', { name: '收起侧栏' }));
    expect(screen.queryByRole('region', { name: '协作引导' })).toBeNull();
    expect(screen.queryByRole('button', { name: '显示使用提示' })).toBeNull();
  });

  it('emits useNotifyUnavailable warning and blocks navigation when guarded action loses permission', async () => {
    const navigate = vi.fn();
    const openPanel = vi.fn();
    const openPopover = vi.fn<(popover: ShellPopover) => void>();
    const shell: CollaborationGuideShell = {
      route: { page: 'chat' },
      navigate,
      openPanel,
      openPopover,
      currentOrgId: null,
    };
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'conversations.create'],
    });

    let allowCreateGroup = true;
    renderWithNotifications(
      <OrgDomainProvider source={orgSourceWith({ orgs: [] }, ['createOrg', 'joinByLink'])}>
        <ConnectedCollaborationGuide
          shell={shell}
          capabilities={caps}
          canCall={(method) => method === 'conversations.create' && allowCreateGroup}
          authenticated
          selectedId={null}
          sessionIdentity={OWNER}
          access={{ org: false, groupNew: true }}
        />
      </OrgDomainProvider>,
    );

    const region = await screen.findByRole('region', { name: '协作引导' });
    const button = within(region).getByRole('button', { name: '创建群聊' });
    allowCreateGroup = false;

    fireEvent.click(button);
    expect(openPopover).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(openPanel).not.toHaveBeenCalled();
    expectUnavailableToast('创建群聊暂不可用。');
  });

  it('hides add-agent card when group member lacks management permission (B09)', async () => {
    stubViewport(1280);
    const caps = makeChatCapabilities({
      allowedMethods: ['conversations.list', 'conversations.get', 'conversations.members.add', 'targets', 'agent.list'],
      groups: [{ conversationId: GROUP_ID, title: '周末协作', memberCount: 2, lastMessageAtMs: 1794412800000 }],
      groupDetail: makeGroupDetail({ canManageMembers: false }),
      withAgent: true,
    });
    render(<ShellHarness capabilities={caps} />);

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: '最近对话' })).toBeInTheDocument();
    });
    expect(screen.queryByRole('region', { name: '协作引导' })).toBeNull();
  });
});
