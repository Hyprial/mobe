import { describe, expect, it } from 'vitest';
import { DomainError } from '../../../../src/client';
import { createFeedBlocksApiFromClient } from '../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { connectFeedMock } from '../../../support/feed/feed-contract-mock';

const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const DIRECT_ID = 'c.conversationoneaaaaaaaaaaa';
const RELEASE_BLOCK = '5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e';
const DIRECT_BLOCK = 'recap-direct-design-01';
const RELEASE_REF = `mobe://feed/${GROUP_ID}/${RELEASE_BLOCK}`;

async function feedApi(selection = {}, without: readonly string[] = []) {
  const { connection, calls } = await connectFeedMock({ scenario: 'success', ...selection }, without);
  return { api: createFeedBlocksApiFromClient(connection.client, { access: connection.methodAccess }), calls };
}

describe('feed adapter over the Contract Mock', () => {
  it('reads live-block items and the related list from the examples', async () => {
    const { api } = await feedApi();
    const all = await api.list({ list: 'all', limit: 20 });
    expect(all.status).toBe('ok');
    if (all.status === 'ok') {
      expect(all.value.items.length).toBeGreaterThan(0);
      for (const item of all.value.items) {
        expect(item.ref).toMatch(/^mobe:\/\/feed\/[cg]\.[a-z2-7]{26}\/[^\s/]+$/);
        expect(item).not.toHaveProperty('postId');
      }
    }
    const related = await api.related({});
    expect(related.status === 'ok' && related.value.items.length).toBeGreaterThan(0);
  });

  it('reads the empty examples as empty lists', async () => {
    const { api } = await feedApi({ scenario: 'empty' });
    const empty = await api.list({ list: 'all', limit: 20, org: 'group-mobe-context' });
    expect(empty.status === 'ok' && empty.value.items).toEqual([]);
    const related = await api.related({ org: 'group-mobe-context' });
    expect(related.status === 'ok' && related.value.items).toEqual([]);
  });

  it('answers a not-joined organisation with ORG_SPACE_NOT_JOINED for list, related and status', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    expect(await api.list({ list: 'all', limit: 20, org: 'group-other' })).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
    expect(await api.related({ org: 'group-other' })).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
    expect(await api.status('group-other')).toEqual({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' });
  });

  it('resolves a live-block reference sending only ref', async () => {
    const { api, calls } = await feedApi();
    const resolved = await api.resolveRef(RELEASE_REF);
    expect(resolved).toEqual({
      status: 'ok',
      value: { conversationId: GROUP_ID, blockId: RELEASE_BLOCK, org: expect.any(String) },
    });
    expect(calls.find((call) => call.method === 'feed.blocks.ref.resolve')?.params).toEqual({ ref: RELEASE_REF });
  });

  it('carries domain codes for missing/inaccessible blocks and invalid references', async () => {
    const { api } = await feedApi({ scenario: 'error' });
    const missing = await api.get({ conversationId: GROUP_ID, blockId: 'missing-block' }, null);
    expect(missing.status).toBe('error');
    expect(await api.resolveRef('https://example.com/post/1')).toEqual({ status: 'error', code: 'FEED_REF_INVALID' });
  });

  it('settles likes, saves and unified feed.blocks.read by (conversationId, blockId)', async () => {
    const { api, calls } = await feedApi();
    expect(await api.setLiked({ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }, true))
      .toMatchObject({ status: 'accepted', value: { conversationId: DIRECT_ID, blockId: DIRECT_BLOCK, liked: true } });
    expect(await api.setSaved({ conversationId: GROUP_ID, blockId: RELEASE_BLOCK }, true))
      .toMatchObject({ status: 'accepted', value: { conversationId: GROUP_ID, blockId: RELEASE_BLOCK, saved: true } });
    const read = await api.markRead([{ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }]);
    expect(read.status).toBe('accepted');
    expect(calls.find((call) => call.method === 'feed.blocks.read')?.params).toEqual({
      items: [{ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }],
    });
  });

  it('maps an answered unknown outcome to unknown for every feed write', async () => {
    const fail = async () => {
      throw new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', { commitState: 'unknown' }, { dispatch: 'dispatched' } as never);
    };
    const api = createFeedBlocksApiFromClient({
      feed: { blocks: {
        like: { set: fail },
        save: { set: fail },
        read: fail,
        publish: fail,
      } },
    } as never);
    expect(await api.setLiked({ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }, true)).toEqual({ status: 'unknown' });
    expect(await api.setSaved({ conversationId: GROUP_ID, blockId: RELEASE_BLOCK }, true)).toEqual({ status: 'unknown' });
    expect(await api.markRead([{ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }])).toEqual({ status: 'unknown' });
    expect(await api.setPublished({ conversationId: GROUP_ID, blockId: RELEASE_BLOCK, published: false })).toEqual({ status: 'unknown' });
  });

  it('refuses a method missing from the catalog before dispatch', async () => {
    const { api, calls } = await feedApi({}, ['feed.blocks.list', 'feed.blocks.like.set', 'feed.blocks.status']);
    expect(await api.list({ list: 'all', limit: 20 })).toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'feed.blocks.list' });
    expect(await api.setLiked({ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }, true))
      .toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'feed.blocks.like.set' });
    expect(await api.status(null)).toMatchObject({ status: 'method-refused', code: 'METHOD_NOT_FOUND' });
    expect(calls.filter((call) => call.method.startsWith('feed.'))).toEqual([]);
  });

  it('refuses a method the composition refuses even when the catalog serves it', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success' });
    const access = (method: string) => (method === 'feed.blocks.like.set'
      ? { available: false, code: 'GUI_CAPABILITY_UNAVAILABLE' }
      : connection.methodAccess(method));
    const api = createFeedBlocksApiFromClient(connection.client, { access: access as typeof connection.methodAccess });
    expect(await api.setLiked({ conversationId: DIRECT_ID, blockId: DIRECT_BLOCK }, true))
      .toEqual({ status: 'method-refused', code: 'GUI_CAPABILITY_UNAVAILABLE', source: 'feed.blocks.like.set' });
    expect(calls.some((call) => call.method === 'feed.blocks.like.set')).toBe(false);
  });
});
