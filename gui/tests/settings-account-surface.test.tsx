import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import type { AccountActions, AccountProgress } from '../src/features/account';
import { stubAccountActions } from './support/account-actions';

async function settings(overrides: Partial<AccountActions> = {}) {
  const actions = { ...stubAccountActions(), ...overrides };
  const user = userEvent.setup();
  render(<App capabilities={{ account: actions }} />);
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  await user.click(screen.getByRole('button', { name: '用户设置' }));
  return { user, actions };
}

describe('settings account surface', () => {
  it('shares the real-event login progress panel in Settings', async () => {
    let progress!: (event: AccountProgress) => void;
    let finish!: (result: { status: 'authenticated'; owner: string }) => void;
    let signedIn = false;
    const getAccountState = vi.fn(async () => (signedIn ? {
      account: { status: 'authenticated' as const, owner: 'settings@example.invalid' },
      device: { status: 'ready' as const },
    } : {
      account: { status: 'unauthenticated' as const },
      device: { status: 'not-ready' as const },
    }));
    const { user } = await settings({
      getAccountState,
      authenticateAccount: () => new Promise((resolve) => { finish = resolve; }),
      subscribeAccountProgress: (listener) => {
        progress = listener;
        return () => {};
      },
    });
    await user.click(screen.getByRole('button', { name: '登录 mobe' }));

    act(() => progress({
      event: 'device',
      verificationUri: 'https://auth.example.invalid/device',
      userCode: 'SETTINGS',
      expiresIn: 300,
      interval: 5,
    }));
    expect(screen.getByText(/请在浏览器完成登录或注册/)).toBeInTheDocument();
    expect(screen.getByText('授权码：SETTINGS')).toBeInTheDocument();
    expect(screen.getByText(/切换账号.*取消授权.*重新登录.*新链接/)).toBeVisible();
    expect(screen.queryByText(/轮询间隔/)).not.toBeInTheDocument();

    signedIn = true;
    await act(async () => finish({
      status: 'authenticated',
      owner: 'settings@example.invalid',
    }));
    await user.click(await screen.findByRole('button', { name: '账号与登录' }));
    expect(await screen.findByText('settings@example.invalid（本机账号）')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '登录 mobe' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/设备状态：/)).not.toBeInTheDocument();
  });

  it('shows an unknown account receipt as unknown, never as completed', async () => {
    const getAccountState = vi.fn().mockResolvedValue({
      account: { status: 'unknown', message: '授权操作 op-9 仍在进行；请刷新以读取服务端回执。' },
      device: { status: 'not-ready' },
    });
    const { user } = await settings({ getAccountState });
    expect(await screen.findByText('授权操作 op-9 仍在进行；请刷新以读取服务端回执。')).toBeInTheDocument();
    expect(screen.queryByText('结果未确认，不视为已登录。')).not.toBeInTheDocument();
    expect(screen.queryByText('账号状态')).not.toBeInTheDocument();
    expect(screen.queryByText(/当前账号：/)).toBeNull();
    expect(getAccountState).toHaveBeenCalled();
    void user;
  });
});
