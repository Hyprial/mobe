/*
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3): the page wiring
 * cases drove the old workspace forms. Create and join from the new dialog are
 * covered in tests/features/org/org-dialog.test.tsx, invite in
 * org-overview.test.tsx; the adapter and live-source cases stay here.
 */
import {
  DomainError,
  TransportError,
  type DispatchState,
  type RequestDiagnostics,
} from '../../../src/client';
import { ORG_COPY } from '../../../src/features/org/impl/domain/copy';
import type {
  InviteResult,
  OrgDomainSnapshot,
} from '../../../src/features/org/impl/domain/types';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../support/org-backend';
import type { OrgStore } from '../../../src/features/org/impl/domain/context';

const DIAGNOSTICS: RequestDiagnostics = {
  method: 'org.fetch',
  requestId: null,
  status: null,
  dispatch: 'unknown',
  catalogDigest: null,
  attempts: 1,
  startedAt: 0,
  durationMs: 1,
};

function diagnostics(dispatch: DispatchState, method = 'org.fetch'): RequestDiagnostics {
  return { ...DIAGNOSTICS, method, dispatch };
}

function memoryStore(initial: OrgDomainSnapshot): OrgStore {
  let current = initial;
  return {
    get: () => current,
    update: (next) => {
      current = next(current);
    },
  };
}

function fakePort(result: (method: string, params: Record<string, unknown>) => unknown) {
  const calls: { method: string; params: Record<string, unknown> }[] = [];
  return {
    calls,
    async request(method: string, params: Record<string, unknown>) {
      calls.push({ method, params });
      const value = result(method, params);
      if (method === 'org.create' && value !== null && typeof value === 'object' && 'space' in value) {
        const create = value as { spaceId: string; space: { spaceId: string } };
        const spaceId = String(params.spaceId);
        return { ...create, spaceId, space: { ...create.space, spaceId } };
      }
      return value;
    },
  };
}

async function caught(promise: Promise<unknown>): Promise<unknown> {
  return promise.then(
    () => {
      throw new Error('expected rejection');
    },
    (error: unknown) => error,
  );
}

const CREATE_SPACE_ID = '11111111-1111-4111-8111-111111111111';
const CREATE_ACL_SPACE_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const JOIN_SPACE_ID = '22222222-2222-4222-8222-222222222222';

const CREATE_RESULT = {
  org: 'group-design',
  name: 'design',
  spaceId: CREATE_SPACE_ID,
  aclSpaceId: CREATE_ACL_SPACE_ID,
  space: {
    spaceId: CREATE_SPACE_ID,
    name: 'group-design',
    owner: 'user:me',
    createdAt: '2026-11-02T09:30:00Z',
  },
  aclSpace: {
    spaceId: CREATE_ACL_SPACE_ID,
    name: 'group-design-acl',
    owner: 'user:me',
    createdAt: '2026-11-02T09:30:00Z',
  },
  existed: false,
  aclExisted: false,
  tailnetInitialized: true,
  published: true,
  devicePublished: true,
};

const LIST_AFTER_CREATE = {
  orgs: [
    {
      org: 'group-design',
        name: 'design',
        spaceId: 'space-design',
      role: 'owner',
      devices: 1,
      state: 'active',
    },
  ],
  leftOrgs: [],
};

const INVITE_RESULT = {
  org: 'group-mobe-dev',
  spaceId: 'space-team',
  aclSpaceId: 'space-team-acl',
  link: 'mobe://join#v2.example-only',
  deepLink: 'mobe://join#v2.example-only',
  command: "mobe org join 'mobe://join#v2.example-only'",
  invite: 'mobe-invite:v2:example-only',
  expiresAt: '2026-11-02T09:30:00Z',
};

const JOIN_RESULT = {
  org: 'group-partner-net',
  spaceId: JOIN_SPACE_ID,
  steps: [
    { kind: 'connect-inviter', ok: true, detail: 'tailnet redeemed' },
    { kind: 'join-org', ok: true, detail: 'joined both spaces' },
    { kind: 'register-device', ok: true, detail: 'registered this device' },
    { kind: 'connect-members', ok: true, detail: 'mapped 2 member device(s)' },
  ],
};

