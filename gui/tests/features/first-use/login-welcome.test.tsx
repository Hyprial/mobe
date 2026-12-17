/** Signed-out users start at login. An unknown account still needs a refresh. */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { LoginRequiredPage } from '../../../src/app/LoginRequiredPage';

describe('LoginRequiredPage', () => {
  it('offers exactly one action and waits for a click', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={onRefresh} />);

    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(screen.getByText('欢迎加入新世纪的 agent 网络。')).toBeVisible();
    expect(screen.queryByText('聊天')).toBeNull();
    expect(screen.queryByRole('button', { name: '重新开始' })).toBeNull();
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '你好我是mobe' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();
    expect(screen.queryByText(/AI 引擎/)).toBeNull();

    await user.click(screen.getByRole('button', { name: '立即加入' }));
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
