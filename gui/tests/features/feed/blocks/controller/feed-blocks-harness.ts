/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - The controller tests drive `useFeedBlocksController` over the product's feed adapter connected to the in-browser
 *   Contract Mock; answers come from the contract's live-block examples only.
 * - Where the contract has no example for an answer (an unknown write, a group a user left), a test wraps one
 *   adapter method and states which.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, vi } from 'vitest';
import { createGroupPostApiFromClient } from '../../../../../src/features/chat-channels';
import { createFeedBlocksApiFromClient, type FeedBlocksApi } from '../../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { feedBlockKey } from '../../../../../src/features/feed/impl/blocks/feed-blocks-filter';
import type { FeedViewModel } from '../../../../../src/features/feed/impl/blocks/feed-blocks-view-model';
import { useFeedBlocksController, type FeedControllerInput } from '../../../../../src/features/feed/impl/blocks/use-feed-blocks-controller';
import type { FeedBlockRef } from '../../../../../src/state/routes';
import type { Selection } from '../../../../../contract-mock/index.ts';
import { connectFeedMock } from '../../../../support/feed/feed-contract-mock';

export const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
export const DIRECT_ID = 'c.conversationoneaaaaaaaaaaa';
export const RELEASE_BLOCK: FeedBlockRef = { conversationId: GROUP_ID, blockId: '5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e' };
export const DIRECT_BLOCK: FeedBlockRef = { conversationId: DIRECT_ID, blockId: 'recap-direct-design-01' };
export const RELEASE_KEY = feedBlockKey(RELEASE_BLOCK);
export const DIRECT_KEY = feedBlockKey(DIRECT_BLOCK);
export const RELEASE_REF = `mobe://feed/${GROUP_ID}/${RELEASE_BLOCK.blockId}`;
export const DIRECT_REF = `mobe://feed/${DIRECT_ID}/${DIRECT_BLOCK.blockId}`;

export interface FeedSetup {
  readonly selection?: Selection;
  readonly without?: readonly string[];
  readonly wrap?: (api: FeedBlocksApi) => FeedBlocksApi;
  readonly withReply?: boolean;
  readonly reactStrictMode?: boolean;
}

export async function connectFeed(setup: FeedSetup = {}) {
  const { connection, calls } = await connectFeedMock(setup.selection ?? { scenario: 'success' }, setup.without ?? []);
  const base = createFeedBlocksApiFromClient(connection.client, { access: connection.methodAccess });
  const feed = setup.wrap ? setup.wrap(base) : base;
  const reply = setup.withReply ? createGroupPostApiFromClient(connection.client, { access: connection.methodAccess }) : undefined;
  return { feed, reply, calls };
}

export function shellEffects() {
  return {
    navigate: vi.fn(),
    toast: vi.fn(),
    notifyUnavailable: vi.fn(),
  };
}

/** A gate a wrapped adapter method waits on; `open` lets it through and lets the answer's effects run. */
export function holdBack() {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const open = async () => {
    await act(async () => {
      release();
      await gate;
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
  };
  return { gate, open };
}

export type HarnessProps = Partial<FeedControllerInput>;

export async function renderFeed(setup: FeedSetup = {}, props: HarnessProps = {}) {
  const { feed, reply, calls } = await connectFeed(setup);
  const effects = shellEffects();
  const initial: FeedControllerInput = {
    feed,
    reply,
    route: {},
    viewedOrg: null,
    popoverOpen: false,
    clipboard: null,
    ...effects,
    ...props,
  };
  const renders: FeedViewModel[] = [];
  const hook = renderHook((input: FeedControllerInput) => {
    const output = useFeedBlocksController(input);
    renders.push(output.model);
    return output;
  }, { initialProps: initial, reactStrictMode: setup.reactStrictMode });
  const rerender = (change: HarnessProps) => hook.rerender({ ...initial, ...change });
  const settled = () => waitFor(() => expect(hook.result.current.model.status).not.toBe('loading'));
  return { hook, rerender, calls, effects, feed, settled, renders, current: () => hook.result.current };
}
