import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { launchBrowser } from '../../support/browser.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { PYTHON, REPO_ROOT } from '../../support/home.mjs';
import { inBrowser } from '../journey.mjs';
import { targetsRoster } from './observations.mjs';
import { verifySource } from './session.mjs';

async function owner(root, org, peers) {
  const socket = join(root, 'state', 'daemon.sock');
  const ipc = (method, params = {}) => ipcCall(socket, method, params);
  assert.equal((await ipc('org.use', { org })).current, org);
  const login = await ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner);
  const { self } = await ipc('org.network', { org });
  assert.ok(self.deviceId && self.owner === login.owner);
  const selected = (await ipc('org.list')).orgs.filter(row => row.current);
  assert.equal(selected.length, 1);
  const [{ name, spaceId }] = selected;
  assert.ok(name && spaceId && org === 'group-' + spaceId && selected[0].org === org);
  const accounts = [login.owner, ...peers];
  assert.equal(accounts.length, 3);
  assert.equal(new Set(accounts).size, 3);
  const fixture = { name, spaceId, org, accounts };
  await verifySource(ipc, fixture);
  return { socket, fixture };
}

export async function withRoster(cold, visit) {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const driver = join(REPO_ROOT, 'contract/e2e/product/_local_members.py');
  const child = spawn(PYTHON, [driver], { stdio: ['pipe', 'pipe', 'inherit'], cwd: REPO_ROOT });
  const finished = once(child, 'exit');
  const lines = createInterface({ input: child.stdout });
  try {
    const line = await lines[Symbol.asyncIterator]().next();
    if (line.done) throw new Error('Isolated roster unavailable');
    const { root, org, peers } = JSON.parse(line.value);
    const { socket, fixture } = await owner(root, org, peers);
    const browser = await launchBrowser();
    const pattern = '**/daemon/request/orgfs.members';
    const firstPage = {
      async newPage(options) {
        const page = await browser.newPage(options);
        await page.route(pattern, route => {
          const endpoint = new URL('/daemon/request/orgfs.members', page.url()).href;
          return targetsRoster(route.request(), endpoint, fixture.spaceId)
            ? route.abort('connectionfailed') : route.continue();
        });
        return page;
      },
    };
    try {
      await inBrowser({
        root, socket, browser: cold ? firstPage : browser,
        visit: session => visit({ ...session, fixture, initialRoute: pattern }),
      });
    } finally {
      await browser.close();
    }
  } finally {
    lines.close();
    child.stdin.end();
    const [status] = await finished;
    if (status !== 0) throw new Error('Isolated roster did not finish');
  }
}
