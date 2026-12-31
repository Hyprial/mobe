import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createOrgLiveSource } from '../../../src/features/org';
import { orgBackendFor } from '../../support/org-backend';
import {
  createResult,
  domainError,
  harnessRoute,
  harnessShell,
  harnessViewedOrg,
  joinResult,
  JOIN_SPACE_ID,
  notServed,
  orgList,
  orgPortDouble,
  renderOrgShell,
  sidebar,
  type OrgRow,
} from '../../support/org/shell-harness';

const TREE: readonly OrgRow[] = [
  { org: 'group-acme', role: 'owner', current: true },
  { org: 'group-beta', role: null },
  { org: 'group-acme-design', role: 'member', parent: 'group-acme' },
];

function listing(rows: readonly OrgRow[]) {
  const state = { rows };
  const self = { owner: 'test@example.invalid', deviceId: 'device-a' };
  const port = orgPortDouble((method, params) => {
    if (method === 'org.list') return orgList(state.rows);
    if (method === 'targets') return { targets: [] };
    if (method === 'org.network') {
      const org = String(params.org);
      return { orgs: [org], directory: { [org]: [self] }, self, unavailableOrgs: [], dataProblems: [] };
    }
    if (method === 'orgfs.members') {
      const user = 'user:' + self.owner;
      return { members: [{ space_id: params.spaceId, user, uidRef: 'u.ou_aaaaaaaaaaaaaaaa', mode: 'rw', added_by: user, added_at: '2026-12-09T09:30:00Z' }] };
    }
    return notServed(method);
  });
  return { port, state };
}

async function pill(): Promise<HTMLElement> {
  return within(sidebar()).findByRole('button', { name: '当前组织，点击切换' });
}

async function openSwitcher(): Promise<HTMLElement> {
  fireEvent.click(await pill());
  return screen.findByRole('group', { name: '切换组织' });
}

function rowOf(switcher: HTMLElement, name: string): HTMLElement {
  const row = within(switcher).getAllByRole('listitem').find((item) => item.dataset.org === name);
  if (!row) throw new Error(`no switcher row for ${name}`);
  return row;
}

describe('the organisation pill', () => {
  it('names the viewed organisation and opens the switcher', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);

    const trigger = await pill();
    expect(trigger).toHaveTextContent('acme');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    const switcher = await openSwitcher();
    expect(within(switcher).getByRole('heading', { name: '你所在的组织' })).toBeInTheDocument();
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
  });

  it('opens the invitation input over the workspace and cancels without writing', async () => {
    const { port } = listing([]);
    await renderOrgShell(port);

    const before = harnessRoute();
    fireEvent.click(await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    const input = within(dialog).getByLabelText('邀请码或邀请链接');
    fireEvent.change(input, { target: { value: 'v4.example' } });
    expect(within(dialog).getByText(/向组织提供当前账号和设备证明/)).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(dialog).not.toBeInTheDocument();
    expect(harnessRoute()).toEqual(before);
    expect(port.calls.filter(call => call.method.startsWith('org.join'))).toHaveLength(0);
    expect(within(sidebar()).getByRole('button', { name: '加入 / 创建组织' })).toHaveFocus();
    expect(within(sidebar()).queryByRole('button', { name: '当前组织，点击切换' })).toBeNull();
  });

  it('keeps creation available when invitations are not supported', async () => {
    const { port } = listing([]);
    const orgSource = createOrgLiveSource(orgBackendFor(port), method =>
      method.startsWith('org.join') ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
    await renderOrgShell(port, { capabilities: { orgSource } });
    fireEvent.click(await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' }));
    expect(await screen.findByLabelText('组织名称')).toBeVisible();
  });

  it('draws nothing without an organisation source', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port, { capabilities: { orgSource: undefined } });

    expect(within(sidebar()).queryByRole('button', { name: '当前组织，点击切换' })).toBeNull();
    expect(within(sidebar()).queryByRole('button', { name: '加入 / 创建组织' })).toBeNull();
  });
});

