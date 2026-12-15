import { describe, expect, it } from 'vitest';
import { TransportError, type RequestDiagnostics } from '../../../src/client';
import type { OrgStore } from '../../../src/features/org/impl/domain/context';
import type { OrgDomainSnapshot } from '../../../src/features/org/impl/domain/types';
import { validateOrgName } from '../../../src/features/org/impl/domain/validation';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../support/org-backend';

const SPACE_ID = '11111111-1111-4111-8111-111111111111';
const OTHER_SPACE_ID = '22222222-2222-4222-8222-222222222222';
const ACL_SPACE_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const ORG_ID = `group-${SPACE_ID}`;
const OTHER_ORG_ID = `group-${OTHER_SPACE_ID}`;

const DIAGNOSTICS: RequestDiagnostics = {
  method: 'org.create',
  requestId: null,
  status: null,
  dispatch: 'unknown',
  catalogDigest: null,
  attempts: 1,
  startedAt: 0,
  durationMs: 1,
};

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
      return result(method, params);
    },
  };
}

function createResult(name: string, spaceId = SPACE_ID) {
  const org = `group-${spaceId}`;
  return {
    org,
    name,
    spaceId,
    aclSpaceId: ACL_SPACE_ID,
    space: { spaceId, name: org, owner: 'user:me', createdAt: '2026-12-15T09:30:00Z' },
    aclSpace: { spaceId: ACL_SPACE_ID, name: `${org}-acl`, owner: 'user:me', createdAt: '2026-12-15T09:30:00Z' },
    existed: false,
    aclExisted: false,
    tailnetInitialized: true,
    published: true,
    devicePublished: true,
  };
}

function listRow(name: string | null, spaceId = SPACE_ID) {
  return {
    org: `group-${spaceId}`,
    name,
    spaceId,
    role: 'owner',
    devices: 1,
    state: 'active',
    current: true,
  };
}

describe('organisation display names', () => {
  it('accepts human text without turning it into a path segment', () => {
    for (const name of ['  研发 设计 / group-team-acl  ', '中文 空格，标点！', 'group-team', 'team-acl', 'a'.repeat(80)]) {
      expect(validateOrgName(name)).toBeNull();
    }
    expect(validateOrgName('   ')).toBe('请填写组织名称');
    expect(validateOrgName('bad\u0000name')).toBe('不能包含控制字符');
    expect(validateOrgName('bad\nname')).toBe('不能包含控制字符');
  });

  it('uses org.list names, including duplicates, and marks a null name as syncing', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') {
        return {
          orgs: [
            listRow('同一个名字'),
            { ...listRow('同一个名字', OTHER_SPACE_ID), current: false },
            { ...listRow(null, '33333333-3333-4333-8333-333333333333'), current: false },
          ],
          leftOrgs: [],
        };
      }
      if (method === 'targets') return { targets: [] };
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    await source.createGateway(store).refresh(null);
    expect(store.get().orgs?.map((row) => [row.id, row.name])).toEqual([
      [ORG_ID, '同一个名字'],
      [OTHER_ORG_ID, '同一个名字'],
      ['group-33333333-3333-4333-8333-333333333333', '名称同步中'],
    ]);
    expect(store.get().orgs?.[2]).toMatchObject({ namePending: true });
  });

  it('requires every org.list row to declare its nullable name', async () => {
    const row = listRow('名字') as Record<string, unknown>;
    delete row.name;
    const port = fakePort(() => ({ orgs: [row], leftOrgs: [] }));
    await expect(createOrgRequestApiForPort(port).listOrgs()).rejects.toThrow(/格式不正确/);
  });
});

