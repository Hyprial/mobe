/**
 * The failure page (#1649): what each origin of a missing session says, and when a reload is offered.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { BootstrapUnavailable } from '../../src/app/BootstrapUnavailable';
import { BrowserBootstrapError, canResumeSession } from '../../src/app/backend';

function show(error: unknown, canReload = false, onReload = vi.fn()) {
  render(<BootstrapUnavailable error={error} canReload={canReload} onReload={onReload} />);
  return onReload;
}

const stored = (view: string | null) => ({ storage: { getItem: () => view, setItem: vi.fn(), removeItem: vi.fn() } });

describe('BootstrapUnavailable', () => {
  it('says that a session refused by the host ended and that mobe must be reopened', () => {
    show(new BrowserBootstrapError('SESSION_REQUIRED', 'refused', 401));
    expect(screen.getByRole('heading')).toHaveTextContent('会话已结束');
    expect(screen.getByRole('alert')).toHaveTextContent('请重新打开 mobe');
    expect(screen.getByText('SESSION_REQUIRED')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('does not claim an ended session when the address was opened without a launch', () => {
    show(new BrowserBootstrapError('SESSION_REQUIRED', 'no launch'));
    expect(screen.getByRole('heading')).toHaveTextContent('这个页面不能直接打开');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('offers the shell relaunch for an ended session, on a click only', async () => {
    const onReopen = vi.fn();
    render(<BootstrapUnavailable
      error={new BrowserBootstrapError('SESSION_REQUIRED', 'refused', 401)}
      canReload={false} onReload={vi.fn()} onReopen={onReopen}
    />);
    expect(screen.getByRole('heading')).toHaveTextContent('会话已结束');
    expect(onReopen).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '重新打开' }));
    expect(onReopen).toHaveBeenCalledOnce();
  });

  it.each([
    new BrowserBootstrapError('SESSION_REQUIRED', 'no launch'),
    new BrowserBootstrapError('SESSION_RECOVERY_TIMEOUT', 'timeout'),
  ])('offers no relaunch when no session ended (%s)', error => {
    render(<BootstrapUnavailable error={error} canReload={false} onReload={vi.fn()} onReopen={vi.fn()} />);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('offers the reload after a recovery timeout', async () => {
    const onReload = show(new BrowserBootstrapError('SESSION_RECOVERY_TIMEOUT', 'timeout'), true);
    expect(screen.getByRole('heading')).toHaveTextContent('本机服务连接超时');
    await userEvent.click(screen.getByRole('button', { name: '重新检查' }));
    expect(onReload).toHaveBeenCalledOnce();
  });
});

describe('canResumeSession', () => {
  it.each([
    ['SESSION_RECOVERY_TIMEOUT', 'view', true],
    ['HTTP_NOT_READY', 'view', true],
    ['HTTP_NOT_READY', null, false],
    ['LAUNCH_GRANT_USED', null, false],
    ['SESSION_REQUIRED', 'view', false],
    ['SESSION_CONTRACT_UNSUPPORTED', 'view', false],
  ] as const)('%s with proof %s: %s', (code, view, expected) => {
    expect(canResumeSession(new BrowserBootstrapError(code, 'refused', 503), stored(view))).toBe(expected);
  });

  it('is false when the storage cannot be read', () => {
    const storage = { getItem: () => { throw new Error('denied'); }, setItem: vi.fn(), removeItem: vi.fn() };
    expect(canResumeSession(new Error('render failed'), { storage })).toBe(false);
  });
});
