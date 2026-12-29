/**
 * Installed product journeys. A missing prerequisite cannot pass, and a later
 * successful check cannot erase a failed observation of the same step.
 * No request bodies, credentials, screenshots or page text in test reports.
 */
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE, OWNER, withRoot } from '../support/home.mjs';

export const from = 'user:' + OWNER;
export const bar = page => page.locator('.app-sidebar');
export const button = (area, name) => area.getByRole('button', { name, exact: true });
export const feedPage = page => page.locator('[data-page="feed"]');
export const postCard = (page, ref) =>
  feedPage(page).locator('[data-block-key="' + ref.conversationId + '/' + ref.blockId + '"]');

export async function product(code, exercise) {
  const { token, sha, batch, cases } = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
  assert.equal(process.env.MOBE_BIN, MOBE);
  assert.deepEqual(Object.keys(cases), [code]);
  assert.deepEqual(cases[code], ['action', 'outcome', 'recovery']);
  const results = Object.fromEntries(cases[code].map(key => [key, 'BLOCKED']));
  const blocked = new Set();
  const block = (step, reason) => {
    assert.ok(Object.hasOwn(results, step));
    blocked.add(step);
    if (results[step] !== 'FAIL') results[step] = 'BLOCKED';
    console.log(code, step, 'BLOCKED', reason);
  };
  const check = async (step, test) => {
    assert.ok(Object.hasOwn(results, step));
    try {
      await test();
      if (results[step] !== 'FAIL' && !blocked.has(step)) results[step] = 'PASS';
      return true;
    } catch (error) {
      if (!(error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message.startsWith('timed out waiting for '))) throw error;
      results[step] = 'FAIL';
      const frame = error.stack.match(/\/acceptance\/product\/([\w-]+\.mjs:\d+:\d+)/);
      console.error(code, step, error.name, frame?.[1]);
      return false;
    }
  };
  try {
    await exercise({ check, block });
  } catch (error) {
    if (!Object.values(results).includes('FAIL')) throw error;
    console.error(code, 'interrupted after confirmed failure', error.name);
    for (const key of cases[code]) if (results[key] !== 'FAIL') block(key, 'scenario incomplete');
  }
  await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify({
    token, sha, batch, results: { [code]: results },
  }), { flag: 'wx' });
}

export async function inBrowser({ root, browser, socket, viewport, visit }) {
  const child = launch(MOBE, ['gui', '--no-open', '--json', '--port', '0'], {
    env: { ...cleanEnvironment(root), MOBE_GUI_BACKEND_DRIVER: 'daemon' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let page;
  try {
    const { payload, line } = await waitForStartup(child, captureProcess(child));
    assert.equal(payload.mode, 'normal');
    assert.equal(payload.backend_driver, 'daemon');
    assert.equal(payload.live_source, false);
    await assertPrivateHandoffPath(root, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    page = await browser.newPage({ viewport: viewport ?? { width: 1366, height: 780 } });
    page.setDefaultTimeout(8500);
    const methods = [];
    page.on('request', request => {
      if (request.method() === 'POST') methods.push(new URL(request.url()).pathname.split('/').at(-1));
    });
    const initialSession = page.waitForResponse(r => r.url() === new URL(url).origin + '/daemon/session' && r.ok())
      .then(r => r.json()).catch(() => null);
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    return await visit({
      page, root, methods, initialSession, count: name => methods.filter(item => item === name).length,
      ipc: (method, params = {}) => ipcCall(socket, method, params),
    });
  } finally {
    try {
      await page?.close();
    } finally {
      await stopChild(child);
    }
  }
}

export async function daemonVisit(root, options, visit) {
  const daemon = await startRealDaemon(root, options);
  try {
    return await visit((method, params = {}) => ipcCall(daemon.upstreamPath, method, params), daemon);
  } finally {
    try {
      await daemon.proxy?.close();
    } finally {
      await stopChild(daemon.child);
    }
  }
}

export async function desktop({ prepare, seed, options, viewport } = {}, visit) {
  return withRoot('journey-', async root => {
    const initial = await prepare?.(root);
    return daemonVisit(root, { prepareHome: !prepare, env: { MOBE_USER_ID: undefined }, ...options },
      async (ipc, daemon) => {
        const fixture = seed ? await seed(ipc, initial) : initial;
        const browser = await launchBrowser();
        try {
          return await inBrowser({
            root, browser, socket: daemon.upstreamPath, viewport,
            visit: session => visit({ ...session, fixture, proxy: daemon.proxy }),
          });
        } finally {
          await browser.close();
        }
      });
  });
}
