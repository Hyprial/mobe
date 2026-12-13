/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §2):
 * - The feed's public face. The route module `app/routes/feed.tsx` builds the port and renders the page from
 *   here; P1 takes the publish adapter, `feedRoute` and the reference recognisers from here.
 * - Nothing here imports `features/notifications`; the two features only meet in the route module.
 */
export {
  FEED_PUBLISH_COPY,
  createFeedApiFromClient,
  type FeedApi,
  type FeedApiOptions,
  type FeedPublishIntent,
  type FeedPublishOutcome,
} from './impl/daemon-api/feed-api';
export { FEED_COPY, type FeedReadOutcome, type FeedWriteOutcome } from './impl/daemon-api/feed-outcomes';
export { feedRoute, type FeedList } from './impl/model/feed-filter';
export { findFeedRefs, isFeedRef } from './impl/model/feed-ref';
export { refreshFeedStatus, useFeedEntryBadge } from './impl/model/feed-store';
export type {
  FeedActions,
  FeedCardViewModel,
  FeedRelatedItemViewModel,
  FeedRepliesViewModel,
  FeedViewModel,
} from './impl/model/feed-view-model';
export { FeedView } from './impl/view/FeedView';
export {
  useFeedController,
  type FeedClipboard,
  type FeedControllerInput,
} from './impl/use-feed-controller';
export type { FeedReplyIntent, FeedReplyOutcome, FeedReplyPort } from './impl/use-feed-reply';
export {
  createFeedBlocksApiFromClient,
  type FeedBlocksApi,
  type FeedBlocksApiOptions,
  type FeedPublishAnswer,
  type FeedPublishRequest,
} from './impl/blocks/feed-blocks-api';
export { feedBlockKey } from './impl/blocks/feed-blocks-filter';
