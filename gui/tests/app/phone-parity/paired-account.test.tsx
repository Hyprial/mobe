/**
 * The account a paired phone shows (#2429, 2026-12-24): the handshake name first, the computer's own status after
 * that, an account id never, and no way to sign the computer out.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AuthOperationGetResult, AuthReloginResult } from '../../../src/client/generated/types';
import { createPairedAccountActions, type AccountActions } from '../../../src/features/account';
import { OWNER, example, mountPhone, openMenu, press } from './support';

const ID = OWNER.slice('u.'.length);

function status(username: string | undefined): AccountActions {
  return {
    getAccountState: async () => ({
      account: { status: 'authenticated', owner: `user:${OWNER}`, ...(username === undefined ? {} : { username }) },
      device: { status: 'not-ready' },
    }),
    logoutAccount: vi.fn(),
  } as AccountActions;
}

async function shown(actions: AccountActions) {
  const { account } = await actions.getAccountState!();
  return account.status === 'authenticated' ? account.username : null;
}

describe('paired account', () => {
  it.each([
    ['bob', 'alice', 'bob'],
    ['user:bob', 'alice', 'bob'],
    [undefined, 'alice', 'alice'],
    ['  ', 'alice', 'alice'],
    [OWNER, 'alice', 'alice'],
    [`user:${OWNER}`, 'alice', 'alice'],
    [ID, 'alice', 'alice'],
    [OWNER, undefined, '我'],
    [OWNER, OWNER, '我'],
  ])('shows the status name %j with the handshake name %j as %s', async (username, name, expected) => {
    expect(await shown(createPairedAccountActions(status(username), { owner: OWNER, name }, true))).toBe(expected);
  });

  it('opens with the handshake name and no owner, and keeps the real device state', async () => {
    const actions = createPairedAccountActions(status('bob'), { owner: OWNER, name: 'alice' }, true);
    expect(actions.openingAccount).toEqual({ status: 'authenticated', username: 'alice' });
    expect((await actions.getAccountState!()).device.status).toBe('not-ready');
  });

  it.each([true, false])('never offers signing the computer out, status served=%s', (served) => {
    expect(createPairedAccountActions(status('bob'), { owner: OWNER, name: 'alice' }, served).logoutAccount).toBeUndefined();
  });

  it('keeps the account of the handshake on a computer that serves no status', async () => {
    const actions = createPairedAccountActions(status('bob'), { owner: OWNER, name: 'alice' }, false);
    expect(Object.keys(actions)).toEqual(['getAccountState']);
    expect(await actions.getAccountState!()).toEqual({
      account: { status: 'authenticated', owner: OWNER, username: 'alice' }, device: { status: 'ready' },
    });
  });

  it('goes to no login page, and follows the status and display name of the computer', async () => {
    const phone = await mountPhone({ ownerName: 'phone-name', cases: { 'user.profile.get': 'named' } });
    expect(screen.queryByText('请先登录')).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: '我的账号' }));
    await phone.expectCall('onboarding.status');
    await waitFor(() => expect(document.querySelector('.app-account-menu__name')).toHaveTextContent('Alice Chen'));
    expect(screen.queryByText('请先登录')).toBeNull();
    expect(document.body.innerHTML).not.toContain(ID);
  });

  it('shows expired sign-in in settings and polls the relogin started by the paired phone', async () => {
    const { result: begin } = example<AuthReloginResult>('auth.relogin', 'relogin-until-serving');
    const { result: receipt } = example<AuthOperationGetResult>('auth.operation.get', 'pending-login');
    const { operation } = receipt;
    if (!begin.verification || operation.kind !== 'login' || !operation.verification) {
      throw new Error('Expected sign-in examples with verification codes');
    }
    const expiresAt = new Date(Date.now() + 300_000).toISOString();
    const started = { ...begin, verification: { ...begin.verification, expiresAt, userCode: 'JKLM-NPQR' } };
    const pending = { ...receipt, operation: { ...operation, verification: { ...operation.verification, expiresAt } } };
    const popup = { closed: false, opener: window, location: { href: 'about:blank', replace: vi.fn() }, close: vi.fn() };
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => popup as unknown as Window);
    try {
      const phone = await mountPhone({
        cases: { 'onboarding.status': 'login-expired' },
        answers: { 'auth.relogin': () => started, 'auth.operation.get': () => pending },
      });
      await openMenu('我的账号');
      await press('用户设置');
      const signIn = within(await screen.findByRole('region', { name: '账号登录' }));
      expect(await signIn.findByText('登录已失效，请重新登录')).toBeInTheDocument();
      expect(phone.calls.filter(({ method }) => method.startsWith('auth.'))).toEqual([]);

      fireEvent.click(signIn.getByRole('button', { name: '登录 mobe' }));
      expect(await signIn.findByText(`授权码：${operation.verification.userCode}`)).toBeInTheDocument();
      expect(phone.called('auth.relogin')).toEqual([expect.objectContaining({ operationKey: expect.stringMatching(/\S/) })]);
      expect(phone.called('auth.login.begin')).toEqual([]);
      const polls = phone.called('auth.operation.get');
      expect(polls.length).toBeGreaterThan(0);
      for (const params of polls) expect(params).toMatchObject({ operationId: started.operationId });
    } finally {
      openSpy.mockRestore();
    }
  });
});
