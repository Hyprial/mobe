import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { launchBrowser } from '../../support/browser.mjs';
import { CONNECTED_READY, waitFor } from '../../support/home.mjs';

export class Unavailable extends Error {}

export async function evaluate(request, handlers) {
  const results = {};
  for (const [id, keys] of Object.entries(request.cases)) {
    const checks = Object.fromEntries(keys.map(key => [key, 'BLOCKED']));
    results[id] = checks;
    const step = async (key, operation) => {
      assert.ok(Object.hasOwn(checks, key));
      try {
        const value = await operation();
        checks[key] = 'PASS';
        return value;
      } catch (error) {
        if (!(error instanceof Unavailable)) checks[key] = 'FAIL';
        throw error;
      }
    };
    const probe = (key, operation) => step(key, operation).then(() => true, () => false);
    const combine = (key, ...required) => {
      const states = required.map(k => checks[k]);
      assert.ok(states.every(Boolean));
      checks[key] = states.includes('FAIL') ? 'FAIL' : states.includes('BLOCKED') ? 'BLOCKED' : 'PASS';
    };
    try {
      await handlers[id]({ step, probe, combine, checks });
    } catch (error) {
      if (!(error instanceof Unavailable) && !Object.values(checks).includes('FAIL')) {
        checks.action = 'FAIL';
      }
    }
  }
  const { token, sha, batch } = request;
  return { token, sha, batch, results };
}

export async function run(handlers) {
  const request = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
  const report = await evaluate(request, handlers);
  await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify(report), { flag: 'wx' });
}

function observe(page, methods) {
  const calls = [];
  const pending = new Map();
  page.on('request', request => {
    const method = new URL(request.url()).pathname.split('/daemon/request/')[1];
    if (!method || request.method() !== 'POST' ||
        !methods.includes(method)) return;
    const record = { method, params: request.postDataJSON() };
    calls.push(record);
    pending.set(request, record);
  });
  page.on('response', async response => {
    const record = pending.get(response.request());
    if (!record) return;
    pending.delete(response.request());
    record.answer = await response.json().catch(() => ({ ok: false }));
  });
  return calls;
}

export async function receipt(calls, method, since = 0, multiple = false) {
  const matching = () => calls.slice(since).filter(item => item.method === method);
  await waitFor(() => matching()[0]?.answer, method);
  const [call] = matching();
  assert.equal(call.answer.ok, true);
  if (!multiple) assert.equal(matching().length, 1);
  return { params: call.params, result: call.answer.result };
}

async function connect(browser, url, methods) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(10_000);
  const calls = observe(page, methods);
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  return { page, calls };
}

export function fixtureFor(suite, methods) {
  assert.match(suite, /^[0-9]+$/);
  return {
    fixture: (mode, body) => fixture(suite, mode, body, methods),
    connect: (browser, url) => connect(browser, url, methods),
  };
}

async function fixture(suite, mode, body, methods) {
  const binary = process.env.MOBE_BIN;
  if (!binary || process.env.MOBE_NETWORK_ISOLATED !== '1' || process.platform === 'win32') {
    throw new Unavailable();
  }
  const child = spawn(join(dirname(binary), 'python'), ['contract/e2e/product/suite_' + suite + '.py', mode], {
    stdio: ['pipe', 'pipe', 'ignore'],
  });
  const done = new Promise(resolve => {
    child.once('error', () => resolve(1));
    child.once('close', resolve);
  });
  child.stdin.on('error', () => {});
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const control = async op => {
    if (op) child.stdin.write(op + '\n');
    const line = await lines.next();
    if (line.done) throw new Unavailable();
    return JSON.parse(line.value);
  };
  let browser;
  try {
    const info = await control();
    browser = await launchBrowser().catch(() => { throw new Unavailable(); });
    const views = await Promise.all(info.urls.map(url => connect(browser, url, methods)));
    await body({ info, views, control, browser });
  } finally {
    child.stdin.end();
    await browser?.close();
    if (await done !== 0 && browser) throw new Error('fixture cleanup');
  }
}
