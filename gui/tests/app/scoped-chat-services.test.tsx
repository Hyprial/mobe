import { readFileSync } from 'node:fs';
import { ServicesView } from '../../src/features/settings';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../../src/App';
import { COMPACT_QUERY } from '../../src/app/shell/use-compact-layout';
import { connectContractMock } from '../../src/dev/contract-mock';
import type { OrgfsMembersParams, OrgfsMembersResult } from '../../src/client/generated/types';

afterEach(() => vi.unstubAllGlobals());

const declarations = JSON.parse(readFileSync('../contract/daemon-request/openapi.json', 'utf8'))['x-mobe-methods'];
const example = (name: string, kind = 'success', id?: string) => declarations.find((method: { name: string }) => method.name === name)
  ['x-mobe-examples'].find((row: { kind: string; name: string }) => row.kind === kind && (!id || row.name === id)).result;

async function connected(switching = false) {
  const { connection } = await connectContractMock({ scenario: 'success', cases: {
    'onboarding.status': switching ? 'first-run-recorded' : 'authenticated-device-pending', 'org.list': 'multi-org-with-sub-org',
    'orgfs.members': 'mobe-dev-members', 'org.network': 'sub-org-network',
    'user.provider.list': 'accepted', 'user.provider.catalog': 'directory',
    'service.grants': 'empty', 'service.list': 'empty',
  } });
  const invite = vi.fn(connection.client.org.invite);
  const sub: OrgfsMembersResult = example('orgfs.members', 'success', 'sub-org-members');
  const owner = sub.members![0]!;
  const orgfs = {
    ...connection.client.orgfs,
    members: async (params: OrgfsMembersParams) => {
      const roster = params.spaceId === owner.space_id ? sub : await connection.client.orgfs.members(params);
      if (!switching) return roster;
      return { ...roster, members: roster.members!.map(row => ({
        ...row, space_id: params.spaceId, uidRef: row.user === owner.user ? 'u.ou_aaaaaaaaaaaaaaaa' : 'u.ou_bbbbbbbbbbbbbbbb',
      })) };
    },
    spaces: async () => {
      const { spaces = [] } = await connection.client.orgfs.spaces({});
      return { spaces: [...spaces, {
        space_id: owner.space_id, name: 'mobe design', owner: owner.user, created_at: owner.added_at,
      }] };
    },
  };
  const { onboarding } = connection.client;
  const client = {
    ...connection.client, orgfs, org: { ...connection.client.org, invite },
    ...(switching ? { onboarding: { ...onboarding, status: async () => ({ ...await onboarding.status({}), owner: 'alice' }) } } : {}),
  };
  const mount = (generation: string) => <App backend={{ status: 'connected', connection: {
    ...connection, client, descriptor: { ...connection.descriptor, generation },
  } }} />;
  const view = render(mount(connection.descriptor.generation));
  const current = await screen.findByRole('button', { name: '当前组织，点击切换' });
  await waitFor(() => expect(current).toHaveTextContent('mobe dev'));
  return { invite, current, reconnect: () => view.rerender(mount(connection.descriptor.generation + '-new')) };
}

function openNew() {
  fireEvent.click(within(screen.getByRole('toolbar', { name: '工具' })).getByRole('button', { name: '新建' }));
  return within(screen.getByRole('menu', { name: '新建' }));
}

async function switchTo(name: string) {
  fireEvent.click(screen.getByRole('button', { name: '当前组织，点击切换' }));
  const switcher = await screen.findByRole('group', { name: '切换组织' });
  fireEvent.click(within(switcher).getByRole('button', { name }));
  await waitFor(() => expect(screen.getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent(name));
}

it('moves the current organisation shortcut to the toolbar without removing onboarding or invitation controls', async () => {
  const { invite, current } = await connected();
  expect(screen.getByRole('button', { name: '新建对话' })).toHaveTextContent('新建');
  expect(screen.getByRole('button', { name: '新建' })).toBeVisible();
  fireEvent.click(openNew().getByRole('menuitem', { name: /邀请成员.*mobe dev/ }));
  expect(await screen.findByRole('tab', { name: '邀请', selected: true })).toBeVisible();
  expect(current).toHaveTextContent('mobe dev');
  expect(within(screen.getByRole('main')).queryByRole('button', { name: '邀请成员' })).toBeNull();
  expect(within(screen.getByRole('navigation', { name: '侧栏' })).getByRole('button', { name: '邀请成员' })).toBeVisible();
  const card = await screen.findByRole('region', { name: /邀请成员加入 mobe dev/ });
  expect(within(card).getByRole('button', { name: '生成邀请链接' })).toBeEnabled();
  expect(invite).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: '管理入组申请' })).toBeVisible();
});

