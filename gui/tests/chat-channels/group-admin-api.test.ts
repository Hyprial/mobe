import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { connectBrowserBackend } from '../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';
import { DomainError, HttpError, MethodRefusedError, TransportError } from '../../src/client';
import { createGeneratedClient } from '../../src/client/generated';
import {
  GroupAdminController,
  GroupResponseMismatchError,
  buildGroupMemberCandidates,
  classifyGroupAdminWriteError,
  createGroupAdminApiFromClient,
  type GroupAdminApi,
  type GroupDetail,
} from '../../src/features/chat-channels';
import {
  MOCK_ORIGIN,
  createContractMock,
  createContractMockFetch,
  projectContract,
  withDigest,
} from '../../contract-mock/index.ts';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER_ID = 'a.revieweraaaaaaaaaaaaaaaaaa';

const CONTRACT = resolve(dirname(fileURLToPath(import.meta.url)), '../../../contract/daemon-request');
const contractFile = (name: string) => JSON.parse(readFileSync(resolve(CONTRACT, name), 'utf8'));

function makeDetail(overrides: Partial<GroupDetail> = {}): GroupDetail {
  return {
    conversationId: GROUP_ID,
    title: 'release',
    createdBy: OWNER,
    createdAtMs: 1790000120000,
    members: [
      { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1790000120000, addedBy: OWNER },
      { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, joinedAtMs: 1790000120001, addedBy: OWNER },
    ],
    self: OWNER,
    canManageMembers: true,
    ...overrides,
  };
}

describe('classifyGroupAdminWriteError', () => {
  it('keeps an answered SUBMIT_OUTCOME_UNKNOWN unknown, never a rejection', () => {
    const error = new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', { commitState: 'unknown' }, {
      method: 'conversations.members.add', requestId: 'r-1', status: 500, dispatch: 'dispatched',
      catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
    });
    expect(classifyGroupAdminWriteError(error, '添加成员失败')).toEqual({ kind: 'unknown', message: '结果未知。' });
  });
});

describe('createGroupAdminApiFromClient', () => {
  it('rejects a conflicting root on creation but preserves a related conversation’s root on read', async () => {
    const client = createGeneratedClient({
      async invoke<T>(): Promise<T> {
        return { ok: true, kind: 'group', ...makeDetail(), groupId: 'g.other' } as T;
      },
    });
    const api = createGroupAdminApiFromClient(client);
    await expect(api.createGroup({ title: 'release', members: [], idempotencyKey: 'k'.repeat(43) }))
      .rejects.toBeInstanceOf(GroupResponseMismatchError);
    await expect(api.getGroup(GROUP_ID)).resolves.toMatchObject({ conversationId: GROUP_ID, groupId: 'g.other' });
  });

  it('validates create, get, add, remove responses and rejects malformed payloads', async () => {
    const client = createGeneratedClient({
      async invoke<T>(method: string): Promise<T> {
        if (method === 'conversations.create') {
          return {
            ok: true,
            kind: 'group',
            conversationId: GROUP_ID,
            title: 'release',
            createdBy: OWNER,
            createdAtMs: 1000,
            members: [
              { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1000, addedBy: OWNER },
            ],
          } as T;
        }
        if (method === 'conversations.get') {
          return {
            ok: true,
            kind: 'group',
            conversationId: 'g.other',
            title: 'other',
            createdBy: OWNER,
            createdAtMs: 1000,
            members: [],
            self: OWNER,
            canManageMembers: true,
          } as T;
        }
        throw new Error(`unexpected ${method}`);
      },
    });
    const api = createGroupAdminApiFromClient(client);
    const created = await api.createGroup({ title: ' release ', members: [WORKER_ID], idempotencyKey: 'k'.repeat(43) });
    expect(created.conversationId).toBe(GROUP_ID);
    await expect(api.getGroup(GROUP_ID)).rejects.toBeInstanceOf(GroupResponseMismatchError);
  });

  it('throws MethodRefusedError before dispatch when catalog refuses a method', async () => {
    const invoke = vi.fn();
    const client = createGeneratedClient({ invoke });
    const api = createGroupAdminApiFromClient(client, (method) => ({
      available: method !== 'conversations.create',
      code: 'METHOD_NOT_CALLABLE',
    }));
    await expect(api.createGroup({ title: 't', members: [], idempotencyKey: 'k'.repeat(43) }))
      .rejects.toBeInstanceOf(MethodRefusedError);
    expect(invoke).not.toHaveBeenCalled();
  });
});

