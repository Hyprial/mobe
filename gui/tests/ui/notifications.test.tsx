/*
 * Decision record (unavailable copy to notifications, PR 1f/F0, 2026-11-14):
 * behaviour contract of the notification port. Operating an unavailable
 * function raises one warning toast `${subject}暂不可用。` in the polite live
 * region that leaves after the usual delay; the technical code never enters the
 * toast text, it travels as the notice `source`; a toast must be layered above an
 * open dialog; a missing provider fails loudly.
 * Decision record (GUI rework F, 2026-12-09): the local notification centre is deleted, so the
 * two cases that read the entry and its source from its list are replaced by one that checks the
 * toast text alone. A notice keeps its `source` as data: no surface shows it,
 * and P5's notifications do not read the local notices (coordinator decision B, 2026-12-09).
 * (#2881, 2026-12-25) Toasts that stay are docked in the page and those that leave float; one live region holds both.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer, useState, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppShell } from '../../src/app/AppShell';
import { GuiCapabilitiesProvider } from '../../src/app/capabilities';
import { Dialog } from '../../src/components/primitives';
import {
  unavailableNotice,
  unavailableText,
  useNotify,
  useNotifyUnavailable,
} from '../../src/components/notifications';
import { ToastHost } from '../../src/components/ToastHost';
import { createFixtureState } from '../../src/dev/fixtures/fixture-state';
import { appReducer } from '../../src/state/appReducer';
import { DEMO_BASELINE } from '../support/demo-baseline';
import { expectUnavailableToast, renderWithNotifications } from '../support/notify-harness';


function UnavailableButton() {
  const notifyUnavailable = useNotifyUnavailable();
  return (
    <button
      type="button"
      onClick={() => notifyUnavailable('创建 Agent', { code: 'METHOD_NOT_FOUND', source: 'agent.create' })}
    >
      创建
    </button>
  );
}

afterEach(() => {
  vi.useRealTimers();
});

describe('unavailableNotice', () => {
  it('formats the text and a source without the reason', () => {
    expect(unavailableText('创建 Agent')).toBe('创建 Agent暂不可用。');
    expect(unavailableNotice('创建 Agent')).toEqual({
      tone: 'warning',
      text: '创建 Agent暂不可用。',
      source: '创建 Agent',
      autoDismiss: true,
    });
    const detailed = unavailableNotice('创建 Agent', {
      code: 'METHOD_NOT_FOUND',
      source: 'agent.create',
      reason: '当前后端目录没有声明 agent.create。',
    });
    expect(detailed.source).toBe('agent.create · METHOD_NOT_FOUND');
    expect(detailed.text).toBe('创建 Agent暂不可用。');
    expect(unavailableNotice('创建 Agent', { code: 'X' }).source).toBe('X');
  });
});

describe('useNotifyUnavailable', () => {
  it('expires the old trial refusal even when a status poll rerenders the shell', () => {
    vi.useFakeTimers();
    const dispatch = vi.fn();
    const notice = { ...unavailableNotice('试聊'), id: 23 };
    const view = render(<ToastHost notices={[notice]} dispatch={dispatch} />);
    for (let i = 0; i < 3; i++) {
      vi.advanceTimersByTime(1000);
      view.rerender(<ToastHost notices={[notice]} dispatch={dispatch} />);
    }
    expect(dispatch).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(dispatch).toHaveBeenCalledExactlyOnceWith({ type: 'dismiss-notice', id: 23 });
  });

  it('raises one warning toast that leaves after the usual delay', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithNotifications(<UnavailableButton />);
    expect(document.querySelector('.toast-host')).toBeNull();

    await user.click(screen.getByRole('button', { name: '创建' }));
    expectUnavailableToast('创建 Agent暂不可用。');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3900);
    });
    expectUnavailableToast('创建 Agent暂不可用。');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(document.querySelector('.toast')).toBeNull();
  });

  it('keeps a warning without autoDismiss on screen until it is closed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    function Persistent() {
      const notify = useNotify();
      return (
        <button type="button" onClick={() => notify({ tone: 'warning', text: '写入被拒绝。' })}>
          触发
        </button>
      );
    }
    renderWithNotifications(<Persistent />);

    await user.click(screen.getByRole('button', { name: '触发' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });

    expect(document.querySelectorAll('.toast.toast-warning')).toHaveLength(1);
  });

  it('docks the toasts that stay with the newest first, floats the ones that leave, and publishes the height only while one is docked', () => {
    const dispatch = vi.fn();
    const notices = [
      { id: 1, tone: 'warning' as const, text: '写入被拒绝。' },
      { ...unavailableNotice('试聊'), id: 2 },
      { id: 3, tone: 'success' as const, text: '已保存', action: { label: '刷新', onSelect: vi.fn() } },
      { id: 4, tone: 'info' as const, text: '已复制' },
    ];
    const height = () => document.documentElement.style.getPropertyValue('--ui-notice-height');
    const texts = (group: string) => [...document.querySelectorAll(`${group} .toast-text`)].map((node) => node.textContent);
    const view = render(<ToastHost notices={notices} dispatch={dispatch} />);
    expect(texts('.toast-dock')).toEqual(['已保存', '写入被拒绝。']);
    expect(texts('.toast-float')).toEqual(['试聊暂不可用。', '已复制']);
    expect(screen.getAllByRole('status')).toHaveLength(1);
    expect(height()).toBe('0px');
    view.rerender(<ToastHost notices={[notices[3]!]} dispatch={dispatch} />);
    expect(document.querySelector('.toast-dock')).toBeNull();
    expect(height()).toBe('');
  });

  it('scrolls the dock back to the newest toast when one arrives, and leaves it alone otherwise', () => {
    const notice = (id: number) => ({ id, tone: 'warning' as const, text: `第 ${id} 条` });
    const view = render(<ToastHost notices={[notice(1), notice(2)]} dispatch={vi.fn()} />);
    const dock = document.querySelector('.toast-dock') as HTMLElement;
    dock.scrollTop = 40;
    view.rerender(<ToastHost notices={[notice(1), notice(2)]} dispatch={vi.fn()} />);
    expect(dock.scrollTop).toBe(40);
    view.rerender(<ToastHost notices={[notice(1), notice(2), notice(3)]} dispatch={vi.fn()} />);
    expect(dock.scrollTop).toBe(0);
  });

  it('deduplicates repeated operations of the same function', async () => {
    const user = userEvent.setup();
    renderWithNotifications(<UnavailableButton />);

    await user.click(screen.getByRole('button', { name: '创建' }));
    await user.click(screen.getByRole('button', { name: '创建' }));

    expect(document.querySelectorAll('.toast')).toHaveLength(1);
  });

  it('keeps the reason out of the toast text and shows no source line anywhere', async () => {
    const user = userEvent.setup();
    function Shell() {
      const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
      return (
        <>
          <button type="button" onClick={() => dispatch({ type: 'push-notice', ...unavailableNotice('创建 Agent', { code: 'METHOD_NOT_FOUND', source: 'agent.create' }) })}>
            触发
          </button>
          <ToastHost notices={state.notices} dispatch={dispatch} />
        </>
      );
    }
    render(<Shell />);

    await user.click(screen.getByRole('button', { name: '触发' }));

    expectUnavailableToast('创建 Agent暂不可用。');
    const text = document.body.textContent ?? '';
    expect(text).not.toMatch(/METHOD_NOT_FOUND|agent\.create|来源/);
    expect(appReducer(createFixtureState(DEMO_BASELINE), { type: 'push-notice', ...unavailableNotice('创建 Agent', { code: 'METHOD_NOT_FOUND', source: 'agent.create' }) }).notices)
      .toMatchObject([{ text: '创建 Agent暂不可用。', source: 'agent.create · METHOD_NOT_FOUND' }]);
  });

  it('fails loudly without a provider', async () => {
    const user = userEvent.setup();
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const thrown: unknown[] = [];
    function Probe() {
      const notifyUnavailable = useNotifyUnavailable();
      return (
        <button
          type="button"
          onClick={() => {
            try {
              notifyUnavailable('创建 Agent');
            } catch (error) {
              thrown.push(error);
            }
          }}
        >
          触发
        </button>
      );
    }
    render(<Probe />);

    await user.click(screen.getByRole('button', { name: '触发' }));

    expect((thrown[0] as Error).message).toBe('notifications provider is missing');
    errors.mockRestore();
  });
});

function SignedOutCapabilities({ children }: { readonly children: ReactNode }) {
  return (
    <GuiCapabilitiesProvider value={{
      account: {
        getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'ready' as const } }),
      },
    }}>
      {children}
    </GuiCapabilitiesProvider>
  );
}

describe('AppShell notifications', () => {
  it('mounts one toast host and the provider in a signed-out frame of the regular shell', async () => {
    function SignedOut() {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createFixtureState(DEMO_BASELINE), { type: 'navigate', page: 'chat' }));
      return (
        <>
          <button type="button" onClick={() => dispatch({ type: 'push-notice', ...unavailableNotice('导出报告') })}>
            触发
          </button>
          <SignedOutCapabilities>
            <AppShell state={state} dispatch={dispatch} />
          </SignedOutCapabilities>
        </>
      );
    }
    const user = userEvent.setup();
    render(<SignedOut />);
    await screen.findByRole('button', { name: '立即加入' });

    await user.click(screen.getByRole('button', { name: '触发' }));

    expect(document.querySelectorAll('.toast-host')).toHaveLength(1);
    expect(document.querySelector('.toast-host')).toHaveTextContent('导出报告暂不可用。');
  });
});

describe('toast layering', () => {
  it('is above the dialog layers', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/styles/tokens.css'), 'utf8');
    const token = (name: string): number => Number(new RegExp(`--ui-z-${name}:\\s*(\\d+)`).exec(css)?.[1]);
    expect(token('toast')).toBeGreaterThan(token('dialog'));
    expect(token('toast')).toBeGreaterThan(token('dialog-popover'));
  });

  it('keeps the developer tool layer above the toast layer', () => {
    const tokens = readFileSync(resolve(process.cwd(), 'src/styles/tokens.css'), 'utf8');
    const dev = readFileSync(resolve(process.cwd(), 'src/dev/dev-module-index.css'), 'utf8');
    const toast = Number(/--ui-z-toast:\s*(\d+)/.exec(tokens)?.[1]);
    const layer = /\.dev-tools-layer\s*\{[^}]*z-index:\s*calc\(var\(--ui-z-toast\)\s*\+\s*(\d+)\)/s.exec(dev);
    expect(layer, 'the dev layer z-index must be derived from the toast token').not.toBeNull();
    expect(toast).toBeGreaterThan(0);
    expect(Number(layer![1])).toBeGreaterThan(0);
  });

  it('shows a toast raised from an open dialog', async () => {
    const user = userEvent.setup();
    function FromDialog() {
      const notifyUnavailable = useNotifyUnavailable();
      const [open, setOpen] = useState(true);
      return (
        <Dialog open={open} title="新建组织" onClose={() => setOpen(false)}>
          <button type="button" onClick={() => notifyUnavailable('新建组织')}>
            提交
          </button>
        </Dialog>
      );
    }
    renderWithNotifications(<FromDialog />);

    await user.click(screen.getByRole('button', { name: '提交' }));

    expect(screen.getByRole('dialog', { name: '新建组织' })).toBeInTheDocument();
    expectUnavailableToast('新建组织暂不可用。');
  });
});

describe('a toast with an action', () => {
  function ActionToast({ autoDismiss = false, onSelect }: { readonly autoDismiss?: boolean; readonly onSelect?: () => void }) {
    const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
    return (
      <>
        <button
          type="button"
          onClick={() =>
            dispatch({ type: 'push-notice', tone: 'success', text: '已分享到动态。', autoDismiss, action: { label: '立即查看', onSelect: onSelect ?? vi.fn() } })
          }
        >
          触发
        </button>
        <ToastHost notices={state.notices} dispatch={dispatch} />
      </>
    );
  }

  it('lets page clicks through a floating toast but not through a docked one, and both keep their controls', () => {
    const style = document.createElement('style');
    style.textContent = readFileSync(resolve(process.cwd(), 'src/components/notification.css'), 'utf8');
    document.head.append(style);
    try {
      render(<ToastHost dispatch={vi.fn()} notices={[
        { id: 1, tone: 'info', text: '已复制。' },
        { id: 2, tone: 'success', text: '已分享到动态。', action: { label: '立即查看', onSelect: vi.fn() } },
      ]} />);
      const pointer = (element: Element) => getComputedStyle(element).pointerEvents;

      expect(pointer(screen.getByText('已复制。'))).toBe('none');
      expect(pointer(screen.getByText('已分享到动态。'))).toBe('auto');
      expect(pointer(screen.getByRole('button', { name: '立即查看' }))).toBe('auto');
      expect(screen.getAllByRole('button', { name: '关闭提示' }).map(pointer)).toEqual(['auto', 'auto']);
    } finally {
      style.remove();
    }
  });

  it('keeps the action in the queue', () => {
    const state = appReducer(createFixtureState(DEMO_BASELINE), {
      type: 'push-notice',
      tone: 'success',
      text: '已分享到动态。',
      action: { label: '立即查看', onSelect: vi.fn() },
    });
    expect(state.notices[0]).toMatchObject({ text: '已分享到动态。', action: { label: '立即查看' } });
    expect(typeof state.notices[0]!.action?.onSelect).toBe('function');
  });

  it('renders the action as a button that runs the caller’s function', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<ActionToast onSelect={onSelect} />);
    await user.click(screen.getByRole('button', { name: '触发' }));
    const action = screen.getByRole('button', { name: '立即查看' });
    expect(action.closest('.toast')).toHaveTextContent('已分享到动态。');
    await user.click(action);
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '立即查看' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(document.querySelector('.toast')).toBeNull();
  });

  it('does not leave on its own while the action is offered', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ActionToast autoDismiss />);
    await user.click(screen.getByRole('button', { name: '触发' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(screen.getByRole('button', { name: '立即查看' })).toBeInTheDocument();
  });

  it('leaves on its own as before when it carries no action', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    function Plain() {
      const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
      return (
        <>
          <button type="button" onClick={() => dispatch({ type: 'push-notice', tone: 'success', text: '已保存。' })}>触发</button>
          <ToastHost notices={state.notices} dispatch={dispatch} />
        </>
      );
    }
    render(<Plain />);
    await user.click(screen.getByRole('button', { name: '触发' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });
    expect(document.querySelector('.toast')).toBeNull();
  });
});