describe('current organisation invitation shortcut', () => {
  const trigger = () => within(sidebar()).queryByRole('button', { name: '新建' });

  it.each(['empty', 'member', 'unknown role', 'waiting for sync', 'not authority', 'hidden', 'refused'] as const)(
    'does not open an invite when the current organisation is %s', async reason => {
      const port = orgPortDouble(method => {
        if (method === 'targets') return { targets: [] };
        if (method !== 'org.list') return notServed(method);
        const result = orgList(reason === 'empty' ? [] : [{ org: 'group-acme', current: true,
          role: reason === 'member' ? 'member' : reason === 'unknown role' ? null : 'owner' }]);
        return { ...result, orgs: result.orgs.map(org => ({ ...org,
          ...(reason === 'waiting for sync' ? { state: 'waiting-for-sync' } : {}),
          ...(reason === 'not authority' ? { authorityDevice: false } : {}),
        })) };
      });
      const orgSource = createOrgLiveSource(orgBackendFor(port), method =>
        reason === 'refused' && method === 'org.invite' ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
      await renderOrgShell(port, { capabilities: { orgSource }, hiddenPages: reason === 'hidden' ? ['org'] : [] });
      if (reason === 'empty') await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' });
      else await pill();
      expect(trigger()).toBeNull();
      expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(0);
    },
  );

  it('drops the original invite card if the currently viewed owner organisation changes', async () => {
    const rows = orgList([{ org: 'group-acme', role: 'owner', current: true }, { org: 'group-beta', role: 'owner' }]);
    const self = { owner: 'test@example.invalid', deviceId: 'dev-a' };
    const user = 'user:' + self.owner;
    const port = orgPortDouble((method, { org, spaceId }) => {
      if (method === 'org.list') return rows;
      if (method === 'targets') return { targets: [] };
      if (method === 'org.network') return {
        orgs: [org], unavailableOrgs: [], dataProblems: [], directory: { [String(org)]: [self] }, self,
      };
      if (method === 'orgfs.spaces') return {
        spaces: rows.orgs.map(row => ({ space_id: row.spaceId, name: row.name, created_at: '1', owner: user })),
      };
      if (method === 'orgfs.members') return {
        members: [{ space_id: spaceId, user, uidRef: 'u.ou_aaaaaaaaaaaaaaaa', mode: 'rw', added_by: user, added_at: '1' }],
      };
      return notServed(method);
    });
    await renderOrgShell(port);
    await pill();
    const shell = harnessShell();
    fireEvent.click(trigger()!);
    fireEvent.click(screen.getByRole('menuitem', { name: /邀请成员.*acme/ }));
    await screen.findByRole('region', { name: /邀请成员加入 acme/ });
    act(() => shell.setCurrentOrgId('group-beta'));
    await waitFor(() => expect(harnessViewedOrg()).toBe('group-beta'));
    await screen.findByRole('tab', { name: '邀请', selected: true });
    expect(screen.queryByRole('region', { name: /邀请成员加入 acme/ })).toBeNull();
    expect(await screen.findByRole('region', { name: /邀请成员加入 beta/ })).toBeVisible();
    act(() => shell.setCurrentOrgId(null));
    expect(harnessViewedOrg()).toBe('group-beta');
    fireEvent.click(within(await openSwitcher()).getByRole('button', { name: 'acme' }));
    await waitFor(() => expect(harnessViewedOrg()).toBeNull());
    expect(await screen.findByRole('region', { name: /邀请成员加入 acme/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: '复制链接' })).toBeNull();
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(0);
  });
});

describe('the organisation switcher', () => {
  it('opens the selected roster for a member without granting management rights', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    const row = rowOf(switcher, 'group-acme-design');
    fireEvent.click(within(row).getByRole('button', { name: '查看 acme-design' }));
    await waitFor(() => expect(harnessRoute()).toMatchObject({ page: 'org', orgId: 'group-acme-design', tab: 'members' }));
    expect(screen.queryByRole('heading', { name: '你所在的组织' })).toBeNull();
  });

  it('lists the tree with role subtitles, marks the viewed row and offers manage to owners only', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();

    const rows = within(switcher).getAllByRole('listitem');
    expect(rows.map((row) => [row.dataset.org, row.dataset.depth])).toEqual([
      ['group-acme', '0'], ['group-acme-design', '1'], ['group-beta', '0'],
    ]);
    expect(rowOf(switcher, 'group-acme')).toHaveTextContent('所有者 · OrgFS 空间');
    expect(within(rowOf(switcher, 'group-acme')).getByRole('button', { name: 'acme' })).toHaveAccessibleDescription('所有者 · OrgFS 空间');
    expect(within(rowOf(switcher, 'group-acme-design')).getByRole('button', { name: 'acme-design' }))
      .toHaveAccessibleDescription('成员 · OrgFS 空间 acme 的子组织');
    expect(rowOf(switcher, 'group-beta')).toHaveTextContent('角色未确认');
    expect(within(rowOf(switcher, 'group-acme')).getByRole('button', { name: 'acme' })).toHaveAttribute('aria-current', 'true');
    expect(within(rowOf(switcher, 'group-beta')).getByRole('button', { name: 'beta' })).not.toHaveAttribute('aria-current');
    expect(within(rowOf(switcher, 'group-acme')).getByRole('button', { name: '管理 acme' })).toBeInTheDocument();
    expect(within(rowOf(switcher, 'group-acme-design')).queryByRole('button', { name: /^管理/ })).toBeNull();
    expect(within(rowOf(switcher, 'group-beta')).queryByRole('button', { name: /^管理/ })).toBeNull();
  });

  it('discloses sub-organisations without selecting, and leaves leaf rows unchanged', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    const before = port.calls.length;
    const names = (orgId: string) => within(rowOf(switcher, orgId)).getAllByRole('button').map((button) => button.getAttribute('aria-label'));

    expect(names('group-acme')).toEqual(['acme 的子组织', 'acme', '组织名册 · acme', '管理 acme']);
    expect(names('group-acme-design')).toEqual(['acme-design', '查看 acme-design']);
    expect(names('group-beta')).toEqual(['beta', '组织名册 · beta']);
    const toggle = within(rowOf(switcher, 'group-acme')).getByRole('button', { name: 'acme 的子组织' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle.getAttribute('aria-controls')).toBe(rowOf(switcher, 'group-acme-design').id);

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAccessibleName('acme 的子组织');
    expect(switcher.querySelector('[data-org="group-acme-design"]')).not.toBeVisible();
    expect(within(switcher).getAllByRole('listitem').map((row) => row.dataset.org)).toEqual(['group-acme', 'group-beta']);
    expect(screen.getByRole('group', { name: '切换组织' })).toBe(switcher);
    expect(harnessViewedOrg()).toBeNull();
    expect(harnessRoute()).toEqual({ page: 'feed' });

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(rowOf(switcher, 'group-acme-design')).toBeVisible();
    expect(port.calls.slice(before)).toEqual([]);
  });

  it('marks each level for indent and draws guides that continue past deeper rows to later siblings', async () => {
    const { port } = listing([
      { org: 'group-acme', role: 'owner', current: true },
      { org: 'group-acme-design', role: 'member', parent: 'group-acme' },
      { org: 'group-acme-design-web', role: 'member', parent: 'group-acme-design' },
      { org: 'group-acme-ops', role: 'member', parent: 'group-acme' },
      { org: 'group-beta', role: null },
    ]);
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    const shape = (orgId: string) => {
      const row = rowOf(switcher, orgId);
      return {
        depth: row.style.getPropertyValue('--org-depth'),
        first: row.classList.contains('org-switcher__row--first-child'),
        elbow: row.querySelectorAll('.org-switcher__guide--elbow').length,
        rails: [...row.querySelectorAll<HTMLElement>('.org-switcher__guide--rail')].map((rail) => rail.style.getPropertyValue('--org-guide-level')),
        hidden: [...row.querySelectorAll('.org-switcher__guide')].every((guide) => guide.getAttribute('aria-hidden') === 'true'),
      };
    };

    expect(shape('group-acme')).toEqual({ depth: '0', first: false, elbow: 0, rails: [], hidden: true });
    expect(shape('group-acme-design')).toEqual({ depth: '1', first: true, elbow: 1, rails: ['1'], hidden: true });
    expect(shape('group-acme-design-web')).toEqual({ depth: '2', first: true, elbow: 1, rails: ['1'], hidden: true });
    expect(shape('group-acme-ops')).toEqual({ depth: '1', first: false, elbow: 1, rails: [], hidden: true });
    expect(shape('group-beta')).toEqual({ depth: '0', first: false, elbow: 0, rails: [], hidden: true });
    expect(within(rowOf(switcher, 'group-acme-design')).getAllByRole('button').map((button) => button.getAttribute('aria-label')))
      .toEqual(['acme-design 的子组织', 'acme-design', '查看 acme-design']);
  });

  it('keeps the current organisation when the target role is unknown', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    const before = port.calls.length;
    fireEvent.click(within(rowOf(switcher, 'group-beta')).getByRole('button', { name: 'beta' }));
    expect(await within(switcher).findByRole('alert')).toHaveTextContent('无法切换组织');
    expect(harnessViewedOrg()).toBeNull();
    expect(await pill()).toHaveTextContent('acme');
    expect(port.calls.slice(before)).toEqual([]);
  });

  it('checks only the intended membership before switching without a daemon write', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    const before = port.calls.length;
    fireEvent.click(within(rowOf(switcher, 'group-acme-design')).getByRole('button', { name: 'acme-design' }));

    await waitFor(() => expect(screen.queryByRole('group', { name: '切换组织' })).toBeNull());
    expect(harnessViewedOrg()).toBe('group-acme-design');
    expect(await pill()).toHaveTextContent('acme-design');
    expect(port.calls.slice(before)).toEqual([
      { method: 'org.list', params: {} },
      { method: 'org.network', params: { org: 'group-acme-design' } },
      { method: 'orgfs.members', params: { spaceId: 'space-group-acme-design' } },
    ]);
    expect(port.calls.some((call) => call.method === 'org.use')).toBe(false);
    expect(harnessRoute()).toEqual({ page: 'feed' });
  });

  it('selects duplicate display names by their stable organisation IDs', async () => {
    const { port } = listing([
      { org: 'group-one', name: '相同名称', role: 'owner', current: true },
      { org: 'group-two', name: '相同名称', role: 'member' },
    ]);
    await renderOrgShell(port);
    const switcher = await openSwitcher();

    fireEvent.click(within(rowOf(switcher, 'group-two')).getByRole('button', { name: '相同名称' }));

    await waitFor(() => expect(harnessViewedOrg()).toBe('group-two'));
    expect(await pill()).toHaveTextContent('相同名称');
  });

  it('selecting the daemon current organisation writes null', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    act(() => harnessShell().setCurrentOrgId('group-beta'));
    const switcher = await openSwitcher();

    fireEvent.click(within(rowOf(switcher, 'group-acme')).getByRole('button', { name: 'acme' }));

    await waitFor(() => expect(harnessViewedOrg()).toBeNull());
    expect(await pill()).toHaveTextContent('acme');
  });

  it('manage opens the manage page of that organisation', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();

    fireEvent.click(within(rowOf(switcher, 'group-acme')).getByRole('button', { name: '管理 acme' }));

    await waitFor(() => expect(harnessRoute()).toEqual({ page: 'org-manage', orgId: 'group-acme' }));
    expect(screen.queryByRole('group', { name: '切换组织' })).toBeNull();
  });

  it('join or create opens the organisation dialog', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    const switcher = await openSwitcher();

    fireEvent.click(within(switcher).getByRole('button', { name: '加入或创建组织' }));

    expect(await screen.findByRole('dialog', { name: '加入或创建组织' })).toBeInTheDocument();
  });
});

