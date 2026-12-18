/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3, §1.4, §1.6, §2):
 * - Pure view taking `{ model, actions }` only; never imports ports, stores, client or `app/shell/*`.
 * - Uses `ShellPage` without `onBack` so the shell owns the back target and label at every width. When a subtitle is
 *   present it sits directly under the heading inside the title node.
 * - The filter menu owns only its local open/close state (button with `aria-expanded` + `Menu`), closing on select,
 *   outside click and Escape. Its trigger reads 「筛选」 with a trailing chevron as in prototype 06. Controls whose action callback is `undefined` are omitted completely.
 * - Focusing a card scrolls it into view at most once per `focusPostId` after the card appears in the DOM.
 */
import { useEffect, useId, useRef, useState } from 'react';
import {
  Button,
  EmptyState,
  ErrorState,
  Icon,
  LoadingState,
  Menu,
  type MenuItem,
} from '../../../../../components/primitives';
import { ShellPage } from '../../../../../components/shell';
import { FEED_COPY } from '../feed-blocks-outcomes';
import { FEED_LIST_LABELS, type FeedList } from '../feed-blocks-filter';
import type { FeedActions, FeedViewModel } from '../feed-blocks-view-model';
import { FeedBlockCard } from './FeedBlockCard';
import { FeedBlockRelatedList } from './FeedBlockRelatedList';
import { FeedShareDialog } from '../../view/FeedShareDialog';
import '../../feed.css';

const FEED_LISTS: readonly FeedList[] = ['all', 'liked', 'saved', 'related'];

export interface FeedBlockViewProps {
  readonly model: FeedViewModel;
  readonly actions: FeedActions;
}

/** Main feed page view: header with filter menu, status states, post or related list and share dialog. */
export function FeedBlockView({ model, actions }: FeedBlockViewProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const filterRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const scrolledFocusRef = useRef<string | null>(null);
  const menuId = useId();

  useEffect(() => {
    if (!menuOpen) return undefined;
    const handlePointerDown = (event: MouseEvent) => {
      if (filterRef.current && !filterRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setMenuOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!model.focusBlockKey) {
      scrolledFocusRef.current = null;
      return;
    }
    if (scrolledFocusRef.current === model.focusBlockKey) return;
    if (model.status !== 'ready' || model.header.list === 'related') return;
    const root = pageRef.current;
    if (!root) return;
    const nodes = root.querySelectorAll<HTMLElement>('[data-block-key]');
    const target = Array.from(nodes).find((node) => node.dataset.blockKey === model.focusBlockKey);
    if (!target) return;
    scrolledFocusRef.current = model.focusBlockKey;
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'center' });
    }
  }, [model.focusBlockKey, model.status, model.header.list, model.cards]);

  const menuItems: readonly MenuItem[] = FEED_LISTS.map((list) => ({
    id: list,
    label: FEED_LIST_LABELS[list],
    icon: model.header.list === list ? 'check' : undefined,
    onSelect: () => {
      setMenuOpen(false);
      actions.onSelectList?.(list);
    },
  }));

  const hasClearFilter = model.header.filtered && Boolean(actions.onClearFilter);
  const hasFilterMenu = Boolean(actions.onSelectList);

  const headerActions = hasClearFilter || hasFilterMenu ? (
    <div className="feed-header__actions">
      {hasClearFilter ? (
        <Button variant="ghost" size="sm" onClick={actions.onClearFilter}>
          退出筛选
        </Button>
      ) : null}
      {hasFilterMenu ? (
        <div ref={filterRef} className="feed-filter">
          <Button
            ref={triggerRef}
            variant="secondary"
            size="sm"
            className="feed-filter__trigger"
            aria-expanded={menuOpen}
            aria-haspopup="menu"
            aria-controls={menuOpen ? menuId : undefined}
            onClick={() => setMenuOpen((open) => !open)}
          >
            筛选
            <Icon name="caret-down" size="sm" />
          </Button>
          {menuOpen ? (
            <div id={menuId} className="feed-filter__popover">
              <Menu label="筛选" items={menuItems} autoFocus />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  ) : undefined;

  const titleNode = model.header.subtitle !== null ? (
    <div className="feed-header__heading">
      <h1 className="feed-header__title">{model.header.title}</h1>
      <p className="feed-header__subtitle">{model.header.subtitle}</p>
    </div>
  ) : model.header.title;

  return (
    <ShellPage title={titleNode} actions={headerActions}>
      <div ref={pageRef} className="feed-page" data-page="feed">
        {model.status === 'loading' ? <LoadingState /> : null}
        {model.status === 'error' ? (
          <ErrorState
            message={model.errorText ?? FEED_COPY.loadFailed}
            retryable={Boolean(actions.onRetry)}
            retryLabel={FEED_COPY.retry}
            onRetry={actions.onRetry}
          />
        ) : null}
        {model.status === 'unavailable' ? (
          <div className="feed-notice" role="status">
            {model.errorText ? <p className="feed-notice__text">{model.errorText}</p> : actions.onRetry ? (
              <div className="feed-intro">
                <Icon name="sparkle" size="lg" />
                <h2>从对话到动态</h2>
                <p>把群聊小结分享到这里，按标签查找进展，或回到原群继续讨论。</p>
                <Button onClick={actions.onRetry}>查看动态</Button>
              </div>
            ) : null}
          </div>
        ) : null}
        {model.recovery && model.recovery !== 'complete' ? (
          <div className="feed-notice" role="status">
            <p className="feed-notice__text">{model.recovery === 'syncing' ? '正在同步动态…'
              : model.recovery === 'partial' ? '部分动态尚未同步'
              : '当前仅显示本机动态。要找回其他设备上的动态，请先完成本人设备配对。'}</p>
            {model.recovery !== 'syncing' && actions.onRetry ? (
              <Button variant="secondary" size="sm" onClick={actions.onRetry}>{FEED_COPY.retry}</Button>
            ) : null}
          </div>
        ) : null}
        {model.status === 'empty' && model.recovery === 'complete' && !model.header.filtered ? (
          <EmptyState title="暂无动态" />
        ) : null}
        {model.status === 'empty' && (!model.recovery || (model.recovery === 'complete' && model.header.filtered)) ? (
          model.header.filtered ? (
            <EmptyState
              title={FEED_COPY.emptyFiltered}
              action={actions.onClearFilter ? { label: FEED_COPY.showAll, onClick: actions.onClearFilter } : undefined}
            />
          ) : (
            <EmptyState title={FEED_COPY.empty} description={model.header.list === 'all' ? FEED_COPY.visibility : undefined} />
          )
        ) : null}
        {model.status === 'ready' ? (
          <>
            {model.header.list === 'related' ? (
              <FeedBlockRelatedList items={model.related} actions={actions} />
            ) : (
              <div className="feed-list">
                {model.cards.map((card) => (
                  <FeedBlockCard
                    key={card.blockKey}
                    card={card}
                    copied={model.copiedBlockKey === card.blockKey}
                    actions={actions}
                  />
                ))}
              </div>
            )}
            {model.hasMore && actions.onLoadMore ? (
              <div className="feed-more">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={model.loadingMore}
                  loading={model.loadingMore}
                  onClick={actions.onLoadMore}
                >
                  {FEED_COPY.loadMore}
                </Button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
      {model.shareDialog ? (
        <FeedShareDialog
          link={model.shareDialog.link}
          onCopy={actions.onCopyShareLink}
          onClose={actions.onCloseShare}
        />
      ) : null}
    </ShellPage>
  );
}
