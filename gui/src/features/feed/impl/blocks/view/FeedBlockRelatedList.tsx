/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.4, owner decision #33, D01, D02):
 * - Renders the 「与我有关」 event list (replies and mentions) with actor avatar, phrase, excerpt, post summary,
 *   time and unread dot.
 * - Each row observes its own full visibility via `useFullVisibility` to feed the 1200 ms read-dwell tracker; clicking
 *   a row opens the related post only when `onOpenRelated` is supplied.
 */
import { useCallback, useRef } from 'react';
import { Avatar } from '../../../../../components/avatar';
import { relatedPhrase, type FeedActions, type FeedRelatedItemViewModel } from '../feed-blocks-view-model';
import { useFullVisibility } from '../../model/read-dwell';

export interface FeedRelatedListProps {
  readonly items: readonly FeedRelatedItemViewModel[];
  readonly actions: FeedActions;
}

function FeedRelatedRow({
  item,
  onOpen,
  onVisible,
}: {
  readonly item: FeedRelatedItemViewModel;
  readonly onOpen?: (eventId: string) => void;
  readonly onVisible?: (eventId: string, visible: boolean) => void;
}) {
  const rowRef = useRef<HTMLLIElement>(null);
  const handleVisible = useCallback(
    (visible: boolean) => {
      onVisible?.(item.eventId, visible);
    },
    [item.eventId, onVisible],
  );
  useFullVisibility(rowRef, onVisible ? handleVisible : undefined);

  const content = (
    <>
      <Avatar subject={item.actor.avatar} size={36} decorative />
      <span className="feed-related__body">
        <span className="feed-related__head">
          <span className="feed-related__actor">{item.actor.name}</span>
          <span className="feed-related__phrase">{relatedPhrase(item.kind)}</span>
          <span className="feed-related__time">{item.timeLabel}</span>
          {item.unread ? <span className="feed-unread-dot" aria-label="未读动态" /> : null}
        </span>
        <span className="feed-related__excerpt">{item.excerpt}</span>
        <span className="feed-related__post">{item.blockExcerpt}</span>
      </span>
    </>
  );

  return (
    <li ref={rowRef} className="feed-related__item" data-event-id={item.eventId}>
      {onOpen ? (
        <button
          type="button"
          className="ui-list-row feed-related__row"
          onClick={() => onOpen(item.eventId)}
        >
          {content}
        </button>
      ) : (
        <div className="feed-related__row feed-related__row--static">{content}</div>
      )}
    </li>
  );
}

/** List of replies and mentions related to the user. */
export function FeedBlockRelatedList({ items, actions }: FeedRelatedListProps) {
  return (
    <ul className="feed-related">
      {items.map((item) => (
        <FeedRelatedRow
          key={item.eventId}
          item={item}
          onOpen={actions.onOpenRelated}
          onVisible={actions.onRelatedVisible}
        />
      ))}
    </ul>
  );
}
