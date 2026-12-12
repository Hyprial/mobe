/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.10, §2.2, §2.3, layer D):
 * - Pure search popover view framed by `PopoverFrame`. Renders only `{ model, actions }`.
 * - Placeholder is 「搜索对话」 (C10). Focus lands on the input on mount (F v2 §8.2).
 * - Pasting a whole `mobe://` reference cancels the paste and invokes `actions.onOpenReference` directly.
 * - ArrowUp / ArrowDown move the active row; Enter opens it; each result row uses the shared `ListRow` primitive
 *   with bolded match segments.
 */
import { useEffect, useRef, useState, type ClipboardEvent, type KeyboardEvent } from 'react';
import { Avatar } from '../../../components/avatar';
import { EmptyState, ErrorState, Icon, ListRow, LoadingState } from '../../../components/primitives';
import { PopoverFrame } from '../../../components/shell';
import {
  wholeMobeReference,
  type SearchActions,
  type SearchHighlightSegment,
  type SearchViewModel,
} from './search-view-model';
import './search.css';

export interface SearchViewProps {
  readonly model: SearchViewModel;
  readonly actions: SearchActions;
}

function renderSegments(segments: readonly SearchHighlightSegment[]) {
  return segments.map((segment, index) => (
    segment.match
      ? <strong key={index} className="chat-search__match">{segment.text}</strong>
      : <span key={index}>{segment.text}</span>
  ));
}

export function SearchView({ model, actions }: SearchViewProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const destinations = actions.destinations ?? [];
  const count = model.results.length + destinations.length;

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    setActiveIndex(0);
  }, [model.query, count]);

  function handlePaste(event: ClipboardEvent<HTMLInputElement>): void {
    const pasted = event.clipboardData?.getData('text') ?? '';
    const ref = wholeMobeReference(pasted);
    if (!ref) return;
    event.preventDefault();
    actions.onOpenReference(ref);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>): void {
    if (event.nativeEvent.isComposing || count === 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActiveIndex((current) => (current + 1) % count);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveIndex((current) => (current - 1 + count) % count);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const target = model.results[activeIndex];
      if (target) actions.onOpen(target.conversationId);
      else destinations[activeIndex - model.results.length]?.open();
    }
  }

  return (
    <PopoverFrame label="搜索对话">
      <div className="chat-search" data-chat-search={model.status}>
        <div className="chat-search__bar">
          <Icon name="magnifying-glass" size="sm" className="chat-search__icon" />
          <input
            ref={inputRef}
            type="search"
            className="chat-search__input"
            value={model.query}
            placeholder="搜索对话"
            aria-label="搜索对话"
            onChange={(event) => actions.onQuery(event.target.value)}
            onPaste={handlePaste}
            onKeyDown={handleKeyDown}
          />
          <kbd className="chat-search__kbd" aria-hidden="true">⌘K</kbd>
        </div>
        <div className="chat-search__body">
          {model.status === 'loading' ? (
            <LoadingState title="正在读取对话" />
          ) : model.status === 'error' || model.status === 'unconfirmed' ? (
            <ErrorState
              title={model.status === 'unconfirmed' ? '对话列表尚未确认' : '对话列表读取失败'}
              message={model.error ?? '对话目录暂时读不到。'}
              retryable={actions.onRetry !== undefined}
              onRetry={actions.onRetry}
            />
          ) : model.status === 'empty' || model.status === 'unavailable' ? (
            destinations.length ? null : <EmptyState title="没有匹配的对话" />
          ) : (
            <>
              <p className="chat-search__group">对话</p>
              <ul className="chat-search__list">
                {model.results.map((item, index) => (
                  <li key={item.conversationId} data-search-conversation-id={item.conversationId}>
                    <ListRow
                      title={renderSegments(item.titleSegments)}
                      subtitle={item.previewSegments ? renderSegments(item.previewSegments) : undefined}
                      leading={<Avatar subject={item.avatar} size={32} decorative />}
                      selected={index === activeIndex}
                      onClick={() => actions.onOpen(item.conversationId)}
                    />
                  </li>
                ))}
              </ul>
            </>
          )}
          {destinations.length > 0 && <>
            <p className="chat-search__group">前往</p>
            <ul className="chat-search__list">
              {destinations.map(({ title, open }, index) => (
                <li key={title}>
                  <ListRow title={title} selected={activeIndex === model.results.length + index} onClick={open} />
                </li>
              ))}
            </ul>
          </>}
        </div>
      </div>
    </PopoverFrame>
  );
}