describe('the shell organisation follows the list', () => {
  it('writes null when a refresh no longer lists the viewed organisation', async () => {
    const { port, state } = listing(TREE);
    await renderOrgShell(port);
    act(() => harnessShell().setCurrentOrgId('group-beta'));
    expect(await pill()).toHaveTextContent('beta');

    state.rows = TREE.filter((row) => row.org !== 'group-beta');
    fireEvent.click(screen.getByRole('button', { name: '探针刷新' }));

    await waitFor(() => expect(harnessViewedOrg()).toBeNull());
    expect(await pill()).toHaveTextContent('acme');
  });

  it('writes the created organisation and opens its page', async () => {
    const { port, state } = listing(TREE);
    port.handler = (method, params) => {
      if (method === 'org.create') {
        state.rows = [...TREE, { org: 'group-new', role: 'owner' }];
        return createResult('group-new', { spaceId: String(params.spaceId) });
      }
      if (method === 'org.list') return orgList(state.rows);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    act(() => harnessShell().openPopover('org-dialog'));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });

    fireEvent.change(within(dialog).getByLabelText('组织名称'), { target: { value: 'new' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '创建组织' }));

    await waitFor(() => expect(harnessViewedOrg()).toBe('group-new'));
    expect(harnessRoute()).toEqual({ page: 'org', orgId: 'group-new' });
  });

  it.each(['完成', '关闭'])('preserves the work page on %s after a verified join', async close => {
    const { port, state } = listing([]);
    const key = 'group-' + JOIN_SPACE_ID;
    port.handler = method => {
      if (method === 'org.join') {
        state.rows = [{ org: key, name: 'partner', role: 'member', spaceId: JOIN_SPACE_ID }];
        return joinResult(key);
      }
      if (method === 'org.list') return orgList(state.rows);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    const before = harnessRoute();
    const workspace = screen.getByRole('heading', { name: '探针页' });
    fireEvent.click(await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: 'v4.example' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    expect(await within(dialog).findByText('已加入 partner')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: close }));
    await waitFor(() => expect(harnessViewedOrg()).toBe(key));
    expect(dialog).not.toBeInTheDocument();
    expect(harnessRoute()).toEqual(before);
    expect(workspace).toBeVisible();
    expect(await pill()).toHaveAccessibleDescription('partner');
    expect(await pill()).toHaveFocus();
    expect(port.calls.filter(call => call.method.startsWith('org.join')).map(call => call.method)).toEqual(['org.join']);
  });

  it('waits for the joined organisation name without reading the previous roster or joining twice', async () => {
    const { port, state } = listing(TREE);
    const key = 'group-' + JOIN_SPACE_ID;
    port.handler = method => {
      if (method === 'org.join') return joinResult(key);
      if (method === 'org.list') return orgList(state.rows);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    const switcher = await openSwitcher();
    fireEvent.click(within(switcher).getByRole('button', { name: '加入或创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    const before = port.calls.length;
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: 'v4.example' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    await within(dialog).findByRole('button', { name: '完成' });
    const reads = () => port.calls.slice(before).filter(call => call.method === 'orgfs.members');
    expect(reads()).toHaveLength(0);
    expect(within(dialog).getByText('已加入组织，名称同步中')).toBeVisible();
    state.rows = [...TREE, { org: key, spaceId: JOIN_SPACE_ID, name: 'partner', role: 'member' }];
    fireEvent.click(within(dialog).getByRole('button', { name: '重新读取组织名称' }));
    expect(await within(dialog).findByText('已加入 partner')).toBeVisible();
    expect(reads().map(call => call.params.spaceId)).toEqual([JOIN_SPACE_ID]);
    expect(within(dialog).queryByRole('button', { name: '重新读取组织名称' })).toBeNull();
    fireEvent.click(within(dialog).getByRole('button', { name: '完成' }));
    await waitFor(() => expect(harnessViewedOrg()).toBe(key));
    expect(port.calls.filter(call => call.method === 'org.join')).toHaveLength(1);
  });

  it('selects the organisation and refocuses its switcher on the same page after device invitation confirmation', async () => {
    const { port, state } = listing(TREE);
    port.handler = (method) => {
      if (method === 'org.join.preview') {
        return { name: 'partner', spaceId: JOIN_SPACE_ID, expiresAtMs: Date.now() + 60_000, operationId: 'synthetic' };
      }
      if (method === 'org.join.confirm') {
        state.rows = [...TREE, { org: 'group-' + JOIN_SPACE_ID, name: 'partner', spaceId: JOIN_SPACE_ID }];
        return joinResult('group-' + JOIN_SPACE_ID);
      }
      if (method === 'org.list') return orgList(state.rows);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    const before = harnessRoute();
    const workspace = screen.getByRole('heading', { name: '探针页' });
    const switcher = await openSwitcher();
    fireEvent.click(within(switcher).getByRole('button', { name: '加入或创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: 'v3.example-only' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '核对组织' }));
    fireEvent.click(await within(dialog).findByRole('button', { name: '确认加入' }));

    await waitFor(() => expect(harnessViewedOrg()).toBe('group-' + JOIN_SPACE_ID));
    expect(harnessRoute()).toEqual(before);
    expect(dialog).not.toBeInTheDocument();
    expect(workspace).toBeVisible();
    expect(await pill()).toHaveAccessibleDescription('partner');
    expect(await pill()).toHaveFocus();
    expect(port.calls.filter(call => call.method.startsWith('org.join')).map(call => call.method)).toEqual(['org.join.preview', 'org.join.confirm']);
    expect(port.calls.filter(call => call.method === 'org.use')).toHaveLength(0);
  });

  it('keeps a missing membership unconfirmed across manual refresh', async () => {
    const { port } = listing([]);
    port.handler = method => {
      if (method === 'org.join') throw domainError('TIMEOUT', 'org.join', 'unknown');
      if (method === 'org.list') return orgList([]);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    fireEvent.click(await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: 'v4.example' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    const check = await within(dialog).findByRole('button', { name: '核对组织列表' });
    const before = port.calls.length;
    fireEvent.click(check);
    expect(await within(dialog).findByText(/组织列表为空/)).toBeVisible();
    expect(port.calls.slice(before).filter(call => call.method === 'org.list')).toHaveLength(1);
    expect(port.calls.filter(call => call.method === 'org.join')).toHaveLength(1);
    expect(within(dialog).queryByText('完成')).toBeNull();
  });

  it.each([true, false])('reads only the chosen roster after a lost reply (existing organisation=%s)', async existing => {
    const { port, state } = listing(existing ? TREE.slice(0, 1) : []);
    const key = 'group-' + JOIN_SPACE_ID;
    const read = port.handler;
    let offline = true;
    port.handler = (method, params) => {
      if (method === 'orgfs.members' && offline) throw domainError('TIMEOUT', method, 'unknown');
      if (method === 'org.network' || method === 'orgfs.members') return read(method, params);
      if (method === 'org.join') {
        state.rows = [...state.rows, { org: key, name: 'partner', role: 'member', spaceId: JOIN_SPACE_ID }];
        throw domainError('TIMEOUT', 'org.join', 'unknown');
      }
      if (method === 'org.list') return orgList(state.rows);
      if (method === 'targets') return { targets: [] };
      return notServed(method);
    };
    await renderOrgShell(port);
    if (existing) {
      const switcher = await openSwitcher();
      fireEvent.click(within(switcher).getByRole('button', { name: '加入或创建组织' }));
    } else {
      fireEvent.click(await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' }));
    }
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    const before = port.calls.length;
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: 'v4.example' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    expect(await within(dialog).findByText(/结果未知.*组织列表/)).toBeVisible();
    expect(within(dialog).queryByText('完成')).toBeNull();
    const reads = () => port.calls.slice(before).filter(call => call.method === 'orgfs.members');
    expect(reads()).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: '核对组织列表' }));
    const list = await screen.findByRole('group', { name: '切换组织' });
    const row = within(rowOf(list, key));
    const verify = row.getByRole('button', { name: '核实名册' });
    const page = harnessRoute();
    fireEvent.click(verify);
    expect(await row.findByText(/^待核实/)).toBeVisible();
    expect(row.queryByText(/^已加入/)).toBeNull();
    expect(reads()).toHaveLength(1);
    offline = false;
    fireEvent.click(verify);
    expect(await row.findByText(/^已核实所选组织的当前成员资格，原邀请结果仍未知/)).toBeVisible();
    expect(row.queryByText(/^待核实/)).toBeNull();
    expect(reads()).toHaveLength(2);
    expect(harnessRoute()).toEqual(page);
    fireEvent.click(row.getByRole('button', { name: '查看 partner' }));
    await waitFor(() => expect(reads().some(call => call.params.spaceId === JOIN_SPACE_ID)).toBe(true));
    expect(reads().every(call => call.params.spaceId === JOIN_SPACE_ID)).toBe(true);
    expect(port.calls.filter(call => call.method === 'org.join')).toHaveLength(1);
  });
});

describe('the account menu organisation line', () => {
  it('names the role and the viewed organisation', async () => {
    const { port } = listing(TREE);
    await renderOrgShell(port);
    await pill();

    fireEvent.click(within(sidebar()).getByRole('button', { name: '我的账号' }));
    expect(await within(sidebar()).findByText('所有者 · acme')).toBeInTheDocument();
    act(() => harnessShell().setCurrentOrgId('group-beta'));
    expect(await within(sidebar()).findByText('角色未确认 · beta')).toBeInTheDocument();
  });

  it('says there is no organisation for an empty list', async () => {
    const { port } = listing([]);
    await renderOrgShell(port);
    await within(sidebar()).findByRole('button', { name: '加入 / 创建组织' });

    fireEvent.click(within(sidebar()).getByRole('button', { name: '我的账号' }));
    expect(await within(sidebar()).findByText('还没有组织')).toBeInTheDocument();
  });
});
