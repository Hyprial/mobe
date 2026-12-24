import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { makePlan } from './ci-plan.mjs';
import { changedPaths } from './ci-scope.mjs';

function repository(t, ci, devHistory = 130) {
  const directory = mkdtempSync(join(tmpdir(), 'ci-fetch-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const git = (cwd, ...args) => execFileSync('git', args, { cwd, encoding: 'utf8', stdio: 'pipe' }).trim();
  const origin = join(directory, 'origin');
  git(directory, 'init', '-b', 'dev', origin);
  git(origin, 'config', 'user.name', 'CI fixture');
  git(origin, 'config', 'user.email', 'ci@example.invalid');
  git(origin, 'config', 'uploadpack.allowReachableSHA1InWant', 'true');
  const policy = join(origin, '.github');
  mkdirSync(policy);
  copyFileSync(new URL('../../.github/git-flow.json', import.meta.url), join(policy, 'git-flow.json'));
  git(origin, 'add', '.');
  git(origin, 'commit', '-m', 'fixture');
  const first = git(origin, 'rev-parse', 'HEAD');
  for (let n = 0; n < devHistory; n += 1) git(origin, 'commit', '--allow-empty', '-m', `history ${n}`);
  const base = git(origin, 'rev-parse', 'HEAD');
  const remote = pathToFileURL(origin).href;
  const checkout = join(directory, 'checkout');
  const clone = (...args) => git(directory, 'clone', ...args, remote, checkout);
  const branch = 'intg/sidecar-fixture';
  const publish = (history = 1) => {
    git(origin, 'checkout', '-b', branch);
    for (let n = 0; n < history; n += 1) git(origin, 'commit', '--allow-empty', '-m', `integration ${n}`);
    return git(origin, 'rev-parse', 'HEAD');
  };
  const trace = join(directory, 'trace');
  return { directory, originGit: (...args) => git(origin, ...args), first, base, branch, publish, checkout,
    clone, local: (...args) => git(checkout, ...args),
    compare: fn => {
      const values = { GITHUB_ACTIONS: ci, GIT_TRACE: trace };
      const previous = Object.keys(values).map(name => [name, process.env[name]]);
      Object.assign(process.env, values);
      try { return fn(); } finally {
        for (const [name, value] of previous) {
          if (value === undefined) delete process.env[name];
          else process.env[name] = value;
        }
      }
    },
    fetches: () => readFileSync(trace, 'utf8').split('\n').flatMap(line => {
      const command = line.split('built-in: git fetch ')[1];
      return command ? [command.split(' ')] : [];
    }),
  };
}

const comparison = (base, head) => ({ pull_request: { base: { sha: base }, head: { sha: head } } });
const integration = (r, after) => ({ after, ref: `refs/heads/${r.branch}` });
const noShallow = r => assert.equal(existsSync(join(r.checkout, '.git/shallow')), false);
const devCount = r => Number(r.local('rev-list', '--count', 'origin/dev'));

for (const ci of ['false', 'true']) {
  test(`scope fetches missing commits from a full clone (CI=${ci})`, t => {
    const r = repository(t, ci);
    r.clone();
    const count = devCount(r);
    const head = r.publish();
    assert.throws(() => r.local('cat-file', '-e', head));
    const base = ci === 'true' ? r.first : r.base;
    assert.deepEqual(r.compare(() => changedPaths(comparison(base, head), 'pull_request', r.checkout)), []);
    if (ci === 'true') {
      assert.deepEqual(r.fetches(), [128, 256].map(depth => ['--no-tags', `--depth=${depth}`, 'origin', base, head]));
    } else {
      noShallow(r);
      assert.ok(devCount(r) >= count);
      assert.equal(r.fetches().length, 1);
    }
  });

  test(`planner fetches absent dev history (CI=${ci})`, t => {
    const inCI = ci === 'true';
    const r = repository(t, ci, inCI ? 0 : 130);
    const head = r.publish(inCI ? 130 : 1);
    r.clone('--branch', r.branch, ...(inCI ? ['--depth=1'] : []));
    const count = inCI ? 0 : devCount(r);
    r.originGit('checkout', 'dev');
    r.originGit('commit', '--allow-empty', '-m', 'new dev tip');
    const dev = r.originGit('rev-parse', 'HEAD');
    assert.throws(() => r.local('cat-file', '-e', dev));
    r.local('update-ref', '-d', 'refs/remotes/origin/dev');
    const result = r.compare(() => makePlan(integration(r, head), 'push', r.checkout));
    assert.equal(result.comparisonBase, r.base);
    assert.equal(r.local('rev-parse', 'origin/dev'), dev);
    if (inCI) {
      assert.deepEqual(r.fetches(), [128, 256].map(depth =>
        ['--no-tags', `--depth=${depth}`, 'origin', '+refs/heads/dev:refs/remotes/origin/dev', head]));
    } else {
      noShallow(r);
      assert.ok(devCount(r) >= count);
      assert.equal(r.fetches().length, 1);
    }
  });
}

test('local planner cannot rewind origin/dev when the remote dev is older', t => {
  const r = repository(t, 'false');
  const head = r.publish();
  r.clone('--branch', r.branch);
  r.local('update-ref', 'refs/remotes/origin/dev', head);
  const count = devCount(r);
  assert.throws(() => r.compare(() => makePlan(integration(r, head), 'push', r.checkout)), /no independent dev boundary/);
  assert.equal(r.local('rev-parse', 'origin/dev'), head);
  assert.equal(devCount(r), count);
  noShallow(r);
});

for (const [name, check] of [
  ['scope', (r, head) => {
    assert.deepEqual(changedPaths(comparison(r.base, head), 'pull_request', r.checkout), []);
    assert.deepEqual(changedPaths({ before: r.base, after: head }, 'push', r.checkout), []);
  }],
  ['planner', (r, head) => {
    assert.equal(makePlan(integration(r, head), 'push', r.checkout).comparisonBase, r.base);
  }],
]) test(`local ${name} uses a usable checkout with an unreachable remote`, t => {
  const r = repository(t, 'TRUE', 2);
  const head = r.publish();
  r.clone('--branch', r.branch);
  r.local('remote', 'set-url', 'origin', pathToFileURL(join(r.directory, 'unreachable')).href);
  r.compare(() => check(r, head));
  assert.deepEqual(r.fetches(), []);
});
