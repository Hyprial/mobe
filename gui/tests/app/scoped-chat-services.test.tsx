import { readFileSync } from 'node:fs';
import { ServicesView } from '../../src/features/settings';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { App } from '../../src/App';
import { connectContractMock } from '../../src/dev/contract-mock';

async function connected() {
  const { connection } = await connectContractMock({ scenario: 'success', cases: {
    'onboarding.status': 'authenticated-device-pending', 'org.list': 'multi-org-with-sub-org',
    'orgfs.members': 'mobe-dev-members', 'org.network': 'sub-org-network',
    'user.provider.list': 'accepted', 'user.provider.catalog': 'directory',
    'service.grants': 'empty', 'service.list': 'empty',
  } });
  render(<App backend={{ status: 'connected', connection }} />);
  await screen.findByRole('button', { name: '当前组织，点击切换' });
}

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

it('limits global creation to entities and locates services in the footer', async () => {
  await connected();
  fireEvent.click(within(screen.getByRole('toolbar', { name: '工具' })).getByRole('button', { name: '新建' }));
  expect(screen.getAllByRole('menuitem').map(row => row.textContent)).toEqual(['创建 Agent', '新建群聊']);
  fireEvent.keyDown(document, { key: 'Escape' });
  const services = screen.getByRole('button', { name: '服务' });
  expect(services.closest('.app-sidebar__footer')).not.toBeNull();
  fireEvent.click(services);
  expect(await screen.findByRole('tab', { name: '本机服务', selected: true })).toBeVisible();
  expect(await screen.findByText('模型网关 (model-gateway)')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '共享给组织' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('radio', { name: '整个组织' }));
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
  const declarations = JSON.parse(readFileSync('../contract/daemon-request/openapi.json', 'utf8'))['x-mobe-methods'];
  const example = (name: string, kind = 'success') => declarations.find((method: { name: string }) => method.name === name)
    ['x-mobe-examples'].find((row: { kind: string }) => row.kind === kind).result;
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
