// @vitest-environment node
// Pin the approved HTTP surface, including Secret inventory and revocation.
// 2026-12-10: count pins are explicit approved constants; bump them together
// with the approved-method list when a new HTTP/MethodSpec exposure is reviewed.
// Both counts include the three org mailbox methods and exclude all fifteen retired methods.
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

// B1/B2 gap evidence: the real HTTP-exposed daemon request surface.
const document = JSON.parse(await readFile(
  fileURLToPath(new URL('../../../../contract/daemon-request/openapi.json', import.meta.url)),
  'utf8',
)) as {
  paths: Record<string, Record<string, { operationId: string; 'x-mobe-http-binding'?: unknown; 'x-mobe-examples'?: unknown }>>;
  'x-mobe-methods': Array<{ name: string; httpExposed?: boolean }>;
};

const operations = Object.entries(document.paths).flatMap(([path, entry]) =>
  Object.entries(entry).map(([method, operation]) => ({ path, method, ...operation })));
const ids = new Set(operations.map(operation => operation.operationId));
const declared = new Set(document['x-mobe-methods'].map(method => method.name));
const httpExposed = new Set(document['x-mobe-methods']
  .filter(method => method.httpExposed === true).map(method => method.name));
const APPROVED_HTTP_COUNT = 192;
const APPROVED_METHOD_COUNT = 289;