it('keeps the current invitation reachable in the collapsed toolbar without a duplicate on the members tab', async () => {
  const { invite } = await connected();
  fireEvent.click(openNew().getByRole('menuitem', { name: /邀请成员.*mobe dev/ }));
  fireEvent.click(await screen.findByRole('tab', { name: '成员' }));
  fireEvent.click(screen.getByRole('button', { name: '收起侧栏' }));
  const main = within(screen.getByRole('main'));
  expect(await main.findByRole('button', { name: '编辑组织' })).toBeVisible();
  expect(main.queryAllByRole('button', { name: '邀请成员' })).toHaveLength(0);
  fireEvent.click(openNew().getByRole('menuitem', { name: /邀请成员.*mobe dev/ }));
  expect(await main.findByRole('tab', { name: '邀请', selected: true })).toBeVisible();
  expect(invite).not.toHaveBeenCalled();
});

it('keeps the pinned roster invitation on its own target when the current organisation is different', async () => {
  const { invite, current } = await connected();
  fireEvent.click(current);
  fireEvent.click(await screen.findByRole('button', { name: '组织名册 · mobe design' }));
  const main = within(screen.getByRole('main'));
  expect(await main.findByRole('heading', { name: 'mobe design' })).toBeVisible();
  fireEvent.click(await main.findByRole('button', { name: '邀请成员' }));
  expect(await screen.findByRole('region', { name: /邀请成员加入 mobe design/ })).toBeVisible();
  expect(current).toHaveTextContent('mobe dev');
  expect(invite).not.toHaveBeenCalled();
});

it('keeps a pinned members tab bound to the original organisation across a switch', async () => {
  const { invite, current } = await connected(true);
  fireEvent.click(current);
  fireEvent.click(await screen.findByRole('button', { name: '组织名册 · mobe dev' }));
  const main = within(screen.getByRole('main'));
  const roster = await main.findByRole('tabpanel', { name: '成员' });
  const targeted = within(roster).getByRole('button', { name: '邀请成员' });
  await switchTo('mobe design');
  fireEvent.click(targeted);
  expect(await screen.findByRole('region', { name: /邀请成员加入 mobe dev/ })).toBeVisible();
  expect(current).toHaveTextContent('mobe design');
  expect(invite).not.toHaveBeenCalled();
});

it('keeps the page shortcut when the compact organisation screen hides the toolbar', async () => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query === COMPACT_QUERY, media: query, addEventListener: () => undefined, removeEventListener: () => undefined,
  }));
  const { invite } = await connected();
  fireEvent.click(openNew().getByRole('menuitem', { name: /邀请成员.*mobe dev/ }));
  const main = within(screen.getByRole('main'));
  fireEvent.click(await main.findByRole('tab', { name: '概览' }));
  fireEvent.click(main.getByRole('button', { name: '邀请成员' }));
  expect(await main.findByRole('tab', { name: '邀请', selected: true })).toBeVisible();
  expect(invite).not.toHaveBeenCalled();
});

