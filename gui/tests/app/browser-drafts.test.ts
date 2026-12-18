import { beforeEach, expect, it } from 'vitest';
import { BrowserDrafts } from '../../src/app/browser-drafts';

const session = (owner = 'u.one', backendEpoch = 'epoch') => ({
  phase: 'ready' as const, driver: 'daemon' as const,
  principal: { owner, actor: 'user:' + owner, node: 'device' }, catalog: { backendEpoch },
  generation: 'http-token', view: 'view-token', csrf: 'csrf-token',
});
const groups = [{ conversationId: 'test' }];
const address = ['group', 'test'] as const;
const connect = (host: BrowserDrafts, identity = session()) => {
  const store = host.connect(identity)!.store;
  store.allow([], groups);
  return store;
};
beforeEach(() => { sessionStorage.clear(); });

it('resumes the same verified principal on reload even with a rotated HTTP generation', () => {
  const original = new BrowserDrafts(sessionStorage, false);
  connect(original).save(address, 'unsent');
  expect(JSON.stringify(sessionStorage)).not.toContain('token');
  original.leave();
  const after = new BrowserDrafts(sessionStorage, true);
  expect(connect(after, { ...session(), generation: 'rotated' }).read(address)?.text).toBe('unsent');
});

it.each(['new document', 'logout', 'switch account', 'new epoch', 'anonymous', 'mock', 'invalid'])(
  'discards before restoring after %s and ignores an old callback', scenario => {
    const browser = new BrowserDrafts(sessionStorage, false);
    const old = connect(browser);
    old.save(address, 'private');
    if (scenario === 'logout') browser.change('logout');
    if (scenario === 'switch account') connect(browser, session('u.two'));
    if (scenario === 'new epoch') connect(browser, session('u.one', 'after-login'));
    if (scenario === 'anonymous') browser.connect({ ...session(), phase: 'bootstrap' });
    if (scenario === 'mock') browser.connect({ ...session(), driver: 'contract-mock' });
    if (scenario === 'invalid') browser.clear();
    if (scenario === 'new document') {
      browser.leave();
      new BrowserDrafts(sessionStorage, false);
    }
    old.save(address, 'late');
    expect(connect(new BrowserDrafts(sessionStorage, true)).read(address)).toBeUndefined();
    expect(sessionStorage.length).toBe(0);
  },
);

it('preserves unsent input through a short reconnect without allowing retired callbacks', () => {
  const browser = new BrowserDrafts(sessionStorage, false);
  const store = connect(browser);
  store.save(address, 'private');
  browser.change('reconnect');
  const next = connect(browser);
  store.save(address, 'late');
  expect(next.read(address)?.text).toBe('private');
});
