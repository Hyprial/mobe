import { screen, waitFor, within } from '@testing-library/react';
import type userEvent from '@testing-library/user-event';

type User = ReturnType<typeof userEvent.setup>;

export const PLUS = {
  groupNew: /^新建群聊/,
  agentCreate: /^创建 Agent/,
} as const;

export type PlusDestination = keyof typeof PLUS;

function plusButton(): HTMLElement | null {
  return within(screen.getByRole('toolbar', { name: '工具' })).queryByRole('button', { name: '新建' });
}

function plusMenu(): HTMLElement {
  return screen.getByRole('menu', { name: '新建' });
}

export function plusButtonShown(): boolean {
  return plusButton() !== null;
}

export async function openPlus(user: User): Promise<HTMLElement> {
  const button = plusButton();
  if (!button) throw new Error('the shell offers no ＋ menu in this composition');
  await user.click(button);
  return plusMenu();
}

export async function offeredInPlus(user: User, destination: PlusDestination): Promise<boolean> {
  if (!plusButtonShown()) return false;
  const menu = await openPlus(user);
  const offered = within(menu).queryByRole('menuitem', { name: PLUS[destination] }) !== null;
  await user.keyboard('{Escape}');
  return offered;
}

export async function openFromPlus(user: User, destination: PlusDestination): Promise<void> {
  const menu = await openPlus(user);
  await user.click(within(menu).getByRole('menuitem', { name: PLUS[destination] }));
  await waitFor(() => {
    if (screen.queryByRole('menu', { name: '新建' }) !== null) throw new Error('the ＋ menu is still open');
  });
}

export async function openContacts(user: User) {
  await user.click(accountButton());
  await user.click(within(screen.getByRole('menu', { name: '账号' })).getByRole('menuitem', { name: '通讯录' }));
}

export function accountButton(): HTMLElement {
  return screen.getByRole('button', { name: '我的账号' });
}

export function userSettingsButton(): HTMLElement {
  return screen.getByRole('button', { name: '用户设置' });
}