describe('GroupAdminController', () => {
  it.each(['add', 'remove', 'publish'] as const)('keeps %s when the first uncached get finishes later', async action => {
    let finish!: (detail: GroupDetail) => void;
    const slow = new Promise<GroupDetail>(resolve => { finish = resolve; });
    const getGroup = vi.fn(() => slow);
    const both = makeDetail().members;
    const owner = both.slice(0, 1);
    const controller = new GroupAdminController({
      api: {
        getGroup,
        createGroup: vi.fn(),
        addMember: async () => ({ conversationId: GROUP_ID, entryId: 'added', members: both }),
        removeMember: async () => ({ conversationId: GROUP_ID, entryId: 'removed', members: owner }),
        setMemberPublish: async input => ({ ...input }),
      },
    });
    const read = controller.loadMembers(GROUP_ID);
    if (action === 'add') await controller.addMember(GROUP_ID, WORKER_ID);
    if (action === 'remove') await controller.removeMember(GROUP_ID, WORKER_ID);
    if (action === 'publish') await controller.setMemberPublish(GROUP_ID, WORKER_ID, true);
    finish(makeDetail({ members: action === 'add' ? owner : both, canManageMembers: false }));
    const detail = await read;
    const state = controller.getSnapshot();
    expect(state.groups[GROUP_ID]).toEqual({ status: 'ready', detail });
    expect(detail?.canManageMembers).toBe(false);
    expect(detail?.members.map(item => item.memberId)).toEqual(action === 'remove' ? [OWNER] : [OWNER, WORKER_ID]);
    if (action === 'publish') expect(detail?.members[1]?.canPublish).toBe(true);
    expect(state.memberCountOverrides[GROUP_ID]).toBe(detail?.members.length);
    expect(getGroup).toHaveBeenCalledTimes(1);
  });

  it('keeps stale members out of mention candidates while loading and after a failed refresh', async () => {
    const getGroup = vi.fn(async () => makeDetail()).mockResolvedValueOnce(makeDetail()).mockRejectedValueOnce(new Error('offline'));
    const controller = new GroupAdminController({
      api: { getGroup, createGroup: vi.fn(), addMember: vi.fn(), removeMember: vi.fn() },
    });
    await controller.loadMembers(GROUP_ID);
    const read = controller.loadMembers(GROUP_ID);
    const loading = controller.getSnapshot().groups[GROUP_ID];
    await read;
    expect(loading).toEqual({ status: 'loading' });
    expect(controller.getSnapshot().groups[GROUP_ID]?.status).toBe('error');
    expect(controller.getSnapshot().groups[GROUP_ID]?.detail).toBeUndefined();
  });

  it('does not roll a newer member change back when an earlier get finishes late', async () => {
    let finish!: (detail: GroupDetail) => void;
    const slow = new Promise<GroupDetail>(resolve => { finish = resolve; });
    const getGroup = vi.fn(async () => makeDetail()).mockResolvedValueOnce(makeDetail()).mockReturnValueOnce(slow);
    const controller = new GroupAdminController({
      api: {
        getGroup,
        createGroup: vi.fn(),
        addMember: vi.fn(),
        removeMember: async () => ({
          conversationId: GROUP_ID, entryId: 'removal', members: makeDetail().members.slice(0, 1),
        }),
      },
    });
    await controller.loadMembers(GROUP_ID);
    const refresh = controller.loadMembers(GROUP_ID);
    await controller.removeMember(GROUP_ID, WORKER_ID);
    finish(makeDetail());
    await refresh;
    const state = controller.getSnapshot();
    expect(state.groups[GROUP_ID]?.detail?.members.map(row => row.memberId)).toEqual([OWNER]);
    expect(state.memberCountOverrides[GROUP_ID]).toBe(1);
    expect(getGroup).toHaveBeenCalledTimes(2);
  });

  it.each(['same', 'rejoined', 'left'])('does not let a publish receipt replace the membership read before confirmation (%s)', async scenario => {
    let finish!: (value: GroupDetail) => void;
    const pending = new Promise<GroupDetail>(resolve => { finish = resolve; });
    const initial = makeDetail();
    const [owner, worker] = initial.members;
    const next = scenario === 'same' ? worker : { ...worker, joinedAtMs: worker.joinedAtMs + 1, canPublish: false };
    const controller = new GroupAdminController({
      api: {
        getGroup: vi.fn<GroupAdminApi['getGroup']>().mockResolvedValueOnce(initial).mockReturnValueOnce(pending),
        createGroup: vi.fn(), addMember: vi.fn(), removeMember: vi.fn(),
        setMemberPublish: async input => input,
      },
    });
    await controller.loadMembers(GROUP_ID);
    const read = controller.loadMembers(GROUP_ID, { background: true });
    await controller.setMemberPublish(GROUP_ID, WORKER_ID, true);
    finish(makeDetail({ members: scenario === 'left' ? [owner] : [owner, next], canManageMembers: false }));
    const expected = scenario === 'left' ? [owner] : [owner, { ...next, canPublish: scenario === 'same' }];
    expect(await read).toMatchObject({ canManageMembers: false, members: expected });
    expect(controller.getSnapshot().groups[GROUP_ID]?.detail?.members).toEqual(expected);
  });

  it('issues exactly one port call per action and updates members from mutation response without re-reading getGroup', async () => {
    const counts = { create: 0, get: 0, add: 0, remove: 0 };
    const memberCallbacks: Array<[string, number]> = [];
    const api: GroupAdminApi = {
      createGroup: async ({ title }) => {
        counts.create += 1;
        return makeDetail({ title });
      },
      getGroup: async () => {
        counts.get += 1;
        return makeDetail();
      },
      addMember: async () => {
        counts.add += 1;
        return {
          conversationId: GROUP_ID,
          entryId: 'e-add',
          members: [
            ...makeDetail().members,
            { memberId: REVIEWER_ID, kind: 'agent', displayName: 'reviewer', manager: false, joinedAtMs: 2000, addedBy: OWNER },
          ],
        };
      },
      removeMember: async () => {
        counts.remove += 1;
        return {
          conversationId: GROUP_ID,
          entryId: 'e-rem',
          members: [makeDetail().members[0]],
        };
      },
    };
    const controller = new GroupAdminController({
      api,
      onGroupMembersUpdated: (groupId, members) => memberCallbacks.push([groupId, members.length]),
    });

    const created = await controller.createGroup('release', [WORKER_ID]);
    expect(created?.conversationId).toBe(GROUP_ID);
    expect(counts).toEqual({ create: 1, get: 0, add: 0, remove: 0 });
    expect(controller.getSnapshot().createdGroups[0]).toMatchObject({
      conversationId: GROUP_ID,
      title: 'release',
      memberCount: 2,
    });
    expect(controller.getSnapshot().highlightedGroupId).toBe(GROUP_ID);

    await controller.loadMembers(GROUP_ID);
    expect(counts).toEqual({ create: 1, get: 1, add: 0, remove: 0 });

    await controller.addMember(GROUP_ID, REVIEWER_ID);
    expect(counts).toEqual({ create: 1, get: 1, add: 1, remove: 0 });
    expect(controller.getSnapshot().groups[GROUP_ID]).toMatchObject({
      status: 'ready',
      detail: { members: expect.arrayContaining([expect.objectContaining({ memberId: REVIEWER_ID })]) },
    });

    await controller.removeMember(GROUP_ID, WORKER_ID);
    expect(counts).toEqual({ create: 1, get: 1, add: 1, remove: 1 });
    expect(controller.getSnapshot().groups[GROUP_ID].detail?.members).toHaveLength(1);
    expect(memberCallbacks).toEqual([[GROUP_ID, 2], [GROUP_ID, 2], [GROUP_ID, 3], [GROUP_ID, 1]]);

    controller.clearHighlight(GROUP_ID);
    expect(controller.getSnapshot().highlightedGroupId).toBeNull();
  });

  it('reuses the create key only for creation and reads back unresolved membership changes without replay', async () => {
    const createKeys: string[] = [];
    const addKeys: string[] = [];
    const removeKeys: string[] = [];
    let failCreate = true;
    const getGroup = vi.fn(async () => makeDetail());
    let seed = 1;

    const controller = new GroupAdminController({
      randomBytes: (count) => new Uint8Array(count).fill(seed++),
      api: {
        createGroup: async ({ idempotencyKey }) => {
          createKeys.push(idempotencyKey);
          if (failCreate) {
            throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', {
              method: 'conversations.create',
              requestId: null,
              status: null,
              dispatch: 'unknown',
              catalogDigest: null,
              attempts: 1,
              startedAt: 1,
              durationMs: 1,
            });
          }
          return makeDetail();
        },
        getGroup,
        addMember: async ({ idempotencyKey }) => {
          addKeys.push(idempotencyKey);
          if (addKeys.length === 1) {
            throw new HttpError('DAEMON_UNAVAILABLE', 'unavailable', 503, {
              method: 'conversations.members.add',
              requestId: 'r-add',
              status: 503,
              dispatch: 'dispatched',
              catalogDigest: 'd',
              attempts: 1,
              startedAt: 1,
              durationMs: 1,
            });
          }
          return { conversationId: GROUP_ID, entryId: 'e-1', members: makeDetail().members };
        },
        removeMember: async ({ idempotencyKey }) => {
          removeKeys.push(idempotencyKey);
          if (removeKeys.length === 1) {
            throw new GroupResponseMismatchError('mismatch');
          }
          return { conversationId: GROUP_ID, entryId: 'e-2', members: [makeDetail().members[0]] };
        },
      },
    });

    await controller.createGroup('release', [WORKER_ID]);
    expect(controller.getSnapshot().create).toMatchObject({
      status: 'unknown',
      message: '结果未知。',
      idempotencyKey: createKeys[0],
    });
    expect(createKeys[0]).toMatch(/^[A-Za-z0-9_-]{43}$/);

    failCreate = false;
    await controller.retryCreateGroup();
    expect(createKeys).toHaveLength(2);
    expect(createKeys[1]).toBe(createKeys[0]);
    expect(controller.getSnapshot().create.status).toBe('idle');

    await controller.addMember(GROUP_ID, REVIEWER_ID);
    expect(controller.getSnapshot().addMembers[GROUP_ID]).toMatchObject({ status: 'unknown', message: '结果未知。' });
    expect(getGroup).toHaveBeenCalledTimes(1);
    await controller.loadMembers(GROUP_ID, { background: true });
    expect(await controller.removeMember(GROUP_ID, WORKER_ID)).toBeNull();
    expect(removeKeys).toHaveLength(0);
    expect(addKeys).toHaveLength(1);
    controller.dismissAddMemberState(GROUP_ID);

    await controller.removeMember(GROUP_ID, WORKER_ID);
    expect(controller.getSnapshot().removeMembers[GROUP_ID]).toMatchObject({ status: 'unknown', message: '结果未知。' });
    expect(getGroup).toHaveBeenCalledTimes(3);
    getGroup.mockResolvedValueOnce(makeDetail({ members: makeDetail().members.slice(0, 1) }));
    await controller.loadMembers(GROUP_ID, { background: true });
    expect(controller.getSnapshot().removeMembers[GROUP_ID]).toMatchObject({ status: 'unknown', idempotencyKey: removeKeys[0] });
    expect(await controller.addMember(GROUP_ID, REVIEWER_ID)).toBeNull();
    expect(addKeys).toHaveLength(1);
    expect(removeKeys).toHaveLength(1);

    await controller.createGroup('second', []);
    expect(createKeys).toHaveLength(3);
    expect(createKeys[2]).not.toBe(createKeys[0]);
  });

  it('classifies domain refusals and routes MethodRefusedError to reportUnavailable', async () => {
    const reports: unknown[] = [];
    let mode: 'agent-not-found' | 'unsupported' | 'refused' = 'agent-not-found';
    const controller = new GroupAdminController({
      reportUnavailable: (subject, detail) => reports.push([subject, detail]),
      api: {
        createGroup: async () => {
          if (mode === 'refused') throw new MethodRefusedError('conversations.create', 'METHOD_NOT_FOUND');
          throw new DomainError(
            mode === 'agent-not-found' ? 'AGENT_NOT_FOUND' : 'UNSUPPORTED_TARGET',
            'rejected',
            {},
            {
              method: 'conversations.create',
              requestId: 'req-1',
              status: 400,
              dispatch: 'dispatched',
              catalogDigest: 'd',
              attempts: 1,
              startedAt: 1,
              durationMs: 1,
            },
          );
        },
        getGroup: async () => makeDetail(),
        addMember: async () => ({ conversationId: GROUP_ID, entryId: null, members: [] }),
        removeMember: async () => ({ conversationId: GROUP_ID, entryId: null, members: [] }),
      },
    });

    await controller.createGroup('release', [WORKER_ID]);
    expect(controller.getSnapshot().create).toMatchObject({
      status: 'rejected',
      code: 'AGENT_NOT_FOUND',
    });

    mode = 'unsupported';
    await controller.createGroup('release', [WORKER_ID]);
    expect(controller.getSnapshot().create).toMatchObject({
      status: 'rejected',
      code: 'UNSUPPORTED_TARGET',
    });

    mode = 'refused';
    await controller.createGroup('release', [WORKER_ID]);
    expect(controller.getSnapshot().create.status).toBe('idle');
    expect(reports).toEqual([['新建群聊', { code: 'METHOD_NOT_FOUND', source: 'conversations.create' }]]);
  });

  it('requires the exact remote address in the selected organization and excludes collisions', () => {
    const uri = `agent:bob:node:${WORKER_ID}`;
    const target = { id: uri, agentId: WORKER_ID, displayName: 'Worker' };
    const scoped = [{ id: WORKER_ID, chatTargetId: uri }];
    expect(buildGroupMemberCandidates([target], [], [], scoped)).toEqual([
      { memberId: WORKER_ID, displayName: 'Worker', uri, remote: true },
    ]);
    expect(buildGroupMemberCandidates([target], [], [], [])).toEqual([]);
    expect(buildGroupMemberCandidates([{ ...target, id: uri + 'x' }], [], [], scoped)).toEqual([]);
    expect(buildGroupMemberCandidates([target], [], [WORKER_ID], scoped)).toEqual([]);
    expect(buildGroupMemberCandidates([target], [{ uri: 'other', agentId: WORKER_ID }], [], scoped)).toEqual([]);
  });

  it('computes candidate intersection of targets with agentId and local agent directory', () => {
    const candidates = buildGroupMemberCandidates(
      [
        { id: 'agent:alice:node:worker', kind: 'agent', agentId: WORKER_ID, displayName: 'worker' },
        { id: 'agent:alice:node:reviewer', kind: 'agent', agentId: REVIEWER_ID, displayName: 'reviewer' },
        { id: 'agent:alice:node:legacy', kind: 'agent', agentId: null, displayName: 'legacy' },
        { id: 'agent:bob:node:a.peer', kind: 'agent', agentId: 'a.peer', displayName: 'remote-peer' },
      ],
      [
        { uri: 'agent:alice:node:worker', agentId: WORKER_ID, displayName: 'worker' },
        { uri: 'agent:alice:node:reviewer', agentId: REVIEWER_ID, displayName: 'reviewer' },
        { uri: 'agent:alice:node:legacy', agentId: null, displayName: 'legacy' },
      ],
      [REVIEWER_ID],
    );
    expect(candidates).toEqual([
      { memberId: WORKER_ID, displayName: 'worker', uri: 'agent:alice:node:worker' },
    ]);
  });

  it('exercises group admin endpoints against Contract Mock', async () => {
    const table = withDigest(projectContract(contractFile('openapi.json'), contractFile('http-envelope.schema.json')));
    const mock = createContractMock(table, { preset: 'success' });
    const memory = new Map<string, string>();
    const bootstrap = await connectBrowserBackend({
      fetch: createContractMockFetch(mock),
      storage: {
        getItem: (key) => memory.get(key) ?? null,
        setItem: (key, value) => { memory.set(key, value); },
        removeItem: (key) => { memory.delete(key); },
      },
      location: { origin: MOCK_ORIGIN, hash: '#grant=contract-mock-launch', pathname: '/', search: '' },
      history: { replaceState() {} },
    });
    const capabilities = createConnectedGuiCapabilities(bootstrap.connection);
    expect(capabilities.groupAdmin).toBeDefined();

    const got = await capabilities.groupAdmin!.getGroup(GROUP_ID);
    expect(got.title).toBe('release');
    expect(got.canManageMembers).toBe(true);
    expect(got.members.map((m) => m.memberId)).toEqual([OWNER, WORKER_ID, REVIEWER_ID]);

    const added = await capabilities.groupAdmin!.addMember({
      conversationId: GROUP_ID,
      member: REVIEWER_ID,
      idempotencyKey: 'a'.repeat(43),
    });
    expect(added.members).toHaveLength(3);

    const removedReviewer = await capabilities.groupAdmin!.removeMember({
      conversationId: GROUP_ID,
      memberId: REVIEWER_ID,
      idempotencyKey: 'r'.repeat(43),
    });
    expect(removedReviewer.members.map((m) => m.memberId)).toEqual([OWNER, WORKER_ID]);

    const removedWorker = await capabilities.groupAdmin!.removeMember({
      conversationId: GROUP_ID,
      memberId: WORKER_ID,
      idempotencyKey: 'w'.repeat(43),
    });
    expect(removedWorker.members.map((m) => m.memberId)).toEqual([OWNER, REVIEWER_ID]);

    const created = await capabilities.groupAdmin!.createGroup({
      title: 'release',
      members: [WORKER_ID, REVIEWER_ID],
      idempotencyKey: 'c'.repeat(43),
    });
    expect(created.conversationId).toBe(GROUP_ID);

    await expect(capabilities.groupAdmin!.createGroup({
      title: 'custom-group',
      members: [WORKER_ID],
      idempotencyKey: 'c'.repeat(43),
    })).rejects.toMatchObject({ code: 'MOCK_EXAMPLE_MISSING' });

    const granted = await capabilities.groupAdmin!.setMemberPublish!({
      conversationId: GROUP_ID,
      memberId: WORKER_ID,
      canPublish: true,
    });
    expect(granted).toEqual({ conversationId: GROUP_ID, memberId: WORKER_ID, canPublish: true });

    const revoked = await capabilities.groupAdmin!.setMemberPublish!({
      conversationId: GROUP_ID,
      memberId: REVIEWER_ID,
      canPublish: false,
    });
    expect(revoked).toEqual({ conversationId: GROUP_ID, memberId: REVIEWER_ID, canPublish: false });
  });

  it('parses member canPublish and toggles publish whitelist via conversations.members.publish.set', async () => {
    const calls: Array<{ method: string; params: unknown }> = [];
    const client = createGeneratedClient({
      async invoke<T>(method: string, params: unknown): Promise<T> {
        calls.push({ method, params });
        if (method === 'conversations.get') {
          return {
            ok: true,
            kind: 'group',
            conversationId: GROUP_ID,
            title: 'release',
            createdBy: OWNER,
            createdAtMs: 1000,
            self: OWNER,
            canManageMembers: true,
            members: [
              { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, canPublish: true, joinedAtMs: 1000, addedBy: OWNER },
              { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, canPublish: false, joinedAtMs: 1001, addedBy: OWNER },
            ],
          } as T;
        }
        if (method === 'conversations.members.publish.set') {
          const input = params as { conversationId: string; memberId: string; canPublish: boolean };
          return { conversationId: input.conversationId, memberId: input.memberId, canPublish: input.canPublish } as T;
        }
        throw new Error(`unexpected ${method}`);
      },
    });
    const api = createGroupAdminApiFromClient(client);
    const controller = new GroupAdminController({ api });
    const got = await controller.loadMembers(GROUP_ID);
    expect(got?.members.map((m) => [m.memberId, m.canPublish])).toEqual([
      [OWNER, true],
      [WORKER_ID, false],
    ]);

    const toggled = await controller.setMemberPublish(GROUP_ID, WORKER_ID, true);
    expect(toggled).toEqual({ conversationId: GROUP_ID, memberId: WORKER_ID, canPublish: true });
    expect(calls.find((call) => call.method === 'conversations.members.publish.set')?.params).toEqual({
      conversationId: GROUP_ID,
      memberId: WORKER_ID,
      canPublish: true,
    });
    expect(controller.getSnapshot().groups[GROUP_ID]?.detail?.members.find((m) => m.memberId === WORKER_ID))
      .toMatchObject({ memberId: WORKER_ID, canPublish: true });
  });
});
