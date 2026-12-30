/*
 * Decision record (signed-out invitation, 2026-12-22; ruling-2a):
 * - The held link lives above `App`, as in the browser entry, so it survives the re-keyed serving session. Each
 *   serving session, and so each account, is a new `App` key in the same document; a re-render keeps the key.
 * - Only a failed login drops the link. Every `unknown` answer, marked or not (the view replaced, the receipt
 *   lost at the daemon restart of the first sign-in, a timeout, a mismatch), and a login promise that ends without
 *   a receipt keep it until the deadline. No answer is matched by its text.
 * - Once the question is shown, the login of the replaced shell may still end: its answer, a failed one included,
 *   then changes nothing, because the signed-in session is the fact. The order of these cases is the one of a first
 *   sign-in (the session is replaced, the question is shown, the old login ends afterwards).
 * - After the switch the next session is signed in as `owner`, and the dialog asks once about it with the account
 *   consent notice. The notice wraps the name in `<bdi>`, so it is asserted on the dialog's text. No answer of the
 *   login starts the join by itself, an authenticated one included: it only lets the question wait for the session.
 *   A further replacement of the session while the question is shown brings the question back with the same
 *   account and link, also from the 「创建」 tab.
 * - The held join is sent once, and its answer is shown even if the shell renders again meanwhile: the dialog of
 *   a held link has no reset. Another account while it runs closes the dialog without a result.
 * - The held link changes the join tab only. On another tab the dialog is as without a link, and back on the join
 *   tab the question is shown again and still joins once.
 * - An account whose owner is blank has no name: nothing is submitted and no join button appears until a named
 *   session arrives for the same owner.
 * - Fake timers stop the polling of `findBy*` and `waitFor`, so those cases settle the tree with `act` and query
 *   with `getBy*`; a case that times out there would leak the fake timers into the rest of this file.
 * - The warning toast adds its own title before the text, so a notice is matched by a pattern, not by its whole text.
 * - While a link is held the signed-out form is gone, so a second paste has no entry; `start` is the second fence
 *   for a holder that is offered again meanwhile, and it must not extend the deadline.
 * - A host that hands `App` no store (mobile shell, previews, fixtures) offers no invitation entry.
 */
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { StrictMode } from 'react';
import { App } from '../src/App';
import { createInviteLogin, useInviteLogin } from '../src/app/shell/invite-login';
import { createOrgLiveSource } from '../src/features/org';
import { domainError, joinResult, JOIN_SPACE_ID, notServed, orgList, orgPortDouble } from './support/org/shell-harness';
import { orgBackendFor } from './support/org-backend';
import { describe, expect, it, vi } from 'vitest';
import { createConnectedAccountPort, useAccountSettings } from '../src/features/account';
import type { GeneratedClient } from '../src/client/generated';
import { DomainError } from '../src/client';
import type { AccountActions, AccountActionResult, AccountProgress, AccountSnapshot } from '../src/features/account';
import type { AuthCancelResult } from '../src/platform/auth';
import { stubAccountActions } from './support/account-actions';

const INVITATION = 'mobe://join#v4.invitation-fixture';
const SECOND_INVITATION = 'mobe://join#v4.another-invitation-fixture';
const OWNER = 'already@example.invalid';
const JOIN = { method: 'org.join', params: { link: INVITATION } };

async function startInviteLogin(join: () => unknown = () => joinResult('group-' + JOIN_SPACE_ID), options: {
  readonly source?: 'missing' | 'refused';
  readonly canJoin?: () => boolean;
  readonly actions?: Partial<AccountActions>;
  readonly operationId?: string;
} = {}) {
  let snapshot = signedOut;
  let reply!: (result: AccountActionResult) => void;
  let reject!: (error: unknown) => void;
  let announce: (event: AccountProgress) => void = () => {};
  const authenticateAccount = vi.fn<NonNullable<AccountActions['authenticateAccount']>>((_values, _mode, attempt) => {
    if (options.operationId) attempt?.onOperation?.(options.operationId);
    return new Promise<AccountActionResult>((resolve, fail) => { reply = resolve; reject = fail; });
  });
  const port = orgPortDouble(method => {
    if (method === 'org.list') return orgList([]);
    if (method === 'org.join') return join();
    return notServed(method);
  });
  const actions: AccountActions = pendingActions({ authenticateAccount, cancelAccount: async () => confirmed,
    getAccountState: async () => snapshot, openAuthorization: async () => ({ ok: true, opened: true }),
    subscribeAccountProgress: listener => { announce = listener; return () => {}; }, ...options.actions });
  const inviteLogin = createInviteLogin();
  const orgSource = options.source === 'missing' ? undefined : createOrgLiveSource(orgBackendFor(port), method => ({
    available: method !== 'org.join' || (options.source !== 'refused' && options.canJoin?.() !== false),
  }));
  let mount = 0;
  const tree = (key = ++mount) => <StrictMode><App key={key} inviteLogin={inviteLogin} capabilities={{ account: actions, orgSource }} /></StrictMode>;
  const app = render(tree());
  await act(async () => {});
  expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '立即加入' }));
  fireEvent.change(screen.getByLabelText('邀请码或邀请链接'), { target: { value: INVITATION } });
  fireEvent.click(screen.getByRole('button', { name: '登录后加入组织' }));
  return {
    app,
    inviteLogin,
    authenticateAccount,
    joins: () => port.calls.filter(call => call.method.startsWith('org.join')),
    switch: async (current: AccountSnapshot) => {
      snapshot = current;
      app.rerender(tree());
      await act(async () => {});
    },
    finish: async (result: AccountActionResult, current = ready(OWNER)) => {
      snapshot = current;
      reply(result);
      await act(async () => {});
    },
    rerender: async () => { app.rerender(tree(mount)); await act(async () => {}); },
    abort: async () => { reject(new DOMException('aborted', 'AbortError')); await act(async () => {}); },
    /** One progress event of the running login, as the port announces it. */
    progress: async (event: AccountProgress) => { await act(async () => { announce(event); }); },
  };
}