const LIST_JOINED = {
  orgs: [
    {
      org: 'group-partner-net',
      name: 'partner-net',
      spaceId: JOIN_SPACE_ID,
      role: 'member',
      devices: 2,
      state: 'active',
    },
  ],
  leftOrgs: [],
};

const DETAIL_METHODS = [
  'targets',
  'org.network',
  'hosts',
  'orgfs.spaces',
  'orgfs.members',
  'orgfs.status',
  'orgfs.ls',
];

function localClock(iso: string): string {
  const when = new Date(iso);
  return `${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}`;
}

describe('org lifecycle request adapter', () => {
  it('accepts the create response without a group status and preserves the publish flags', async () => {
    const port = fakePort(() => CREATE_RESULT);
    const outcome = await createOrgRequestApiForPort(port).createOrg('group-design', '11111111-1111-4111-8111-111111111111');
    expect(port.calls).toEqual([
      { method: 'org.create', params: { name: 'group-design', spaceId: CREATE_SPACE_ID } },
    ]);
    expect(outcome).toEqual({
      org: {
        id: 'group-design',
        name: 'design',
        spaceId: CREATE_SPACE_ID,
        kind: 'work',
        role: null,
        lifecycle: 'unknown',
        ownerLabel: null,
        authorityDevice: null,
        deviceCount: null,
        parentId: null,
        tailnetId: null,
      },
      published: true,
      devicePublished: true,
      tailnetInitialized: true,
      existed: false,
    });
  });

  it('create rejects a result without both publish flags', async () => {
    const { published: _published, ...withoutPublished } = CREATE_RESULT;
    const port = fakePort(() => withoutPublished);
    await expect(createOrgRequestApiForPort(port).createOrg('group-design', '11111111-1111-4111-8111-111111111111')).rejects.toThrow(
      /格式不正确/,
    );
  });

  it('create preserves the explicit isolated publication state', async () => {
    const port = fakePort(() => ({
      ...CREATE_RESULT,
      tailnetInitialized: false,
      published: null,
      devicePublished: null,
    }));
    const outcome = await createOrgRequestApiForPort(port).createOrg('group-design', '11111111-1111-4111-8111-111111111111');
    expect(outcome).toMatchObject({
      tailnetInitialized: false,
      published: null,
      devicePublished: null,
      existed: false,
    });
  });

  it.each([undefined, null, 'false'])('create rejects malformed Tailnet state %s', async (tailnetInitialized) => {
    const port = fakePort(() => ({ ...CREATE_RESULT, tailnetInitialized }));
    await expect(createOrgRequestApiForPort(port).createOrg('group-design', '11111111-1111-4111-8111-111111111111')).rejects.toThrow(/格式不正确/);
  });

  it('invite maps the link, command and local expiry with no invented short link', async () => {
    const port = fakePort(() => INVITE_RESULT);
    const result = await createOrgRequestApiForPort(port).invite('group-mobe-dev');
    expect(port.calls).toEqual([
      {
        method: 'org.invite',
        params: { org: 'group-mobe-dev' },
      },
    ]);
    expect(result).toEqual({
      link: INVITE_RESULT.link,
      joinCommand: INVITE_RESULT.command,
      expiresAt: localClock(INVITE_RESULT.expiresAt),
      expiresAtMs: Date.parse(INVITE_RESULT.expiresAt),
    });
  });

  it('invite rejects a result with an empty link or expiry', async () => {
    await expect(
      createOrgRequestApiForPort(
        fakePort(() => ({
          ...INVITE_RESULT,
          link: '',
        })),
      ).invite('group-mobe-dev'),
    ).rejects.toThrow(/格式不正确/);
    await expect(
      createOrgRequestApiForPort(
        fakePort(() => ({ ...INVITE_RESULT, expiresAt: 'not-a-time' })),
      ).invite('group-mobe-dev'),
    ).rejects.toThrow(/格式不正确/);
  });

  it('join maps the four declared steps in execution order', async () => {
    const port = fakePort(() => JOIN_RESULT);
    const outcome = await createOrgRequestApiForPort(port).join('mobe://join#v2.example');
    expect(port.calls).toEqual([
      { method: 'org.join', params: { link: 'mobe://join#v2.example' } },
    ]);
    expect(outcome.steps).toEqual(['connect', 'join', 'register', 'peers']);
    expect(outcome.org).toMatchObject({
      id: 'group-partner-net',
      name: '名称同步中',
      kind: 'work',
      role: null,
      lifecycle: 'unknown',
      deviceCount: null,
      parentId: null,
      tailnetId: null,
    });
  });

  it('join rejects an unknown step or a step that is not ok', async () => {
    await expect(
      createOrgRequestApiForPort(
        fakePort(() => ({
          ...JOIN_RESULT,
          steps: [{ kind: 'delete-org', ok: true, detail: 'x' }],
        })),
      ).join('mobe://join#v2.example'),
    ).rejects.toThrow(/格式不正确/);
    await expect(
      createOrgRequestApiForPort(
        fakePort(() => ({
          ...JOIN_RESULT,
          steps: [{ kind: 'join-org', ok: false, detail: 'x' }],
        })),
      ).join('mobe://join#v2.example'),
    ).rejects.toThrow(/格式不正确/);
  });

  it('marks create/invite/join result-shape failures as unknown with a stable code', async () => {
    const { published: _published, ...withoutPublished } = CREATE_RESULT;
    const cases: Promise<unknown>[] = [
      createOrgRequestApiForPort(fakePort(() => withoutPublished)).createOrg('group-design', '11111111-1111-4111-8111-111111111111'),
      createOrgRequestApiForPort(
        fakePort(() => ({
          ...INVITE_RESULT,
          link: '',
        })),
      ).invite('group-mobe-dev'),
      createOrgRequestApiForPort(
        fakePort(() => ({
          ...JOIN_RESULT,
          steps: [{ kind: 'not-a-step', ok: true, detail: 'x' }],
        })),
      ).join('mobe://join#v2.example'),
    ];
    for (const promise of cases) {
      const error = await caught(promise);
      expect(error).toBeInstanceOf(OrgResultShapeError);
      expect(error).toMatchObject({
        code: ORG_RESULT_INVALID,
        dispatch: 'unknown',
      });
    }
  });
});