describe('daemon request HTTP projection gap', () => {
  // The count pin forces every new HTTP exposure through review: bump it only
  // together with the approved-method list below.
  it('keeps all connector lifecycle calls off HTTP', () => {
    for (const id of ['agent.connector.prepare', 'agent.connector.status', 'agent.connector.release',
      'agent.connector.installation', 'agent.connector.assignment']) {
      expect(declared.has(id), id).toBe(true);
      expect(httpExposed.has(id), id).toBe(false);
      expect(ids.has(id), id).toBe(false);
    }
  });

  it('pins the integrated HTTP-exposed method count', () => {
    expect(operations).toHaveLength(APPROVED_HTTP_COUNT);
    expect(operations.length).toBe(ids.size);
    expect([...ids].sort()).toEqual([...httpExposed].sort());
    expect(ids.has('management.adapter.remove.preview')).toBe(true);
    expect(ids.has('management.adapter.remove')).toBe(true);
    expect(ids.has('agent.destroy.preview')).toBe(true);
    expect(ids.has('agent.destroy')).toBe(true);
    expect(ids.has('org.receivers.get')).toBe(false);
    expect(ids.size).toBe(operations.length);
    expect(operations.every(operation => operation.method === 'post')).toBe(true);
    expect(operations.every(operation => operation['x-mobe-http-binding'] !== undefined)).toBe(true);
  });

  it('keeps explicit org invite and join and retires account invite pickup', () => {
    expect(ids.has('org.invite')).toBe(true);
    expect(ids.has('org.join')).toBe(true);
    for (const method of ['org.join.preview', 'org.join.confirm']) {
      expect(declared.has(method), method).toBe(true);
      expect(ids.has(method), method).toBe(true);
    }
    for (const method of ['org.invites.list', 'org.invites.accept']) {
      expect(declared.has(method), method).toBe(false);
      expect(ids.has(method), method).toBe(false);
    }
  });

  it('keeps hosts and top.snapshot HTTP-bound with declared examples', () => {
    for (const method of ['hosts', 'top.snapshot']) {
      const operation = operations.find(candidate => candidate.operationId === method);
      expect(operation, method).toBeTruthy();
      expect(operation?.path).toBe('/daemon/request/' + method);
      expect(operation?.['x-mobe-http-binding']).toBeDefined();
      expect(operation?.['x-mobe-examples']).toBeDefined();
    }
  });

  it('requires a nonempty examples array on every HTTP projection', () => {
    const methodsMissingExamples = operations
      .filter(operation => {
        const examples = operation['x-mobe-examples'];
        return !Array.isArray(examples) || examples.length === 0;
      })
      .map(operation => operation.operationId);
    expect(methodsMissingExamples).toEqual([]);
  });

  it('exposes only the approved new adapter and message HTTP methods', () => {
    for (const method of [
      'adapter.list',
      'adapter.identities.list',
      'adapter.identities.sync',
      'adapter.register',
      'adapter.onboard.begin',
      'adapter.onboard.operation',
      'adapter.onboard.cancel',
      'adapter.routes.list',
      'adapter.routes.candidates',
      'adapter.routes.add',
      'adapter.routes.remove',
      'adapter.authorization.status',
      'adapter.authorization.begin',
      'adapter.authorization.operation',
      'adapter.authorization.cancel',
      'adapter.reload',
      'adapter.start',
      'adapter.status',
      'adapter.stop',
      'agent.cell.get',
      'agent.cell.update',
      'agent.rename',
      'message.query',
      'message.send',
      'message.send.key_lookup',
      'message.send.lookup',
      'progress.list',
      'targets',
    ]) {
      expect(ids.has(method), method).toBe(true);
    }
    for (const method of ['message.pending.batch', 'message.status', 'message.conversations']) {
      expect(ids.has(method), method).toBe(false);
    }
  });

  it('names every HTTP exposure and IPC-only declaration added since the 126/174 pin', () => {
    for (const method of [
      'agent.library.list',
      'autoupdate.history',
      'avatar.image.read',
      'avatar.image.upload.append',
      'avatar.image.upload.begin',
      'avatar.image.upload.commit',
      'avatar.list',
      'avatar.set',
      'conversations.admission',
      'conversations.block.edit',
      'conversations.find',
      'conversations.members.leave',
      'conversations.members.leave.cancel',
      'conversations.members.leave.status',
      'conversations.members.publish.set',
      'conversations.read.mark',
      'conversations.title.set',
      'conversations.unread.list',
      'daemon.proxy.get',
      'daemon.proxy.set',
      'daemon.proxy.test',
      'daemon.restart',
      'daemon.subscribe',
      'doctor.model-catalog',
      'feed.blocks.get',
      'feed.blocks.like.set',
      'feed.blocks.list',
      'feed.blocks.publish',
      'feed.blocks.read',
      'feed.blocks.recover',
      'feed.blocks.ref.resolve',
      'feed.blocks.related.list',
      'feed.blocks.replies.list',
      'feed.blocks.save.set',
      'feed.blocks.status',
      'mobile.pair.confirm',
      'mobile.pair.reject',
      'mobile.pair.create',
      'mobile.pair.revoke',
      'mobile.pair.status',
      'notifications.list',
      'notifications.seen',
      'notifications.status',
      'org.address',
      'org.authority.configure',
      'org.rename',
      'org.request',
      'org.request_policy.set',
      'user.device.list',
      'user.profile.get',
      'user.profile.set',
      'user.provider.catalog',
      'user.provider.models',
      'user.provider.impact',
      'user.provider.setEnabled',
      'user.provider.tools.inspect',
      'user.provider.tools.install',
      'user.provider.tools.operation',
      'user.provider.tools.cancel',
      'user.provider.update',
    ]) {
      expect(ids.has(method), method).toBe(true);
    }
    for (const method of [
      'dispatch.matrix.resolve',
      'workflow.remote.current',
      'workflow.worker.stop',
      'workflow.worker.restart',
      'workflow.start',
      'workflow.plan',
      'workflow.expansion.plan',
      'workflow.complete',
      'workflow.fail',
      'pac.actor.stop',
      'pac.flag.reset',
      'pac.flag.set',
      'pac.graph.activate',
      'pac.graph.close',
      'ping',
      'shutdown',
      'worker.channel.request',
      'workflow.cancel',
      'workflow.history.status',
      'workflow.node.inspect',
      'workflow.status',
      'autoupdate.trigger',
      'down',
      'ps',
      'message.member_delivery.retry',
      'user.device.approve',
      'user.device.pairing.confirm',
      'user.device.pairing.join',
      'user.device.pairing.propose',
      'user.device.receiver.select',
      'user.device.receiver.vote',
      'user.device.registerLocal',
      'user.device.status',
    ]) {
      expect(declared.has(method), method).toBe(true);
      expect(ids.has(method), method).toBe(false);
    }
  });

  it('exposes the cell-model conversation reads, keeping attach IPC-only and retiring link/threads', () => {
    for (const method of ['conversations.list', 'conversations.history']) {
      expect(ids.has(method), method).toBe(true);
    }
    for (const method of [
      'conversations.recap.request',
      'conversations.recap.status',
      'conversations.recap.tags.add',
      'conversations.recaps.list',
      'feed.get',
      'feed.like.set',
      'feed.list',
      'feed.publish',
      'feed.read',
      'feed.ref.resolve',
      'feed.related.list',
      'feed.replies.list',
      'feed.save.set',
      'feed.status',
    ]) {
      expect(declared.has(method), method).toBe(false);
      expect(ids.has(method), method).toBe(false);
    }
    for (const method of ['threads.get', 'threads.list', 'link.list', 'link.stats', 'link.add', 'link.drop']) {
      expect(ids.has(method), method).toBe(false);
    }
  });

  it('does not invent settings methods outside the runtime contract', () => {
    for (const method of [
      'daemon.status',
      'autoupdate.status',
      'autoupdate.check',
      'autoupdate.configure',
      'upgrade.steps.status',
      'log.page',
      'identity.users.list',
      'identity.users.add',
      'agent.secret.provider-list',
      'agent.secret.grant',
      'agent.secret.revoke',
    ]) {
      expect(ids.has(method), method).toBe(true);
    }
    for (const method of [
      'daemon.shutdown',
      'logs.page',
      'user-proxy.inspect',
      'local-settings.set',
      'profile.list',
      'doctor.run',
      'agent.provider.auth.status',
    ]) {
      expect(ids.has(method), method).toBe(false);
    }
    expect(document['x-mobe-methods']).toHaveLength(APPROVED_METHOD_COUNT);
    expect(declared.size).toBe(document['x-mobe-methods'].length);
    expect(declared.has('session.turn.refresh')).toBe(false);
    expect(declared.has('org.personal.ensure')).toBe(false);
    expect(declared.has('agent.rename')).toBe(true);
    expect(declared.has('teleport.run')).toBe(true);
    for (const id of ids) expect(declared.has(id), id).toBe(true);
    for (const method of [
      'conversations.list', 'conversations.history',
      'conversations.create', 'conversations.get',
      'conversations.members.add', 'conversations.members.remove',
    ]) {
      expect(declared.has(method), method).toBe(true);
    }
    for (const method of ['agent.attach', 'agent.detach', 'threads.get', 'threads.list', 'link.list', 'link.stats', 'link.add', 'link.drop']) {
      expect(declared.has(method), method).toBe(false);
    }
    expect(declared.has('message.pending.batch')).toBe(true);
    expect(declared.has('message.status')).toBe(true);
    expect(declared.has('message.conversations')).toBe(false);
  });
});