const questionFor = (account: string) => `当前账号 ${account}。加入会向组织提供当前账号和设备证明。`;
const QUESTION = questionFor(OWNER);
const question = (_text: string, element: Element | null) => element?.tagName === 'SPAN' && element.textContent === QUESTION;
const OLD_QUESTION = /用此账号加入组织？/;
const authenticated: AccountActionResult = { status: 'authenticated', owner: OWNER };
/** What the port answers when the serving session replaces the view mid-login. */
const replaced: AccountActionResult = { status: 'unknown',
  message: '登录期间连接已变化，正在重新连接本机服务。如未恢复，请重新打开 mobe。' };
/** What it answers when the login poll lands on the daemon restart of the first sign-in (503, dispatch unknown). */
const lostReceipt: AccountActionResult = { status: 'unknown',
  message: '授权操作 op-1 的最新回执未知；不会自动重发。' };
const refused: AccountActionResult = { status: 'failed', message: 'authorization denied', retryable: false, loginEnding: 'denied' };

it('keeps the invitation through an authenticated receipt and still asks before the one join', async () => {
  const attempt = await startInviteLogin();
  expect(attempt.authenticateAccount).toHaveBeenCalledTimes(1);
  expect(attempt.joins()).toHaveLength(0);
  await attempt.finish(authenticated);
  await act(async () => {});
  expect(attempt.joins()).toHaveLength(0);
  expect(screen.queryByText(/登录结果未确认.*未提交加入申请/)).toBeNull();
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  expect(attempt.joins()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
  expect([location.href, JSON.stringify(localStorage), JSON.stringify(sessionStorage)]
    .some(value => value.includes(INVITATION))).toBe(false);
});

it('keeps the answer of the one join when the shell renders again while it runs', async () => {
  let releaseJoin!: () => void;
  const attempt = await startInviteLogin(() => new Promise(resolve => { releaseJoin = () => resolve(joinResult('group-' + JOIN_SPACE_ID)); }));
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await screen.findByText(/正在用此账号加入组织。/);
  await attempt.rerender();
  expect(screen.getByRole('dialog').textContent).toMatch(/正在用此账号加入组织。/);
  const workspace = document.querySelector('[data-shell-page]');
  const page = workspace?.getAttribute('data-shell-page');
  await act(async () => { releaseJoin(); });
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
  expect(await screen.findByText('已加入组织，名称同步中')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '完成' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(workspace).toBeInTheDocument();
  expect(workspace).toHaveAttribute('data-shell-page', page);
  expect(attempt.joins()).toEqual([JOIN]);
});

it('closes the joining dialog when the account changes while the join runs', async () => {
  let releaseJoin!: () => void;
  const attempt = await startInviteLogin(() => new Promise(resolve => { releaseJoin = () => resolve(joinResult('group-' + JOIN_SPACE_ID)); }));
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await screen.findByText(/正在用此账号加入组织。/);
  await attempt.switch(ready('other@example.invalid'));
  await act(async () => { releaseJoin(); });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText(/已加入/)).toBeNull();
  expect(attempt.joins()).toEqual([JOIN]);
});

it('names the account in the joining dialog while the join runs, without an invitation field', async () => {
  let releaseJoin!: () => void;
  const attempt = await startInviteLogin(() => new Promise(resolve => { releaseJoin = () => resolve(joinResult('group-' + JOIN_SPACE_ID)); }));
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await screen.findByText(/已登录为 .*，正在用此账号加入组织。/);
  expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
  await act(async () => { releaseJoin(); });
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('keeps the reason and next step for an expired invitation after changing tabs', async () => {
  const attempt = await askOnce(OWNER, () => { throw domainError('INVITE_EXPIRED', 'org.join'); });
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  expect(await screen.findByText('邀请已过期（1 小时）')).toBeVisible();
  expect(screen.getByText('如果刚换了新链接，请再粘贴一次。否则请邀请人重新生成邀请链接')).toBeVisible();
  expect(screen.queryByRole('button', { name: '核对组织' })).toBeNull();
  fireEvent.click(screen.getByRole('tab', { name: '创建' }));
  fireEvent.click(screen.getByRole('tab', { name: '用邀请链接加入' }));
  expect(screen.getByText('邀请已过期（1 小时）')).toBeVisible();
  expect(screen.getByText('如果刚换了新链接，请再粘贴一次。否则请邀请人重新生成邀请链接')).toBeVisible();
  expect(screen.queryByRole('button', { name: '核对组织' })).toBeNull();
  expect(screen.queryByText(/正在用此账号加入组织。/)).toBeNull();
  expect(attempt.joins()).toEqual([JOIN]);
});

it.each([
  ['unknown', '加入结果未知，请在组织列表中打开目标组织的名册，核对自己的账号和设备。刷新不会再次提交。'],
  ['stopped', '已停止等待组织核验。加入请求可能仍在处理，请先核对组织列表。如果没有找到该组织，可以再次粘贴同一条邀请链接继续查询。'],
] as const)('keeps the %s held join result when switching tabs without submitting again', async (outcome, reason) => {
  const attempt = await askOnce(OWNER, () => {
    if (outcome === 'unknown') throw domainError('TIMEOUT', 'org.join', 'unknown');
    const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
    throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 15_000 }, diagnostics);
  });
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  if (outcome === 'stopped') fireEvent.click(await screen.findByRole('button', { name: '停止等待' }));
  expect(await screen.findByText(reason)).toBeVisible();
  fireEvent.click(screen.getByRole('tab', { name: '创建' }));
  fireEvent.click(screen.getByRole('tab', { name: '用邀请链接加入' }));
  expect(screen.getByText(reason)).toBeVisible();
  expect(screen.queryByRole('button', { name: '核对组织' })).toBeNull();
  expect(attempt.joins()).toEqual([JOIN]);
});

it.each(['missing', 'refused'] as const)('keeps an invitation unspent when joining is %s', async source => {
  const attempt = await startInviteLogin(undefined, { source });
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(OWNER));
  expect(screen.getByText('暂时无法加入组织。')).toBeVisible();
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  expect(attempt.inviteLogin.get()?.kind).toBe('login');
  expect(attempt.joins()).toEqual([]);
});

