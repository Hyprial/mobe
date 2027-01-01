/** Match the browser's confirmation read to the normal submit path without serving responses. */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { confirmationRead, confirmedPost } from './publication-actions.mjs';
import { method } from './publication.mjs';

const post = 'conversations.post';
const history = 'conversations.history';

function parse(serialized) {
  try {
    return JSON.parse(serialized);
  } catch {
    return null;
  }
}

function decode({ base64Encoded, body }) {
  return parse(base64Encoded ? Buffer.from(body, 'base64').toString('utf8') : body);
}

export async function confirmationTrace(page, holdPost = false) {
  const session = await page.context().newCDPSession(page);
  const { frameTree } = await session.send('Page.getFrameTree');
  const url = name => new URL('/daemon/request/' + name, page.url()).href;
  const methods = new Map([post, history, method].map(name => [url(name), name]));
  const sequence = [];
  const requests = new Map();
  const paused = [];
  const byMethod = name => sequence.filter(entry => entry.method === name);
  await session.send('Network.enable');
  await session.send('Debugger.enable');
  await session.send('Debugger.setAsyncCallStackDepth', { maxDepth: 16 });
  session.on('Network.requestWillBeSent', ({ requestId, request, frameId, timestamp, initiator }) => {
    const name = methods.get(request.url);
    if (!name || request.method !== 'POST') return;
    const entry = {
      id: requestId, method: name, main: frameId === frameTree.frame.id,
      params: parse(request.postData), sent: timestamp, stack: initiator.stack,
    };
    if (requests.has(requestId)) {
      entry.failed = true;
      requests.get(requestId).failed = true;
    }
    requests.set(requestId, entry);
    sequence.push(entry);
  });
  session.on('Network.responseReceived', ({ requestId, timestamp, response }) => {
    const entry = requests.get(requestId);
    if (!entry) return;
    if (entry.received != null) entry.failed = true;
    entry.received = timestamp;
    entry.status = response.status;
  });
  session.on('Network.loadingFinished', ({ requestId, timestamp }) => {
    const entry = requests.get(requestId);
    if (entry) entry.finished = timestamp;
  });
  session.on('Network.loadingFailed', ({ requestId }) => {
    const entry = requests.get(requestId);
    if (entry) entry.failed = true;
  });
  if (holdPost) {
    session.on('Fetch.requestPaused', event => paused.push(event));
    await session.send('Fetch.enable', { patterns: [{ urlPattern: url(post), requestStage: 'Response' }] });
  }
  const match = baseline => {
    const posts = byMethod(post);
    const publishes = byMethod(method);
    if (posts.length !== 1 || publishes.length !== (holdPost ? 0 : 1)) return null;
    return confirmationRead(posts[0], byMethod(history), publishes[0], baseline);
  };
  return {
    async intervene(original, publish) {
      await waitFor(() => paused.length, 'the actual group post response', 8500);
      const [{ requestId, networkId, responseStatusCode }] = paused;
      assert.equal(paused.length, 1);
      const entry = requests.get(networkId);
      assert.ok(entry?.main && entry.method === post && responseStatusCode === 200);
      const body = decode(await session.send('Fetch.getResponseBody', { requestId }));
      const ref = { ...original, blockId: body?.result?.messageId };
      assert.ok(ref.blockId && confirmedPost(ref, entry.params, body));
      assert.equal(byMethod(method).length, 0);
      await publish(ref);
      assert.equal(byMethod(method).length, 0);
      await session.send('Fetch.continueResponse', { requestId });
      return ref;
    },
    reference(postReceipt, publishReceipt) {
      const found = match();
      if (!found) return null;
      assert.deepEqual(byMethod(post)[0].params, postReceipt.params);
      assert.deepEqual(byMethod(method)[0].params, publishReceipt.params);
      return found.key;
    },
    async observed(baseline) {
      const found = match(baseline);
      if (!found) return null;
      const { id, main, params, status } = found.request;
      const body = found.successful
        ? await session.send('Network.getResponseBody', { requestId: id }).then(decode).catch(() => null)
        : null;
      const current = match(baseline);
      if (current?.request !== found.request) return null;
      if (!current.successful) return { main, params, status, body: null };
      return { main, params, status, body };
    },
    stop: () => session.detach(),
  };
}
