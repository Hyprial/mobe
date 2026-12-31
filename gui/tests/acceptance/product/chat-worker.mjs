/** F18.03, F21.02 and F21.03 share one private terminal and model per installed journey. */
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { launchBrowser } from '../support/browser.mjs';
import { launch, stopChild } from '../support/cli.mjs';
import {
  cleanEnvironment, OWNER, pairedUserId, prepareDaemonHome, prepareRoot, PYTHON, REPO_ROOT, withRoot,
} from '../support/home.mjs';
import { daemonVisit, inBrowser } from './journey.mjs';

export function identify({ actors, targets, users }, name, actor, owner) {
  const matches = actors.filter(row => row.actor === name);
  assert.equal(matches.length, 1);
  const [agent] = matches;
  assert.ok(agent.agentId && agent.uri === actor);
  const recipients = targets.filter(row => row.agentId === agent.agentId);
  const local = users.filter(row => row.status === 'local-inbox');
  assert.equal(recipients.length, 1);
  assert.equal(local.length, 1);
  assert.equal(recipients[0].targetUri, actor);
  assert.equal(local[0].targetUri, owner);
  return { inbox: owner, target: actor };
}

export function verifiedReply(response, mid) {
  const { reply } = response;
  assert.ok(!response.failed && reply?.ack === true && reply.original === mid, 'Conversation worker reply failed');
  assert.ok(typeof reply.id === 'string' && reply.id.trim() && reply.id !== mid);
  return reply;
}

export function observedUsage(usage) {
  assert.equal(usage?.model, 'mobe-e2e-local/e2e-model');
  assert.ok(Number.isSafeInteger(usage.requests) && usage.requests > 0);
  return usage;
}

async function within(promise, milliseconds) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('Conversation worker did not finish')), milliseconds);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

function controller(root, name) {
  const env = cleanEnvironment(root);
  delete env.MOBE_USER_ID;
  env.MOBE_PRODUCT_PACKAGES = process.env.MOBE_PRODUCT_PACKAGES ?? '';
  const path = join(REPO_ROOT, 'contract/e2e/product/_conversation_member.py');
  const child = launch(PYTHON, [path, root, name], { env, stdio: ['pipe', 'pipe', 'inherit'] });
  const finished = once(child, 'close').catch(() => [null]);
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const receive = async () => {
    const { value, done } = await within(lines.next(), 125000);
    if (done) throw new Error('Conversation worker ended unexpectedly');
    return JSON.parse(value);
  };
  const send = async command => {
    await new Promise((resolve, reject) => child.stdin.write(
      JSON.stringify(command) + '\n', error => error ? reject(error) : resolve(),
    ));
    return receive();
  };
  const close = async () => {
    child.stdin.end();
    try {
      const [code] = await within(finished, 60000);
      if (code !== 0) throw new Error('Conversation worker setup or cleanup unsuccessful');
    } finally {
      await stopChild(child);
    }
  };
  return { receive, send, close };
}

async function runBrowser(root, ipc, daemon, control, actor, name, visit) {
  const fixture = identify({
    actors: (await ipc('agent.list')).agents,
    targets: (await ipc('targets', { kind: 'agent' })).targets,
    users: (await ipc('targets', { kind: 'user' })).targets,
  }, name, actor, 'user:u.' + pairedUserId(OWNER));
  const reply = async ({ mid, question, answer }) => {
    const response = await control.send({ action: 'reply', inbox: fixture.inbox, mid, question, answer });
    const confirmed = verifiedReply(response, mid);
    const usage = observedUsage(response.usage);
    console.log('scripted provider', usage.model, 'cumulative requests', usage.requests);
    return confirmed;
  };
  const browser = await launchBrowser();
  try {
    return await inBrowser({
      root, browser, socket: daemon.upstreamPath, visit: session => visit({ ...session, fixture, reply }),
    });
  } finally {
    await browser.close();
  }
}

async function withCleanup(run, cleanup) {
  let failed = false;
  try {
    return await run();
  } catch (error) {
    failed = true;
    throw error;
  } finally {
    try {
      await cleanup();
    } catch (error) {
      if (!failed) throw error;
      console.error('Additional conversation cleanup failure', error.name);
    }
  }
}

export async function withWorkerModel(name, block, visit) {
  return withRoot('journey-', async root => {
    await prepareRoot(root);
    await prepareDaemonHome(root);
    const control = controller(root, name);
    return withCleanup(async () => {
      const setup = await control.receive();
      if (setup.unavailable) {
        for (const step of ['action', 'outcome', 'recovery']) block(step, 'Isolated Pi, hc or model gateway unavailable');
        return;
      }
      assert.ok(setup.ready && setup.env?.MAGPIE_ADDR);
      const env = { ...setup.env, MOBE_USER_ID: undefined, MOBE_SERVICE_AUTOINSTALL: '0' };
      return daemonVisit(root, { prepareHome: false, env }, (ipc, daemon) => visit({ root, ipc, daemon, control }));
    }, control.close);
  });
}

export async function visitWorker(name, block, visit) {
  return withWorkerModel(name, block, ({ root, ipc, daemon, control }) => withCleanup(async () => {
    const started = await control.send({ action: 'start' });
    assert.ok(!started.failed && started.actor, 'Conversation worker start failed');
    return runBrowser(root, ipc, daemon, control, started.actor, name, visit);
  }, async () => {
    const stop = await control.send({ action: 'stop' });
    assert.equal(stop.stopped, true, 'Conversation worker stop failed');
  }));
}
