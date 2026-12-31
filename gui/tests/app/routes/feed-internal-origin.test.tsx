import { fireEvent, screen, waitFor } from '@testing-library/react';
import { useCallback, useReducer } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { feedModule } from '../../../src/app/routes/feed';
import { OrgDomainProvider, UNWIRED_SNAPSHOT, UNWIRED_SOURCE, type OrgDomainSnapshot } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { GuiRoute } from '../../../src/state/routes';
import { connectFeed, RELEASE_BLOCK, RELEASE_REF } from '../../features/feed/blocks/controller/feed-blocks-harness';
import { renderWithNotifications } from '../../support/notify-harness';

const ORIGIN = 'group-mobe-dev';
const OTHER = 'group-other';
type FeedRoute = Extract<GuiRoute, { page: 'feed' }>;
type Directory = 'missing' | 'loading' | 'error';

async function openFeed(directory: Directory, route: FeedRoute, options: {
  recover?: boolean;
  unavailable?: boolean;
  cases?: Record<string, string>;
} = {}) {
  const snapshot: OrgDomainSnapshot = {
    ...UNWIRED_SNAPSHOT,
    currentOrgId: OTHER,
    status: directory === 'missing' ? 'ready' : directory,
    orgs: directory === 'missing'
      ? [{ id: OTHER, name: OTHER, kind: 'work', lifecycle: 'active', role: null, ownerLabel: null,
        authorityDevice: null, deviceCount: null, parentId: null, tailnetId: null }]
      : null,
  };
  const { feed, calls } = await connectFeed({
    without: options.recover ? [] : ['feed.blocks.recover'],
    selection: { scenario: 'success', cases: options.cases },
  });
  const navigated = vi.fn<(next: GuiRoute) => void>();
  const toast = vi.fn();
  const initial = appReducer(createEmptyState(), { type: 'navigate', ...route });
  function Journey() {
    const [state, dispatch] = useReducer(appReducer, initial);
    const navigate = useCallback((next: GuiRoute) => {
      navigated(next);
      dispatch({ type: 'navigate', ...next });
    }, []);
    const ctx = {
      route: state.route, state: { ...state, sessionIdentity: 'user:reader' },
      shell: { navigate, currentOrgId: OTHER, toast },
      ports: { feed }, capabilities: {}, authenticated: true, canCall: () => !options.unavailable,
    };
    return state.route?.page === 'feed' ? <>{feedModule.pages.feed!(ctx as never)}</> : null;
  }
  renderWithNotifications(<OrgDomainProvider source={{ ...UNWIRED_SOURCE, initial: snapshot }} externalSnapshot={snapshot}>
    <Journey />
  </OrgDomainProvider>);
  const checkReads = (org: string) => {
    const reads = calls.filter(call => ['feed.blocks.list', 'feed.blocks.get', 'feed.blocks.recover', 'feed.blocks.related.list'].includes(call.method));
    expect(reads.length).toBeGreaterThan(0);
    for (const read of reads) expect(read.params).toMatchObject({ org });
    expect(calls.some(call => call.method === 'feed.blocks.read')).toBe(false);
  };
  return { calls, navigated, toast, checkReads };
}

function selectList(label: string) {
  fireEvent.click(screen.getByRole('button', { name: '筛选' }));
  fireEvent.click(screen.getByRole('menuitem', { name: label }));
}

