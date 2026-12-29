/**
 * Product checks for #3181 run the installed client in a new local account.
 * Prepare posts and verify stored effects via the isolated daemon. Only the
 * browser passes through the optional lost-response proxy.
 */
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import {
  cleanEnvironment, CONNECTED_READY, MOBE, OWNER, pairedUserId, prepareRoot, PYTHON, REPO_ROOT, run, withRoot,
} from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';

async function preparePosts(call, count) {
  const { agent } = await call('agent.create', { name: 'feed-member' });
  const { conversationId } = await call('conversations.create', {
    title: '周报讨论', members: [agent.agentId], idempotencyKey: 'weekly-feed-group',
  });
  const posts = [];
  for (let index = 0; index < count; index += 1) {
    const message = '周报第 ' + (index + 1) + ' 期';
    const { messageId: blockId } = await call('conversations.post', {
      conversationId, kind: 'recap', message, summary: message, idempotencyKey: 'weekly-feed-recap-post-' + index,
    });
    const ref = { conversationId, blockId };
    const result = await call('feed.blocks.publish', { ...ref, published: true });
    assert.equal(result.published, true);
    posts.push(ref);
  }
  return posts;
}

async function openFeed({ page, port, root, owner, posts }, verify) {
  return inSameTab({ page, port, root, owner }, async () => {
    await page.locator('.app-sidebar').getByRole('button', { name: /^动态/ }).click();
    const feed = page.locator('[data-page="feed"]');
    const cards = posts.map(({ conversationId, blockId }) =>
      feed.locator('[data-block-key="' + conversationId + '/' + blockId + '"]'));
    await Promise.all(cards.map(card => card.waitFor()));
    return await verify({ page, feed, cards });
  });
}

export async function inSameTab({ page, port, root, owner }, verify) {
  const host = launch(MOBE, ['gui', '--no-open', '--json', '--port', String(port)], {
    env: { ...cleanEnvironment(root), ...(owner ? { MOBE_USER_ID: pairedUserId(owner) } : {}), MOBE_GUI_BACKEND_DRIVER: 'daemon' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  try {
    const { payload, line } = await waitForStartup(host, captureProcess(host));
    assert.equal(payload.mode, 'normal');
    assert.equal(payload.backend_driver, 'daemon');
    assert.equal(payload.live_source, false);
    await assertPrivateHandoffPath(root, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    return await verify();
  } finally {
    try {
      await page.goto('about:blank');
    } finally {
      await stopChild(host);
    }
  }
}

function recorder(code, checks) {
  return async (key, test) => {
    assert.equal(checks[key], 'BLOCKED');
    try {
      await test();
      checks[key] = 'PASS';
      return true;
    } catch (error) {
      if (!(error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message.startsWith('timed out waiting for '))) throw error;
      checks[key] = 'FAIL';
      const frame = error.stack.match(/\/acceptance\/product\/([\w-]+\.mjs:\d+:\d+)/);
      console.error(code, key, error.name, frame?.[1]);
      return false;
    }
  };
}

async function visit(page, port, { owner = OWNER, count = 2, dropMethod }, verify) {
  return withRoot('product-feed-', async root => {
    if (owner !== OWNER) {
      await prepareRoot(root);
      await run(PYTHON, [
        '-m', 'tests.support.gui_home', 'prepare', '--home', join(root, 'home'),
        '--state-dir', join(root, 'state'), '--owner', owner, '--user-id', pairedUserId(owner), '--json',
      ], { cwd: REPO_ROOT, env: { ...cleanEnvironment(root), MOBE_USER_ID: pairedUserId(owner) } });
    }
    const daemon = await startRealDaemon(root, {
      throughProxy: dropMethod !== undefined, dropMethod, prepareHome: owner === OWNER,
      env: { MOBE_USER_ID: undefined },
    });
    try {
      const call = (method, params) => ipcCall(daemon.upstreamPath, method,
        method === 'agent.create' ? params : { from: 'user:' + owner, ...params });
      const posts = await preparePosts(call, count);
      return await openFeed({ page, port, root, owner, posts }, ui =>
        verify({ ...ui, call, posts, proxy: daemon.proxy }));
    } finally {
      try {
        await daemon.proxy?.close();
      } finally {
        await stopChild(daemon.child);
      }
    }
  });
}

export async function productFeed(code, verify) {
  const { token, sha, batch, cases } = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
  assert.equal(process.env.MOBE_BIN, MOBE);
  assert.deepEqual(Object.keys(cases), [code]);
  assert.deepEqual(cases[code], ['action', 'outcome', 'recovery']);
  const checks = Object.fromEntries(cases[code].map(key => [key, 'BLOCKED']));
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 720 } });
    page.setDefaultTimeout(12_000);
    const port = await freePort();
    await verify(visit.bind(null, page, port), recorder(code, checks));
  } finally {
    await browser.close();
  }
  await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify({
    token, sha, batch, results: { [code]: checks },
  }), { flag: 'wx' });
}
