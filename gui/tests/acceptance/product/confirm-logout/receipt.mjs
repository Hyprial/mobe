/** Drop only the return path of one confirmed logout. Hold subsequent account reads until the UI is checked. */
import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { confirmed, freshReceipt, signedOut } from './evidence.mjs';

function submission(request) {
  assert.equal(request.method(), 'POST');
  const params = request.postDataJSON();
  assert.ok(params?.confirm === true && params.operationKey);
  return params.operationKey;
}

async function completion(response, poll) {
  if (response.status() !== 200) return null;
  const body = await response.json().catch(() => null);
  const result = body?.result;
  if (body?.ok !== true || !result?.operationId) return null;
  const terminal = result.state === 'accepted' ? await poll(result.operationId) : null;
  return confirmed(result, terminal) ? result : null;
}

export async function normal(page, submit, poll) {
  const endpoint = new URL(page.url()).origin + '/daemon/request/auth.logout';
  const [response] = await Promise.all([page.waitForResponse(r => r.url() === endpoint), submit()]);
  const key = submission(response.request());
  const receipt = await completion(response, poll);
  assert.ok(receipt);
  return { key, operation: receipt.operationId, receipt: receipt.receiptId };
}

async function protectedWhileUnknown(page) {
  for (const name of ['退出登录', '退出本机登录', '登录 mobe', '立即加入']) {
    const control = button(page, name);
    if (await control.isVisible() && await control.isEnabled()) return false;
  }
  return true;
}

export async function missing(page, submit, poll, prior, proof) {
  const endpoint = new URL(page.url()).origin + '/daemon/request/';
  const match = endpoint + '*';
  const reads = new Set();
  const release = Promise.withResolvers();
  let target;
  let response;
  let holding = true;
  const failure = request => {
    if (request === target) proof.lost = true;
  };
  const intercept = async route => {
    const request = route.request();
    if (target && ['auth.login.begin', 'auth.relogin'].some(method => request.url() === endpoint + method)) {
      proof.noDuplicate = false;
      return route.abort();
    }
    if (request.url() === endpoint + 'auth.logout') {
      if (target) {
        proof.noDuplicate = false;
        return route.abort();
      }
      target = request;
      try {
        response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 45_000 });
      } catch {
        proof.unavailable = true;
      }
      return route.abort('connectionreset');
    }
    if (target && request.url() === endpoint + 'onboarding.status' && request.method() === 'POST') {
      reads.add(request);
      if (holding) await release.promise;
    }
    return route.fallback();
  };
  await page.route(match, intercept);
  page.on('requestfailed', failure);
  try {
    await submit();
    await waitFor(() => proof.lost === true, 'lost logout response', 48_000);
    if (!response) return;
    const receipt = await completion(response, poll);
    if (!receipt) return;
    if (!freshReceipt(prior, submission(target), receipt)) {
      proof.noDuplicate = false;
      return;
    }
    proof.committed = true;
    const refresh = button(page, '刷新账号状态');
    await waitFor(async () => reads.size > 0 || await refresh.isVisible(), 'desktop identity check', 15_000);
    if (!reads.size) await refresh.click();
    await waitFor(() => reads.size > 0, 'identity read after logout', 15_000);
    proof.held = true;
    proof.protected = await protectedWhileUnknown(page);
    const checked = page.waitForResponse(async reply => {
      if (!reads.has(reply.request()) || reply.status() !== 200) return false;
      const body = await reply.json().catch(() => null);
      return body?.ok === true && signedOut(body.result);
    }, { timeout: 30_000 });
    holding = false;
    release.resolve();
    await checked;
    proof.checked = true;
  } finally {
    holding = false;
    release.resolve();
    page.off('requestfailed', failure);
    await page.unroute(match, intercept);
    await response?.dispose();
  }
}
