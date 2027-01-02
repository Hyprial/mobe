/**
 * Decision record (DEV-UI-04 group pickers, 2026-12-12):
 * - Behavior tests covering #522 F12, B07, B08, B09 and #455 J01, J03 across GroupNewView and GroupPanel:
 *   search filtering with surviving selected summary/count, explicit confirm/cancel, organization setup
 *   round-trip with scoped session draft and candidate revalidation, subject isolation, no replay on unknown,
 *   factual owner/device/addedBy attribution, ordinary member application vs manager review,
 *   cross-owner refusal while preserving same-owner flows, and missing title/avatar edit notifications.
 * - jsdom evidence with hand-written ports and real NotificationsProvider/ToastHost only.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError, TransportError } from '../../../src/client';
import { GroupAdminController, type GroupAdminApi, type GroupDetail } from '../../../src/features/chat-channels';
import { OrgDomainProvider, createUnwiredGateway, type OrgDomainSource } from '../../../src/features/org';
import { GROUP_ID, GroupNewHarness, GroupPanelHarness, STATIC_PEOPLE, choosePerson, searchMember, submitGroup } from './group-harness';
import { overlapFirstAdd, overlaps } from './group-add-overlap';
import { newOrgDetail } from '../../support/org-fixture-data';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';
import {
  ALICE, ASSISTANT_ID, ASSISTANT_URI, RESEARCH_ID, RESEARCH_URI, ZHOU,
  makeGroupDetail, makeMember, makeNewCapabilities, makeOrgSource,
} from './group-picker-fixtures';

const DIAGNOSTICS = {
  method: 'conversations.create', requestId: 'req-journey-1', status: 400, dispatch: 'dispatched' as const,
  catalogDigest: 'd1', attempts: 1, startedAt: 1, durationMs: 4,
};

afterEach(() => {
  window.history.replaceState(null, '');
});

describe('DEV-UI-04 new group picker journey (#522 F12, B07, B09; #455 J01)', () => {
  it('supports search with surviving selected names/count, factual owner/device attribution, and explicit confirm', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members }) => makeGroupDetail({ title, members: members.map((id) => makeMember(id, id.startsWith('user:') ? 'user' : 'agent', id)) }));
    const navigate = vi.fn();
    renderWithNotifications(<GroupNewHarness capabilities={makeNewCapabilities({ createGroup })} navigate={navigate} />);

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    const selectedRegion = screen.getByLabelText('已选成员');
    expect(within(selectedRegion).getByText('已选 0 位')).toBeInTheDocument();
    expect(screen.getAllByText(/Alice 的 Agent · 设备 mac-mini/).length).toBeGreaterThanOrEqual(2);

    const search = screen.getByRole('searchbox', { name: '成员' });
    expect(search.closest('.ui-field')).not.toBeNull();
    fireEvent.change(search, { target: { value: 'Research' } });
    expect(screen.queryByRole('switch', { name: '周末小帮手 · Agent' })).toBeNull();
    fireEvent.click(screen.getByRole('switch', { name: 'Research · Agent' }));
    expect(within(selectedRegion).getByText('已选 1 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('Research')).toBeInTheDocument();

    fireEvent.change(search, { target: { value: '周末小帮手' } });
    expect(screen.queryByRole('switch', { name: 'Research · Agent' })).toBeNull();
    expect(within(selectedRegion).getByText('已选 1 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('Research')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('周末小帮手')).toBeInTheDocument();

    fireEvent.change(search, { target: { value: '不存在的关键词' } });
    expect(screen.getByText('没有匹配的成员')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清空搜索' }));
    expect(screen.getByRole('switch', { name: 'Research · Agent' })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('switch', { name: '周末小帮手 · Agent' })).toHaveAttribute('aria-checked', 'true');

    expect(createGroup).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '周末协作' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID }));
    expect(createGroup).toHaveBeenCalledWith(expect.objectContaining({
      title: '周末协作',
      members: [RESEARCH_ID, ASSISTANT_ID],
    }));
  });

  it('persists owner-scoped draft in merged history.state without URL rewrite or web storage, revalidates candidates, and clears on cancel or success', async () => {
    const navigate = vi.fn();
    const backToChat = vi.fn();
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title }) => makeGroupDetail({ title }));
    const initialUrl = window.location.href;
    const onCreateOrg = vi.fn();
    window.history.replaceState({ existingRouteKey: 'keep-me' }, '');

    const first = renderWithNotifications(
      <OrgDomainProvider source={makeOrgSource([])}>
        <GroupNewHarness
          capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', includeRemoved: true, createGroup })}
          navigate={navigate}
          onCreateOrg={onCreateOrg}
          backToChat={backToChat}
        />
      </OrgDomainProvider>,
    );

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '组织前草稿' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('switch', { name: '待删助手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '先创建组织' }));
    expect(onCreateOrg).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();
    expect(window.location.href).toBe(initialUrl);
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    first.unmount();

    const otherSubject = renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ZHOU, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    otherSubject.unmount();

    const changed = vi.fn();
    const restored = renderWithNotifications(
      <OrgDomainProvider source={makeOrgSource([{ id: 'org-acme', name: 'Acme' }])}>
        <GroupNewHarness
          capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', includeRemoved: false, createGroup })}
          toast={changed}
          navigate={navigate}
          backToChat={backToChat}
        />
      </OrgDomainProvider>,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('组织前草稿');
    await waitFor(() => expect(within(screen.getByLabelText('已选成员')).getByText('已选 1 位')).toBeInTheDocument());
    expect(screen.getByRole('switch', { name: '周末小帮手 · Agent' })).toHaveAttribute('aria-checked', 'true');
    expect(within(screen.getByLabelText('已选成员')).queryByText('待删助手')).toBeNull();
    expect(changed).toHaveBeenCalledWith({ tone: 'warning', text: '草稿中有 1 位成员已无法加入，请重新核对已选成员。' });
    expect(createGroup).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(backToChat).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    restored.unmount();

    const afterCancel = renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '成功清草稿' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(createGroup).toHaveBeenCalledTimes(1));
    afterCancel.unmount();

    renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('preserves unsubmitted draft across browser refresh via history.state without touching web storage', async () => {
    const first = renderWithNotifications(
      <GroupNewHarness capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-refresh' })} />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '刷新保留群' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    window.dispatchEvent(new Event('beforeunload'));
    first.unmount();

    renderWithNotifications(
      <GroupNewHarness capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-refresh' })} />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('刷新保留群');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 1 位')).toBeInTheDocument();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('does not replay creation or overwrite unsettled title when remounting in unknown state', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async () => {
      throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', { ...DIAGNOSTICS, dispatch: 'unknown' });
    });
    const caps = makeNewCapabilities({ actor: ALICE, generation: 'g-unk', createGroup });
    const first = renderWithNotifications(<GroupNewHarness capabilities={caps} />);

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '未知群' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    expect(await screen.findByText(/建群结果未知/)).toBeInTheDocument();
    expect(createGroup).toHaveBeenCalledTimes(1);
    first.unmount();

    renderWithNotifications(<GroupNewHarness capabilities={caps} />);
    expect(await screen.findByText(/建群结果未知/)).toBeInTheDocument();
    expect(screen.getByLabelText('群聊名称')).toHaveValue('未知群');
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();
    expect(createGroup).toHaveBeenCalledTimes(1);
  });

  it('surfaces cross-owner refusal on group create while preserving the same-owner path', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members }) => {
      if (members.includes(RESEARCH_ID)) {
        throw new DomainError('UNSUPPORTED_TARGET', 'cross owner', null, DIAGNOSTICS);
      }
      return makeGroupDetail({ title });
    });
    const toast = vi.fn();
    const navigate = vi.fn();
    renderWithNotifications(<GroupNewHarness capabilities={makeNewCapabilities({ createGroup })} navigate={navigate} toast={toast} />);

    await screen.findByRole('switch', { name: 'Research · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '评审群' } });
    fireEvent.click(screen.getByRole('switch', { name: 'Research · Agent' }));
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    expect(await screen.findByText(/无法核实此成员在当前群和组织中的身份/)).toBeInTheDocument();
    expect(toast).toHaveBeenCalledWith({ tone: 'error', text: '创建群聊暂不可用。' });
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '移除 Research' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID }));
    expect(createGroup).toHaveBeenLastCalledWith(expect.objectContaining({ members: [ASSISTANT_ID] }));
  });
});

describe('DEV-UI-04 group panel attribution, search, role actions and missing edits (#522 B08, B09; #455 J01, J03)', () => {
  it('shows factual owner, device and addedBy attribution, supports add-members search/cancel, and handles cross-owner refusal while preserving same-owner add', async () => {
    let members = [
      makeMember(ALICE, 'user', 'Alice', { manager: true, addedBy: ALICE }),
      makeMember(RESEARCH_ID, 'agent', 'Research', { addedBy: ALICE, address: RESEARCH_URI }),
    ];
    const orgId = 'org-acme';
    const scopedZhou = `org/${orgId}/${ZHOU}`;
    const addMember = vi.fn<GroupAdminApi['addMember']>(async ({ conversationId, member: targetId }) => {
      if (targetId === scopedZhou) {
        throw new DomainError('UNSUPPORTED_TARGET', 'cross owner', null, { ...DIAGNOSTICS, method: 'conversations.members.add' });
      }
      members = [...members, makeMember(targetId, 'agent', '周末小帮手', { addedBy: ALICE, address: ASSISTANT_URI })];
      return { conversationId, members, entryId: 'e-1' };
    });
    const caps: GuiCapabilities = {
      ...makeNewCapabilities(),
      groupAdmin: {
        createGroup: async () => makeGroupDetail({ members }),
        getGroup: async () => makeGroupDetail({ members, canManageMembers: true }),
        addMember,
        removeMember: async () => ({ conversationId: GROUP_ID, members, entryId: null }),
      },
    };
    const base = makeOrgSource([{ id: orgId, name: 'Acme' }]);
    const load = vi.fn();
    const source: OrgDomainSource = {
      initial: { ...base.initial, currentOrgId: orgId },
      createGateway: store => ({
        ...createUnwiredGateway(),
        async loadOrgDetail(id) {
          load(id);
          const detail = newOrgDetail();
          const common = { source: 'orgfs' as const, sync: 'synced' as const, machineIds: [], agentIds: [] };
          store.update(previous => ({
            ...previous,
            details: {
              [id]: {
                ...detail,
                people: [
                  { ...common, id: ALICE, account: 'alice', displayName: 'Alice', isMe: true,
                    role: 'owner', chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' },
                  { ...common, id: ZHOU, account: 'zhou', displayName: '小周', isMe: false,
                    role: 'member', chatTargetId: 'user:u.ou_bbbbbbbbbbbbbbbb' },
                ],
              },
            },
          }));
          return { kind: 'ok', value: undefined };
        },
      }),
    };
    renderWithNotifications(
      <OrgDomainProvider source={source}>
        <GroupPanelHarness capabilities={caps} ports={{ people: STATIC_PEOPLE }} />
      </OrgDomainProvider>,
    );

    expect(await screen.findByText('2 位成员')).toBeInTheDocument();
    const memberList = screen.getByRole('list', { name: '群聊成员' });
    expect(within(memberList).getByText(/Alice 的 Agent · 设备 mac-mini · 由你添加/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    await screen.findByRole('checkbox', { name: '周末小帮手' });
    expect(screen.queryByRole('checkbox', { name: 'Research' })).toBeNull();

    const search = screen.getByRole('searchbox', { name: '搜索成员' });
    expect(search.closest('.ui-field')).not.toBeNull();
    const selectedRegion = screen.getByLabelText('已选成员');
    fireEvent.change(search, { target: { value: '小周' } });
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '小周' })).toBeEnabled());
    fireEvent.click(screen.getByRole('checkbox', { name: '小周' }));
    fireEvent.change(search, { target: { value: '周末小帮手' } });
    fireEvent.click(screen.getByRole('checkbox', { name: '周末小帮手' }));
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('小周')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('周末小帮手')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(addMember).not.toHaveBeenCalled();
    expect(screen.getByRole('list', { name: '群聊成员' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '小周' })).toBeEnabled());
    expect(load.mock.calls).toEqual([[orgId], [orgId]]);
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: '小周' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '周末小帮手' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

    expect(await screen.findByText(/无法核实此成员在当前群和组织中的身份/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '放弃' }));

    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
    expect(addMember).toHaveBeenLastCalledWith(expect.objectContaining({ member: ASSISTANT_ID }));
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual([scopedZhou, ASSISTANT_ID]);
  });

  it('keeps applications private even when an ordinary member has the admission port', async () => {
    const addMember = vi.fn<GroupAdminApi['addMember']>();
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>();
    const memberCaps: GuiCapabilities = {
      ...makeNewCapabilities({ actor: ZHOU }),
      groupAdmin: {
        createGroup: async () => makeGroupDetail(),
        getGroup: async () => makeGroupDetail({ self: ZHOU, canManageMembers: false }),
        addMember,
        admission,
        removeMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
      },
    };
    renderWithNotifications(<GroupPanelHarness capabilities={memberCaps} ports={{ people: STATIC_PEOPLE }} />);
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
    expect(within(screen.getByRole('list', { name: '群聊成员' })).getAllByText(/由 Alice 添加/).length).toBe(2);
    expect(screen.queryByRole('button', { name: '管理成员' })).toBeNull();
    expect(screen.queryByText(/入群申请/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '申请带入 Agent' }));
    expectUnavailableToast('申请带入 Agent暂不可用。');
    expect(addMember).not.toHaveBeenCalled();
    expect(admission).not.toHaveBeenCalled();
  });

  it.each(['missing port', 'denied method'])('explains how to review before interaction with a %s', async reason => {
    const addMember = vi.fn<GroupAdminApi['addMember']>();
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>();
    const caps = makeNewCapabilities({ addMember, admission: reason === 'missing port' ? undefined : admission });
    renderWithNotifications(<GroupPanelHarness capabilities={caps}
      canCall={method => reason !== 'denied method' || method !== 'conversations.admission'} />);
    expect(await screen.findByRole('button', { name: '管理成员' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '申请带入 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '审批入群申请' })).toBeNull();
    expect(screen.getByText(/当前会话无法审批入群申请/)).toHaveTextContent(
      /群创建者以管理员身份.*支持审批的客户端.*本群成员面板.*「审批入群申请」/,
    );
    expect(screen.queryByText('暂时没有入群申请')).toBeNull();
    expect(admission).not.toHaveBeenCalled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('shows the applicant, target group and one-time approval only after a manager requests the list', async () => {
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>().mockResolvedValue({
      ok: true,
      items: [{
        request: 'a'.repeat(32), applicant: 'user:lin', recipient: RESEARCH_URI,
        title: '周末协作', state: 'pending', expiresAt: 0,
      }],
    });
    renderWithNotifications(<GroupPanelHarness capabilities={makeNewCapabilities({ admission })} />);
    const review = await screen.findByRole('button', { name: '审批入群申请' });
    expect(admission).not.toHaveBeenCalled();
    expect(screen.queryByText(/无法审批入群申请/)).toBeNull();
    fireEvent.click(review);
    expect(await screen.findByText('lin 申请加入「周末协作」')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '预批一次（60 秒）' })).toBeEnabled();
    expect(admission).toHaveBeenCalledExactlyOnceWith({ action: 'list', conversationId: GROUP_ID });
  });

  it.each(['consumed', 'expired', 'revoked'] as const)('observes %s without repeating a grant or adding a member', async state => {
    const row = { request: 'a'.repeat(32), applicant: 'user:lin', recipient: RESEARCH_URI,
      title: '周末协作', expiresAt: Date.now() + 60_000 };
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>()
      .mockResolvedValueOnce({ ok: true, items: [{ ...row, state: 'pending' }] })
      .mockResolvedValueOnce({ ok: true, items: [] })
      .mockResolvedValueOnce({ ok: true, items: [{ ...row, state: 'approved' }] })
      .mockResolvedValue({ ok: true, items: [{ ...row, state }] });
    const caps = makeNewCapabilities({ admission });
    const getGroup = vi.spyOn(caps.groupAdmin!, 'getGroup')
      .mockResolvedValueOnce(makeGroupDetail())
      .mockResolvedValue(makeGroupDetail({ members: [...makeGroupDetail().members, makeMember('user:lin', 'user', '小林')] }));
    renderWithNotifications(<GroupPanelHarness capabilities={caps} />);
    fireEvent.click(await screen.findByRole('button', { name: '审批入群申请' }));
    const approve = await screen.findByRole('button', { name: '预批一次（60 秒）' });
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.click(approve); });
      expect(screen.getByText(/已预批/)).toHaveTextContent(/等待.*接待/);
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
      if (state === 'consumed') {
        expect(screen.getByText('已入群')).toBeVisible();
        expect(within(screen.getByRole('list', { name: '群聊成员' })).getByText('小林')).toBeVisible();
      } else if (state === 'expired') expect(screen.getByText(/60 秒内未完成/)).toHaveTextContent(/重新申请/);
      else expect(screen.getByText('已撤销')).toBeVisible();
      expect(getGroup).toHaveBeenCalledTimes(state === 'consumed' ? 2 : 1);
      await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
      expect(admission.mock.calls.map(([p]) => p.action)).toEqual(['list', 'approve', 'list', 'list']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('distinguishes a failed read from an empty list and lets the manager retry', async () => {
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ ok: true, items: [] });
    renderWithNotifications(<GroupPanelHarness capabilities={makeNewCapabilities({ admission })} />);
    fireEvent.click(await screen.findByRole('button', { name: '审批入群申请' }));
    expect(await screen.findByText(/暂时无法确认审批状态/)).toBeInTheDocument();
    expect(screen.queryByText('暂时没有入群申请')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '刷新申请' }));
    expect(await screen.findByText('暂时没有入群申请')).toBeInTheDocument();
    expect(screen.queryByText(/暂时无法确认审批状态/)).toBeNull();
    expect(admission).toHaveBeenCalledTimes(2);
    expect(admission).toHaveBeenLastCalledWith({ action: 'list', conversationId: GROUP_ID });
  });

  it('reports unavailable warning on missing group title and avatar edits without mutating title or navigating', async () => {
    const navigate = vi.fn();
    const caps: GuiCapabilities = {
      ...makeNewCapabilities(),
      groupAdmin: {
        createGroup: async () => makeGroupDetail(),
        getGroup: async () => makeGroupDetail({ title: '原群名' }),
        addMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
        removeMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
      },
    };
    renderWithNotifications(
      <GroupPanelHarness capabilities={caps} ports={{}} canChangeAvatar={false} navigate={navigate} />,
    );

    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    fireEvent.click(screen.getByRole('button', { name: '更换头像' }));
    expectUnavailableToast('更换群头像暂不可用。');
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '伪改名' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expectUnavailableToast('修改群聊名称暂不可用。');

    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(screen.getByRole('heading', { name: '原群名' })).toBeInTheDocument();
  });
});

const ORG = '设计/甲';
const OTHER_ORG = '协作乙';
const LIN = 'user:lin';
const ZHOU_REF = `org/${encodeURIComponent(ORG)}/${ZHOU}`;
const LIN_REF = `org/${encodeURIComponent(ORG)}/${LIN}`;

function ownerWorkspace(options: { authority?: boolean; verified?: boolean; refuse?: string; changed?: () => boolean } = {}) {
  const base = makeOrgSource([{ id: OTHER_ORG, name: '乙' }, { id: ORG, name: '甲' }]);
  const refresh = vi.fn(async (): Promise<'valid' | 'transferred' | 'failed' | 'stale' | 'stale-detail'> => 'valid');
  let superseded = false;
  let reload!: () => Promise<unknown>;
  let authorize!: (authorityDevice: boolean) => void;
  const load = vi.fn();
  const source: OrgDomainSource = {
    initial: {
      ...base.initial,
      currentOrgId: OTHER_ORG,
      orgs: base.initial.orgs?.map(org => ({ ...org, authorityDevice: options.authority ?? true })) ?? [],
    },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async refresh(id, check) {
        if (id !== ORG) throw new Error('unexpected organization');
        store.update(state => ({ ...state, status: 'loading' }));
        const result = await refresh();
        if (result === 'failed') return { kind: 'failed', message: 'unavailable' };
        if (result === 'stale') store.update(state => ({ ...state, status: 'ready' }));
        else {
          store.update(state => ({
            ...state, status: 'ready',
            orgs: state.orgs?.map(row => row.id === id ? { ...row, authorityDevice: result !== 'transferred' } : row) ?? [],
          }));
        }
        if (result === 'stale-detail') return { kind: 'ok', value: undefined };
        const read = await this.loadOrgDetail(id);
        if (superseded && check && 'requireApplied' in check) return { kind: 'skipped', message: '' };
        return read;
      },
      async loadOrgDetail(id, check) {
        load(id);
        reload = () => this.loadOrgDetail(id);
        authorize = authorityDevice => store.update(state => ({
          ...state, orgs: state.orgs?.map(row => ({ ...row, authorityDevice })) ?? [],
        }));
        const common = { source: 'orgfs' as const, sync: 'synced' as const, machineIds: [], agentIds: [] };
        store.update(state => ({
          ...state,
          details: { ...state.details, [id]: {
            ...newOrgDetail(),
            people: [
              { ...common, id: ALICE, account: 'alice', displayName: 'Alice', isMe: true,
                role: 'owner', chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' },
              { ...common, id: ZHOU, account: 'zhou', displayName: '小周', isMe: false, role: 'member',
                ...(options.verified === false ? {} : { chatTargetId: options.changed?.()
                  ? 'user:u.ou_dddddddddddddddd' : 'user:u.ou_bbbbbbbbbbbbbbbb' }) },
              { ...common, id: LIN, account: 'lin', displayName: '小林', isMe: false,
                role: 'member', chatTargetId: 'user:u.ou_cccccccccccccccc' },
            ],
          } },
        }));
        if (superseded) {
          authorize(true);
          if (check && 'requireApplied' in check) return { kind: 'skipped', message: '' };
        }
        return { kind: 'ok', value: undefined };
      },
    }),
  };
  const navigate = vi.fn();
  const notify = vi.fn();
  const creator = makeMember(ALICE, 'user', 'Alice', { manager: true });
  let members = [creator];
  const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members: local }) => {
    members = [creator, ...local.map(id => makeMember(id, 'agent', 'Research'))];
    return makeGroupDetail({ title, members });
  });
  const getGroup = vi.fn<GroupAdminApi['getGroup']>(async () => makeGroupDetail({ members }));
  const addMember = vi.fn<GroupAdminApi['addMember']>(async ({ conversationId, member }) => {
    if (member === options.refuse) {
      throw new DomainError('UNSUPPORTED_TARGET', 'refused', null, { ...DIAGNOSTICS, method: 'conversations.members.add' });
    }
    const id = member.split('/').at(-1)!;
    members = [...members, makeMember(id, 'user', id === ZHOU ? '小周' : '小林')];
    return { conversationId, members, entryId: `e-${members.length}` };
  });
  const caps = makeNewCapabilities({ createGroup, addMember });
  const conversations = vi.spyOn(caps.messageRead!, 'conversations');
  const capabilities: GuiCapabilities = { ...caps, groupAdmin: { ...caps.groupAdmin!, getGroup } };
  const people = async () => {
    const rows = await STATIC_PEOPLE();
    return [...rows, { ...rows[1], owner: 'lin', userKey: 'u-lin', displayName: '小林' }];
  };
  const noPeople = async () => [];
  const form = (currentOrgId = ORG, empty = false) => (
    <OrgDomainProvider source={source}>
      <GroupNewHarness capabilities={capabilities} navigate={navigate} toast={notify}
        currentOrgId={currentOrgId} people={empty ? noPeople : people} />
    </OrgDomainProvider>
  );
  const panel = (
    <OrgDomainProvider source={source}><GroupPanelHarness capabilities={capabilities} /></OrgDomainProvider>
  );
  return { refresh, load, reload: () => reload(), form, panel, createGroup, getGroup, addMember, conversations, navigate, notify,
    supersede: () => { superseded = true; }, authorize: (allowed: boolean) => authorize(allowed) };
}

describe('G01 organization owner creates a shared group', () => {
  it('reads the viewed roster without a conversation directory, retains choices and adds only the final person', async () => {
    const work = ownerWorkspace();
    renderWithNotifications(work.form(ORG, true));
    await screen.findByRole('searchbox');
    searchMember('@zhou');
    await choosePerson(/小周/);
    searchMember('lin');
    await choosePerson(/小林/);
    const selected = within(screen.getByLabelText('已选成员'));
    expect(selected.getByText('已选 2 位')).toBeVisible();
    fireEvent.click(selected.getByRole('button', { name: /移除 小林/ }));
    expect(selected.getByText('已选 1 位')).toBeVisible();
    expect(work.load).toHaveBeenCalledWith(ORG);
    expect(work.createGroup).not.toHaveBeenCalled();
    submitGroup();
    await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: ORG }));
    expect(work.createGroup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ members: [], title: '周末协作' }));
    expect(work.addMember).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ conversationId: GROUP_ID, member: ZHOU_REF }));
    expect(work.getGroup).toHaveBeenCalledWith(GROUP_ID);
    expect(work.getGroup.mock.invocationCallOrder.at(-1)).toBeGreaterThan(work.addMember.mock.invocationCallOrder[0]);
  });

  it.each(['never delivered', 'committed but reply lost'])('checks creation without writes and requires explicit confirmation (%s)', async mode => {
    const work = ownerWorkspace();
    const roots = new Set<string>();
    work.conversations.mockResolvedValue({
      entries: [], recordAvailable: true, nextCursor: null,
      groups: [{
        conversationId: mode === 'never delivered' ? 'g.unrelatedaaaaaaaaaaaaaaaaa' : GROUP_ID,
        title: '周末协作', memberCount: 2, lastMessageAtMs: 1,
      }],
    });
    const accept = work.createGroup.getMockImplementation()!;
    let first = true;
    work.createGroup.mockImplementation(async request => {
      if (!first || mode === 'committed but reply lost') roots.add(request.idempotencyKey);
      if (first) {
        first = false;
        throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost', { ...DIAGNOSTICS, dispatch: 'unknown' });
      }
      return accept(request);
    });
    renderWithNotifications(work.form());
    await choosePerson(/小林/);
    await choosePerson(/小周/);
    fireEvent.click(await screen.findByRole('switch', { name: 'Research · Agent' }));
    submitGroup();
    const check = await screen.findByRole('button', { name: '核实结果' });
    const reads = work.conversations.mock.calls.length;
    await act(async () => { fireEvent.click(check); });
    await waitFor(() => expect(work.conversations.mock.calls.length).toBeGreaterThan(reads));
    expect(await screen.findByText(/建群结果未知/)).toBeVisible();
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(roots.size).toBe(mode === 'never delivered' ? 0 : 1);
    expect(work.addMember).not.toHaveBeenCalled();
    expect(work.navigate).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: '重试建群' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(/(没有|未)送达.*(创建群聊|建群)/);
    for (const text of ['周末协作', '甲', '小林', '小周', 'Research']) expect(dialog).toHaveTextContent(text);
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: '重试建群' }));
    const second = await screen.findByRole('dialog');
    fireEvent.click(within(second).getByRole('button', { name: /确认.*重试|确认.*建群|确认.*创建/ }));
    await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: ORG }));
    expect(roots.size).toBe(1);
    const calls = work.createGroup.mock.calls.map(([params]) => params);
    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual(calls[1]);
    expect(calls[0].idempotencyKey).toBeTruthy();
    expect(calls[0].members).toEqual([RESEARCH_ID]);
    const adds = work.addMember.mock.calls.map(([params]) => params);
    expect(adds.map(row => [row.conversationId, row.member])).toEqual([[GROUP_ID, LIN_REF], [GROUP_ID, ZHOU_REF]]);
    expect(new Set(adds.map(row => row.idempotencyKey)).size).toBe(2);
  });

  it.each(['transferred', 'failed', 'stale', 'stale-detail'] as const)('stops before creation when the authority read is %s', async outcome => {
    const work = ownerWorkspace();
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    work.refresh.mockResolvedValueOnce(outcome);
    await act(async () => { submitGroup(); });
    expect(work.createGroup).not.toHaveBeenCalled();
    expect(work.addMember).not.toHaveBeenCalled();
    expect(work.refresh).toHaveBeenCalledTimes(1);
    expect(work.notify).toHaveBeenCalledWith(expect.objectContaining({ tone: 'warning' }));
  });

  it('checks the management device again before an original-key retry even with a readable roster', async () => {
    const work = ownerWorkspace();
    work.createGroup.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost',
      { ...DIAGNOSTICS, dispatch: 'unknown' }));
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    submitGroup();
    fireEvent.click(await screen.findByRole('button', { name: '重试建群' }));
    const dialog = await screen.findByRole('dialog');
    work.refresh.mockResolvedValueOnce('transferred');
    const reads = work.load.mock.calls.length;
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: /确认.*重试|确认.*建群|确认.*创建/ }));
    });
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).not.toHaveBeenCalled();
    expect(work.load.mock.calls.length).toBeGreaterThan(reads);
    expect(work.refresh).toHaveBeenCalledTimes(2);
    expect(work.navigate).not.toHaveBeenCalled();
  });

  it('requires a completed authority refresh and accepts a still-current device after loading', async () => {
    const work = ownerWorkspace();
    let approve!: (value: 'valid') => void;
    work.refresh.mockImplementationOnce(() => new Promise(resolve => { approve = resolve; }));
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    submitGroup();
    await waitFor(() => expect(work.refresh).toHaveBeenCalledTimes(1));
    expect(work.createGroup).not.toHaveBeenCalled();
    await act(async () => { approve('valid'); });
    await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: ORG }));
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).toHaveBeenCalledTimes(1);
  });

  it.each(['create', 'retry', 'next member'])('stops when another read replaced both snapshots during %s', async stage => {
    const work = ownerWorkspace();
    if (stage === 'retry') work.createGroup.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE',
      'lost', { ...DIAGNOSTICS, dispatch: 'unknown' }));
    if (stage === 'next member') {
      const accept = work.addMember.getMockImplementation()!;
      work.addMember.mockImplementationOnce(async params => {
        const result = await accept(params);
        work.supersede();
        return result;
      });
    }
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    await choosePerson(/小林/);
    if (stage === 'create') work.supersede();
    await act(async () => { submitGroup(); });
    if (stage === 'retry') {
      fireEvent.click(await screen.findByRole('button', { name: '重试建群' }));
      const dialog = await screen.findByRole('dialog');
      work.supersede();
      await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: /确认.*重试/ })); });
    }
    expect(work.createGroup).toHaveBeenCalledTimes(stage === 'create' ? 0 : 1);
    expect(work.addMember.mock.calls.map(([request]) => request.member))
      .toEqual(stage === 'next member' ? [ZHOU_REF] : []);
    expect(work.navigate).not.toHaveBeenCalled();
    if (stage === 'next member') expect(await screen.findByRole('button', { name: '打开原群' })).toBeEnabled();
  });

  it('does not retry creation with an incomplete selection after one account changes identity', async () => {
    let changed = false;
    const work = ownerWorkspace({ changed: () => changed });
    work.createGroup.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost',
      { ...DIAGNOSTICS, dispatch: 'unknown' }));
    renderWithNotifications(work.form());
    await choosePerson(/小林/);
    await choosePerson(/小周/);
    submitGroup();
    fireEvent.click(await screen.findByRole('button', { name: /重试/ }));
    const dialog = await screen.findByRole('dialog');
    const reads = work.load.mock.calls.length;
    changed = true;
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: /确认.*重试|确认.*建群|确认.*创建/ }));
    });
    await waitFor(() => expect(work.load.mock.calls.length).toBeGreaterThan(reads));
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).not.toHaveBeenCalled();
    expect(work.navigate).not.toHaveBeenCalled();
  });

  it.each(['organization switch', 'authority loss'])('discards a late creation reply after %s', async change => {
    const work = ownerWorkspace();
    let finish!: (result: GroupDetail) => void;
    work.createGroup.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    function SwitchOrganization() {
      const [org, setOrg] = useState(ORG);
      return <><button onClick={() => setOrg(OTHER_ORG)}>切换至乙</button>{work.form(org)}</>;
    }
    renderWithNotifications(<SwitchOrganization />);
    await choosePerson(/小周/);
    submitGroup();
    await waitFor(() => expect(work.createGroup).toHaveBeenCalledTimes(1));
    if (change === 'organization switch') fireEvent.click(screen.getByRole('button', { name: '切换至乙' }));
    else {
      act(() => work.authorize(false));
      act(() => work.authorize(true));
    }
    await act(async () => finish(makeGroupDetail({ members: [makeMember(ALICE, 'user', 'Alice', { manager: true })] })));
    expect(work.navigate).not.toHaveBeenCalled();
    expect(work.addMember).not.toHaveBeenCalled();
    expect(await screen.findByText('已选 0 位')).toBeVisible();
    if (change === 'authority loss') {
      expect(await screen.findByRole('alert')).toHaveTextContent(/已创建.*小周/);
      expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '打开原群' })); });
      expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: ORG });
    } else expect(screen.queryByRole('button', { name: '打开原群' })).toBeNull();
  });

  it('remembers an identity change published while the organization list is loading', async () => {
    let changed = false;
    const work = ownerWorkspace({ changed: () => changed });
    work.refresh.mockImplementationOnce(async () => {
      changed = true;
      await work.reload();
      changed = false;
      await work.reload();
      return 'valid';
    });
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    await act(async () => { submitGroup(); });
    expect(work.refresh).toHaveBeenCalledOnce();
    expect(work.load.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(work.createGroup).not.toHaveBeenCalled();
    expect(work.addMember).not.toHaveBeenCalled();
  });

  it.each([
    ...overlaps.map(stage => [stage, 'temporary membership']),
    ['root', 'batched authority loss'], ['addition', 'batched authority loss'], ['background', 'temporary membership'],
    ['root', 'temporary membership'], ['read', 'temporary membership'], ['addition', 'temporary membership'],
  ])('stops a new group queue during %s after %s', async (stage, change) => {
    const work = ownerWorkspace();
    const observe = <T extends Pick<GroupDetail, 'members'>>(detail: T) => {
      if (change === 'temporary membership') return { ...detail, members: [...detail.members, makeMember(ZHOU, 'user', '小周')] };
      work.authorize(false);
      work.authorize(true);
      return detail;
    };
    const create = work.createGroup.getMockImplementation()!;
    const read = work.getGroup.getMockImplementation()!;
    const add = work.addMember.getMockImplementation()!;
    if (stage === 'root') work.createGroup.mockImplementationOnce(async params => observe(await create(params)));
    if (stage === 'read') work.getGroup.mockImplementationOnce(async id => observe(await read(id)));
    if (stage === 'addition') work.addMember.mockImplementationOnce(async params => observe(await add(params)));
    renderWithNotifications(work.form());
    await choosePerson(/小林/);
    await choosePerson(/小周/);
    const load = vi.spyOn(GroupAdminController.prototype, 'loadMembers');
    if (stage === 'background') work.addMember.mockImplementationOnce(async params => {
      const controller = load.mock.contexts[0];
      if (!(controller instanceof GroupAdminController)) throw new Error('Expected the new group controller');
      work.getGroup.mockImplementationOnce(async id => observe(await read(id)));
      await controller.loadMembers(GROUP_ID, { background: true });
      await controller.loadMembers(GROUP_ID, { background: true });
      return add(params);
    });
    const complete = overlapFirstAdd(stage, makeGroupDetail(), read => work.getGroup.mockReturnValueOnce(read));
    try { await act(async () => { submitGroup(); }); } finally {
      await act(async () => { await complete?.(); });
      load.mockRestore();
    }
    if (stage === 'background') expect.soft(work.getGroup).toHaveBeenCalledTimes(3);
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember.mock.calls.map(([params]) => params.member)).toEqual(['addition', 'background', ...overlaps].includes(stage) ? [LIN_REF] : []);
    expect(work.navigate).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '打开原群' })).toBeEnabled();
  });

  it('keeps the root and stops the queue if the next seat changes after adding the first colleague', async () => {
    let changed = false;
    const work = ownerWorkspace({ changed: () => changed });
    const accept = work.addMember.getMockImplementation()!;
    work.addMember.mockImplementationOnce(async params => {
      const result = await accept(params);
      changed = true;
      return result;
    });
    renderWithNotifications(work.form());
    await choosePerson(/小林/);
    await choosePerson(/小周/);
    submitGroup();
    expect(await screen.findByRole('alert')).toHaveTextContent(/已创建.*小周/);
    expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ member: LIN_REF }));
    expect(work.navigate).not.toHaveBeenCalled();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '打开原群' })); });
    expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: ORG });
  });

  it('never reuses a draft person from a different viewed organization', async () => {
    const work = ownerWorkspace();
    const first = renderWithNotifications(work.form());
    await choosePerson(/小周/);
    fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
    first.unmount();
    renderWithNotifications(work.form(OTHER_ORG));
    await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
    expect(screen.getByRole('switch', { name: /小周/ })).not.toBeChecked();
  });

  it.each([{ authority: false }, { verified: false }])('refuses a local directory match without a verified seat %o', async options => {
    const work = ownerWorkspace(options);
    renderWithNotifications(work.form());
    await screen.findByRole('switch', { name: 'Research · Agent' });
    if (options.verified === false) await waitFor(() => expect(work.load).toHaveBeenCalledWith(ORG));
    const candidate = screen.queryByRole('switch', { name: /小周/ });
    if (candidate) expect(candidate).toBeDisabled();
    expect(work.createGroup).not.toHaveBeenCalled();
    expect(work.addMember).not.toHaveBeenCalled();
  });

  it('keeps the original group and explains a refused second addition after the first succeeded', async () => {
    const work = ownerWorkspace({ refuse: LIN_REF });
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    await choosePerson(/小林/);
    submitGroup();
    await waitFor(() => expect(work.addMember).toHaveBeenCalledTimes(2));
    expect(work.addMember.mock.calls.map(([row]) => [row.conversationId, row.member]))
      .toEqual([[GROUP_ID, ZHOU_REF], [GROUP_ID, LIN_REF]]);
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      const notices = work.notify.mock.calls.map(([notice]) => notice.text).join(' ');
      const inline = screen.queryAllByRole('alert').map(element => element.textContent).join(' ');
      expect(`${notices} ${inline}`).toMatch(/小林|@lin/);
    });
  });

  it('reports a person already added in another window and stops before the next addition', async () => {
    const work = ownerWorkspace();
    const members = [makeMember(ALICE, 'user', 'Alice', { manager: true }), makeMember(ZHOU, 'user', '小周')];
    work.addMember.mockResolvedValueOnce({ conversationId: GROUP_ID, members, entryId: null });
    work.getGroup.mockResolvedValueOnce(makeGroupDetail({ members: members.slice(0, 1) }))
      .mockResolvedValueOnce(makeGroupDetail({ members }));
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    await choosePerson(/小林/);
    submitGroup();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/小周.*已在群里.*小林/);
    expect(alert).not.toHaveTextContent('结果未知');
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).toHaveBeenCalledTimes(1);
    expect(work.getGroup.mock.calls).toEqual([[GROUP_ID], [GROUP_ID]]);
  });

  it('stops at the first unknown addition, rereads that root and never retries creation or sends the next addition', async () => {
    const work = ownerWorkspace();
    work.addMember.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost',
      { ...DIAGNOSTICS, method: 'conversations.members.add', dispatch: 'unknown' }));
    renderWithNotifications(work.form());
    await choosePerson(/小周/);
    await choosePerson(/小林/);
    submitGroup();
    await waitFor(() => expect(work.getGroup).toHaveBeenCalledTimes(2));
    expect(work.getGroup.mock.calls).toEqual([[GROUP_ID], [GROUP_ID]]);
    expect(work.createGroup).toHaveBeenCalledTimes(1);
    expect(work.addMember).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ conversationId: GROUP_ID, member: ZHOU_REF }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/小周.*小林/);
  });

  it.each(['wrong group', 'other creator', 'lost permission', 'already a member', 'missing roster'])(
    'stops before the first addition when the reread shows %s', async fault => {
      const work = ownerWorkspace();
      if (fault === 'missing roster') work.getGroup.mockRejectedValueOnce(new Error('offline'));
      else work.getGroup.mockResolvedValueOnce(makeGroupDetail({
        conversationId: fault === 'wrong group' ? 'g.wronggroupaaaaaaaaaaaaaaaa' : GROUP_ID,
        createdBy: fault === 'other creator' ? LIN : ALICE,
        canManageMembers: fault !== 'lost permission',
        members: [makeMember(ALICE, 'user', 'Alice', { manager: true }),
          ...(fault === 'already a member' ? [makeMember(ZHOU, 'user', '小周')] : [])],
      }));
      renderWithNotifications(work.form());
      await choosePerson(/小周/);
      submitGroup();
      await waitFor(() => expect(work.getGroup).toHaveBeenCalledWith(GROUP_ID));
      expect(work.addMember).not.toHaveBeenCalled();
      expect(work.createGroup).toHaveBeenCalledTimes(1);
    },
  );
});

it('G04 finds a unique account with @ and preserves only that selection across searches', async () => {
  const work = ownerWorkspace();
  renderWithNotifications(work.panel);
  fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
  fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '小周' })).toBeEnabled());
  searchMember('@zhou');
  fireEvent.click(screen.getByRole('checkbox', { name: '小周' }));
  searchMember('周末小帮手');
  expect(screen.getByRole('checkbox', { name: '周末小帮手' })).not.toBeChecked();
  expect(within(screen.getByLabelText('已选成员')).getByText('已选 1 位')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '下一步' }));
  const confirmation = within(screen.getByRole('dialog'));
  expect(confirmation.getByText('@zhou')).toBeVisible();
  expect(confirmation.queryByText('周末小帮手')).toBeNull();
  expect(work.addMember).not.toHaveBeenCalled();
});
