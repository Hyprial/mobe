/**
 * Decision record (#1896, 2026-12-23):
 * - Covers `GroupAdminController.loadMembers(groupId, { background: true })` failure handling:
 *   transient failures keep the already-displayed ready member list without replacing it with an error state,
 *   while membership/existence failures (`CONVERSATION_NOT_MEMBER`, `CONVERSATION_NOT_FOUND`) still surface
 *   the error state instead of retaining a stale roster.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, MethodRefusedError, TransportError } from '../../../src/client';
import { GroupAdminController, type GroupAdminApi, type GroupDetail } from '../../../src/features/chat-channels';

const OWNER = 'user:alice';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';

const DIAGNOSTICS = {
  method: 'conversations.get',
  requestId: 'req-bg-1',
  status: null,
  dispatch: 'dispatched' as const,
  catalogDigest: null,
  attempts: 1,
  startedAt: 1,
  durationMs: 5,
};

function makeDetail(): GroupDetail {
  return {
    conversationId: GROUP_ID,
    title: 'release',
    createdBy: OWNER,
    createdAtMs: 1_000,
    self: OWNER,
    canManageMembers: true,
    members: [
      { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1_000, addedBy: OWNER },
      { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, joinedAtMs: 1_001, addedBy: OWNER },
    ],
  };
}

function makeController(getGroup: GroupAdminApi['getGroup']) {
  const reportUnavailable = vi.fn();
  const detail = makeDetail();
  const controller = new GroupAdminController({
    api: {
      createGroup: async () => detail,
      getGroup,
      addMember: async () => ({ conversationId: GROUP_ID, members: detail.members, entryId: null }),
      removeMember: async () => ({ conversationId: GROUP_ID, members: detail.members, entryId: null }),
    },
    reportUnavailable,
  });
  return { controller, detail, reportUnavailable };
}

describe('GroupAdminController background loadMembers failures', () => {
  it.each([
    ['daemon unavailable', new DomainError('DAEMON_UNAVAILABLE', 'unavailable', null, DIAGNOSTICS)],
    ['transport failure', new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', { ...DIAGNOSTICS, dispatch: 'unknown' })],
    ['transient catalog refusal', new MethodRefusedError('conversations.get', 'METHOD_NOT_AVAILABLE')],
    ['generic error', new Error('temporary failure')],
  ])('keeps the ready member list on transient background failure (%s)', async (_label, failure) => {
    const initial = makeDetail();
    const getGroup = vi.fn<GroupAdminApi['getGroup']>()
      .mockResolvedValueOnce(initial)
      .mockRejectedValueOnce(failure);
    const { controller, reportUnavailable } = makeController(getGroup);

    await controller.loadMembers(GROUP_ID);
    expect(controller.getSnapshot().groups[GROUP_ID]).toEqual({ status: 'ready', detail: initial });

    const result = await controller.loadMembers(GROUP_ID, { background: true });
    expect(result).toBeNull();
    expect(controller.getSnapshot().groups[GROUP_ID]).toEqual({ status: 'ready', detail: initial });
    expect(reportUnavailable).not.toHaveBeenCalled();
  });

  it.each([
    'CONVERSATION_NOT_MEMBER',
    'CONVERSATION_NOT_FOUND',
  ] as const)('surfaces %s instead of keeping a stale roster on background refresh', async (code) => {
    const initial = makeDetail();
    const getGroup = vi.fn<GroupAdminApi['getGroup']>()
      .mockResolvedValueOnce(initial)
      .mockRejectedValueOnce(new DomainError(code, 'no access', null, DIAGNOSTICS));
    const { controller } = makeController(getGroup);

    await controller.loadMembers(GROUP_ID);
    expect(controller.getSnapshot().groups[GROUP_ID]).toEqual({ status: 'ready', detail: initial });

    const result = await controller.loadMembers(GROUP_ID, { background: true });
    expect(result).toBeNull();
    expect(controller.getSnapshot().groups[GROUP_ID]).toEqual({
      status: 'error',
      code,
      message: '暂时无法访问群聊。',
    });
  });
});
