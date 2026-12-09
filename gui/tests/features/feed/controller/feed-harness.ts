/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - The controller tests drive `useFeedController` over the product's feed adapter connected to the in-browser
 *   Contract Mock; answers come from the contract's examples only. Where the contract has no example for an
 *   answer (an unknown write, a group a user left), a test wraps one adapter method and states which.
 * - The shell's effects are recorded, not performed: navigation, toasts and unavailable notices.
 * - Every model the hook renders is kept in `renders`, so a test can check a frame that a later effect replaced.
 * - `holdBack` holds a wrapped adapter method until the test opens it, so a test can change the list, the
 *   organisation or the route while a request is out and then let the old answer arrive.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, vi } from 'vitest';
import { createGroupPostApiFromClient } from '../../../../src/features/chat-channels';
import { createFeedApiFromClient, type FeedApi } from '../../../../src/features/feed/impl/daemon-api/feed-api';
import type { FeedViewModel } from '../../../../src/features/feed/impl/model/feed-view-model';
import { useFeedController, type FeedControllerInput } from '../../../../src/features/feed/impl/use-feed-controller';
import type { Selection } from '../../../../contract-mock/index.ts';
import { connectFeedMock } from '../../../support/feed/feed-contract-mock';

export const RELEASE = 'p.releasesharedaaaaaaaaaaaaa';
export const DESIGN = 'p.bobdesignaaaaaaaaaaaaaaaaa';
export const DESIGN_NEXT = 'p.bobdesignnextaaaaaaaaaaaaa';
export const RELEASE_REF = 'mobe://space-mobe-dev/feed/p.releasesharedaaaaaaaaaaaaa';

export interface FeedSetup {
  readonly selection?: Selection;
  readonly without?: readonly string[];
  readonly wrap?: (api: FeedApi) => FeedApi;
  readonly withReply?: boolean;
}

export async function connectFeed(setup: FeedSetup = {}) {
  const { connection, calls } = await connectFeedMock(setup.selection ?? { scenario: 'success' }, setup.without ?? []);
  const base = createFeedApiFromClient(connection.client, { access: connection.methodAccess });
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
    const output = useFeedController(input);
    renders.push(output.model);
    return output;
  }, { initialProps: initial });
  const rerender = (change: HarnessProps) => hook.rerender({ ...initial, ...change });
  const settled = () => waitFor(() => expect(hook.result.current.model.status).not.toBe('loading'));
  return { hook, rerender, calls, effects, feed, settled, renders, current: () => hook.result.current };
}
