import { fireEvent, screen } from '@testing-library/react';
import { feedModule } from '../../../src/app/routes/feed';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

function mount(page: 'feed' | 'notifications') {
  const list = vi.fn();
  const ctx = {
    shell: { navigate: vi.fn(), closePopover: vi.fn(), toast: vi.fn(), currentOrgId: null },
    capabilities: {}, ports: { feed: { list }, notifications: { list } }, state: {},
    canCall: () => false, authenticated: true, route: { page },
  };
  renderWithNotifications(<>{feedModule.pages[page]!(ctx as never)}</>);
  return list;
}

it('keeps filters without claiming an empty feed or calling a refused list', () => {
  const list = mount('feed');
  fireEvent.click(screen.getByRole('button', { name: '筛选' }));
  fireEvent.click(screen.getByText('我的收藏'));
  expectUnavailableToast('动态暂不可用。');
  expect(screen.getByRole('button', { name: '查看动态' })).toBeEnabled();
  expect(list).not.toHaveBeenCalled();
});

it('offers a notifications read without reporting an empty inbox', () => {
  const list = mount('notifications');
  fireEvent.click(screen.getByRole('button', { name: '查看通知' }));
  expectUnavailableToast('通知暂不可用。');
  expect(screen.queryByText('暂无通知')).toBeNull();
  expect(list).not.toHaveBeenCalled();
});