it('keeps a resumed invitation unspent if access is withdrawn before the click', async () => {
  let allowed = true;
  const attempt = await startInviteLogin(undefined, { canJoin: () => allowed });
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(OWNER));
  const confirm = await screen.findByRole('button', { name: '加入组织' });
  allowed = false;
  await act(async () => { confirm.click(); });
  expect(attempt.joins()).toEqual([]);
  expect(attempt.inviteLogin.get()?.kind).toBe('login');
});

it('offers no invitation entry to a host that holds no invitation store', async () => {
  const actions = pendingActions({ getAccountState: async () => signedOut });
  render(<StrictMode><App capabilities={{ account: actions }} /></StrictMode>);
  await act(async () => {});
  fireEvent.click(await screen.findByRole('button', { name: '立即加入' }));
  expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
  expect(screen.queryByRole('button', { name: '登录后加入组织' })).toBeNull();
});

async function askOnce(owner = OWNER, join?: () => unknown) {
  const attempt = await startInviteLogin(join);
  await attempt.finish(replaced, signedOut);
  await attempt.switch(ready(owner));
  await screen.findByText(question);
  return attempt;
}

const BLANK = ' ';
const nameless = (): AccountSnapshot => ready(BLANK);
const named = (owner = OWNER): AccountSnapshot => ({ ...ready(owner), account: { status: 'authenticated', owner, username: 'Named Owner' } });

