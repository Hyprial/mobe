/**
 * Retired input (GUI rework F-d1, 2026-12-08): the journey used to sign the
 * preview in through the first-run actions before authorizing the Feishu channel.
 * The first-run state and its actions are deleted; the initial session already
 * carries the baseline Squire, and the retained cases assert the projection
 * contract without the deleted entry: authorization connects only for an existing
 * Agent, a failure flow keeps it unconnected, and the channel is projected onto the
 * bound Agent only.
 */
import { createInitialSession } from '../../../src/dev/session/initial-session';
import { sessionReducer } from '../../../src/dev/session/session-reducer';
import {
  FEISHU_CHANNEL_ID,
  selectAgentSeed,
  selectConnections,
} from '../../../src/dev/session/session-selectors';

describe('J4 Feishu session projections', () => {
  it('J4 session: authorization only connects when the Agent exists and failure keeps it unconnected', () => {
    let state = createInitialSession();
    expect(state.messageConnection).toBe('not-connected');

    state = sessionReducer(state, {
      type: 'feishu-authorize',
      agentId: 'agent-missing',
    });
    expect(state.messageConnection).toBe('not-connected');

    expect(state.agents.some((agent) => agent.id === 'agent-squire')).toBe(true);

    const authorized = sessionReducer(state, {
      type: 'feishu-authorize',
      agentId: 'agent-squire',
    });
    expect(authorized.messageConnection).toBe('connected');
    expect(selectConnections(authorized).some((row) => row.id === FEISHU_CHANNEL_ID)).toBe(true);

    const failed = sessionReducer(
      { ...state, flowScenarios: { ...state.flowScenarios, feishu: 'authorize-failure' } },
      { type: 'feishu-authorize', agentId: 'agent-squire' },
    );
    expect(failed.messageConnection).toBe('not-connected');

    const switched = sessionReducer(state, { type: 'flow-feishu-set', value: 'unavailable' });
    expect(switched.messageConnection).toBe('not-connected');
  });
});

describe('J4 channel projection (J2 regression)', () => {
  it('projects the Feishu channel onto the bound Agent only', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'agent-create',
      draft: {
        displayName: '整理助手',
        role: '整理',
        modelServiceId: 'model-1',
        organizationId: null,
      },
    });
    const before = selectAgentSeed(state).agents;
    expect(before.every((agent) => agent.channelServiceId !== FEISHU_CHANNEL_ID)).toBe(true);

    state = sessionReducer(state, {
      type: 'feishu-authorize',
      agentId: 'agent-squire',
    });
    const after = selectAgentSeed(state).agents;
    const squire = after.find((agent) => agent.id === 'agent-squire');
    const created = after.find((agent) => agent.id !== 'agent-squire');
    expect(created).toBeDefined();
    expect(before.find((agent) => agent.id === created!.id)?.channelServiceId).not.toBe(FEISHU_CHANNEL_ID);
    expect(squire?.channelServiceId).toBe(FEISHU_CHANNEL_ID);
    expect(created?.channelServiceId).not.toBe(FEISHU_CHANNEL_ID);

    const cleared = sessionReducer(state, { type: 'flow-feishu-set', value: 'unavailable' });
    expect(
      selectAgentSeed(cleared).agents.every(
        (agent) => agent.channelServiceId !== FEISHU_CHANNEL_ID,
      ),
    ).toBe(true);
  });
});
