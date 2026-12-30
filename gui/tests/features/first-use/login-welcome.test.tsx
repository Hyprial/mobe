/**
 * Behavior tests for DEV-UI-06 #522 F01/B01 signed-out welcome transition and
 * unconfirmed account gate on LoginRequiredPage.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { LoginRequiredPage } from '../../../src/app/LoginRequiredPage';

describe('LoginRequiredPage welcoming transition (F01 / B01)', () => {
  it('offers a single first step before asking the user to sign in', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    render(<LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={vi.fn()} />);
    expect(screen.queryByRole('button', { name: '去登录' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '立即加入' }));
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '去登录' })).toBeEnabled();
  });

  it('clears the invitation and its error when starting over', async () => {
    const user = userEvent.setup();
    const onInvite = vi.fn();
    render(<LoginRequiredPage page="chat" confirmed onLogin={vi.fn()} onRefresh={vi.fn()} onInvite={onInvite} />);
    expect(screen.getAllByRole('button')).toHaveLength(1);
    const start = () => user.click(screen.getByRole('button', { name: '立即加入' }));
    await start();
    await user.type(screen.getByLabelText('邀请码或邀请链接'), 'invalid');
    await user.click(screen.getByRole('button', { name: '登录后加入组织' }));
    expect(screen.getByText('请输入账号核验邀请链接。')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '重新开始' }));
    expect(screen.getAllByRole('button')).toHaveLength(1);
    await start();
    expect(screen.getByLabelText('邀请码或邀请链接')).toHaveValue('');
    expect(screen.queryByText('请输入账号核验邀请链接。')).toBeNull();
    expect(onInvite).not.toHaveBeenCalled();
  });

  it('shows the mobe welcome hero and transitions to setup progress on 立即加入, with 重新开始 back to welcome', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={onRefresh} />);

    expect(screen.getByRole('heading', { name: '你好，我是 mobé' })).toBeInTheDocument();
    expect(screen.getByText('让每个人都能调动一支 Agent 团队')).toBeVisible();
    expect(screen.getAllByRole('button')).toEqual([screen.getByRole('button', { name: '立即加入' })]);
    expect(screen.getByText('请先登录')).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '立即加入' }));

    expect(screen.getByRole('heading', { name: '登录 mobe 账号' })).toBeInTheDocument();
    const stepper = screen.getByRole('navigation', { name: '首次设置进度' });
    expect(within(stepper).getByText('账号登录')).toBeInTheDocument();
    expect(within(stepper).getByText('设备准备')).toBeInTheDocument();
    expect(within(stepper).getByText('本机模型账号')).toBeInTheDocument();
    expect(screen.getByText(/添加本机模型账号/)).toBeInTheDocument();
    expect(screen.queryByText(/AI 引擎/)).toBeNull();
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('账号登录');

    await user.click(screen.getByRole('button', { name: '重新开始' }));
    expect(screen.getByRole('heading', { name: '你好，我是 mobé' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();

    expect(screen.queryByRole('button', { name: '去登录' })).toBeNull();
    expect(screen.getByRole('button', { name: '立即加入' })).toBeEnabled();
    expect(onLogin).not.toHaveBeenCalled();
    expect(onRefresh).not.toHaveBeenCalled();
  });

  it('invokes onLogin from the login progress step as well', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: '立即加入' }));
    await user.click(screen.getByRole('button', { name: '去登录' }));

    expect(onLogin).toHaveBeenCalledTimes(1);
  });

  it('keeps the unconfirmed account path intact without welcome hero or setup progress', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();

    render(<LoginRequiredPage page="chat" confirmed={false} onLogin={onLogin} onRefresh={onRefresh} />);

    expect(screen.getByText('账号状态未确认')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '你好，我是 mobé' })).toBeNull();
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(onRefresh).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: '去登录' }));
    expect(onLogin).toHaveBeenCalledTimes(1);
  });
});
