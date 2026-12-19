import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { App } from '../../src/App';
import { connectContractMock } from '../../src/dev/contract-mock';

it('#1305 组织所有者从新建直接进入当前组织的邀请入口', async () => {
  const { connection } = await connectContractMock({ scenario: 'success', cases: {
    'onboarding.status': 'authenticated-device-pending', 'org.list': 'multi-org-with-sub-org',
    'orgfs.members': 'mobe-dev-members', 'org.network': 'sub-org-network',
    'user.provider.list': 'accepted', 'user.provider.catalog': 'directory',
    'service.grants': 'empty', 'service.list': 'empty',
  } });
  render(<App backend={{ status: 'connected', connection }} />);
  const current = await screen.findByRole('button', { name: '当前组织，点击切换' });
  await waitFor(() => expect(current).toHaveTextContent('mobe dev'));
  fireEvent.click(screen.getByRole('button', { name: '新建' }));
  const labels = screen.getAllByRole('menuitem').map(el => el.textContent);
  console.info('当前组织 mobe dev，新建菜单', labels);
  const entry = screen.queryByRole('menuitem', { name: /邀请成员/ });
  expect(entry, '新建菜单缺少邀请成员').not.toBeNull();
  expect(entry).toBeVisible();
  fireEvent.click(entry!);
  await waitFor(() => {
    const dialog = screen.queryByRole('dialog', { name: /邀请成员加入.*mobe dev/ });
    if (dialog) return expect(dialog).toBeVisible();
    expect(screen.getByRole('tab', { name: '邀请', selected: true })).toBeVisible();
    expect(screen.getByRole('button', { name: '生成邀请链接' })).toBeEnabled();
    expect(current).toHaveTextContent('mobe dev');
  });
});
