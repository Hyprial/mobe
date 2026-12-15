import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { Sidebar, type SidebarProps } from '../../src/app/shell/Sidebar';
import type { ShellPopover } from '../../src/state/routes';

function base(overrides: Partial<SidebarProps> = {}): SidebarProps {
  return {
    collapsed: false,
    onToggleCollapsed: vi.fn(),
    theme: 'light',
    onToggleTheme: vi.fn(),
    popover: null,
    onPopover: vi.fn(),
    hasPopover: () => false,
    renderPopover: () => null,
    notificationsUnread: 0,
    plusItems: [],
    account: { name: 'Alice', orgLine: null, onSettings: vi.fn() },
    feed: { shown: true, current: false, unread: 0, onOpen: vi.fn() },
    device: { shown: true, label: null, current: false, onOpen: vi.fn() },
    ...overrides,
  };
}

function Stateful(props: Partial<SidebarProps>) {
  const [popover, setPopover] = useState<ShellPopover | null>(null);
  return <Sidebar {...base(props)} popover={popover} onPopover={setPopover} />;
}

describe('sidebar', () => {
  it('shows only the always-present tools when no module supplies slots', () => {
    render(<Sidebar {...base()} />);
    const toolbar = screen.getByRole('toolbar', { name: '工具' });
    expect(within(toolbar).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(['切换到深色', '收起侧栏']);
    expect(screen.getByRole('button', { name: '我的账号' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '动态' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '设备' })).toBeInTheDocument();
  });

  it('names the theme toggle after the theme it switches to', async () => {
    const onToggleTheme = vi.fn();
    render(<Sidebar {...base({ theme: 'dark', onToggleTheme })} />);
    await userEvent.click(screen.getByRole('button', { name: '切换到浅色' }));
    expect(onToggleTheme).toHaveBeenCalledTimes(1);
  });

  it('shows search and notifications when their popovers exist, with the unread count', async () => {
    render(<Stateful hasPopover={(p) => p === 'search' || p === 'notifications'} notificationsUnread={2}
      renderPopover={(p) => <p>{`弹层 ${p}`}</p>} />);
    await userEvent.click(screen.getByRole('button', { name: '通知，2 条未读' }));
    expect(screen.getByText('弹层 notifications')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '搜索' }));
    expect(screen.queryByText('弹层 notifications')).toBeNull();
    expect(screen.getByText('弹层 search')).toBeInTheDocument();
  });

  it('opens the ＋ menu and closes it with Escape, returning focus', async () => {
    const onSelect = vi.fn();
    render(<Stateful plusItems={[{ id: 'chat-new', label: '新对话', onSelect }]} />);
    const trigger = screen.getByRole('button', { name: '新建' });
    await userEvent.click(trigger);
    expect(screen.getByRole('menuitem', { name: '新对话' })).toHaveFocus();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('menu', { name: '新建' })).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('closes a popover on a press outside', async () => {
    render(<div><Stateful plusItems={[{ id: 'a', label: 'A', onSelect: vi.fn() }]} /><p>外面</p></div>);
    await userEvent.click(screen.getByRole('button', { name: '新建' }));
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await userEvent.click(screen.getByText('外面'));
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('hides the ＋ button when no item is available', () => {
    render(<Sidebar {...base()} />);
    expect(screen.queryByRole('button', { name: '新建' })).toBeNull();
  });

  it('renders the module slots in the middle', () => {
    render(<Sidebar {...base({ mobeCard: <p>mobe 卡片</p>, orgPill: <p>组织胶囊</p>, recents: <p>最近列表</p> })} />);
    expect(screen.getByText('mobe 卡片')).toBeInTheDocument();
    expect(screen.getByText('组织胶囊')).toBeInTheDocument();
    expect(screen.getByText('最近列表')).toBeInTheDocument();
  });

  it('keeps only the tools when collapsed', async () => {
    const onToggleCollapsed = vi.fn();
    render(<Sidebar {...base({ collapsed: true, onToggleCollapsed, recents: <p>最近列表</p> })} />);
    expect(screen.queryByText('最近列表')).toBeNull();
    expect(screen.queryByRole('button', { name: '我的账号' })).toBeNull();
    const expand = screen.getByRole('button', { name: '展开侧栏' });
    expect(expand).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(expand);
    expect(onToggleCollapsed).toHaveBeenCalledTimes(1);
  });

  it('draws no organisation line until a slice supplies one', async () => {
    render(<Stateful account={{ name: 'Alice', orgLine: null, onSettings: vi.fn() }} />);
    await userEvent.click(screen.getByRole('button', { name: '我的账号' }));
    expect(screen.getByText('Alice')).toBeInTheDocument();
    expect(document.querySelector('.app-account-menu__line')).toBeNull();
    expect(screen.queryByText(/还没有组织|个人账号/)).toBeNull();
    expect(screen.queryByRole('menuitem', { name: '退出本机登录' })).toBeNull();
  });

  it('shows the organisation line a slice supplies', async () => {
    render(<Stateful account={{ name: 'Alice', orgLine: '星野研究所', onSettings: vi.fn() }} />);
    await userEvent.click(screen.getByRole('button', { name: '我的账号' }));
    expect(document.querySelector('.app-account-menu__line')).toHaveTextContent('星野研究所');
  });

  it('focuses the first action when the signed-in account arrives after keyboard open', async () => {
    const user = userEvent.setup();
    const account = { name: '我的账号', orgLine: null, onSettings: vi.fn() };
    const { rerender } = render(<Stateful account={account} />);
    const trigger = screen.getByRole('button', { name: '我的账号' });
    trigger.focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('menu', { name: '账号' })).toBeVisible();
    expect(screen.queryByRole('menuitem')).toBeNull();
    rerender(<Stateful account={{ ...account, onLogout: vi.fn() }} />);
    expect(screen.getByRole('menuitem', { name: '退出本机登录' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
  });

  it('keeps focus on settings if the user moved there before account actions arrived', async () => {
    const user = userEvent.setup();
    const account = { name: '我的账号', orgLine: null, onSettings: vi.fn() };
    const { rerender } = render(<Stateful account={account} />);
    screen.getByRole('button', { name: '我的账号' }).focus();
    await user.keyboard('{Enter}{Tab}');
    const settings = screen.getByRole('button', { name: '用户设置' });
    expect(settings).toHaveFocus();
    rerender(<Stateful account={{ ...account, onLogout: vi.fn() }} />);
    expect(screen.getByRole('menuitem', { name: '退出本机登录' })).toBeVisible();
    expect(settings).toHaveFocus();
  });

  it('opens the account menu with settings, organisation line and logout', async () => {
    const onSettings = vi.fn();
    const onLogout = vi.fn();
    render(<Stateful account={{ name: 'Alice', orgLine: '个人账号 · 还没有组织', onSettings, onLogout }} />);
    await userEvent.click(screen.getByRole('button', { name: '我的账号' }));
    expect(screen.getByText('个人账号 · 还没有组织')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '用户设置' })).toHaveTextContent('设置');
    expect(screen.queryByRole('menuitem', { name: '用户设置' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '用户设置' }));
    expect(onSettings).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });

  it('names feed unread as a count or a dot, and hides the feed when unavailable', () => {
    const { rerender } = render(<Sidebar {...base({ feed: { shown: true, current: true, unread: 3, onOpen: vi.fn() } })} />);
    expect(screen.getByRole('button', { name: '动态，3 条未读' })).toHaveAttribute('aria-current', 'page');
    rerender(<Sidebar {...base({ feed: { shown: true, current: false, unread: true, onOpen: vi.fn() } })} />);
    expect(screen.getByRole('button', { name: '动态，有未读动态' })).toBeInTheDocument();
    rerender(<Sidebar {...base({ feed: { shown: false, current: false, unread: 0, onOpen: vi.fn() } })} />);
    expect(screen.queryByRole('button', { name: /动态/ })).toBeNull();
  });

  it('opens the device page without a devices popover and the popover with one', async () => {
    const onOpen = vi.fn();
    const { unmount } = render(<Sidebar {...base({ device: { shown: true, label: 'MacBook', current: false, onOpen } })} />);
    await userEvent.click(screen.getByRole('button', { name: '设备：MacBook' }));
    expect(onOpen).toHaveBeenCalledTimes(1);
    unmount();
    render(<Stateful device={{ shown: false, label: 'MacBook', current: false, onOpen }} hasPopover={(p) => p === 'devices'} renderPopover={() => <p>我的设备</p>} />);
    await userEvent.click(screen.getByRole('button', { name: '设备：MacBook' }));
    expect(screen.getByText('我的设备')).toBeInTheDocument();
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it('has no device button when neither the page nor the popover exists', () => {
    render(<Sidebar {...base({ device: { shown: false, label: null, current: false, onOpen: vi.fn() } })} />);
    expect(screen.queryByRole('button', { name: /设备/ })).toBeNull();
  });
});
