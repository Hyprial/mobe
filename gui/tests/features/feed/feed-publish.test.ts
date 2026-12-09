import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { FEED_PUBLISH_COPY, createFeedApiFromClient } from '../../../src/features/feed/impl/daemon-api/feed-api';
import { connectFeedMock } from '../../support/feed/feed-contract-mock';

const INTENT = { conversationId: 'g.5nwm5tv7i6fkxiryphjufinzvu', recapId: 'r.releasesharedaaaaaaaaaaaaa' };
const diagnostics = (dispatch: 'dispatched' | 'unknown') => ({ dispatch }) as never;

function clientWith(publish: (params: Record<string, unknown>) => Promise<unknown>) {
  return { feed: { publish } } as unknown as Pick<GeneratedClient, 'feed'>;
}

describe('feed.publish adapter', () => {
  it('accepts the shared recap and the already-shared answer with its existing post', async () => {
    const { connection } = await connectFeedMock({ scenario: 'success' });
    const api = createFeedApiFromClient(connection.client, { access: connection.methodAccess });
    const first = await api.publish(INTENT);
    expect(first).toMatchObject({ status: 'accepted', alreadyPublished: false, post: { postId: 'p.releasesharedaaaaaaaaaaaaa' } });
    const again = await api.publish({ ...INTENT, org: 'group-mobe-dev' });
    expect(again).toMatchObject({ status: 'accepted', alreadyPublished: true });
  });

  it('maps RECAP_SUPERSEDED and ORG_SPACE_NOT_JOINED to refusals with their copy', async () => {
    for (const code of ['RECAP_SUPERSEDED', 'ORG_SPACE_NOT_JOINED']) {
      const api = createFeedApiFromClient(clientWith(async () => { throw new DomainError(code, code, null, diagnostics('dispatched')); }));
      expect(await api.publish(INTENT)).toEqual({ status: 'refused', code, notice: FEED_PUBLISH_COPY.refusals[code] });
    }
    expect(FEED_PUBLISH_COPY.refusals.RECAP_SUPERSEDED).toBe('这张小结已更新，请使用最新成果。');
    expect(FEED_PUBLISH_COPY.refusals.ORG_SPACE_NOT_JOINED).toBe('这个组织的动态空间尚未就绪，暂时无法分享。');
  });

  it('after an unknown result resends the same key only on confirm, and accepts a replay', async () => {
    const keys: unknown[] = [];
    const publish = vi.fn(async (params: Record<string, unknown>) => {
      keys.push(params.idempotencyKey);
      if (keys.length === 1) throw new TransportError('network', 'NETWORK', 'lost', diagnostics('unknown'));
      return { alreadyPublished: false, replayed: true, operationId: params.idempotencyKey, post: { postId: 'p.x' } };
    });
    const api = createFeedApiFromClient(clientWith(publish));
    const outcome = await api.publish(INTENT);
    expect(outcome.status).toBe('unknown');
    expect(publish).toHaveBeenCalledOnce();
    if (outcome.status !== 'unknown') return;
    const confirmed = await outcome.confirm();
    expect(confirmed).toMatchObject({ status: 'accepted', replayed: true });
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(keys[1]).toBe(keys[0]);
    const next = await api.publish(INTENT);
    expect(next.status).toBe('accepted');
    expect(keys[2]).not.toBe(keys[0]);
  });

  it('calls an answer without the echoed key unknown', async () => {
    const api = createFeedApiFromClient(clientWith(async () => ({ operationId: 'other', post: { postId: 'p.x' } })));
    expect((await api.publish(INTENT)).status).toBe('unknown');
  });
});