describe.each(['missing', 'loading', 'error'] as const)('feed navigation with the directory %s', directory => {
  it('keeps the source when reading saved posts', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory, { page: 'feed', orgId: ORIGIN }, { recover: true });
    await screen.findByRole('button', { name: '只看 #release 的动态' });
    selectList('我的收藏');
    await waitFor(() => expect(calls.find(call => call.method === 'feed.blocks.list')?.params).toBeDefined());
    expect(calls.find(call => call.method === 'feed.blocks.list')?.params).toMatchObject({ list: 'saved', org: ORIGIN });
    expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN, filter: { kind: 'saved' } });
    checkReads(ORIGIN);
  });

  it('opens the original from a liked post with an organisation-bound recovery', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory,
      { page: 'feed', orgId: ORIGIN, filter: { kind: 'liked' } }, { recover: true, cases: { 'feed.blocks.list': 'liked' } });
    fireEvent.click(await screen.findByRole('link', { name: /查看原动态/ }));
    expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN, block: RELEASE_BLOCK });
    await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.recover')).toBe(true));
    checkReads(ORIGIN);
  });

  it('selects a tag in the source organisation', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory, { page: 'feed', orgId: ORIGIN }, { recover: true });
    fireEvent.click(await screen.findByRole('button', { name: '只看 #release 的动态' }));
    await waitFor(() => expect(calls.filter(call => call.method === 'feed.blocks.recover')).toHaveLength(2));
    checkReads(ORIGIN);
    expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN, filter: { kind: 'tag', tag: 'release' } });
  });

  it('clears a filter without resetting the organisation', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory,
      { page: 'feed', orgId: ORIGIN, filter: { kind: 'tag', tag: 'release' } });
    await screen.findByRole('button', { name: '只看 #release 的动态' });
    fireEvent.click(screen.getByRole('button', { name: '退出筛选' }));
    expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN });
    await waitFor(() => expect(calls.filter(call => call.method === 'feed.blocks.list')).toHaveLength(2));
    checkReads(ORIGIN);
  });

  it('opens a related event in its original organisation even when a targeted read is needed', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory,
      { page: 'feed', orgId: ORIGIN, filter: { kind: 'related' } }, { cases: { 'feed.blocks.list': 'no-items' } });
    fireEvent.click(await screen.findByRole('button', { name: /回复了你/ }));
    await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.get')).toBe(true));
    expect(calls.find(call => call.method === 'feed.blocks.get')?.params).toEqual({ ...RELEASE_BLOCK, org: ORIGIN });
    expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN, block: RELEASE_BLOCK });
    checkReads(ORIGIN);
  });

  it('resolves a shared link once and scopes the follow-up lookup to the source', async () => {
    const { calls, navigated, checkReads } = await openFeed(directory,
      { page: 'feed', orgId: ORIGIN, shareLink: RELEASE_REF }, { cases: { 'feed.blocks.list': 'no-items' } });
    await waitFor(() => expect(navigated).toHaveBeenCalledTimes(1));
    expect(navigated).toHaveBeenCalledWith({ page: 'feed', orgId: ORIGIN, block: RELEASE_BLOCK });
    await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.get')).toBe(true));
    expect(calls.filter(call => call.method === 'feed.blocks.ref.resolve').map(call => call.params)).toEqual([{ ref: RELEASE_REF }]);
    checkReads(ORIGIN);
  });
});

it('retains the source through a recovery ticket for a shared link', async () => {
  const { calls, navigated, checkReads } = await openFeed('missing', { page: 'feed', orgId: ORIGIN, shareLink: RELEASE_REF },
    { recover: true });
  await waitFor(() => expect(navigated).toHaveBeenCalledTimes(1));
  expect(navigated).toHaveBeenCalledWith({ page: 'feed', orgId: ORIGIN, block: RELEASE_BLOCK });
  expect(calls.filter(call => call.method === 'feed.blocks.recover').map(call => call.params)).toEqual([
    { org: ORIGIN, limit: 20 },
    { ...RELEASE_BLOCK, org: ORIGIN, ticket: expect.any(String) },
  ]);
  checkReads(ORIGIN);
});

it('keeps the original scope when link resolution is denied', async () => {
  const { calls, navigated, checkReads } = await openFeed('missing', { page: 'feed', orgId: ORIGIN, shareLink: RELEASE_REF },
    { cases: { 'feed.blocks.ref.resolve': 'not-member' } });
  await waitFor(() => expect(navigated).toHaveBeenCalledTimes(1));
  expect(navigated).toHaveBeenCalledWith({ page: 'feed', orgId: ORIGIN });
  expect(calls.some(call => call.method === 'feed.blocks.get')).toBe(false);
  checkReads(ORIGIN);
});

it('keeps the requested scope when a shared post belongs to a different organisation', async () => {
  const { navigated, checkReads, toast } = await openFeed('missing', { page: 'feed', orgId: 'group-source', shareLink: RELEASE_REF });
  await waitFor(() => expect(navigated).toHaveBeenCalledTimes(1));
  expect(navigated).toHaveBeenCalledWith({ page: 'feed', orgId: 'group-source' });
  expect(toast).toHaveBeenCalledOnce();
  checkReads('group-source');
});

it('removes an invalid link without leaving the original organisation', async () => {
  const { calls, navigated, checkReads } = await openFeed('missing', { page: 'feed', orgId: ORIGIN, shareLink: 'invalid' });
  await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.list')).toBe(true));
  expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN });
  expect(calls.some(call => call.method === 'feed.blocks.ref.resolve')).toBe(false);
  checkReads(ORIGIN);
});

it('keeps the original scope when clearing a filter with no available feed port', async () => {
  const { navigated, calls } = await openFeed('missing', { page: 'feed', orgId: ORIGIN, filter: { kind: 'liked' } }, { unavailable: true });
  fireEvent.click(screen.getByRole('button', { name: '退出筛选' }));
  expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', orgId: ORIGIN });
  expect(calls).toHaveLength(0);
});

it('continues to follow the switcher when entering without a source organisation', async () => {
  const { calls, navigated, checkReads } = await openFeed('missing', { page: 'feed' });
  await screen.findByRole('button', { name: '只看 #release 的动态' });
  selectList('我赞过的');
  expect(navigated).toHaveBeenCalledExactlyOnceWith({ page: 'feed', filter: { kind: 'liked' } });
  await waitFor(() => expect(calls.filter(call => call.method === 'feed.blocks.list')).toHaveLength(2));
  checkReads(OTHER);
});