describe('organisation UUID create intent', () => {
  it('creates with name and spaceId and returns the receipt name without deriving it from org', async () => {
    const port = fakePort(() => createResult('研发 / group-acl'));
    const outcome = await createOrgRequestApiForPort(port).createOrg('研发 / group-acl', SPACE_ID, 'group-parent');
    expect(port.calls).toEqual([
      { method: 'org.create', params: { name: '研发 / group-acl', spaceId: SPACE_ID, parent: 'group-parent' } },
    ]);
    expect(outcome.org).toMatchObject({ id: ORG_ID, name: '研发 / group-acl', parentId: 'group-parent' });
  });

  it('reuses the same spaceId after an ambiguous result and never puts name in org', async () => {
    let attempts = 0;
    let createdSpaceId = SPACE_ID;
    const port = fakePort((method, params) => {
      if (method === 'org.create') {
        attempts += 1;
        if (attempts === 1) throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', DIAGNOSTICS);
        createdSpaceId = String(params.spaceId);
        return createResult(String(params.name), createdSpaceId);
      }
      if (method === 'org.list') return { orgs: [listRow('研发 / group-acl', createdSpaceId)], leftOrgs: [] };
      if (method === 'targets') return { targets: [] };
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const gateway = source.createGateway(memoryStore(source.initial));

    const first = await gateway.createOrg('研发 / group-acl', undefined, SPACE_ID);
    const second = await gateway.createOrg('研发 / group-acl', undefined, SPACE_ID);

    expect(first).toMatchObject({ kind: 'failed', unknown: true });
    expect(second).toMatchObject({ kind: 'ok', value: { id: `group-${createdSpaceId}`, name: '研发 / group-acl' } });
    const writes = port.calls.filter((call) => call.method === 'org.create');
    expect(writes).toHaveLength(2);
    expect(writes[0].params).toEqual({ name: '研发 / group-acl', spaceId: expect.any(String) });
    expect(writes[1].params).toEqual(writes[0].params);
    expect(writes[0].params.spaceId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });
});

describe('organisation rename', () => {
  it('does not report an unknown write outcome when the space is missing', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return { orgs: [{ ...listRow('同步中'), spaceId: null }], leftOrgs: [] };
      if (method === 'targets') return { targets: [] };
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const gateway = source.createGateway(memoryStore(source.initial));
    await gateway.refresh(null);
    const result = await gateway.renameOrg!(ORG_ID, '新的名称');
    expect(result).toMatchObject({ kind: 'failed', unknown: false });
    expect(port.calls.some((call) => call.method === 'org.rename')).toBe(false);
  });

  it('calls org.rename with the full UUID and validates its receipt', async () => {
    const port = fakePort(() => ({ spaceId: SPACE_ID, name: '新 名称/group-acl' }));
    const result = await createOrgRequestApiForPort(port).renameOrg(SPACE_ID, '新 名称/group-acl');
    expect(port.calls).toEqual([
      { method: 'org.rename', params: { spaceId: SPACE_ID, name: '新 名称/group-acl' } },
    ]);
    expect(result).toEqual({ spaceId: SPACE_ID, name: '新 名称/group-acl' });
  });

  it('resolves the current stable ID to its UUID and rereads that same organisation', async () => {
    let name = '旧名称';
    const port = fakePort((method, params) => {
      if (method === 'org.list') return { orgs: [listRow(name)], leftOrgs: [] };
      if (method === 'targets') return { targets: [] };
      if (method === 'org.rename') {
        name = String(params.name);
        return { spaceId: params.spaceId, name };
      }
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);
    await gateway.refresh(null);

    const result = await gateway.renameOrg!(ORG_ID, '新名称');

    expect(result).toMatchObject({ kind: 'ok', value: { id: ORG_ID, name: '新名称' } });
    expect(port.calls.filter((call) => call.method === 'org.rename')).toEqual([
      { method: 'org.rename', params: { spaceId: SPACE_ID, name: '新名称' } },
    ]);
    expect(store.get().currentOrgId).toBe(ORG_ID);
    expect(store.get().orgs?.[0]).toMatchObject({ id: ORG_ID, name: '新名称' });
  });
  it('does not report rename success when the reread does not confirm the receipt name', async () => {
    const port = fakePort((method, params) => {
      if (method === 'org.list') return { orgs: [listRow('旧名称')], leftOrgs: [] };
      if (method === 'targets') return { targets: [] };
      if (method === 'org.rename') return { spaceId: params.spaceId, name: params.name };
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);
    await gateway.refresh(null);

    const result = await gateway.renameOrg!(ORG_ID, '新名称');

    expect(result).toMatchObject({ kind: 'failed', unknown: true });
    expect(result).not.toMatchObject({ kind: 'ok' });
    expect(store.get().orgs?.[0]).toMatchObject({ id: ORG_ID, name: '旧名称' });
  });
});

describe('organisation read generations', () => {
  it('drops an older list response that arrives after a newer refresh', async () => {
    let finishOld!: (value: unknown) => void;
    const oldList = new Promise((resolve) => { finishOld = resolve; });
    let listCalls = 0;
    const port = fakePort((method) => {
      if (method === 'org.list') {
        listCalls += 1;
        return listCalls === 1
          ? oldList
          : { orgs: [listRow('新列表', OTHER_SPACE_ID)], leftOrgs: [] };
      }
      if (method === 'targets') return { targets: [] };
      throw new Error(`unused ${method}`);
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);

    const stale = gateway.refresh(null);
    await gateway.refresh(null);
    expect(store.get().orgs?.[0]).toMatchObject({ id: OTHER_ORG_ID, name: '新列表' });
    finishOld({ orgs: [listRow('旧列表')], leftOrgs: [] });
    await stale;

    expect(store.get().orgs?.[0]).toMatchObject({ id: OTHER_ORG_ID, name: '新列表' });
  });
});
