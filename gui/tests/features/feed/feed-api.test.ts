import { describe, expect, it } from 'vitest';
import { createFeedApiFromClient } from '../../../src/features/feed/impl/daemon-api/feed-api';
import { connectFeedMock } from '../../support/feed/feed-contract-mock';

async function feedApi(selection = {}, without: readonly string[] = []) {
  const { connection, calls } = await connectFeedMock({ scenario: 'success', ...selection }, without);
  return { api: createFeedApiFromClient(connection.client, { access: connection.methodAccess }), calls };
}

describe('feed adapter over the Contract Mock', () => {
  it('reads posts, an empty organisation and the related list from the examples', async () => {
    const { api } = await feedApi();
    const all = await api.list({ list: 'all', limit: 20 });
    expect(all.status).toBe('ok');
    if (all.status === 'ok') {
      expect(all.value.posts.length).toBeGreaterThan(0);
      for (const post of all.value.posts) expect(post.ref).toMatch(/^mobe:\/\/[^/\s]+\/feed\/p\.[a-z2-7]{26}$/);
    }
    const related = await api.related({});
    expect(related.status === 'ok' && related.value.items.length).toBeGreaterThan(0);
  });

  it('reads the empty examples as empty lists', async () => {
    const { api } = await feedApi({ scenario: 'empty' });
    const empty = await api.list({ list: 'all', limit: 20, org: 'group-mobe-context' });
    expect(empty.status === 'ok' && empty.value.posts).toEqual([]);
    const related = await api.related({ org: 'group-mobe-context' });
    expect(related.status === 'ok' && related.value.items).toEqual([]);
  });

  it('answers a not-joined organisation with its code, for the list, the related list and the status', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    expect(await api.list({ list: 'all', limit: 20, org: 'group-other' })).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
    expect(await api.related({ org: 'group-other' })).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
    expect(await api.status('group-other')).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
  });

  it('carries domain codes for a hidden or missing post and an invalid reference', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    expect(await api.get('p.hiddenaaaaaaaaaaaaaaaaaaaa', null)).toEqual({ status: 'error', code: 'FEED_POST_FORBIDDEN' });
    expect(await api.get('p.unknownaaaaaaaaaaaaaaaaaaa', null)).toEqual({ status: 'error', code: 'FEED_POST_NOT_FOUND' });
    expect(await api.resolveRef('https://example.com/post/1')).toEqual({ status: 'error', code: 'FEED_REF_INVALID' });
  });

  it('resolves a reference sending only ref', async () => {
    const { api, calls } = await feedApi();
    const ref = 'mobe://space-mobe-dev/feed/p.releasesharedaaaaaaaaaaaaa';
    const resolved = await api.resolveRef(ref);
    expect(resolved).toEqual({ status: 'ok', value: { postId: 'p.releasesharedaaaaaaaaaaaaa', org: expect.any(String), spaceId: 'space-mobe-dev' } });
    expect(calls.find((call) => call.method === 'feed.ref.resolve')?.params).toEqual({ ref });
  });

  it('settles likes and saves as accepted, and a missing post as refused', async () => {
    const { api } = await feedApi();
    expect(await api.setLiked('p.bobdesignaaaaaaaaaaaaaaaaa', true)).toMatchObject({ status: 'accepted', value: { liked: true } });
    expect(await api.setSaved('p.releasesharedaaaaaaaaaaaaa', true)).toMatchObject({ status: 'accepted', value: { saved: true } });
  });

  it('settles a write the daemon refuses as refused with its code', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    expect(await api.setLiked('p.unknownaaaaaaaaaaaaaaaaaaa', true)).toEqual({ status: 'refused', code: 'FEED_POST_NOT_FOUND' });
    expect(await api.setSaved('p.unknownaaaaaaaaaaaaaaaaaaa', true)).toEqual({ status: 'refused', code: 'FEED_POST_NOT_FOUND' });
  });

  it('refuses a method missing from the catalog before dispatch', async () => {
    const { api, calls } = await feedApi({}, ['feed.list', 'feed.like.set', 'feed.status']);
    expect(await api.list({ list: 'all', limit: 20 })).toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'feed.list' });
    expect(await api.setLiked('p.bobdesignaaaaaaaaaaaaaaaaa', true)).toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'feed.like.set' });
    expect(await api.status(null)).toMatchObject({ status: 'method-refused', code: 'METHOD_NOT_FOUND' });
    expect(calls.filter((call) => call.method.startsWith('feed.'))).toEqual([]);
  });

  it('refuses a method the composition refuses even when the catalog serves it', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success' });
    const access = (method: string) => (method === 'feed.like.set'
      ? { available: false, code: 'GUI_CAPABILITY_UNAVAILABLE' }
      : connection.methodAccess(method));
    const api = createFeedApiFromClient(connection.client, { access: access as typeof connection.methodAccess });
    expect(await api.setLiked('p.bobdesignaaaaaaaaaaaaaaaaa', true))
      .toEqual({ status: 'method-refused', code: 'GUI_CAPABILITY_UNAVAILABLE', source: 'feed.like.set' });
    expect(calls.some((call) => call.method === 'feed.like.set')).toBe(false);
  });

  it('treats a failed read as an error under the error scenario', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    const list = await api.list({ list: 'all', limit: 20 });
    expect(list.status).toBe('error');
  });
});
