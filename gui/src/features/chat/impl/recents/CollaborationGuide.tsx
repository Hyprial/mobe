/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Shared responsive collaboration guide component for desktop sidebar and 390x844 phone home.
 * - Reuses existing `Card`, `Button` and `IconButton` primitives and `--ui-*` tokens only.
 * - Supports #522 B06 interactions: mouse wheel, pagination dots, pointer/touch swipe left/right,
 *   keyboard arrows, no accidental CTA firing after swipe, single-card mode with no dead dots,
 *   and close/reopen persistence via history.replaceState without URL change or browser storage.
 */
import { useCallback, useEffect, useState } from 'react';
import { Button, Card, cx, IconButton } from '../../../../components/primitives';
import {
  readGuideDismissed,
  stepGuideIndex,
  writeGuideDismissed,
  type CollaborationGuideCard,
  type CollaborationGuideCardId,
} from './guide/guide-model';
import { useGuideGestures } from './guide/use-guide-gestures';
import {
  useCollaborationGuide,
  type ConnectedCollaborationGuideInput,
} from './guide/use-collaboration-guide';
import './guide/collaboration-guide.css';

export interface CollaborationGuideProps {
  readonly cards: readonly CollaborationGuideCard[];
  readonly onAction: (card: CollaborationGuideCard) => void;
  readonly storageScope?: string | null;
}

export function CollaborationGuide({
  cards,
  onAction,
  storageScope = null,
}: CollaborationGuideProps) {
  const [dismissed, setDismissed] = useState<boolean>(() => readGuideDismissed(storageScope));
  const [activeId, setActiveId] = useState<CollaborationGuideCardId | null>(null);

  useEffect(() => {
    setDismissed(readGuideDismissed(storageScope));
  }, [storageScope]);

  const foundIndex = activeId ? cards.findIndex((card) => card.id === activeId) : -1;
  const activeIndex = foundIndex >= 0 ? foundIndex : 0;
  const activeCard = cards[activeIndex];
  const hasMultiple = cards.length > 1;

  const selectCardAt = useCallback((index: number) => {
    const next = cards[index];
    if (next) setActiveId(next.id);
  }, [cards]);

  const handleStep = useCallback((delta: -1 | 1) => {
    const nextIndex = stepGuideIndex(activeIndex, delta, cards.length);
    const next = cards[nextIndex];
    if (next) setActiveId(next.id);
  }, [activeIndex, cards]);

  const gestures = useGuideGestures({
    enabled: hasMultiple,
    onStep: handleStep,
  });

  const handleDismiss = useCallback(() => {
    setDismissed(true);
    writeGuideDismissed(true, storageScope);
  }, [storageScope]);

  const handleReopen = useCallback(() => {
    setDismissed(false);
    writeGuideDismissed(false, storageScope);
  }, [storageScope]);

  if (!activeCard) return null;

  if (dismissed) {
    return (
      <div className="collab-guide collab-guide--dismissed" data-collaboration-guide="dismissed">
        <Button
          variant="ghost"
          size="compact"
          className="collab-guide__reopen"
          onClick={handleReopen}
        >
          显示使用提示
        </Button>
      </div>
    );
  }

  return (
    <Card
      as="section"
      padding="sm"
      className={cx('collab-guide', hasMultiple && 'collab-guide--swipeable')}
      aria-label="协作引导"
      aria-roledescription={hasMultiple ? '轮播' : undefined}
      data-collaboration-guide="open"
      data-card-id={activeCard.id}
      onWheel={gestures.onWheel}
      onPointerDown={gestures.onPointerDown}
      onPointerMove={gestures.onPointerMove}
      onPointerUp={gestures.onPointerUp}
      onPointerCancel={gestures.onPointerCancel}
      onTouchStart={gestures.onTouchStart}
      onTouchMove={gestures.onTouchMove}
      onTouchEnd={gestures.onTouchEnd}
      onTouchCancel={gestures.onTouchCancel}
      onClickCapture={gestures.onClickCapture}
      onKeyDown={gestures.onKeyDown}
    >
      <div className="collab-guide__header">
        <p className="collab-guide__body">{activeCard.body}</p>
        <IconButton
          icon="x"
          label="关闭引导"
          className="collab-guide__close"
          onClick={handleDismiss}
        />
      </div>
      <div className="collab-guide__footer">
        <Button
          variant="secondary"
          size="sm"
          className="collab-guide__action"
          onClick={() => {
            if (gestures.consumeSuppressedClick()) return;
            onAction(activeCard);
          }}
        >
          {activeCard.actionLabel}
        </Button>
        {hasMultiple ? (
          <div className="collab-guide__dots" role="group" aria-label="提示分页">
            {cards.map((card, index) => {
              const active = index === activeIndex;
              return (
                <Button variant="ghost" size="compact"
                  key={card.id}
                  type="button"
                  className={cx('collab-guide__dot', 'first-guide-dot', active && 'is-active')}
                  aria-label={`第 ${index + 1} 条提示，共 ${cards.length} 条`}
                  aria-pressed={active}
                  data-active={active ? 'true' : 'false'}
                  onClick={() => selectCardAt(index)}
                ><span className="ui-visually-hidden">{card.actionLabel}</span></Button>
              );
            })}
          </div>
        ) : null}
      </div>
    </Card>
  );
}

export function ConnectedCollaborationGuide(props: ConnectedCollaborationGuideInput) {
  const { cards, storageScope, onAction } = useCollaborationGuide(props);
  return <CollaborationGuide cards={cards} storageScope={storageScope} onAction={onAction} />;
}
