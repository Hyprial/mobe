/**
 * Decision record (GUI rework P1 layer G, 2026-12-09): the contract chat scenarios (J3 `contract-*`) and the agent-chat
 * mock they drove are deleted with the old chat page; chat previews read the Contract Mock through the capabilities.
 * The J3 option list loses those six values, and the directory check compares the fixture state with the fixture
 * directory the deleted mock used to return.
 */
import { CHAT_FIXTURE_DIRECTORY, CHAT_FIXTURE_TARGET } from '../src/dev/fixtures/chat-channels/directory';
import { appReducer, type StateBaseline } from '../src/state/appReducer';
import { createFixtureState } from '../src/dev/fixtures/fixture-state';
import { FIXTURE_AGENTS, FIXTURE_CONNECTIONS, FIXTURE_THREADS } from '../src/dev/fixtures/demo';
import { buildChatSeed } from '../src/dev/chat-scenarios';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DevPreviewApp } from '../src/dev/DevPreviewApp';
import { resetDevPreviewStore } from '../src/dev';
import { DevAgentScenarioSelector, DevChatScenarioSelector } from '../src/dev/DevScenarioSelector';

const DEMO_BASELINE: StateBaseline = {
  targets: FIXTURE_AGENTS,
  connections: FIXTURE_CONNECTIONS,
  threads: FIXTURE_THREADS,
};

beforeEach(() => {
  window.location.hash = '';
  resetDevPreviewStore();
});

afterEach(() => {
  window.location.hash = '';
  document.querySelectorAll('.dev-tools-host').forEach((node) => node.remove());
});

async function openPanel(
  user: ReturnType<typeof userEvent.setup>,
): Promise<HTMLElement> {
  await user.click(screen.getByRole('button', { name: '开发工具' }));
  return screen.getByRole('dialog', { name: '开发工具面板' });
}

describe('scenario selector surfaces', () => {
  it('keeps the J2 and J3 option sets and the data-mock-scenario hooks', () => {
    render(
      <>
        <DevAgentScenarioSelector value="baseline" onChange={vi.fn()} />
        <DevChatScenarioSelector value="baseline" onChange={vi.fn()} />
      </>,
    );

    const j2 = screen.getByLabelText('J2 场景');
    expect(j2).toHaveAttribute('data-mock-scenario', 'j2');
    expect(
      within(j2)
        .getAllByRole('option')
        .map((option) => option.getAttribute('value')),
    ).toEqual(['baseline', 'm04', 'm05', 'm06']);

    const j3 = screen.getByLabelText('J3 场景');
    expect(j3).toHaveAttribute('data-mock-scenario', 'j3');
    expect(
      within(j3)
        .getAllByRole('option')
        .map((option) => option.getAttribute('value')),
    ).toEqual(['baseline', 'm06', 'm07', 'm08', 'm23']);
  });

  it('limits the floating panel to the archived scenario selectors of the retained pages', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const panel = await openPanel(user);

    expect(within(panel).getAllByRole('combobox')).toHaveLength(2);
    expect(within(panel).getByLabelText('J2 场景')).toHaveAttribute('data-mock-scenario', 'j2');
    expect(within(panel).getByLabelText('J3 场景')).toHaveAttribute('data-mock-scenario', 'j3');
    expect(within(panel).queryByRole('button', { name: /init/ })).toBeNull();
    expect(within(panel).queryByLabelText(/J1|J5|J6|J7/)).toBeNull();
  });
});

describe('J3 local history semantics', () => {
  it.each([['m06', 0], ['m07', 1], ['m08', 0], ['m23', 2]] as const)('%s explicitly owns its history', (scenario, count) => {
    const state = createFixtureState(DEMO_BASELINE, buildChatSeed(scenario));
    expect(state.threads[CHAT_FIXTURE_TARGET]).toHaveLength(count);
    if (scenario === 'm07') expect(state.threads[CHAT_FIXTURE_TARGET][0]).toMatchObject({ author: 'user', delivery: 'failed', text: '请帮我检查模型连接。' });
    if (scenario === 'm06') expect(state.targets.find(t => t.id === CHAT_FIXTURE_TARGET)?.availability).toBe('needs-connection');
  });
});

it.each(['m06', 'm07', 'm08', 'm23'] as const)('%s uses the fixture directory and canonical URI throughout local state', scenario => {
  const directory = { targets: CHAT_FIXTURE_DIRECTORY };
  let state = createFixtureState(DEMO_BASELINE, buildChatSeed(scenario));
  expect(state.targets.map(t => ({ targetUri: t.id, displayName: t.displayName }))).toEqual(directory.targets.map(({ targetUri, displayName }) => ({ targetUri, displayName })));
  expect(state.activeTargetId).toBe(CHAT_FIXTURE_TARGET);
  expect(state.targets[0]).toMatchObject({ role: CHAT_FIXTURE_TARGET, capabilities: [], availability: scenario === 'm06' ? 'needs-connection' : 'available' });
  expect(Object.keys(state.threads)).toEqual(directory.targets.map(target => target.targetUri));
  expect(state.targets.map(target => target.availability)).toEqual(scenario === 'm06' ? Array(4).fill('needs-connection') : ['available', 'available', 'available', 'needs-connection']);
  if (scenario === 'm08') expect(Object.values(state.threads).every(thread => thread.length === 0)).toBe(true);
  expect(state.threads[state.targets[3].id]).toEqual([]);
  if (scenario === 'm23') expect(new Set(state.targets.slice(0, 3).map(target => state.threads[target.id][0].text)).size).toBe(3);
  expect(state.threads[CHAT_FIXTURE_TARGET].every(message => message.targetId === CHAT_FIXTURE_TARGET)).toBe(true);
  state = appReducer(state, { type: 'set-draft', value: '检查 URI' });
  expect(state.drafts).toEqual({ [CHAT_FIXTURE_TARGET]: '检查 URI' });
  if (scenario === 'm07') {
    state = appReducer(state, { type: 'chat-retry', targetId: CHAT_FIXTURE_TARGET, messageId: 'seed-failed-1' });
    expect(state.threads[CHAT_FIXTURE_TARGET][0]).toMatchObject({ targetId: CHAT_FIXTURE_TARGET, text: '检查 URI', delivery: 'pending' });
  }
  if (scenario === 'm08') {
    state = appReducer(state, { type: 'chat-send', targetId: CHAT_FIXTURE_TARGET, text: '检查 URI' });
    expect(state.threads[CHAT_FIXTURE_TARGET][0]).toMatchObject({ targetId: CHAT_FIXTURE_TARGET, text: '检查 URI', delivery: 'pending' });
  }
});

it('keeps the baseline directory unchanged and rejects an empty injected directory', () => {
  expect(createFixtureState(DEMO_BASELINE).targets).toEqual(FIXTURE_AGENTS);
  expect(createFixtureState(DEMO_BASELINE).activeTargetId).toBe('agent-squire');
  expect(() => createFixtureState(DEMO_BASELINE, { targets: [] as never })).toThrow(/nonempty/i);
});