it.each(['reconnect', 'switch'] as const)('clears a generated invitation after %s even when the same organisation returns', async (action) => {
  const { invite, reconnect } = await connected(action === 'switch');
  const original = invite.getMockImplementation()!;
  invite.mockImplementationOnce(async (input) => ({ ...await original(input), expiresAt: new Date(Date.now() + 60_000).toISOString() }));
  fireEvent.click(openNew().getByRole('menuitem', { name: /邀请成员/ }));
  fireEvent.click(await screen.findByRole('button', { name: '生成邀请链接' }));
  await screen.findByRole('button', { name: '复制链接' });
  if (action === 'reconnect') reconnect();
  else {
    await switchTo('mobe design');
    expect(screen.queryByRole('button', { name: '复制链接' })).toBeNull();
    await switchTo('mobe dev');
  }
  await waitFor(() => expect(screen.queryByRole('button', { name: '复制链接' })).toBeNull());
  expect(await screen.findByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('mobe dev');
  expect(screen.queryByRole('button', { name: '复制链接' })).toBeNull();
  expect(invite).toHaveBeenCalledTimes(1);
});

it('targets the selected sub-organisation and calls the verified invite only on explicit confirmation', async () => {
  const { invite } = await connected(true);
  await switchTo('acme lab');
  expect(openNew().queryByRole('menuitem', { name: /邀请成员/ })).toBeNull();
  fireEvent.keyDown(document, { key: 'Escape' });
  await switchTo('mobe design');
  const menu = openNew();
  expect(menu.queryByRole('menuitem', { name: /mobe dev/ })).toBeNull();
  fireEvent.click(menu.getByRole('menuitem', { name: /邀请成员.*mobe design/ }));
  const card = await screen.findByRole('region', { name: /邀请成员加入 mobe design/ });
  expect(invite).not.toHaveBeenCalled();
  const confirm = within(card).getByRole('button', { name: '生成邀请链接' });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await waitFor(() => expect(invite).toHaveBeenCalledExactlyOnceWith({
    org: 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', verifyAccount: true,
  }));
});

it('returns from organisation settings to the same unsubmitted group form', async () => {
  await connected();
  fireEvent.click(within(screen.getByRole('toolbar', { name: '工具' })).getByRole('button', { name: '新建' }));
  fireEvent.click(screen.getByRole('menuitem', { name: '新建群聊' }));
  fireEvent.change(await screen.findByLabelText('群聊名称'), { target: { value: '校对草稿' } });
  fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
  const organisation = () => within(document.querySelector<HTMLElement>('.org-overview')!);
  fireEvent.click(await organisation().findByRole('button', { name: '返回建群' }));
  expect(await screen.findByLabelText('群聊名称')).toHaveValue('校对草稿');
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  fireEvent.click(screen.getByRole('button', { name: '当前组织，点击切换' }));
  fireEvent.click((await screen.findAllByRole('button', { name: /^组织名册/ }))[0]!);
  expect(await organisation().findByRole('button', { name: '返回对话' })).toBeVisible();
  expect(screen.queryByRole('button', { name: '返回建群' })).toBeNull();
});

it('keeps both creation actions before the current invitation and locates services in the footer', async () => {
  await connected();
  fireEvent.click(within(screen.getByRole('toolbar', { name: '工具' })).getByRole('button', { name: '新建' }));
  expect(screen.getAllByRole('menuitem').map(row => row.textContent)).toEqual(['创建 Agent', '新建群聊', '邀请成员mobe dev']);
  fireEvent.keyDown(document, { key: 'Escape' });
  const services = screen.getByRole('button', { name: '服务' });
  expect(services.closest('.app-sidebar__footer')).not.toBeNull();
  fireEvent.click(services);
  expect(await screen.findByRole('tab', { name: '本机服务', selected: true })).toBeVisible();
  expect(await screen.findByText('模型网关 (model-gateway)')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '共享给组织' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('radio', { name: '某个成员的一台设备', checked: true })).toBeVisible();
  const scope = dialog.getByRole('group', { name: '共享范围' });
  expect(scope).toHaveAccessibleDescription('授权只对所选的这一台设备有效。对方换设备或使用另一台设备时，需要重新授权。');
  const note = dialog.getByText(/需要重新授权/);
  expect(note.compareDocumentPosition(dialog.getByRole('combobox', { name: '选择设备' })))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  fireEvent.click(dialog.getByRole('radio', { name: '整个组织的所有设备' }));
  expect(dialog.queryByText(/需要重新授权/)).toBeNull();
  await waitFor(() => expect(dialog.getByRole('button', { name: '确认共享' })).toBeEnabled());
  for (const name of ['3 天', '7 天', '30 天', '永久']) expect(dialog.getByRole('radio', { name })).toBeEnabled();
  fireEvent.keyDown(document, { key: 'Escape' });
  fireEvent.click(screen.getByRole('tab', { name: '共享给我' }));
  expect(await screen.findByText('还没有收到共享')).toBeVisible();
  for (const name of ['连接', '断开', '使用说明']) {
    expect(screen.queryByRole('button', { name: new RegExp(name) })).not.toBeInTheDocument();
  }
});

it('binds each service action to the corresponding contract row', async () => {
  const { granted, received } = example('service.grants');
  const { services: mappings } = example('service.list');
  const { exposures } = example('network.exposures');
  const pending = async () => false;
  const actions = { onRevoke: vi.fn(pending), onConnect: vi.fn(), onGuide: vi.fn(), onDisconnect: vi.fn(pending) };
  const { rerender } = render(<ServicesView currentOrgId={null} model={{ granted, received, mappings, exposures }} actions={actions} />);
  fireEvent.click(screen.getByRole('button', { name: '撤销' }));
  fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认撤销' })).toBeEnabled());
  expect(actions.onRevoke).toHaveBeenCalledWith(granted[0].org, granted[0].grantId);
  fireEvent.keyDown(document, { key: 'Escape' });
  fireEvent.click(screen.getByRole('tab', { name: '共享给我' }));
  fireEvent.click(screen.getByRole('button', { name: '连接' }));
  expect(actions.onConnect).toHaveBeenCalledWith(received[0].serviceName);
  fireEvent.click(screen.getAllByRole('button', { name: '使用说明' }).at(-1)!);
  expect(actions.onGuide).toHaveBeenCalledWith(mappings[0].name);
  expect(screen.queryByRole('button', { name: '断开' })).not.toBeInTheDocument();
  const empty = example('service.grants', 'empty');
  rerender(<ServicesView currentOrgId={null} model={{ ...empty, mappings, exposures }} actions={actions} />);
  fireEvent.click(screen.getByRole('button', { name: '断开' }));
  fireEvent.click(screen.getByRole('button', { name: '确认断开' }));
  expect(actions.onDisconnect).toHaveBeenCalledWith(mappings[0].name);
});
