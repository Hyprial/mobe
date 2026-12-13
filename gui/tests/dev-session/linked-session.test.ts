/*
 * Decision record (GUI rework F, 2026-12-09): `linkedWithModel` builds one connected model service, the state the
 * retired first-run wizard used to leave behind.
 */
import {
  createInitialSession,
} from '../../src/dev/session/initial-session';
import {
  sessionReducer,
} from '../../src/dev/session/session-reducer';
import {
  FEISHU_CHANNEL_ID,
  selectMessageConnection,
  selectAgentSeed,
  selectChatSeed,
  selectConnections,
} from '../../src/dev/session/session-selectors';
import {
  EXTERNAL_INVITE_CODE,
  INVALID_CODE,
  OWNER_INVITE_CODE,
  type LinkedSession,
} from '../../src/dev/session/session-types';

function linkedWithModel(session: LinkedSession = createInitialSession()): LinkedSession {
  return sessionReducer(session, { type: 'model-add', label: '模型服务 A', method: 'account' });
}

describe('linked session: agents', () => {
  it('A-05 adds one Agent with an unconnected channel and no duplicate ids', () => {
    let state = linkedWithModel();
    state = sessionReducer(state, {
      type: 'agent-create',
      draft: {
        displayName: '新助手',
        role: '整理',
        modelServiceId: 'model-1',
        organizationId: null,
      },
    });

    expect(state.agents).toHaveLength(2);
    expect(selectAgentSeed(state).agents[1].channelServiceId).not.toBe(FEISHU_CHANNEL_ID);
    expect(selectMessageConnection(state)).toEqual({
      state: 'not-connected',
      agentId: null,
      authorizeOutcome: 'success',
    });
    expect(new Set(state.agents.map((agent) => agent.id)).size).toBe(2);
    expect(selectAgentSeed(state).agents).toHaveLength(2);
  });

  it('A-06 exposes model and channel states through the seed', () => {
    const state = linkedWithModel();
    const seed = selectAgentSeed(state);
    const squire = seed.agents[0];
    expect(squire.modelLabel).toBeTruthy();
    expect(seed.connections.some((connection) => connection.status === 'connected')).toBe(
      true,
    );
  });

  it('feeds the chat journey from the same Squire conversation', () => {
    const state = linkedWithModel();
    const chat = selectChatSeed(state);
    expect(chat.availableTargetId).toBe('agent-squire');
    expect(chat.sendMode).toBe('reply');
  });
});

