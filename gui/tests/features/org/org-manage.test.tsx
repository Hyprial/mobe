/**
 * 管理组织页（P3-plan §1.4、§6.1）：真实外壳 + 产品 org 路由模块，数据经 createOrgLiveSource 与生成客户端。
 * 断言没有「检查并发布」、角色只读、只有所有者有写入口、返回组织；移出成员预览 → 输入组织名 → 确认只带预览的
 * operationId / deviceIds，预览换版时重新预览并再次确认；新建子组织 `org.create {name, spaceId, parent}` 与 AUTHORITY_REQUIRED；
 * 删除子组织预览 → 确认、OPERATION_CONFLICT，删除外壳当前查看的子组织时清空外壳的当前组织。
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GuiRoute } from '../../../src/state/routes';
import { createUnwiredGateway, OrgDomainProvider, UNWIRED_SNAPSHOT } from '../../../src/features/org';
import { NewSubOrgDialog } from '../../../src/features/org/impl/dialogs/NewSubOrgDialog';
import { RemovalPreviewView } from '../../../src/features/org/impl/dialogs/RemovalPreviewView';
import { orgManageModel } from '../../../src/features/org/impl/manage/org-manage-view-model';
import {
  CREATE_TO_REPEAT,
  createResult,
  createToRepeat,
  domainError,
  harnessRoute,
  harnessShell,
  harnessViewedOrg,
  notServed,
  orgList,
  orgPortDouble,
  quotedButton,
  refreshOrgList,
  renderOrgShell,
  type OrgHandler,
} from '../../support/org/shell-harness';

const RENAME_SPACE_ID = '11111111-1111-4111-8111-111111111111';

const ORGS = orgList([
  { org: 'group-acme', role: 'owner', current: true },
  { org: 'group-design', role: 'owner', parent: 'group-acme' },
  { org: 'group-beta', role: 'member' },
]);

function removalPreview(operationId: string, deviceIds: readonly string[], expectedRevision: number) {
  return {
    phase: 'pending-confirmation',
    operationId,
    deviceIds: [...deviceIds],
    expectedRevision,
    tailnetId: 'tn',
    authorityDeviceId: 'dev-a',
  };
}

function backend(overrides: Partial<Record<string, OrgHandler>> = {}) {
  return orgPortDouble((method, params) => {
    const override = overrides[method];
    if (override) return override(method, params);
    switch (method) {
      case 'org.list':
        return ORGS;
      case 'targets':
        return { targets: [] };
      case 'org.network':
        return {
          orgs: [params.org],
          unavailableOrgs: [],
          dataProblems: [],
          directory: {
            [String(params.org)]: [
              { deviceId: 'dev-a', owner: 'user:me', presence: 'online', updatedAt: '2026-12-09T09:30:00Z' },
              { deviceId: 'dev-b', owner: 'user:bob', presence: 'offline', updatedAt: '2026-12-09T09:30:00Z' },
            ],
          },
          self: { deviceId: 'dev-a', owner: 'user:me' },
        };
      case 'hosts':
        return { hosts: [] };
      case 'orgfs.spaces':
        return {
          spaces: ['group-acme', 'group-design', 'group-beta'].map((org) => ({
            space_id: `space-${org}`,
            name: org.replace('group-', ''),
            owner: org === 'group-beta' ? 'user:carol' : 'user:me',
            created_at: '2026-12-09T09:30:00Z',
          })),
        };
      case 'orgfs.status':
        return { space_id: params.spaceId };
      case 'orgfs.ls':
      case 'orgfs.trash':
        return { nodes: [] };
      case 'orgfs.members':
        return {
          members: [
            { space_id: params.spaceId, user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: '2026-12-09T09:30:00Z' },
            { space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2026-12-09T09:31:00Z' },
          ],
        };
      default:
        return notServed(method);
    }
  });
}

type Port = ReturnType<typeof backend>;

function writes(port: Port, method: string) {
  return port.calls.filter((call) => call.method === method).map((call) => call.params);
}

async function openManage(port: Port, route: GuiRoute = { page: 'org-manage', orgId: 'group-acme' }): Promise<HTMLElement> {
  await renderOrgShell(port);
  await waitFor(() => expect(port.calls.some((call) => call.method === 'org.list')).toBe(true));
  act(() => harnessShell().navigate(route));
  const body = await waitFor(() => {
    const root = document.querySelector<HTMLElement>('[data-page="org-manage"]');
    expect(root).not.toBeNull();
    return root!;
  });
  await within(body).findByRole('tab', { name: '成员名册' });
  return body.closest<HTMLElement>('.ui-shell-page')!;
}

function toastText(): string {
  return Array.from(document.querySelectorAll('.toast')).map((node) => node.textContent ?? '').join('\n');
}

async function openMember(page: HTMLElement, name: string) {
  fireEvent.click(within(page).getByRole('tab', { name: '成员名册' }));
  fireEvent.click(await within(page).findByRole('button', { name: new RegExp(`^${name}`) }));
  return within(page).getByRole('complementary', { name: `成员 ${name}` });
}

describe('organisation manage page', () => {
  it('refreshes the managed roster after an invitation without sending a membership command', async () => {
    const names = ['me'];
    const port = backend({
      'orgfs.members': (_, params) => ({
        members: names.map((name) => ({
          space_id: params.spaceId, user: `user:${name}`, mode: 'rw', added_by: 'user:me', added_at: '2026-12-09T09:30:00Z',
        })),
      }),
    });
    const page = await openManage(port);
    const before = writes(port, 'orgfs.members').length;
    names.push('newcomer');
    const sheet = await openMember(page, 'newcomer');
    expect(sheet).toBeInTheDocument();
    expect(writes(port, 'orgfs.members')).toHaveLength(before + 1);
    expect(writes(port, 'org.invite')).toEqual([]);
    expect(writes(port, 'org.remove')).toEqual([]);
  });

  it('keeps the cached page visible and retries the list after a failed re-read', async () => {
    let fail = false;
    const port = backend({ 'org.list': () => {
      if (fail) throw domainError('INTERNAL', 'org.list', 'dispatched');
      return ORGS;
    } });
    const page = await openManage(port);
    await within(page).findByRole('tablist');
    fail = true;
    await act(async () => { await refreshOrgList(); });
    expect(within(page).getByText('组织读取失败')).toBeInTheDocument();
    expect(within(page).getByRole('tablist')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(page).getByRole('button', { name: '重新读取' }));
    await waitFor(() => expect(within(page).queryByText('组织读取失败')).toBeNull());
    expect(port.calls.filter((call) => call.method === 'org.list')).toHaveLength(3);
  });

  it('has an Agent tab for owners, no publish footer, and goes back to the organisation', async () => {
    const page = await openManage(backend());
    expect(within(page).getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['基础信息', '成员名册', 'Agent', '子组织']);
    const basics = page.querySelector<HTMLElement>('[data-org-section="basics"]')!;
    expect(within(basics).getByText('acme')).toBeTruthy();
    expect(within(basics).getByText('我')).toBeTruthy();
    expect(within(page).queryByRole('textbox')).toBeNull();
    for (const name of ['检查并发布', '放弃改动', '保存']) expect(within(page).queryByRole('button', { name })).toBeNull();
    expect(page.textContent).not.toMatch(/cell|版本 r/);
    fireEvent.click(within(page).getByRole('button', { name: '返回组织' }));
    expect(harnessRoute()).toEqual({ page: 'org', orgId: 'group-acme' });
  });

  it('offers no write control to a member', async () => {
    const page = await openManage(backend(), { page: 'org-manage', orgId: 'group-beta' });
    expect(within(page).queryByRole('region', { name: '危险操作' })).toBeNull();
    const sheet = await openMember(page, 'bob');
    expect(within(page).queryByRole('button', { name: '邀请成员' })).toBeNull();
    expect(within(page).queryByRole('button', { name: '编辑名称' })).toBeNull();
    expect(within(sheet).getByText('成员')).toBeTruthy();
    expect(within(sheet).queryByRole('button', { name: '移出组织' })).toBeNull();
    fireEvent.click(within(page).getByRole('tab', { name: '子组织' }));
    expect(within(page).queryByRole('button', { name: '新建子组织' })).toBeNull();
  });

  it('shows the role read-only and offers no removal of oneself', async () => {
    const page = await openManage(backend());
    const sheet = await openMember(page, 'me');
    expect(within(sheet).getByText('所有者')).toBeTruthy();
    expect(within(sheet).queryByRole('combobox')).toBeNull();
    expect(within(sheet).queryByRole('button', { name: '移出组织' })).toBeNull();
  });

  it('keeps same-name, same-status devices distinct in the member sheet', async () => {
    const errors = vi.spyOn(console, 'error');
    try {
      const owner = 'user:bob';
      const devices = ['dev-b', 'dev-c'].map((deviceId) => ({
        deviceId, owner, presence: 'offline', machineFingerprint: 'same-name', updatedAt: '2026-12-09T09:30:00Z',
      }));
      const port = backend({ 'org.network': (_method, params) => ({
        orgs: [params.org], unavailableOrgs: [], dataProblems: [],
        directory: { [String(params.org)]: devices },
        self: { deviceId: 'dev-a', owner: 'user:me' },
      }) });
      const sheet = await openMember(await openManage(port), 'bob');
      expect(within(sheet).getAllByText(/^same-name · /)).toHaveLength(2);
      expect(errors.mock.calls.flat().join(' ')).not.toContain('Encountered two children with the same key');
    } finally {
      errors.mockRestore();
    }
  });

  it.each([1, 2])('retires an unknown removal confirmation after %i synchronous click(s)', async (clicks) => {
    const port = backend({ 'org.remove': (_method, params) => {
      if (params.confirmed) throw domainError('INTERNAL', 'org.remove', 'unknown');
      return removalPreview('op-1', ['dev-b'], 7);
    } });
    const sheet = await openMember(await openManage(port), 'bob');
    fireEvent.click(within(sheet).getByRole('button', { name: '移出组织' }));
    const dialog = await screen.findByRole('dialog', { name: '把 bob 移出 acme？' });
    await within(dialog).findByText('dev-b');
    const typed = within(dialog).getByLabelText(/输入组织名确认/);
    fireEvent.change(typed, { target: { value: 'acme' } });
    const confirm = within(dialog).getByRole('button', { name: '确认移除' });
    act(() => {
      for (let click = 0; click < clicks; click += 1) confirm.click();
    });
    expect(writes(port, 'org.remove').filter((params) => params.confirmed)).toHaveLength(1);
    expect(await within(dialog).findByRole('alert')).toHaveClass('ui-notice--warning');
    expect(confirm).toBeDisabled();
    expect(typed).toHaveValue('');
    expect(within(dialog).queryByText('dev-b')).toBeNull();
  });

  it('removes a member after the preview and the typed name, sending only the preview’s operation and devices', async () => {
    const port = backend({
      'org.remove': (_method, params) => (params.confirmed
        ? { phase: 'pending-authority', operationId: 'op-1' }
        : removalPreview('op-1', ['dev-b'], 7)),
    });
    const page = await openManage(port);
    fireEvent.click(within(await openMember(page, 'bob')).getByRole('button', { name: '移出组织' }));
    const dialog = await screen.findByRole('dialog', { name: '把 bob 移出 acme？' });
    await within(dialog).findByText('dev-b');
    expect(within(dialog).getByText('被移除的设备目前不能重新加入。')).toBeInTheDocument();
    expect(within(dialog).queryByText(/不能用这台设备重新加入/)).toBeNull();
    const confirm = within(dialog).getByRole('button', { name: '确认移除' });
    expect(confirm.hasAttribute('disabled')).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    expect(confirm.hasAttribute('disabled')).toBe(false);
    fireEvent.click(confirm);
    const unfinished = await screen.findByRole('dialog', { name: '移出 bob：还没有完成' });
    expect(within(unfinished).getByText('移除还没有完成，对方暂时仍在组织里')).toBeInTheDocument();
    expect(within(unfinished).getByText(/在那之前会保留这一行/)).toBeInTheDocument();
    expect(within(unfinished).queryByText(/已提交/)).toBeNull();
    expect(writes(port, 'org.remove')).toEqual([
      { org: 'group-acme', user: 'user:bob' },
      { org: 'group-acme', user: 'user:bob', confirmed: true, operationId: 'op-1', deviceIds: ['dev-b'] },
    ]);
    await waitFor(() => expect(toastText()).toContain('移出 bob：移除还没有完成，对方暂时仍在组织里'));
  });

  it.each(['orgfs-pending', 'tailnet-pending', 'complete'])('does not say the member is still there in phase %s', async (phase) => {
    const port = backend({
      'org.remove': (_method, params) => (params.confirmed
        ? { phase, operationId: 'op-1' }
        : removalPreview('op-1', ['dev-b'], 7)),
    });
    const sheet = await openMember(await openManage(port), 'bob');
    fireEvent.click(within(sheet).getByRole('button', { name: '移出组织' }));
    const dialog = await screen.findByRole('dialog', { name: '把 bob 移出 acme？' });
    await within(dialog).findByText('dev-b');
    fireEvent.change(within(dialog).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认移除' }));
    const done = await screen.findByRole('dialog', { name: '已提交：移出 bob' });
    expect(within(done).getByText('已提交，等待处理')).toBeInTheDocument();
    expect(within(done).getByText('名册收到事件或刷新后才更新，不会立即删除这一行。')).toBeInTheDocument();
    expect(within(done).queryByText(/还没有完成|仍在组织里|保留这一行/)).toBeNull();
    await waitFor(() => expect(toastText()).toContain('移出 bob：已提交，等待处理'));
  });

  it('shows the new preview when the removal went stale and confirms with the new operation', async () => {
    let confirmations = 0;
    const port = backend({
      'org.remove': (_method, params) => {
        if (!params.confirmed) {
          return confirmations === 0 ? removalPreview('op-1', ['dev-b'], 7) : removalPreview('op-2', ['dev-b', 'dev-c'], 8);
        }
        confirmations += 1;
        return confirmations === 1
          ? { ...removalPreview('op-2', ['dev-b', 'dev-c'], 8), phase: 'revision-confirmation' }
          : { phase: 'pending-authority', operationId: 'op-2' };
      },
    });
    const page = await openManage(port);
    fireEvent.click(within(await openMember(page, 'bob')).getByRole('button', { name: '移出组织' }));
    const dialog = await screen.findByRole('dialog', { name: '把 bob 移出 acme？' });
    await within(dialog).findByText('dev-b');
    fireEvent.change(within(dialog).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认移除' }));
    expect(await within(dialog).findByText('预览已变化，请核对最新预览后再次确认。')).toBeTruthy();
    expect(within(dialog).getByText('新出现')).toBeTruthy();
    const again = within(dialog).getByRole('button', { name: '再次确认移除' });
    expect(again.hasAttribute('disabled')).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    fireEvent.click(again);
    await screen.findByRole('dialog', { name: '移出 bob：还没有完成' });
    expect(writes(port, 'org.remove').filter((params) => params.confirmed)).toEqual([
      { org: 'group-acme', user: 'user:bob', confirmed: true, operationId: 'op-1', deviceIds: ['dev-b'] },
      { org: 'group-acme', user: 'user:bob', confirmed: true, operationId: 'op-2', deviceIds: ['dev-b', 'dev-c'] },
    ]);
  });

  it('says a sub-organisation removal frees only that seat', async () => {
    const page = await openManage(backend({ 'org.remove': () => removalPreview('op-1', ['dev-b'], 7) }), {
      page: 'org-manage',
      orgId: 'group-design',
    });
    const sheet = await openMember(page, 'bob');
    expect(within(sheet).getByText(/移出只释放这个子组织的席位/)).toBeTruthy();
  });

  it('warns in the shared preview that leaving prevents this device from rejoining', () => {
    render(
      <RemovalPreviewView
        preview={{
          operationId: 'leave-op-1',
          devices: ['dev-a'],
          tailnet: 'tn',
          authority: 'dev-owner',
          impact: '只在这台电脑上离开',
        }}
      />,
    );
    expect(screen.getByText('目前退出后不能用这台设备重新加入，请先确认')).toBeInTheDocument();
  });

  it('creates a sub-organisation under this one and toasts', async () => {
    const port = backend({ 'org.create': (_method, params) => createResult('group-ops', { spaceId: String(params.spaceId) }) });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    fireEvent.click(within(page).getByRole('button', { name: '新建子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    fireEvent.change(within(dialog).getByLabelText(/子组织名称/), { target: { value: 'ops' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新建子组织' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '在 acme 下新建子组织' })).toBeNull());
    expect(writes(port, 'org.create')).toEqual([{ name: 'ops', spaceId: expect.any(String), parent: 'group-acme' }]);
    await waitFor(() => expect(toastText()).toContain('已新建子组织'));
  });

  it('shows an unknown outcome and preserves the draft when the sub-organisation gateway rejects', async () => {
    const onCreated = vi.fn();
    const createOrg = vi.fn().mockRejectedValue(new Error('unexpected gateway failure'));
    render(
      <OrgDomainProvider source={{ initial: UNWIRED_SNAPSHOT, createGateway: () => ({ ...createUnwiredGateway(), createOrg }) }}>
        <NewSubOrgDialog parentId="group-acme" parentName="acme" onCreated={onCreated} onClose={vi.fn()} />
      </OrgDomainProvider>,
    );
    const dialog = await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    const input = within(dialog).getByLabelText(/子组织名称/);
    fireEvent.change(input, { target: { value: 'ops' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新建子组织' }));
    expect(await within(dialog).findByRole('alert')).toHaveClass('ui-notice--warning');
    expect(input).toHaveValue('ops');
    expect(onCreated).not.toHaveBeenCalled();
    expect(createOrg).toHaveBeenCalledOnce();
  });

  it.each(['saved', 'unknown'] as const)('asks for a second press when the save is %s, and that press finishes the same sub-organisation', async (state) => {
    let attempts = 0;
    const port = backend({ 'org.create': (_method, params) => {
      attempts += 1;
      if (attempts === 1) throw createToRepeat(state);
      return createResult('group-ops', { spaceId: String(params.spaceId) });
    } });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    fireEvent.click(within(page).getByRole('button', { name: '新建子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    const input = within(dialog).getByLabelText(/子组织名称/);
    fireEvent.change(input, { target: { value: 'ops' } });
    const button = within(dialog).getByRole('button', { name: '新建子组织' });
    fireEvent.click(button);

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveClass('ui-notice--warning');
    expect(alert.textContent).toBe(CREATE_TO_REPEAT[state].text('新建子组织') + CREATE_TO_REPEAT[state].cause);
    expect(quotedButton(dialog, alert)).toBe(button);
    expect(input).toHaveValue('ops');
    await waitFor(() => expect(button).toBeEnabled());
    expect(writes(port, 'org.create')).toHaveLength(1);

    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '在 acme 下新建子组织' })).toBeNull());
    const sent = writes(port, 'org.create');
    expect(sent).toEqual([{ name: 'ops', spaceId: expect.any(String), parent: 'group-acme' }, sent[0]]);
    await waitFor(() => expect(toastText()).toContain('已新建子组织'));
  });

  it.each(['saved', 'unknown'] as const)('shows the %s text only while name and parent are the ones that were sent', async (state) => {
    const { cause } = CREATE_TO_REPEAT[state];
    const text = CREATE_TO_REPEAT[state].text('新建子组织');
    const answer = { kind: 'failed', code: 'SUBMIT_OUTCOME_UNKNOWN', unknown: true, message: cause, commitState: state } as const;
    const answers: ((value: typeof answer) => void)[] = [];
    const createOrg = vi.fn((_name: string, _parent?: string, _spaceId?: string) =>
      new Promise<typeof answer>((resolve) => { answers.push(resolve); }));
    const source = { initial: UNWIRED_SNAPSHOT, createGateway: () => ({ ...createUnwiredGateway(), createOrg }) };
    const under = (parentId: string) => (
      <OrgDomainProvider source={source}>
        <NewSubOrgDialog parentId={parentId} parentName="acme" onCreated={vi.fn()} onClose={vi.fn()} />
      </OrgDomainProvider>
    );
    const view = render(under('group-acme'));
    const dialog = await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    const input = within(dialog).getByLabelText(/子组织名称/);
    const rename = (value: string) => fireEvent.change(input, { target: { value } });
    const press = () => {
      const calls = createOrg.mock.calls.length;
      fireEvent.click(within(dialog).getByRole('button', { name: '新建子组织' }));
      expect(createOrg).toHaveBeenCalledTimes(calls + 1);
      expect(input).toHaveAttribute('readonly');
    };
    const settle = async () => {
      await act(async () => { answers[answers.length - 1]?.(answer); });
      await waitFor(() => expect(input).not.toHaveAttribute('readonly'));
    };

    rename('ops');
    press();
    rename('ops two');
    await settle();
    expect(within(dialog).queryByRole('alert')).toBeNull();
    rename('ops');
    expect(within(dialog).getByRole('alert').textContent).toBe(text + cause);

    view.rerender(under('group-beta'));
    expect(within(dialog).queryByRole('alert')).toBeNull();
    view.rerender(under('group-acme'));
    expect(within(dialog).getByRole('alert').textContent).toBe(text + cause);
    press();
    await settle();
    expect(createOrg.mock.calls[1]).toEqual(createOrg.mock.calls[0]);

    view.rerender(under('group-beta'));
    press();
    await settle();
    rename('ops two');
    press();
    await settle();
    expect(createOrg.mock.calls.map(([name, parent]) => [name, parent])).toEqual([
      ['ops', 'group-acme'], ['ops', 'group-acme'], ['ops', 'group-beta'], ['ops two', 'group-beta'],
    ]);
    expect(new Set(createOrg.mock.calls.map(([, , spaceId]) => spaceId)).size).toBe(3);
  });

  it('keeps the draft and says where a sub-organisation can be created on AUTHORITY_REQUIRED', async () => {
    const port = backend({ 'org.create': () => { throw domainError('AUTHORITY_REQUIRED', 'org.create', 'dispatched'); } });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    fireEvent.click(within(page).getByRole('button', { name: '新建子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    fireEvent.change(within(dialog).getByLabelText(/子组织名称/), { target: { value: 'ops' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新建子组织' }));
    expect((await within(dialog).findByRole('alert')).textContent).toBe('只能在根组织所有者的管理设备上新建子组织。');
    expect((within(dialog).getByLabelText(/子组织名称/) as HTMLInputElement).value).toBe('ops');
    expect(toastText()).not.toContain('已新建子组织');
  });

  it('deletes the selected root organisation from its overview and leaves the deleted route', async () => {
    let deleted = false;
    const rootOrgs = orgList([
      { org: 'group-acme', role: 'owner', current: true },
      { org: 'group-beta', role: 'member' },
    ]);
    const port = backend({
      'org.list': () => deleted ? orgList([{ org: 'group-beta', role: 'member', current: true }]) : rootOrgs,
      'org.delete': (_method, params) => {
        if (!params.confirmed) {
          return { operationId: 'root-delete', phase: 'pending-confirmation', deviceIds: ['dev-b'], authorityDeviceId: 'dev-a', irreversible: true };
        }
        deleted = true;
        return { operationId: 'root-delete', phase: 'complete' };
      },
    });
    await renderOrgShell(port);
    act(() => {
      harnessShell().setCurrentOrgId('group-acme');
      harnessShell().navigate({ page: 'org', orgId: 'group-acme' });
    });
    fireEvent.click(await screen.findByRole('button', { name: '编辑组织' }));
    const danger = await screen.findByRole('region', { name: '危险操作' });
    const remove = within(danger).getByRole('button', { name: '删除组织' });
    fireEvent.click(remove);
    const preview = await screen.findByRole('dialog', { name: '删除组织 acme' });
    await within(preview).findByText('dev-b');
    fireEvent.change(within(preview).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    fireEvent.click(within(preview).getByRole('button', { name: '取消' }));
    expect(writes(port, 'org.delete')).toEqual([{ org: 'group-acme' }]);

    fireEvent.click(remove);
    const dialog = await screen.findByRole('dialog', { name: '删除组织 acme' });
    await within(dialog).findByText('dev-b');
    expect(within(dialog).getByText('dev-a')).toBeInTheDocument();
    const confirm = within(dialog).getByRole('button', { name: '确认删除' });
    const name = within(dialog).getByLabelText(/输入组织名确认/);
    fireEvent.change(name, { target: { value: 'beta' } });
    expect(confirm).toBeDisabled();
    fireEvent.change(name, { target: { value: 'acme' } });
    const before = writes(port, 'org.list').length;
    fireEvent.click(confirm);

    await waitFor(() => expect(harnessRoute()).toEqual({ page: 'org' }));
    expect(writes(port, 'org.delete')).toEqual([
      { org: 'group-acme' },
      { org: 'group-acme' },
      { org: 'group-acme', confirmed: true, operationId: 'root-delete' },
    ]);
    expect(writes(port, 'org.list').length).toBeGreaterThan(before);
    expect(harnessViewedOrg()).toBeNull();
    expect(toastText()).toContain('已删除组织 acme');
    expect(await screen.findByRole('heading', { level: 1, name: 'beta' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '当前组织，点击切换' }));
    const switcher = await screen.findByRole('group', { name: '切换组织' });
    expect(within(switcher).queryByText('acme')).toBeNull();
  });

  it('explains which device can delete the root organisation when the preview is refused', async () => {
    const port = backend({ 'org.delete': () => { throw domainError('AUTHORITY_REQUIRED', 'org.delete', 'dispatched'); } });
    const page = await openManage(port);
    fireEvent.click(within(page).getByRole('button', { name: '删除组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除组织 acme' });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('只能在该组织的管理设备上删除组织');
    expect(within(dialog).getByRole('button', { name: '确认删除' })).toBeDisabled();
    expect(writes(port, 'org.delete')).toEqual([{ org: 'group-acme' }]);
  });

  it('rereads a stale root deletion preview and requires a fresh typed confirmation', async () => {
    let operationId = 'stale-id';
    const port = backend({
      'org.delete': (_method, params) => {
        if (params.confirmed) {
          operationId = 'fresh-id';
          throw domainError('REMOVAL_CONFIRMATION_STALE', 'org.delete', 'dispatched');
        }
        return { operationId, phase: 'pending-confirmation', deviceIds: ['dev-b'], authorityDeviceId: 'dev-a', irreversible: true };
      },
    });
    const page = await openManage(port);
    fireEvent.click(within(page).getByRole('button', { name: '删除组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除组织 acme' });
    await within(dialog).findByText('dev-b');
    fireEvent.change(within(dialog).getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
    const confirm = within(dialog).getByRole('button', { name: '确认删除' });
    fireEvent.click(confirm);
    expect(await within(dialog).findByText(/预览已重新读取/)).toBeInTheDocument();
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/确认前删除状态已变化/);
    expect(within(dialog).getByRole('textbox')).toHaveValue('');
    expect(confirm).toBeDisabled();
    expect(writes(port, 'org.delete')).toEqual([
      { org: 'group-acme' },
      { org: 'group-acme', confirmed: true, operationId: 'stale-id' },
      { org: 'group-acme' },
    ]);
  });

  it('does not show the root delete entry in an owned sub-organisation settings page', async () => {
    const page = await openManage(backend(), { page: 'org-manage', orgId: 'group-design' });
    expect(within(page).queryByRole('region', { name: '危险操作' })).toBeNull();
  });

  it('deletes a sub-organisation after the preview and the typed name, and clears it as the shell’s current one', async () => {
    const port = backend({
      'org.delete': (_method, params) => (params.confirmed
        ? { operationId: 'del-1', phase: 'complete' }
        : { operationId: 'del-1', phase: 'pending-confirmation', deviceIds: ['dev-c'], authorityDeviceId: 'dev-a', irreversible: true }),
    });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    act(() => harnessShell().setCurrentOrgId('group-design'));
    await waitFor(() => expect(harnessViewedOrg()).toBe('group-design'));
    fireEvent.click(await within(page).findByRole('button', { name: /^design/ }));
    const sheet = within(page).getByRole('complementary', { name: '子组织 design' });
    expect(within(sheet).getByText('负责人 我')).toBeTruthy();
    fireEvent.click(within(sheet).getByRole('button', { name: '删除子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除子组织 design' });
    await within(dialog).findByText('dev-c');
    expect(within(dialog).getByText('删除后不能恢复', { selector: 'dd' })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: '确认删除' }).hasAttribute('disabled')).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/输入子组织名确认/), { target: { value: 'acme' } });
    expect(within(dialog).getByRole('button', { name: '确认删除' }).hasAttribute('disabled')).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/输入子组织名确认/), { target: { value: 'design' } });
    const confirm = within(dialog).getByRole('button', { name: '确认删除' });
    act(() => { confirm.click(); confirm.click(); });
    await waitFor(() => expect(toastText()).toContain('已删除子组织 design'));
    expect(writes(port, 'org.delete')).toEqual([
      { org: 'group-design' },
      { org: 'group-design', confirmed: true, operationId: 'del-1' },
    ]);
    expect(harnessViewedOrg()).toBeNull();
  });

  it('retires the delete confirmation when the write outcome is unknown', async () => {
    const port = backend({
      'org.delete': (_method, params) => {
        if (params.confirmed) throw domainError('INTERNAL', 'org.delete', 'unknown');
        return { operationId: 'del-1', phase: 'pending-confirmation', deviceIds: ['dev-c'], authorityDeviceId: 'dev-a', irreversible: true };
      },
    });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    fireEvent.click(await within(page).findByRole('button', { name: /^design/ }));
    fireEvent.click(within(page).getByRole('button', { name: '删除子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除子组织 design' });
    await within(dialog).findByText('dev-c');
    fireEvent.change(within(dialog).getByLabelText(/输入子组织名确认/), { target: { value: 'design' } });
    const confirm = within(dialog).getByRole('button', { name: '确认删除' });
    fireEvent.click(confirm);
    expect(await within(dialog).findByRole('alert')).toHaveClass('ui-notice--warning');
    expect(confirm).toBeDisabled();
    expect(writes(port, 'org.delete')).toEqual([
      { org: 'group-design' },
      { org: 'group-design', confirmed: true, operationId: 'del-1' },
    ]);
  });

  it('says to delete its sub-organisations first on OPERATION_CONFLICT and sends no confirmation', async () => {
    const port = backend({ 'org.delete': () => { throw domainError('OPERATION_CONFLICT', 'org.delete', 'dispatched'); } });
    const page = await openManage(port, { page: 'org-manage', orgId: 'group-acme', tab: 'sub-orgs' });
    fireEvent.click(await within(page).findByRole('button', { name: /^design/ }));
    fireEvent.click(within(page).getByRole('button', { name: '删除子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除子组织 design' });
    expect((await within(dialog).findByRole('alert')).textContent).toMatch(/^请先删除它的子组织/);
    expect(within(dialog).getByRole('button', { name: '确认删除' }).hasAttribute('disabled')).toBe(true);
    expect(writes(port, 'org.delete').filter((params) => params.confirmed)).toEqual([]);
  });

  it('lets an owner cancel and save a human name against the same space ID', async () => {
    let name = '旧 名称';
    const port = backend({
      'org.list': () => orgList([{ org: 'group-acme', name, spaceId: RENAME_SPACE_ID, role: 'owner', current: true }]),
      'orgfs.spaces': () => ({ spaces: [{ space_id: RENAME_SPACE_ID, name: 'group-acme', owner: 'user:me', created_at: '2026-12-09T09:30:00Z' }] }),
      'org.rename': (_method, params) => {
        name = String(params.name);
        return { spaceId: params.spaceId, name };
      },
    });
    const page = await openManage(port);

    fireEvent.click(within(page).getByRole('button', { name: '编辑名称' }));
    fireEvent.change(within(page).getByLabelText(/组织名称/), { target: { value: '取消的草稿' } });
    fireEvent.keyDown(within(page).getByLabelText(/组织名称/), { key: 'Enter', isComposing: true });
    expect(writes(port, 'org.rename')).toEqual([]);
    fireEvent.click(within(page).getByRole('button', { name: '取消编辑' }));
    expect(within(page).getByText('旧 名称')).toBeTruthy();
    expect(writes(port, 'org.rename')).toEqual([]);

    fireEvent.click(within(page).getByRole('button', { name: '编辑名称' }));
    fireEvent.change(within(page).getByLabelText(/组织名称/), { target: { value: '新 名称 / group-acl' } });
    fireEvent.click(within(page).getByRole('button', { name: '保存名称' }));

    await waitFor(() => expect(toastText()).toContain('已将组织名称保存为 新 名称 / group-acl'));
    expect(writes(port, 'org.rename')).toEqual([{ spaceId: RENAME_SPACE_ID, name: '新 名称 / group-acl' }]);
    expect(within(page).getByRole('heading', { level: 1, name: '管理组织 · 新 名称 / group-acl' })).toBeTruthy();
  });

  it('copies the actual space ID without displaying the raw org key', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    const previous = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    try {
      const port = backend({
        'org.list': () => orgList([{ org: 'group-acme', name: '显示名称', spaceId: RENAME_SPACE_ID, role: 'owner', current: true }]),
        'orgfs.spaces': () => ({ spaces: [{ space_id: RENAME_SPACE_ID, name: 'group-acme', owner: 'user:me', created_at: '2026-12-09T09:30:00Z' }] }),
      });
      const page = await openManage(port);
      expect(within(page).queryByText('group-acme')).toBeNull();
      fireEvent.click(within(page).getByRole('button', { name: '复制空间 ID' }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(RENAME_SPACE_ID));
    } finally {
      if (previous) Object.defineProperty(navigator, 'clipboard', previous);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('keeps a failed rename draft and marks an unknown result without retrying', async () => {
    const port = backend({
      'org.list': () => orgList([{ org: 'group-acme', name: '旧名称', spaceId: RENAME_SPACE_ID, role: 'owner', current: true }]),
      'orgfs.spaces': () => ({ spaces: [{ space_id: RENAME_SPACE_ID, name: 'group-acme', owner: 'user:me', created_at: '2026-12-09T09:30:00Z' }] }),
      'org.rename': () => { throw domainError('INTERNAL', 'org.rename', 'unknown'); },
    });
    const page = await openManage(port);
    fireEvent.click(within(page).getByRole('button', { name: '编辑名称' }));
    fireEvent.change(within(page).getByLabelText(/组织名称/), { target: { value: '未确认的新名称' } });
    fireEvent.click(within(page).getByRole('button', { name: '保存名称' }));

    expect(await within(page).findByRole('alert')).toHaveClass('ui-notice--warning');
    expect(within(page).getByLabelText(/组织名称/)).toHaveValue('未确认的新名称');
    expect(writes(port, 'org.rename')).toHaveLength(1);
    expect(toastText()).not.toContain('已将组织名称保存为');
  });
});

describe('organisation manage model', () => {
  it('reads a failed re-read over a list without the viewed organisation as an error, not as empty', () => {
    const offers = { invite: true, rename: true, remove: true, createSubOrg: true, deleteOrg: true };
    const failed = { ...UNWIRED_SNAPSHOT, status: 'error' as const, readError: 'INTERNAL', orgs: [] };
    const model = orgManageModel({ snapshot: failed, viewedId: 'group-acme', requestedTab: undefined, detailError: null, sheet: null, offers });
    expect(model.status).toBe('error');
    expect(model.error).toBe('INTERNAL');
    expect(orgManageModel({ snapshot: { ...failed, status: 'ready', readError: null }, viewedId: 'group-acme', requestedTab: undefined, detailError: null, sheet: null, offers }).status)
      .toBe('empty');
  });
});
