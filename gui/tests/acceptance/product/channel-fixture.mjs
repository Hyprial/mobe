/** Use isolated credentials, with the loopback SDK fixture only for the lifecycle case. */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { PYTHON, REPO_ROOT } from '../support/home.mjs';
import { randomUUID } from 'node:crypto';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { prepareDaemonHome, prepareRoot } from '../support/home.mjs';
import { pair } from './agent-setup.mjs';

export const channel = 'team-isolated';
export const sentinel = 'isolated-' + randomUUID();
const configuration = (id, secret, env) => ({
  prepare: async root => {
    await prepareRoot(root);
    await prepareDaemonHome(root);
    const dir = join(root, 'home');
    const ref = 'lark-' + channel;
    const gateways = [{ provider: 'lark', name: channel, appId: id, credentialRef: ref, routes: [] }];
    await writeFile(join(dir, 'channels.json'), JSON.stringify({ version: 1, gateways }), { mode: 0o600 });
    await mkdir(join(dir, 'secrets'), { recursive: true, mode: 0o700 });
    await writeFile(join(dir, 'secrets', ref + '.json'), JSON.stringify({ appSecret: secret }), { mode: 0o600 });
  },
  options: { env: { MOBE_USER_ID: undefined, ...env } },
  seed: async ipc => {
    const people = await pair(ipc);
    const name = people.agent.uri;
    const { cell } = await ipc('agent.cell.get', { name });
    await ipc('agent.cell.update', {
      name, expectedRevision: cell.revision,
      members: [...cell.members, { ref: channel, role: 'adapter' }],
      params: { ...cell.params, 'cell.members': { ...cell.params['cell.members'], [channel]: { adapter: channel } } },
    });
    return people;
  },
});

export const binding = configuration('cli_synthetic_role', sentinel, {});

export async function loopback(visit) {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const file = join(REPO_ROOT, 'contract/e2e/product/_platform_events.py');
  const child = spawn(PYTHON, [file], { stdio: ['pipe', 'pipe', 'inherit'], cwd: REPO_ROOT });
  const finished = once(child, 'exit');
  const reader = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const read = async () => {
    const line = await reader.next();
    if (line.done) throw new Error('Loopback platform prerequisite unavailable');
    return JSON.parse(line.value);
  };
  try {
    const { id, sample, base } = await read();
    assert.equal(new URL(base).hostname, '127.0.0.1');
    const isolated = configuration(id, sample, {
      MOBE_LARK_BASE_URL: base, NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost',
      HTTPS_PROXY: undefined, HTTP_PROXY: undefined, ALL_PROXY: undefined,
      https_proxy: undefined, http_proxy: undefined, all_proxy: undefined,
    });
    await visit(isolated, async action => {
      child.stdin.write(action + '\n');
      return read();
    });
  } finally {
    child.stdin.end();
    const [status] = await finished;
    assert.equal(status, 0);
  }
}