it('asks with the name once the first session had an account without one', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(replaced, signedOut);
  await attempt.switch(nameless());
  await attempt.switch(named(BLANK));
  expect(attempt.joins()).toHaveLength(0);
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  await attempt.switch(named());
  await act(async () => {});
  expect(screen.getByRole('dialog').textContent).toContain(questionFor('Named Owner'));
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('prefers the username to the owner when naming the account for confirmation', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(replaced, signedOut);
  await attempt.switch({ ...ready(OWNER), account: { status: 'authenticated', owner: OWNER, username: 'Display Name' } });
  expect(screen.getByRole('dialog').textContent).toContain(questionFor('Display Name'));
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('explains an unready device after login and waits for confirmation after a read-only refresh', async () => {
  let current = signedOut;
  const attempt = await startInviteLogin(undefined, { actions: { getAccountState: async () => current } });
  await attempt.finish(replaced, signedOut);
  current = { ...ready(OWNER), device: { status: 'not-ready' } };
  await attempt.switch(current);
  const refresh = await screen.findByRole('button', { name: '重新读取设备状态' });
  expect(screen.getByRole('dialog')).toHaveTextContent('账号已登录，当前设备尚未就绪');
  expect(screen.queryByText('正在确认登录结果…')).toBeNull();
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  expect(attempt.joins()).toEqual([]);
  current = ready(OWNER);
  fireEvent.click(refresh);
  expect(await screen.findByText(question)).toBeVisible();
  expect(attempt.authenticateAccount).toHaveBeenCalledTimes(1);
  expect(attempt.joins()).toEqual([]);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('clears the held invitation if a signed-in user leaves before the device is ready', async () => {
  const cancelAccount = vi.fn(async () => confirmed);
  const attempt = await startInviteLogin(undefined, { actions: { cancelAccount } });
  await attempt.finish(replaced, signedOut);
  await attempt.switch({ ...ready(OWNER), device: { status: 'unknown', message: '设备状态尚未确认。' } });
  expect(screen.getByRole('dialog')).toHaveTextContent('账号已登录，当前设备状态尚未确认');
  fireEvent.click(await screen.findByRole('button', { name: '取消加入' }));
  await attempt.switch(ready(OWNER));
  expect(screen.queryByText(question)).toBeNull();
  expect(cancelAccount).not.toHaveBeenCalled();
  expect(attempt.joins()).toEqual([]);
});

it('forgets the invitation on a confirmed sign-out while the device is still unavailable', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(replaced, signedOut);
  await attempt.switch({ ...ready(OWNER), device: { status: 'not-ready' } });
  await screen.findByRole('button', { name: '重新读取设备状态' });
  await attempt.switch(signedOut);
  await attempt.switch(ready(OWNER));
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.inviteLogin.get()).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it.each(['waiting', 'shown'])('clears a %s invitation when a bound account reports an expired login', async phase => {
  const attempt = await startInviteLogin();
  await attempt.finish(replaced, signedOut);
  if (phase === 'shown') {
    await attempt.switch(ready(OWNER));
    await screen.findByText(question);
  }
  await attempt.switch({ ...ready(OWNER), account: { status: 'authenticated', owner: OWNER, loginExpired: true } });
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.inviteLogin.get()).toBeNull();
  await attempt.switch(ready(OWNER));
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('drops a held invitation when refreshing device status returns a different account', async () => {
  let current = signedOut;
  const attempt = await startInviteLogin(undefined, { actions: { getAccountState: async () => current } });
  await attempt.finish(replaced, signedOut);
  current = { ...ready(OWNER), device: { status: 'not-ready' } };
  await attempt.switch(current);
  const refresh = await screen.findByRole('button', { name: '重新读取设备状态' });
  current = ready('other@example.invalid');
  fireEvent.click(refresh);
  await waitFor(() => expect(attempt.inviteLogin.get()).toBeNull());
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('asks once after the switch without a receipt, and joins once when the shown account is confirmed', async () => {
  const attempt = await askOnce();
  expect(attempt.joins()).toHaveLength(0);
  expect(screen.queryByText(OLD_QUESTION)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('submits nothing when the question is cancelled', async () => {
  const attempt = await askOnce();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(attempt.joins()).toHaveLength(0);
  expect(screen.queryByText(question)).toBeNull();
});

it('keeps the held link across a switch to another tab and back', async () => {
  const attempt = await askOnce();
  fireEvent.click(screen.getByRole('tab', { name: '创建' }));
  expect(screen.queryByText(question)).toBeNull();
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  expect(screen.getByLabelText('组织名称')).toBeVisible();
  fireEvent.click(screen.getByRole('tab', { name: '用邀请链接加入' }));
  expect(screen.getByRole('dialog').textContent).toContain(QUESTION);
  expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('keeps the invitation through an unmarked unknown answer and still asks before the one join', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(lostReceipt, signedOut);
  await act(async () => {});
  expect(screen.queryByText(/未提交加入申请/)).toBeNull();
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  expect(attempt.joins()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('drops the invitation with the reason when the login failed', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(refused, signedOut);
  await screen.findByText('授权未获允许，请重新登录。未提交加入申请。');
  expect(screen.queryByText(/authorization denied/)).toBeNull();
  await attempt.switch(ready(OWNER));
  await act(async () => {});
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
});

it.each([
  ['failed', (): AccountActionResult => ({ status: 'failed', message: '无法读取授权回执，请手动重试。', retryable: true })],
  ['unknown', (): AccountActionResult => lostReceipt],
  ['unauthenticated', (): AccountActionResult => ({ status: 'unauthenticated' })],
] as const)('keeps the question when the old login answers %s after it was shown, and joins once', async (_status, answer) => {
  const attempt = await startInviteLogin();
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  await attempt.finish(answer(), ready(OWNER));
  await act(async () => {});
  expect(screen.getByRole('dialog').textContent).toContain(QUESTION);
  expect(screen.queryByText(/未提交加入申请/)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('keeps the invitation when the login read is aborted by the switch and no receipt arrives', async () => {
  const attempt = await startInviteLogin();
  await attempt.abort();
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  expect(screen.queryByText(/登录结果未确认.*未提交加入申请/)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('keeps the waiting dialog after an unknown answer, without the code, and cancels at once', async () => {
  const attempt = await startInviteLogin();
  await attempt.progress({ event: 'device', userCode: 'ABCD-EFGH', verificationUri: 'https://issuer.invalid/device',
    expiresIn: 300, interval: 5 });
  expect(screen.getByText('授权码：ABCD-EFGH')).toBeVisible();
  await attempt.finish(lostReceipt, signedOut);
  const dialog = await screen.findByRole('dialog', { name: '登录后加入组织' });
  expect(dialog.textContent).toMatch(/正在确认登录结果/);
  expect(dialog.textContent).not.toMatch(/授权码：/);
  expect(dialog.textContent).not.toMatch(/请在浏览器完成登录/);
  expect(screen.queryByRole('button', { name: '重试登录' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '取消登录' }));
  await screen.findByText(/已取消登录.*未提交加入申请/);
  expect(screen.queryByRole('dialog')).toBeNull();
  await attempt.switch(ready(OWNER));
  await act(async () => {});
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
});

it('keeps the waiting dialog across the replacement until the signed-in session is read', async () => {
  const attempt = await startInviteLogin();
  await attempt.finish(lostReceipt, signedOut);
  await attempt.switch(unknown);
  const dialog = await screen.findByRole('dialog', { name: '登录后加入组织' });
  expect(dialog.textContent).toMatch(/正在确认登录结果/);
  expect(attempt.joins()).toHaveLength(0);
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  expect(attempt.joins()).toHaveLength(0);
});

it.each(['join', 'create'] as const)('shows the question again after a second replacement of the session, from the %s tab', async tab => {
  const attempt = await askOnce();
  if (tab === 'create') fireEvent.click(screen.getByRole('tab', { name: '创建' }));
  await attempt.switch(unknown);
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
  await attempt.switch(ready(OWNER));
  await screen.findByText(question);
  expect(screen.queryByText(/账号已变化.*未提交加入申请|已离开登录页面.*未提交加入申请/)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
});

it('drops the question on a confirmed sign-out and does not restore it for the same account', async () => {
  const attempt = await askOnce();
  await attempt.switch(signedOut);
  expect(screen.getByText('已退出登录，未提交加入申请。')).toBeVisible();
  await attempt.switch(ready(OWNER));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('does not ignore a late failure before the named question can be shown', async () => {
  const attempt = await startInviteLogin();
  await attempt.switch(nameless());
  expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
  await attempt.finish({ status: 'failed', message: 'private diagnostic' }, nameless());
  expect(screen.getByText('登录未完成，请检查登录状态。未提交加入申请。')).toBeVisible();
  expect(screen.queryByText(/private diagnostic/)).toBeNull();
  await attempt.switch(named());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it.each(['recovery', 'refresh'] as const)('drops the invitation on a same-round terminal %s', async path => {
  const operationId = 'login-current';
  const terminal = { status: 'failed', message: 'private diagnostic', loginEnding: 'expired' } as const;
  const readLoginOperation = vi.fn(async () => terminal);
  const attempt = await startInviteLogin(undefined, { operationId, actions: { readLoginOperation } });
  await attempt.finish(lostReceipt, signedOut);
  if (path === 'recovery') {
    await attempt.switch({ ...unknown, pendingLogin: { operationId } });
    expect(readLoginOperation).toHaveBeenCalledWith(operationId);
  } else {
    await attempt.switch({ ...signedOut, account: terminal, endedLogins: [{ operationId, ending: 'expired' }] });
  }
  expect(screen.getByText('授权已过期，请重新登录。未提交加入申请。')).toBeVisible();
  await attempt.switch(ready(OWNER));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('does not attribute another operation’s recovered failure to the pasted invitation', async () => {
  const readLoginOperation = vi.fn(async () => ({ status: 'failed', message: 'expired', loginEnding: 'expired' }) as const);
  const attempt = await startInviteLogin(undefined, { operationId: 'login-current', actions: { readLoginOperation } });
  await attempt.finish(lostReceipt, signedOut);
  await attempt.switch({ ...unknown, pendingLogin: { operationId: 'login-other' } });
  await attempt.switch(ready(OWNER));
  expect(screen.getByText(question)).toBeVisible();
  expect(attempt.joins()).toEqual([]);
});

const loginFixture = (operationId: string, state: string) => ({ kind: 'login', operationId, state });

function connectedLoginFixture() {
  const status = { ok: true, authenticated: false, deviceReady: false, initialized: false, phase: 'bootstrap', owner: null, operations: [] };
  const client = {
    onboarding: { status: vi.fn().mockResolvedValue(status) },
    auth: { login: { begin: vi.fn().mockResolvedValueOnce(loginFixture('111', 'pending')).mockResolvedValueOnce(loginFixture('222', 'pending')) },
      operation: { get: vi.fn(), cancel: vi.fn().mockResolvedValue({ ok: true, cancelled: true }) } },
  };
  const port = createConnectedAccountPort(client as unknown as Pick<GeneratedClient, 'onboarding' | 'auth'>, () => ({ available: true }));
  return { client, port, status };
}

it('reopens paste after a failed authorization start without an id and joins only the replacement', async () => {
  const { client, port, status } = connectedLoginFixture();
  client.auth.login.begin.mockReset().mockImplementationOnce(async () => {
    client.onboarding.status.mockResolvedValue({ ...status, operations: [loginFixture('111', 'failed')] });
    throw domainError('IDENTITY_SOURCE_UNAVAILABLE', 'auth.login.begin', 'dispatched');
  }).mockImplementationOnce(async () => {
    client.onboarding.status.mockResolvedValue({ ...status, authenticated: true, deviceReady: true, initialized: true, owner: OWNER, phase: 'serving' });
    return loginFixture('222', 'pending');
  });
  client.auth.operation.get.mockResolvedValue({ operation: { ...loginFixture('222', 'authenticated'), owner: OWNER } });
  const attempt = await startInviteLogin(undefined, { actions: port.actions });
  await act(async () => {});
  expect(attempt.inviteLogin.get()).toBeNull();
  expect(screen.getByText(/未能获取授权页.*未提交加入申请/)).toBeVisible();
  const input = screen.getByLabelText('邀请码或邀请链接');
  expect(input).toHaveValue('');
  expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
  expect(client.auth.operation.get).not.toHaveBeenCalled();
  expect(attempt.joins()).toEqual([]);
  fireEvent.change(input, { target: { value: SECOND_INVITATION } });
  fireEvent.click(screen.getByRole('button', { name: '登录后加入组织' }));
  const submit = await screen.findByRole('button', { name: '加入组织' });
  expect(client.auth.login.begin).toHaveBeenCalledTimes(2);
  expect(attempt.joins()).toEqual([]);
  fireEvent.click(submit);
  await waitFor(() => expect(attempt.joins()).toEqual([{ ...JOIN, params: { link: SECOND_INVITATION } }]));
});

it.each([
  ['unknown delivery', 'SUBMIT_OUTCOME_UNKNOWN', [loginFixture('111', 'failed')]],
  ['ambiguous receipts', 'IDENTITY_SOURCE_UNAVAILABLE', [loginFixture('111', 'failed'), loginFixture('222', 'failed')]],
  ['unresolved login', 'IDENTITY_SOURCE_UNAVAILABLE', [loginFixture('111', 'failed'), loginFixture('222', 'unknown')]],
  ['reordered old failure', 'IDENTITY_SOURCE_UNAVAILABLE', [loginFixture('333', 'cancelled'), loginFixture('111', 'failed')]],
] as const)('does not discard an invitation on %s without an operation id', async (_case, code, operations) => {
  const { client, port, status } = connectedLoginFixture();
  if (_case === 'reordered old failure') {
    client.onboarding.status.mockResolvedValue({ ...status, operations: [loginFixture('111', 'failed'), loginFixture('222', 'cancelled')] });
  }
  client.auth.login.begin.mockReset().mockImplementationOnce(async () => {
    client.onboarding.status.mockResolvedValue({ ...status, operations });
    throw domainError(code, 'auth.login.begin', code === 'SUBMIT_OUTCOME_UNKNOWN' ? 'unknown' : 'dispatched');
  });
  client.auth.operation.get.mockResolvedValue({ operation: loginFixture('222', 'unknown') });
  const attempt = await startInviteLogin(undefined, { actions: port.actions });
  await act(async () => {});
  expect(attempt.inviteLogin.get()?.kind).toBe('login');
  expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
  expect(attempt.joins()).toEqual([]);
});

it.each([true, false])('keeps other login endings distinct from this round (this round ended: %s)', async sameRound => {
  const { client, port, status } = connectedLoginFixture();
  const operations = [...(sameRound ? [loginFixture('111', 'expired')] : []), loginFixture('fff', 'cancelled')];
  const statusRead = client.onboarding.status;
  statusRead.mockResolvedValueOnce(status).mockResolvedValueOnce(status).mockResolvedValue({ ...status, operations });
  client.auth.operation.get.mockResolvedValue({ operation: loginFixture('111', 'unknown') });
  const attempt = await startInviteLogin(undefined, { actions: port.actions });
  await act(async () => {});
  expect(statusRead).toHaveBeenLastCalledWith({});
  expect(statusRead.mock.calls.length).toBeGreaterThanOrEqual(3);
  if (sameRound) {
    expect(screen.getByText('授权已过期，请重新登录。未提交加入申请。')).toBeVisible();
    expect(attempt.inviteLogin.get()).toBeNull();
  } else {
    expect(screen.getByText('正在确认登录结果…')).toBeVisible();
    expect(attempt.inviteLogin.get()?.kind).toBe('login');
  }
  statusRead.mockResolvedValue({ ...status, authenticated: true, deviceReady: true, initialized: true, owner: OWNER, phase: 'serving' });
  await attempt.switch(ready(OWNER));
  if (sameRound) expect(screen.queryByRole('dialog')).toBeNull();
  else expect(screen.getByText(question)).toBeVisible();
  expect(attempt.joins()).toEqual([]);
});

it.each([
  ['matching confirmation', true, '111', true],
  ['different operation', true, 'fff', false],
  ['unconfirmed cancel', false, '111', false],
] as const)('releases only the confirmed cancelled poll: %s', async (_case, acknowledged, operationId, startsAgain) => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  try {
    const { client, port, status } = connectedLoginFixture();
    client.auth.operation.cancel.mockResolvedValue({ ok: true, cancelled: acknowledged });
    const get = client.auth.operation.get;
    get.mockResolvedValueOnce({ operation: loginFixture('111', 'pending') }).mockRejectedValueOnce(new Error('offline'))
      .mockImplementation(() => new Promise(() => {}));
    const attempt = await startInviteLogin(undefined, { actions: port.actions });
    await act(async () => {});
    expect(get.mock.calls).toEqual([[{ operationId: '111' }, expect.any(Object)]]);
    client.onboarding.status.mockResolvedValue({ ...status, operations: [loginFixture(operationId, 'cancelled')] });
    fireEvent.click(screen.getByRole('button', { name: '更换邀请' }));
    await act(async () => {});
    expect(client.auth.operation.cancel).toHaveBeenCalledWith({ operationId: '111' });
    fireEvent.change(screen.getByLabelText('邀请码或邀请链接'), { target: { value: SECOND_INVITATION } });
    fireEvent.click(screen.getByRole('button', { name: '登录后加入组织' }));
    await act(async () => {});
    expect(client.auth.login.begin).toHaveBeenCalledTimes(startsAgain ? 2 : 1);
    if (!startsAgain) {
      expect(port.busy()).toBe(true);
      expect(attempt.inviteLogin.get()).toBeNull();
      return;
    }
    const held = attempt.inviteLogin.get();
    expect(held).toMatchObject({ kind: 'login', intent: { link: SECOND_INVITATION }, operationId: '222' });
    await pass(2_100);
    expect(attempt.inviteLogin.get()).toBe(held);
    expect(get.mock.calls.map(([params]) => params.operationId)).toEqual(['111', '111', '222']);
    expect(attempt.joins()).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it('does not retain another invitation while cancellation before begin completes is unconfirmed', async () => {
  const attempt = await startInviteLogin(undefined, { actions: { cancelAccount: async () => notCancelled } });
  fireEvent.click(await screen.findByRole('button', { name: '更换邀请' }));
  fireEvent.change(await screen.findByLabelText('邀请码或邀请链接'), { target: { value: SECOND_INVITATION } });
  fireEvent.click(screen.getByRole('button', { name: '登录后加入组织' }));
  expect(await screen.findByText('请先检查登录状态。未提交加入申请。')).toBeVisible();
  expect(attempt.authenticateAccount).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('dialog')).toBeNull();
  await attempt.switch(ready(OWNER));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

it('does not retain an invitation when login is refused before dispatch', async () => {
  const attempt = await startInviteLogin(undefined, { actions: { loginRefusal: () => ({ code: 'METHOD_NOT_AVAILABLE' }) } });
  expect(await screen.findByText('请先检查登录状态。未提交加入申请。')).toBeVisible();
  expect(attempt.authenticateAccount).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).toBeNull();
  await attempt.switch(ready(OWNER));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([]);
});

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

it('offers cancel and replace after 91 seconds with login still running', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
  try {
    await startInviteLogin();
    await pass(91_000);
    expect(screen.getByRole('button', { name: '取消登录' })).toBeVisible();
    expect(screen.getByRole('button', { name: '更换邀请' })).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试登录' })).toBeNull();
    expect(screen.queryByText(/可取消或重试/)).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

it('submits nothing when the question is confirmed after the deadline', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  try {
    const attempt = await startInviteLogin();
    await attempt.finish(replaced, signedOut);
    await attempt.switch(ready(OWNER));
    await act(async () => {});
    expect(screen.getByText(question)).toBeVisible();
    await pass(180_000);
    expect(screen.getByText('确认已超时，未提交加入申请。')).toBeVisible();
    expect(screen.queryByRole('button', { name: '加入组织' })).toBeNull();
    expect(attempt.joins()).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

it('submits nothing when the click comes after the deadline and the timeout has not fired yet', async () => {
  vi.useFakeTimers({ toFake: ['Date'] });
  try {
    const attempt = await askOnce();
    vi.setSystemTime(Date.now() + 180_000);
    fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
    expect(screen.getByText('确认已超时，未提交加入申请。')).toBeVisible();
    expect(attempt.joins()).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

it('closes the question when the account changes while it is shown', async () => {
  const attempt = await askOnce();
  await attempt.switch(ready('other@example.invalid'));
  await screen.findByText(/账号已变化.*未提交加入申请/);
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
});

it.each([
  ['cancelled', '授权已取消。'],
  ['expired', '授权已过期，请重新登录。'],
  ['denied', '授权未获允许，请重新登录。'],
  ['failed', '登录未完成，请检查登录状态。'],
  ['stopped', '授权后服务未就绪，请检查状态后重试。'],
] as const)('submits nothing when the login ends %s while the view is alive', async (loginEnding, message) => {
  const attempt = await startInviteLogin();
  await attempt.finish({ status: 'failed', message: 'raw operation result', retryable: true, loginEnding });
  await screen.findByText(message + '未提交加入申请。');
  expect(screen.queryByText(/raw operation result/)).toBeNull();
  await attempt.switch(ready(OWNER));
  await act(async () => {});
  expect(screen.queryByText(question)).toBeNull();
  expect(attempt.joins()).toHaveLength(0);
});

it('keeps the join at one across a second session replacement and a re-render', async () => {
  const attempt = await askOnce();
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
  await attempt.switch(ready(OWNER));
  await attempt.rerender();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(attempt.joins()).toEqual([JOIN]);
});

it('keeps the question at one join after the click and a re-render', async () => {
  const attempt = await askOnce();
  fireEvent.click(screen.getByRole('button', { name: '加入组织' }));
  await waitFor(() => expect(attempt.joins()).toEqual([JOIN]));
  await attempt.rerender();
  expect(attempt.joins()).toEqual([JOIN]);
});

it('starts one login however often a link is pasted', async () => {
  const attempt = await startInviteLogin();
  await screen.findByRole('dialog', { name: '登录后加入组织' });
  expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
  expect(screen.queryByRole('button', { name: '登录后加入组织' })).toBeNull();
  expect(attempt.authenticateAccount).toHaveBeenCalledTimes(1);
});

it('ignores a second start while the link is held, so the deadline is not extended', () => {
  const store = createInviteLogin();
  const deadline = () => {
    const held = store.get();
    return held?.kind === 'login' ? held.intent.deadline : 0;
  };
  const run = vi.fn(async () => {});
  const account = { run, hasLogin: true, busy: null, statusLoaded: true,
    snapshot: signedOut } as unknown as ReturnType<typeof useAccountSettings>;
  const notify = vi.fn();
  const { result, rerender } = renderHook(({ snapshot }) => useInviteLogin(store, { ...account, snapshot },
    'contacts', true, notify), { initialProps: { snapshot: signedOut } });
  vi.useFakeTimers({ toFake: ['Date'] });
  try {
    act(() => { result.current.start(INVITATION); });
    const first = deadline();
    vi.setSystemTime(Date.now() + 60_000);
    act(() => { result.current.start(SECOND_INVITATION); });
    expect(run).toHaveBeenCalledTimes(1);
    expect(deadline()).toBe(first);
    rerender({ snapshot: ready(OWNER) });
    act(() => { result.current.markShown(); });
    const submit = vi.fn();
    const take = result.current.take;
    act(() => {
      for (const link of [take(), take()]) if (link) submit(link);
    });
    expect(submit.mock.calls).toEqual([[INVITATION]]);
  } finally {
    store.set(null);
    vi.useRealTimers();
  }
});

it.each(['取消登录', '关闭', '更换邀请'])('drops the invitation on %s and ignores a late sign-in reply', async action => {
  const attempt = await startInviteLogin();
  fireEvent.click(await screen.findByRole('button', { name: action }));
  await attempt.finish(authenticated);
  expect(attempt.joins()).toHaveLength(0);
});

it('drops the invitation at the deadline even if sign-in later succeeds', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  try {
    const attempt = await startInviteLogin();
    await act(async () => { await vi.advanceTimersByTimeAsync(180_000); });
    expect(screen.getByText(/登录等待已超时.*未提交加入申请/)).toBeVisible();
    await attempt.finish(authenticated);
    expect(attempt.joins()).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

const signedOut: AccountSnapshot = {
  account: { status: 'unauthenticated' },
  device: { status: 'not-ready' },
};
/** What a new `App` reads when the session is being replaced: no account is known yet. */
const unknown: AccountSnapshot = {
  account: { status: 'unknown', message: '正在重新连接本机服务。' },
  device: { status: 'unknown', message: '设备状态尚未确认。' },
};
const ready = (owner: string): AccountSnapshot => ({
  account: { status: 'authenticated', owner },
  device: { status: 'ready' },
});
const alreadyAuthenticated = ready(OWNER);
const confirmed: AuthCancelResult = { ok: true, cancelled: true };
const notCancelled: AuthCancelResult = { ok: true, cancelled: false };
const failed: AuthCancelResult = { ok: false, cancelled: true };

type CancelAction = NonNullable<AccountActions['cancelAccount']>;

function pendingActions(overrides: Partial<AccountActions> = {}): AccountActions {
  return {
    ...stubAccountActions(),
    authenticateAccount: () => new Promise<never>(() => {}),
    getAccountState: async () => signedOut,
    ...overrides,
  };
}
function useSettings(actions: AccountActions) {
  const state = useAccountSettings(actions);
  return { start: () => { void state.run('login'); }, retry: () => { void state.retry(); } };
}
async function startAndRetry(useSurface: typeof useSettings, actions: AccountActions) {
  const { result } = renderHook(() => useSurface(actions));
  await act(async () => {});
  act(() => { result.current.start(); });
  await act(async () => { result.current.retry(); });
  return result;
}
async function startAndRetryAgain(result: { current: { start: () => void; retry: () => void } }) {
  act(() => { result.current.start(); });
  await act(async () => { result.current.retry(); });
}

describe('settings cancellation acknowledgement', () => {
  for (const failure of ['cancel rejects', 'cancel missing'] as const) {
    it(`does not start another login when ${failure}, even though status can be refreshed`, async () => {
      const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
      const actions = pendingActions({
        authenticateAccount,
        cancelAccount: failure === 'cancel rejects'
          ? vi.fn(async () => { throw new Error('connection lost'); })
          : undefined,
      });
      const result = await startAndRetry(useSettings, actions);
      await startAndRetryAgain(result);
      expect(authenticateAccount).toHaveBeenCalledTimes(1);
    });
  }

  it('does not start another login when the status refresh after cancel is unconfirmed', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const actions = pendingActions({
      authenticateAccount,
      cancelAccount: vi.fn(async () => confirmed),
      getAccountState: vi.fn(async () => { throw new Error('status unknown'); }),
    });
    const result = await startAndRetry(useSettings, actions);
    await startAndRetryAgain(result);
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
  });

  it('does not start another login when the native cancel result says not cancelled', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const cancelAccount = vi.fn(async () => notCancelled);
    const result = await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount }));
    await startAndRetryAgain(result);
    expect(cancelAccount).toHaveBeenCalledTimes(2);
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
  });

  it('does not start another login when the native cancel result reports failure', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const cancelAccount = vi.fn(async () => failed);
    const result = await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount }));
    await startAndRetryAgain(result);
    expect(cancelAccount).toHaveBeenCalledTimes(2);
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
  });

  for (const [shape, value] of [
    ['missing', undefined],
    ['null', null],
    ['empty', {}],
    ['without cancelled', { ok: true }],
    ['non-boolean', { ok: 'true', cancelled: true }],
  ] as const) {
    it(`does not start another login when the native cancel result is ${shape}`, async () => {
      const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
      const cancelAccount = vi.fn(async () => value) as unknown as CancelAction;
      const result = await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount }));
      await startAndRetryAgain(result);
      expect(authenticateAccount).toHaveBeenCalledTimes(1);
    });
  }

  it('does not start a second login after cancellation refreshes to an already ready account', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const cancelAccount = vi.fn(async () => confirmed);
    let reads = 0;
    const getAccountState = vi.fn(async () => (++reads === 1 ? signedOut : alreadyAuthenticated));
    await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount, getAccountState }));
    expect(cancelAccount).toHaveBeenCalledTimes(1);
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
  });

  it('allows retry after cancellation and state reconciliation succeed', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const cancelAccount = vi.fn(async () => confirmed);
    await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount }));
    expect(cancelAccount).toHaveBeenCalledTimes(1);
    expect(authenticateAccount).toHaveBeenCalledTimes(2);
  });

  it('retries login only after a later cancel and status refresh both succeed', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    let attempts = 0;
    const cancelAccount = vi.fn(async () => {
      attempts += 1;
      return attempts === 1 ? failed : confirmed;
    });
    const result = await startAndRetry(useSettings, pendingActions({ authenticateAccount, cancelAccount }));
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
    await startAndRetryAgain(result);
    expect(cancelAccount).toHaveBeenCalledTimes(2);
    expect(authenticateAccount).toHaveBeenCalledTimes(2);
  });
});

describe('A7 account lifecycle without implicit server cancellation', () => {
  it('stops polling on unmount and never cancels the server operation', async () => {
    const cancelAccount = vi.fn(async () => confirmed);
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const actions = pendingActions({ authenticateAccount, cancelAccount });
    const { result, unmount } = renderHook(() => useAccountSettings(actions));
    await act(async () => {});
    act(() => { void result.current.run('login'); });
    await act(async () => {});
    unmount();
    expect(cancelAccount).not.toHaveBeenCalled();
    expect(authenticateAccount).toHaveBeenCalledTimes(1);
  });

  it('re-reads status for an unknown receipt and does not begin again', async () => {
    const authenticateAccount = vi.fn(() => new Promise<never>(() => {}));
    const getAccountState = vi.fn(async () => ({
      account: { status: 'unknown' as const, message: '授权操作 op-9 仍在进行；请刷新以读取服务端回执。' },
      device: { status: 'not-ready' as const },
    }));
    const actions = pendingActions({ authenticateAccount, getAccountState });
    const { result } = renderHook(() => useAccountSettings(actions));
    await act(async () => {});
    await act(async () => { void result.current.retry(); });
    expect(authenticateAccount).not.toHaveBeenCalled();
    expect(getAccountState.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(result.current.snapshot.account.status).toBe('unknown');
  });
});
