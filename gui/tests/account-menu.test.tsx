import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { createFixtureAccountActions } from '../src/dev/fixtures/fixture-state';

async function openAccountMenu() {
  const user = userEvent.setup();
  render(<App capabilities={{ account: createFixtureAccountActions() }} />);
  const trigger = screen.getByRole('button', {
    name: '我的账号',
  });
  await user.click(trigger);
  return { user, trigger };
}

describe('account menu', () => {
  it('opens as a menu, moves focus and closes with Escape', async () => {
    const { user, trigger } = await openAccountMenu();

    const menu = screen.getByRole('menu', { name: '账号' });
    expect(menu).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: '退出本机登录' })).toHaveFocus();

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();
  });

  it('keeps 用户设置 in the menu head: it is a button, not a menu item', async () => {
    const { user } = await openAccountMenu();

    const head = within(screen.getByRole('menu', { name: '账号' }).closest('.app-account-menu') as HTMLElement);
    expect(head.getAllByRole('menuitem').map((item) => item.textContent)).toEqual(['退出本机登录']);
    expect(within(screen.getByRole('menu', { name: '账号' })).queryByRole('menuitem', { name: '用户设置' })).toBeNull();
    expect(screen.getByRole('button', { name: '用户设置' })).toHaveTextContent('设置');
    await user.click(screen.getByRole('button', { name: '用户设置' }));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('moves to 退出本机登录 with the arrow keys and closes with Escape', async () => {
    const { user, trigger } = await openAccountMenu();
    const menu = screen.getByRole('menu', { name: '账号' });
    await user.keyboard('{ArrowDown}');
    expect(within(menu).getByRole('menuitem', { name: '退出本机登录' })).toHaveFocus();

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();
  });

  it('navigates to settings from the menu head', async () => {
    const { user } = await openAccountMenu();

    await user.click(screen.getByRole('button', { name: '用户设置' }));

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: '用户设置' }),
    ).toBeInTheDocument();
  });

  it('confirms 退出本机登录 in place and routes it through the shared account capability', async () => {
    const { user } = await openAccountMenu();
    await user.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
    const dialog = await screen.findByRole('dialog', { name: '退出本机登录' });
    expect(dialog).toHaveTextContent('退出后本机的 daemon 继续运行，Agent 不受影响；再次登录要用同一个账号。');
    expect(screen.queryByRole('dialog', { name: '登出此账号？' })).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: '我的账号' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
    await user.click(within(await screen.findByRole('dialog', { name: '退出本机登录' })).getByRole('button', { name: '退出登录' }));
    expect(await screen.findByText('请先登录')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    expect(screen.getByRole('menu', { name: '账号' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: '退出本机登录' })).toBeNull();
    await user.keyboard('{Escape}');
  });

  it('leaves out 退出本机登录 when the account port cannot sign out, as on a phone', async () => {
    const user = userEvent.setup();
    const { getAccountState } = createFixtureAccountActions();
    render(<App capabilities={{ account: { getAccountState } }} />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));

    expect(await screen.findByRole('button', { name: '用户设置' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: '退出本机登录' })).toBeNull();
  });
});
