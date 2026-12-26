/*
 * Decision record (unified notifications, dev-02): the notification state
 * layer is exercised through a harness button, independently of whatever page
 * is shown. The harness used to open the deleted Agent 设置 destination first;
 * with that destination gone (GUI rework F-d1, 2026-12-08) it needs no extra
 * capability.
 * Decision record (GUI rework F, 2026-12-09): the local notification centre is deleted
 * (F-interfaces.md §7.2, §8.8-5; rework plan section 2: the bell shows daemon
 * notifications, which P5 builds). Warnings and errors reach the user as toasts
 * only: nothing is kept behind a bell, so no unread count and no history. The
 * tests of the centre's list, its clear button and its unread count went with
 * it. A module that supplies no `notifications` popover gets no bell: the shell
 * must not draw one over content of its own.
 */
import { vi } from 'vitest';
import { GuiCapabilitiesProvider } from '../../../src/app/capabilities';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer } from 'react';
import { AppShell } from '../../../src/app/AppShell';
import { appReducer } from '../../../src/state/appReducer';
import { createFixtureState } from '../../../src/dev/fixtures/fixture-state';
import type { AppState } from '../../../src/state/types';
import { DEMO_BASELINE, AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
const CAPABILITIES = AUTHENTICATED_TEST_CAPABILITIES;

function NotificationHarness() {
  const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
  return <><button onClick={() => dispatch({ type: 'push-notice', tone: 'warning', text: '功能暂不可用。', source: 'connection.adapter.manage' })}>触发测试通知</button>
    <GuiCapabilitiesProvider value={CAPABILITIES}><AppShell state={state} dispatch={dispatch} /></GuiCapabilitiesProvider></>;
}

describe('统一通知：状态层', () => {
  it('push-notice 入队且同文案去重', () => {
    let state: AppState = createFixtureState(DEMO_BASELINE);
    state = appReducer(state, { type: 'push-notice', tone: 'info', text: 'A' });
    state = appReducer(state, { type: 'push-notice', tone: 'warning', text: 'B' });
    state = appReducer(state, { type: 'push-notice', tone: 'info', text: 'A' });
    expect(state.notices.map((n) => n.text)).toEqual(['B', 'A']);
  });

  it('warning 与 error 只进 toast 队列，不留下任何历史或未读数', () => {
    let state: AppState = createFixtureState(DEMO_BASELINE);
    for (const tone of ['warning', 'error', 'info'] as const) {
      state = appReducer(state, { type: 'push-notice', tone, text: tone });
    }
    state = appReducer(state, { type: 'dismiss-notice', id: state.notices[0]!.id });
    expect(state.notices.map((n) => n.text)).toEqual(['error', 'info']);
    expect(Object.keys(state).filter((key) => /center|notification/i.test(key))).toEqual([]);
  });

  it('session-identity 仅在确认身份变化时清空 toast；登出期间的条目保留', () => {
    const raise = (state: AppState) => appReducer(state, { type: 'push-notice', tone: 'warning', text: 'w' });
    const identity = (state: AppState, value: string | null) => appReducer(state, { type: 'session-identity', identity: value });
    let state = identity(createFixtureState(DEMO_BASELINE), null);
    state = identity(raise(state), 'a');
    expect(state.notices).toHaveLength(1);
    expect(identity(state, 'a')).toBe(state);
    expect(identity(state, '').notices).toHaveLength(1);
    expect(identity(state, 'b').notices).toEqual([]);
    expect(identity(state, null).notices).toEqual([]);
    expect(identity(raise(identity(state, null)), 'a').notices).toHaveLength(1);
  });

  it('带身份的 toast 只在同一身份下加入', () => {
    const raise = (state: AppState, value?: string) => appReducer(state, { type: 'push-notice', tone: 'warning', text: 'w', identity: value });
    const state = appReducer(createFixtureState(DEMO_BASELINE), { type: 'session-identity', identity: 'b' });
    expect(raise(state, 'a')).toBe(state);
    expect(raise(state, 'b').notices).toHaveLength(1);
    expect(raise(state, '').notices).toHaveLength(1);
    expect(raise(state).notices).toHaveLength(1);
  });

  it('旧 set-notice 镜像进 toast 队列', () => {
    let state: AppState = createFixtureState(DEMO_BASELINE);
    state = appReducer(state, { type: 'set-notice', text: '功能暂不可用。' });
    expect(state.notices.map((n) => n.text)).toEqual(['功能暂不可用。']);
  });

  it('push-notice 携带来源；看起来相同的提示只留最新一条，来源不同也一样', () => {
    let state: AppState = createFixtureState(DEMO_BASELINE);
    state = appReducer(state, {
      type: 'push-notice', tone: 'warning', text: '功能暂不可用。', source: 'agent.start',
    });
    state = appReducer(state, {
      type: 'push-notice', tone: 'warning', text: '功能暂不可用。', source: 'connection.adapter.add',
    });
    state = appReducer(state, {
      type: 'push-notice', tone: 'warning', text: '功能暂不可用。', source: 'agent.start',
    });
    expect(state.notices.map((n) => n.source)).toEqual(['agent.start']);
    state = appReducer(state, { type: 'push-notice', tone: 'error', text: '功能暂不可用。' });
    expect(state.notices.map((n) => n.tone)).toEqual(['warning', 'error']);
  });

  it('相同的提示合成一条时，旧的那条带的按钮和回调留下', () => {
    const action = { label: '刷新', onSelect: vi.fn() };
    const newer = { label: '重试', onSelect: vi.fn() };
    const offered = appReducer(createFixtureState(DEMO_BASELINE), { type: 'push-notice', tone: 'info', text: '有更新。', source: 'a', action });
    const pushed = appReducer(offered, { type: 'push-notice', tone: 'info', text: '有更新。', source: 'b' });
    const mirrored = appReducer(offered, { type: 'set-notice', text: '有更新。' });
    for (const state of [pushed, mirrored]) {
      expect(state.notices).toHaveLength(1);
      expect(state.notices[0]!.id).not.toBe(offered.notices[0]!.id);
      expect(state.notices[0]!.action).toBe(action);
    }
    const replaced = appReducer(pushed, { type: 'push-notice', tone: 'info', text: '有更新。', action: newer });
    expect(replaced.notices.map((n) => n.action)).toEqual([newer]);
  });

  it('旧 set-notice 镜像不携带来源', () => {
    let state: AppState = createFixtureState(DEMO_BASELINE);
    state = appReducer(state, { type: 'set-notice', text: '功能暂不可用。' });
    expect(state.notices[0].source).toBeUndefined();
  });
});

describe('统一通知：界面', () => {
  it('没有模块提供通知弹层时，外壳不画铃铛', () => {
    render(<NotificationHarness />);

    expect(screen.queryByRole('button', { name: /^通知/ })).toBeNull();
    expect(screen.getByRole('button', { name: '我的账号' })).toBeInTheDocument();
  });

  it('toast 可手动关闭', async () => {
    const user = userEvent.setup();
    render(<NotificationHarness />);
    await user.click(screen.getByRole('button', { name: '触发测试通知' }));
    const host = document.querySelector('.toast-host') as HTMLElement;
    await user.click(within(host).getByRole('button', { name: '关闭提示' }));
    expect(document.querySelector('.toast-host')).toBeNull();
  });
});
