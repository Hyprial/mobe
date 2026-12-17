/** Signed-out users start at login. An unknown account still needs a refresh. */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { LoginRequiredPage } from '../../../src/app/LoginRequiredPage';

describe('LoginRequiredPage', () => {
  it('opens login directly without starting authorization or showing the welcome step', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={onRefresh} />);

    expect(screen.queryByRole('button', { name: '立即加入' })).toBeNull();
    expect(screen.queryByRole('button', { name: '重新开始' })).toBeNull();
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '登录 mobe 账号' })).toBeInTheDocument();
    const stepper = screen.getByRole('navigation', { name: '首次设置进度' });
    expect(within(stepper).getByText('账号登录')).toBeInTheDocument();
    expect(within(stepper).getByText('设备准备')).toBeInTheDocument();
    expect(within(stepper).getByText('接入引擎')).toBeInTheDocument();
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('账号登录');

    await user.click(screen.getByRole('button', { name: '去登录' }));
    expect(onLogin).toHaveBeenCalledTimes(1);
    expect(onRefresh).not.toHaveBeenCalled();
  });

  it('keeps the unconfirmed account path intact without welcome hero or setup progress', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed={false} onLogin={onLogin} onRefresh={onRefresh} />);

    expect(screen.getByText('账号状态未确认')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '你好，我是 mobe' })).toBeNull();
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(onRefresh).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: '去登录' }));
    expect(onLogin).toHaveBeenCalledTimes(1);
  });
});
