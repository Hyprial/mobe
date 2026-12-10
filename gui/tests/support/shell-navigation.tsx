/*
 * Decision record (GUI rework F, 2026-12-08):
 * - The rail is gone. Destinations are reached the way the prototype reaches them: the sidebar's
 *   toolbar (role=toolbar "工具") opens the ＋ menu (role=menu "新建") and one of its items is chosen.
 * - A test that used to click the rail's `Agent` or `组织` button goes through this helper, so the
 *   reachable name of a destination is written in one place. `通讯录` is the Agent / contacts page;
 *   `邀请成员` is the only ＋ item that lands on the organisation page (its 邀请 tab) until P3 builds
 *   the organisation pill.
 * - `offeredInPlus` only looks and closes the menu again: a destination the shell hides leaves no menu
 *   item, which is what the "no entry while the capability is absent" cases assert. A composition that
 *   reaches no destination through the ＋ has no ＋ button at all (GUI rework F, critic-486 m8: a placeholder
 *   page offers no entry), and then every destination is simply not offered.
 * - The chat page has no sidebar entry until P1 supplies the mobe card and the recents list. It is the
 *   default route and is never replaced by a fallback, so a test that only needs to be on chat does not
 *   navigate.
 * - `PLUS` holds the ＋ menu's destinations as patterns on their accessible names. The account entry is the
 *   sidebar button 「我的账号」 and its popover is role=menu "账号". 用户设置 is the button in that menu's head,
 *   not a menu item (prototype screen 02), and `userSettingsButton` finds it. `plusButtonShown` is false when the
 *   composition offers no destination; `openPlus` opens the menu and leaves it open for a test that reads it.
 */
import { screen, waitFor, within } from '@testing-library/react';
import type userEvent from '@testing-library/user-event';

type User = ReturnType<typeof userEvent.setup>;

export const PLUS = {
  chatNew: /^新对话/,
  groupNew: /^新建群聊/,
  agentCreate: /^创建 Agent/,
  contacts: /^通讯录/,
  invite: /^邀请成员/,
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

export function accountButton(): HTMLElement {
  return screen.getByRole('button', { name: '我的账号' });
}

export function userSettingsButton(): HTMLElement {
  return screen.getByRole('button', { name: '用户设置' });
}