describe('org lifecycle live source', () => {
  it('creates with a generated space ID and returns the refreshed row', async () => {
    const port = fakePort((method) =>
      method === 'org.create' ? CREATE_RESULT : LIST_AFTER_CREATE,
    );
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);

    const result = await gateway.createOrg('design');

    expect(port.calls.map((call) => call.method)).toEqual([
      'org.create',
      'org.list',
      ...DETAIL_METHODS,
    ]);
    expect(port.calls[0].params).toEqual({ name: 'design', spaceId: expect.any(String) });
    expect(result).toMatchObject({
      kind: 'ok',
      value: {
        id: 'group-design',
        name: 'design',
        role: 'owner',
        lifecycle: 'active',
        deviceCount: 1,
        parentId: null,
        tailnetId: null,
      },
    });
    expect(store.get().orgs?.[0].id).toBe('group-design');
  });

  it('never claims success when the device row was not published', async () => {
    const port = fakePort((method) =>
      method === 'org.create'
        ? { ...CREATE_RESULT, published: false, devicePublished: false }
        : LIST_AFTER_CREATE,
    );
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const result = await source.createGateway(store).createOrg('design');

    expect(result).toEqual({ kind: 'failed', message: ORG_COPY.createNotPublished });
    expect(result).not.toMatchObject({ kind: 'ok' });
    expect(port.calls.map((call) => call.method)).toEqual([
      'org.create',
      'org.list',
      ...DETAIL_METHODS,
    ]);
  });

  it('accepts an isolated local create without claiming publication or resending', async () => {
    const port = fakePort((method) => method === 'org.create'
      ? { ...CREATE_RESULT, tailnetInitialized: false, published: null, devicePublished: null }
      : LIST_AFTER_CREATE);
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const result = await source.createGateway(store).createOrg('design');
    expect(result).toMatchObject({ kind: 'ok', value: { id: 'group-design', role: 'owner' } });
    expect(port.calls.filter((call) => call.method === 'org.create')).toHaveLength(1);
    expect(store.get().orgs?.[0].id).toBe('group-design');
  });

  it.each([
    { tailnetInitialized: true, published: null, devicePublished: null },
    { tailnetInitialized: false, published: true, devicePublished: null },
    { tailnetInitialized: false, published: null, devicePublished: false },
  ])('does not treat an unconfirmed partial publication as isolated success: %s', async (publication) => {
    const port = fakePort((method) => method === 'org.create'
      ? { ...CREATE_RESULT, ...publication }
      : LIST_AFTER_CREATE);
    const source = createOrgLiveSourceForPort(port);
    const result = await source.createGateway(memoryStore(source.initial)).createOrg('design');
    expect(result).toEqual({ kind: 'failed', message: ORG_COPY.createNotPublished });
    expect(port.calls.filter((call) => call.method === 'org.create')).toHaveLength(1);
  });

  it('treats a timed-out create as unknown and never retries', async () => {
    const port = fakePort(() => {
      throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', DIAGNOSTICS);
    });
    const source = createOrgLiveSourceForPort(port);
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createOrg('design');
    expect(result).toEqual({
      kind: 'failed',
      code: 'REQUEST_TIMEOUT',
      message: ORG_COPY.createUnknown,
      unknown: true,
    });
    expect(port.calls.map((call) => call.method)).toEqual(['org.create', 'org.list']);
  });

  it('maps a refused create to its code and reason', async () => {
    const port = fakePort(() => {
      throw new DomainError(
        'ORG_ACTION_NOT_AUTHORIZED',
        'not allowed',
        null,
        diagnostics('not-dispatched', 'org.create'),
      );
    });
    const source = createOrgLiveSourceForPort(port);
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createOrg('design');
    expect(result).toEqual({
      kind: 'failed',
      code: 'ORG_ACTION_NOT_AUTHORIZED',
      message: '当前身份没有该组织的操作权限。',
    });
    expect(port.calls).toHaveLength(1);
  });

  it('adapts the unbound invite contract once and keeps the link out of storage and the URL', async () => {
    const port = fakePort(() => INVITE_RESULT);
    const source = createOrgLiveSourceForPort(port);
    const href = window.location.href;
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createInvite('group-mobe-dev');
    expect(port.calls).toEqual([
      {
        method: 'org.invite',
        params: { org: 'group-mobe-dev' },
      },
    ]);
    expect(result.kind).toBe('ok');
    expect((result as { value: InviteResult }).value).toEqual({
      link: INVITE_RESULT.link,
      joinCommand: INVITE_RESULT.command,
      expiresAt: localClock(INVITE_RESULT.expiresAt),
      expiresAtMs: Date.parse(INVITE_RESULT.expiresAt),
    });
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    expect(window.location.href).toBe(href);
  });

  it('maps a refused invite to its code and reason', async () => {
    const port = fakePort(() => {
      throw new DomainError(
        'AUTHORITY_REQUIRED',
        'only the tailnet authority may mint an invite',
        null,
        diagnostics('dispatched', 'org.invite'),
      );
    });
    const source = createOrgLiveSourceForPort(port);
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createInvite('group-mobe-dev');
    expect(result).toEqual({
      kind: 'failed',
      code: 'AUTHORITY_REQUIRED',
      message: '只有组织的管理设备能生成邀请。',
    });
  });

  it('joins, replays the real steps in order and refreshes the member row', async () => {
    const port = fakePort((method) => (method === 'org.join' ? JOIN_RESULT : LIST_JOINED));
    const source = createOrgLiveSourceForPort(port);
    const steps: string[] = [];
    const store = memoryStore(source.initial);
    const result = await source
      .createGateway(store)
      .joinByLink('mobe://join#v2.example', (step) => steps.push(step));
    expect(port.calls.map((call) => call.method)).toEqual([
      'org.join',
      'org.list',
      ...DETAIL_METHODS,
    ]);
    expect(steps).toEqual(['connect', 'join', 'register', 'peers']);
    expect(result).toMatchObject({
      kind: 'ok',
      value: { id: 'group-partner-net', spaceId: JOIN_SPACE_ID, role: 'member', deviceCount: 2 },
    });
  });

  it('does not replay steps when the join is refused and never retries', async () => {
    const port = fakePort(() => {
      throw new DomainError(
        'INVITE_EXPIRED',
        'expired',
        null,
        diagnostics('dispatched', 'org.join'),
      );
    });
    const source = createOrgLiveSourceForPort(port);
    const steps: string[] = [];
    const result = await source
      .createGateway(memoryStore(source.initial))
      .joinByLink('mobe://join#v2.example', (step) => steps.push(step));
    expect(steps).toEqual([]);
    expect(result).toMatchObject({ kind: 'failed', code: 'INVITE_EXPIRED' });
    expect(port.calls).toHaveLength(1);
  });

  it('treats a timed-out join as unknown without retrying or faking steps', async () => {
    const port = fakePort(() => {
      throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', DIAGNOSTICS);
    });
    const source = createOrgLiveSourceForPort(port);
    const steps: string[] = [];
    const result = await source
      .createGateway(memoryStore(source.initial))
      .joinByLink('mobe://join#v2.example', (step) => steps.push(step));
    expect(result).toEqual({
      kind: 'failed',
      code: 'REQUEST_TIMEOUT',
      message: ORG_COPY.joinUnknown,
      unknown: true,
    });
    expect(steps).toEqual([]);
    expect(port.calls.map(({ method }) => method)).toEqual(['org.join', 'org.list']);
  });

  it('keeps a malformed create result unknown and only checks the list', async () => {
    const { published: _published, ...withoutPublished } = CREATE_RESULT;
    const port = fakePort(() => withoutPublished);
    const source = createOrgLiveSourceForPort(port);
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createOrg('design');

    expect(result).toEqual({
      kind: 'failed',
      code: ORG_RESULT_INVALID,
      message: ORG_COPY.createUnknown,
      unknown: true,
    });
    expect(port.calls.map((call) => call.method)).toEqual(['org.create', 'org.list']);
  });

  it('keeps a malformed invite result unknown and never invents a link', async () => {
    const port = fakePort(() => ({
      ...INVITE_RESULT,
      expiresAt: 'invalid',
    }));
    const source = createOrgLiveSourceForPort(port);
    const result = await source
      .createGateway(memoryStore(source.initial))
      .createInvite('group-mobe-dev');

    expect(result).toEqual({
      kind: 'failed',
      code: ORG_RESULT_INVALID,
      message: ORG_COPY.inviteUnknown,
      unknown: true,
    });
    expect(result).not.toMatchObject({ kind: 'ok' });
    expect(port.calls).toHaveLength(1);
  });

  it('keeps a malformed join result unknown without faking steps or retrying', async () => {
    const port = fakePort(() => ({
      ...JOIN_RESULT,
      steps: [{ kind: 'not-a-step', ok: true, detail: 'x' }],
    }));
    const source = createOrgLiveSourceForPort(port);
    const steps: string[] = [];
    const result = await source
      .createGateway(memoryStore(source.initial))
      .joinByLink('mobe://join#v2.example', (step) => steps.push(step));

    expect(result).toEqual({
      kind: 'failed',
      code: ORG_RESULT_INVALID,
      message: ORG_COPY.joinUnknown,
      unknown: true,
    });
    expect(steps).toEqual([]);
    expect(port.calls.map(({ method }) => method)).toEqual(['org.join', 'org.list']);
  });

  it('does not define the 13 actions the live source never implements', () => {
    const port = fakePort(() => ({}));
    const source = createOrgLiveSourceForPort(port);
    const gateway = source.createGateway(memoryStore(source.initial));
    for (const name of ["claimInvite","listTemplates","previewImport","validateConfig","publishCandidate","adoptCandidate","decideMigration","checkMigration","planMigration","submitMigration","startMigration","cancelMigration","rollbackMigration"]) {
      expect(gateway[name as keyof typeof gateway], name).toBeUndefined();
    }
    expect(port.calls).toEqual([]);
  });

  it('carries none of the 17 actions retired with the old workspace', () => {
    const port = fakePort(() => ({}));
    const source = createOrgLiveSourceForPort(port);
    const gateway = source.createGateway(memoryStore(source.initial)) as unknown as Record<string, unknown>;
    for (const name of ["setCurrentOrg","syncContext","previewRepair","repairOrg","claimInvite","listTemplates","previewImport","validateConfig","publishCandidate","adoptCandidate","retryMachine","saveFile","createEntry","moveEntry","deleteEntry","restoreEntry","decideMigration"]) {
      expect(gateway[name], name).toBeUndefined();
    }
    expect(port.calls).toEqual([]);
  });
});
