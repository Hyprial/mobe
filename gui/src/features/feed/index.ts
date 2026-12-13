/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - The feed's public face. The route module `app/routes/feed.tsx` builds the port and renders the page from
 *   here; chat consumes `createFeedBlocksApiFromClient`, `feedRoute` and live-block reference recognisers from here.
 * - Nothing here imports `features/notifications`; the two features only meet in the route module.
 */
export {
  createFeedBlocksApiFromClient as createFeedApiFromClient,
  createFeedBlocksApiFromClient,
  type FeedBlocksApi as FeedApi,
  type FeedBlocksApi,
  type FeedBlocksApiOptions as FeedApiOptions,
  type FeedBlocksApiOptions,
  type FeedPublishAnswer,
  type FeedPublishRequest,
} from './impl/blocks/feed-blocks-api';
export { FEED_COPY, type FeedReadOutcome, type FeedWriteOutcome } from './impl/blocks/feed-blocks-outcomes';
export { feedBlockKey, feedRoute, type FeedList } from './impl/blocks/feed-blocks-filter';
export { findFeedRefs, isFeedRef } from './impl/blocks/feed-blocks-ref';
export { refreshFeedStatus, useFeedEntryBadge } from './impl/blocks/feed-blocks-store';
export type {
  FeedActions,
  FeedCardViewModel,
  FeedRelatedItemViewModel,
  FeedRepliesViewModel,
  FeedViewModel,
} from './impl/blocks/feed-blocks-view-model';
export { FeedBlockView as FeedView } from './impl/blocks/view/FeedBlockView';
export {
  useFeedBlocksController as useFeedController,
  type FeedClipboard,
  type FeedControllerInput,
} from './impl/blocks/use-feed-blocks-controller';
export type { FeedReplyIntent, FeedReplyOutcome, FeedReplyPort } from './impl/blocks/use-feed-blocks-reply';
