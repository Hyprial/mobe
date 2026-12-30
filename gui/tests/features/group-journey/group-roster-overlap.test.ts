import { expect, it } from 'vitest';
import { createOrgLiveSource } from '../../../src/features/org';
import { orgBackendFor } from '../../support/org-backend';

const orgId = 'group-desk';

function signal() {
  let release!: () => void;
  const reached = new Promise<void>(resolve => { release = resolve; });
  return { reached, release };
}

async function workspace() {
  const started = signal();
  const resume = signal();
  let hold: string | undefined;
  let lists = 0;
  const source = createOrgLiveSource(orgBackendFor({
    async request(method) {
      const list = method === 'org.list' ? ++lists : undefined;
      if (method === hold) {
        hold = undefined;
        started.release();
        await resume.reached;
      }
      if (method === 'org.list') return {
        leftOrgs: [],
        orgs: [{ org: orgId, name: `desk-${list}`, spaceId: null, role: 'owner', devices: 1,
          state: 'active', current: true, authorityDevice: true }],
      };
      if (method === 'targets') return { targets: [] };
      if (method === 'org.network') return {
        orgs: [orgId], unavailableOrgs: [], dataProblems: [], directory: { [orgId]: [] },
        self: { deviceId: 'desk', owner: 'user:alice' },
      };
      if (method === 'hosts') return { hosts: [] };
      return {};
    },
  }));
  let snapshot = source.initial;
  const gateway = source.createGateway({
    get: () => snapshot,
    update: next => { snapshot = next(snapshot); },
  });
  expect((await gateway.refresh(orgId)).kind).toBe('ok');
  const current = () => ({ summary: snapshot.orgs?.find(row => row.id === orgId), detail: snapshot.details[orgId] });
  expect(current().summary?.name).toBe('desk-1');
  expect(current().detail).toBeDefined();
  return {
    gateway, current, resume: resume.release,
    pauseNext(method: string) {
      hold = method;
      return started.reached;
    },
  };
}

for (const requireApplied of [true, false]) {
  const expected = requireApplied ? 'skipped' : 'ok';
  it.each(['list', 'detail within refresh', 'standalone detail'])(
    `reports ${expected} for a superseded %s even when both snapshots change`, async stage => {
      const { gateway, current, pauseNext, resume } = await workspace();
      const prior = current();
      const paused = pauseNext(stage === 'list' ? 'org.list' : 'org.network');
      const older = stage === 'standalone detail'
        ? requireApplied ? gateway.loadOrgDetail(orgId, { requireApplied: true }) : gateway.loadOrgDetail(orgId)
        : requireApplied ? gateway.refresh(orgId, { requireApplied: true }) : gateway.refresh(orgId);
      await Promise.race([paused, older.then(() => { throw new Error('read completed before the overlap'); })]);
      const winner = stage === 'detail within refresh'
        ? await gateway.loadOrgDetail(orgId)
        : await gateway.refresh(orgId, { requireApplied: true });
      const applied = current().detail;
      resume();
      const result = await older;
      expect(winner.kind).toBe('ok');
      expect(current().summary).not.toBe(prior.summary);
      expect(current().summary?.name).toBe(stage === 'list' ? 'desk-3' : 'desk-2');
      expect(current().detail).not.toBe(prior.detail);
      expect(current().detail).toBe(applied);
      expect(result.kind).toBe(expected);
    },
  );
}

it('reports ok for an applied detail when the caller needs the result of its own read', async () => {
  const { gateway, current } = await workspace();
  const prior = current().detail;
  expect((await gateway.loadOrgDetail(orgId, { requireApplied: true })).kind).toBe('ok');
  expect(current().detail).not.toBe(prior);
});