describe('linked session: organization, members and identity', () => {
  it('A-07 creates the organization, the owner member and enables communication', () => {
    const state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });

    expect(state.org?.name).toBe('设计组');
    expect(state.org?.inviteCode).toBe(OWNER_INVITE_CODE);
    expect(state.members).toHaveLength(1);
    expect(state.members[0].role).toBe('owner');
    expect(state.communication).toBe('available');
  });

  it('A-08 adds one pending invite and stays owner-only', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });
    state = sessionReducer(state, { type: 'org-invite' });
    state = sessionReducer(state, { type: 'org-invite' });

    expect(state.invites).toHaveLength(1);
    expect(state.invites[0]).toMatchObject({
      code: OWNER_INVITE_CODE,
      identity: 'invitee',
      state: 'pending',
    });

    const asInvitee = sessionReducer(state, {
      type: 'viewer-set',
      viewer: 'invitee',
    });
    const inviteAgain = sessionReducer(asInvitee, { type: 'org-invite' });
    expect(inviteAgain.invites).toHaveLength(1);
  });

  it('V-01a owner builds, invitee joins with the owner code and becomes a member', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });
    state = sessionReducer(state, { type: 'org-invite' });
    state = sessionReducer(state, { type: 'viewer-set', viewer: 'invitee' });
    state = sessionReducer(state, { type: 'org-join', code: OWNER_INVITE_CODE });

    expect(state.members).toHaveLength(2);
    expect(state.members[1]).toMatchObject({ identity: 'invitee', role: 'member' });
    expect(state.invites[0].state).toBe('accepted');

    state = sessionReducer(state, { type: 'viewer-set', viewer: 'owner' });
    expect(state.members.map((member) => member.name)).toEqual([
      '创建者',
      '受邀成员',
    ]);
  });

  it('V-01b an invitee joins the external organization and keeps that organization', () => {
    const invitee = sessionReducer(createInitialSession(), {
      type: 'viewer-set',
      viewer: 'invitee',
    });

    const state = sessionReducer(invitee, { type: 'org-join', code: EXTERNAL_INVITE_CODE });
    expect(state.org?.name).toBe('外部组织');
    expect(state.members).toHaveLength(1);
    expect(state.activeViewer).toBe('invitee');

    const rejoined = sessionReducer(state, { type: 'org-join', code: OWNER_INVITE_CODE });
    expect(rejoined.org?.name).toBe('外部组织');
    expect(rejoined.members).toHaveLength(1);
  });

  it('rejects an unknown code without changing the session', () => {
    const before = createInitialSession();
    const after = sessionReducer(before, { type: 'org-join', code: 'WRONG' });
    expect(after.org).toBeNull();
    expect(after.members).toHaveLength(0);
    expect(after.orgJoinError).toBe(INVALID_CODE);
  });

  it('is idempotent when the same identity joins twice', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-join',
      code: EXTERNAL_INVITE_CODE,
    });
    state = sessionReducer(state, { type: 'org-join', code: EXTERNAL_INVITE_CODE });
    expect(state.members).toHaveLength(1);
  });

  it('A-09b and A-09c switch identity without losing data', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });
    state = sessionReducer(state, { type: 'viewer-set', viewer: 'invitee' });
    expect(state.org?.name).toBe('设计组');
    expect(state.members).toHaveLength(1);
    state = sessionReducer(state, { type: 'viewer-set', viewer: 'owner' });
    expect(state.activeViewer).toBe('owner');
    expect(state.members).toHaveLength(1);
  });
});

describe('linked session: machines and communication', () => {
  it('V-07 adds a second computer only after the organization exists', () => {
    const withoutOrg = sessionReducer(createInitialSession(), {
      type: 'machine-add',
    });
    expect(withoutOrg.machines).toHaveLength(0);

    let state = sessionReducer(createInitialSession(), { type: 'org-create', name: '设计组' });
    state = sessionReducer(state, { type: 'machine-add' });
    expect(state.machines).toHaveLength(1);
    expect(state.machines[0].isThisComputer).toBe(false);
    expect(state.machines[0].label).toBe('第二台电脑');
    expect(state.machines[0].status).toBe('online');

    const switched = sessionReducer(state, { type: 'viewer-set', viewer: 'invitee' });
    expect(switched.machines).toHaveLength(1);
  });

  it('A-11 marks communication unavailable without dropping the organization', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });
    state = sessionReducer(state, {
      type: 'communication-set',
      value: 'unavailable',
    });
    expect(state.communication).toBe('unavailable');
    expect(state.org?.name).toBe('设计组');
    expect(state.members).toHaveLength(1);
  });

  it('rejects the external code once an organization already exists', () => {
    let state = sessionReducer(createInitialSession(), {
      type: 'org-create',
      name: '设计组',
    });
    state = sessionReducer(state, { type: 'viewer-set', viewer: 'invitee' });
    state = sessionReducer(state, { type: 'org-join', code: EXTERNAL_INVITE_CODE });

    expect(state.org?.name).toBe('设计组');
    expect(state.members).toHaveLength(1);
    expect(state.orgJoinError).toBe(INVALID_CODE);
  });

  it('projects the linked service into the connections list', () => {
    const state = linkedWithModel();
    const connections = selectConnections(state);
    const service = connections.find((entry) => entry.kind === 'model');
    expect(service?.label).toBe('模型服务 A');
    expect(service?.status).toBe('connected');
  });
});
