import { describe, expect, it, vi } from 'vitest';
import { DomainError, HttpError, TransportError } from '../../../../src/client';
import type { GeneratedClient } from '../../../../src/client/generated';
import { createFeedBlocksApiFromClient } from '../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { connectFeedMock } from '../../../support/feed/feed-contract-mock';

const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const DRAFT_BLOCK = '7a3c5e1f-9b2d-5f4a-8c6e-2d4f6a8b0c1e';
const RELEASE_BLOCK = '5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e';
const diagnostics = (dispatch: 'dispatched' | 'unknown') => ({ dispatch }) as never;

function clientWith(publish: (params: Record<string, unknown>) => Promise<unknown>) {
  return { feed: { blocks: { publish } } } as unknown as Pick<GeneratedClient, 'feed'>;
}

describe('feed.blocks.publish toggle adapter', () => {
  it('publishes a draft block and unpublishes a published block over the Contract Mock without idempotency keys', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success' });
    const api = createFeedBlocksApiFromClient(connection.client, { access: connection.methodAccess });
    const published = await api.setPublished({ conversationId: GROUP_ID, blockId: DRAFT_BLOCK, published: true });
    expect(published).toMatchObject({
      status: 'accepted',
      value: {
        conversationId: GROUP_ID,
        blockId: DRAFT_BLOCK,
        published: true,
        publishedBy: { id: expect.any(String), displayName: expect.any(String) },
        publishedAtMs: expect.any(Number),
      },
    });
    const unpublished = await api.setPublished({ conversationId: GROUP_ID, blockId: RELEASE_BLOCK, published: false });
    expect(unpublished).toMatchObject({
      status: 'accepted',
      value: {
        conversationId: GROUP_ID,
        blockId: RELEASE_BLOCK,
        published: false,
        publishedBy: null,
        publishedAtMs: null,
      },
    });
    const publishCalls = calls.filter((call) => call.method === 'feed.blocks.publish');
    expect(publishCalls).toHaveLength(2);
    for (const call of publishCalls) {
      expect(call.params).not.toHaveProperty('idempotencyKey');
    }
  });

  it('maps domain refusals (CALLER_NOT_AUTHORIZED, BLOCK_NOT_PUBLISHABLE, BLOCK_NOT_FOUND) to refused with code', async () => {
    for (const code of ['CALLER_NOT_AUTHORIZED', 'BLOCK_NOT_PUBLISHABLE', 'BLOCK_NOT_FOUND']) {
      const api = createFeedBlocksApiFromClient(clientWith(async () => {
        throw new DomainError(code, code, null, diagnostics('dispatched'));
      }));
      expect(await api.setPublished({ conversationId: GROUP_ID, blockId: DRAFT_BLOCK, published: true }))
        .toEqual({ status: 'refused', code });
    }
  });

  it('returns unknown on lost transport response without resending', async () => {
    const publish = vi.fn(async () => {
      throw new TransportError('network', 'NETWORK', 'lost', diagnostics('unknown'));
    });
    const api = createFeedBlocksApiFromClient(clientWith(publish));
    expect(await api.setPublished({ conversationId: GROUP_ID, blockId: DRAFT_BLOCK, published: true }))
      .toEqual({ status: 'unknown' });
    expect(publish).toHaveBeenCalledOnce();
  });

  it('keeps an HTTP 503 with unknown dispatch as unknown', async () => {
    const publish = vi.fn(async () => {
      throw new HttpError('DAEMON_DISCONNECTED', 'lost after dispatch', 503, diagnostics('unknown'));
    });
    const api = createFeedBlocksApiFromClient(clientWith(publish));
    expect(await api.setPublished({ conversationId: GROUP_ID, blockId: DRAFT_BLOCK, published: true }))
      .toEqual({ status: 'unknown' });
    expect(publish).toHaveBeenCalledOnce();
  });

  it('refuses before dispatch when feed.blocks.publish is missing from the catalog', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success' }, ['feed.blocks.publish']);
    const api = createFeedBlocksApiFromClient(connection.client, { access: connection.methodAccess });
    expect(await api.setPublished({ conversationId: GROUP_ID, blockId: DRAFT_BLOCK, published: true }))
      .toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'feed.blocks.publish' });
    expect(calls.some((call) => call.method === 'feed.blocks.publish')).toBe(false);
  });
});
