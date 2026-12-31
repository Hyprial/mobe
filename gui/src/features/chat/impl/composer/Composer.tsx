/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.4, §1.7, §1.8, layers A–B):
 * - The floating input: a text area named 发消息 with the subject's placeholder, and a send button that appears
 *   once there is text. Enter sends, Shift+Enter breaks the line, and nothing is sent while an input method is
 *   composing.
 * - The draft is the controller's; the composer only reports changes. A send in flight disables sending, so one
 *   intent is one request. (layer G) While the model is `blocked` the send button carries `disabled`, and
 *   Enter does not send either.
 * - Voice and attachment controls report missing capabilities without opening pickers or capturing media.
 * - (layer B) With mention candidates (a group the reader can post to) an `@` where a word starts opens the
 *   提及成员 list; while it is open ↑↓ move, Enter chooses instead of sending and Esc closes it until the next `@`.
 *   Each opening asks for the members once (the controller reads them only the first time). Choosing reports the
 *   new draft and the member.
 * - (layer B) A quoted message shows above the input as 回复 <名> with its excerpt and 取消引用; quoting moves focus
 *   to the input.
 */
import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { Button, IconButton, TruncatedText } from '../../../../components/primitives';
import type { ChatActions, ChatComposerModel, ComposerSendOptions } from '../chat-view-model';
import { parseRecapTags } from '../message/recap-model';
import { MentionPopover } from './MentionPopover';
import { filterMentionCandidates, insertMention, mentionQuery, type MentionCandidate } from './mention-model';

export interface ComposerProps {
  readonly model: ChatComposerModel;
  readonly onDraftChange: ChatActions['onDraftChange'];
  readonly onOpenPublication?: ChatActions['onOpenPublication'];
  readonly onRecapDraftChange?: ChatActions['onRecapDraftChange'];
  readonly continueLabel?: string;
  readonly onSend?: (draft: string, options?: ComposerSendOptions) => void;
  readonly onMentionsNeeded?: () => void;
  readonly onMention?: (memberId: string, start: number) => void;
  readonly onCancelQuote?: () => void;
  readonly inputRef?: RefObject<HTMLTextAreaElement | null>;
  readonly formRef?: RefObject<HTMLFormElement | null>;
}

export function Composer({ model, onDraftChange, onOpenPublication, onRecapDraftChange, onSend, continueLabel, onMentionsNeeded, onMention, onCancelQuote, inputRef, formRef }: ComposerProps) {
  const unavailable = useNotifyUnavailable();
  const composing = useRef(false);
  const localInput = useRef<HTMLTextAreaElement>(null);
  const input = inputRef ?? localInput;
  const selection = useRef<readonly [number, number] | undefined>(undefined);
  const pendingCaret = useRef<number | null>(null);
  const listId = useId();
  const [caret, setCaret] = useState(model.draft.length);
  const [dismissed, setDismissed] = useState<number | null>(null);
  const [active, setActive] = useState(0);
  const recapMode = model.recapDraft?.enabled ?? false;
  const recapTags = model.recapDraft?.tags ?? '';
  const canSend = onSend !== undefined && !model.blocked && model.draft.trim().length > 0;

  const candidates = model.mentionCandidates;
  const query = candidates && onMention ? mentionQuery(model.draft, caret) : null;
  const open = query !== null && query.start !== dismissed;
  const items = open && candidates ? filterMentionCandidates(candidates.items, query.query) : [];
  const activeIndex = items.length === 0 ? -1 : Math.min(active, items.length - 1);
  const optionId = (index: number) => `${listId}-option-${index}`;

  useLayoutEffect(() => {
    const node = input.current;
    if (!node) return;
    const capture = (event: Event) => {
      const history = event instanceof InputEvent && (event.inputType === 'historyUndo' || event.inputType === 'historyRedo');
      selection.current = history ? undefined : [node.selectionStart, node.selectionEnd];
    };
    node.addEventListener('beforeinput', capture);
    return () => {
      node.removeEventListener('beforeinput', capture);
      selection.current = undefined;
    };
  }, [input, model.draft]);

  const needMembers = useRef(onMentionsNeeded);
  needMembers.current = onMentionsNeeded;
  useEffect(() => {
    if (open) needMembers.current?.();
  }, [open]);

  useEffect(() => {
    setActive(0);
  }, [query?.start, query?.query]);

  useEffect(() => {
    if (dismissed !== null && query?.start !== dismissed) setDismissed(null);
  }, [dismissed, query?.start]);

  useEffect(() => {
    if (model.quote) input.current?.focus();
  }, [model.quote?.messageId]);

  useLayoutEffect(() => {
    const at = pendingCaret.current;
    if (at === null || !input.current) return;
    pendingCaret.current = null;
    input.current.setSelectionRange(at, at);
  });

  function send(): void {
    if (!canSend || composing.current) return;
    if (recapMode) {
      const tags = parseRecapTags(recapTags);
      onSend(model.draft, { kind: 'recap', ...(tags.length > 0 ? { tags } : {}) });
      return;
    }
    onSend(model.draft);
  }

  function choose(candidate: MentionCandidate): void {
    if (!query) return;
    const next = insertMention(model.draft, query, candidate.name);
    pendingCaret.current = next.caret;
    setCaret(next.caret);
    const end = query.end + Number(model.draft[query.end] === ' ');
    onDraftChange(next.draft, next.caret, [query.start, end]);
    onMention?.(candidate.id, query.start);
  }

  function track(node: HTMLTextAreaElement): void {
    setCaret(node.selectionStart ?? node.value.length);
  }

  return (
    <form ref={formRef} className="chat-composer-float" aria-label="发送消息" onSubmit={(event) => {
      event.preventDefault();
      send();
    }}>
      {model.quote && (
        <div className="chat-quote-chip" role="group" aria-label={`回复 ${model.quote.authorName}`}>
          <div className="chat-quote-chip__text">
            <span className="chat-quote-chip__author">回复 {model.quote.authorName}</span>
            <TruncatedText className="chat-quote-chip__excerpt">{model.quote.excerpt}</TruncatedText>
          </div>
          {onCancelQuote && <IconButton icon="x" label="取消引用" className="chat-quote-chip__cancel" onClick={onCancelQuote} />}
        </div>
      )}
      {open && candidates && (
        <MentionPopover
          id={listId}
          model={candidates}
          items={items}
          active={activeIndex}
          optionId={optionId}
          onChoose={choose}
          onHover={setActive}
          onRetry={onMentionsNeeded}
        />
      )}
      {recapMode && onSend && (
        <div className="chat-composer-recap-tags">
          <input
            type="text"
            className="chat-composer-recap-tags__input"
            aria-label="小结标签"
            placeholder="小结标签（逗号或空格分隔，可选）"
            value={recapTags}
            onChange={(event) => onRecapDraftChange?.({ enabled: true, tags: event.currentTarget.value })}
          />
        </div>
      )}
      <div className="chat-composer-float__row">
        {onOpenPublication && (
          <Button variant="ghost" size="compact" onClick={() => onOpenPublication()}>发动态</Button>
        )}
        {onSend && <IconButton icon="plus" label="添加附件" onClick={() => unavailable('添加附件')} />}
        {onSend && (
          <Button
            size="sm"
            variant={recapMode ? 'secondary' : 'ghost'}
            className={recapMode ? 'chat-composer-float__mode chat-composer-float__mode--active' : 'chat-composer-float__mode'}
            aria-label="发小结"
            aria-pressed={recapMode}
            onClick={() => onRecapDraftChange?.({ enabled: !recapMode, tags: recapTags })}
          >
            小结
          </Button>
        )}
        <textarea
          ref={input}
          className="chat-composer-float__input"
          aria-label="发消息"
          aria-autocomplete={candidates && onMention ? 'list' : undefined}
          aria-controls={open ? listId : undefined}
          aria-activedescendant={open && activeIndex >= 0 ? optionId(activeIndex) : undefined}
          placeholder={recapMode ? '写一条小结…' : model.placeholder}
          rows={1}
          value={model.draft}
          onChange={(event) => {
            track(event.currentTarget);
            const replaced = selection.current;
            selection.current = undefined;
            onDraftChange(event.currentTarget.value, event.currentTarget.selectionStart, replaced);
          }}
          onSelect={(event) => track(event.currentTarget)}
          onCompositionStart={() => { composing.current = true; }}
          onCompositionEnd={() => { composing.current = false; }}
          onKeyDown={(event) => {
            const imeBusy = composing.current || event.nativeEvent.isComposing || event.keyCode === 229;
            if (open && !imeBusy) {
              if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                if (items.length === 0) return;
                event.preventDefault();
                const step = event.key === 'ArrowDown' ? 1 : -1;
                setActive((activeIndex + step + items.length) % items.length);
                return;
              }
              if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                setDismissed(query.start);
                return;
              }
              if (event.key === 'Enter' && !event.shiftKey && activeIndex >= 0) {
                event.preventDefault();
                const chosen = items[activeIndex];
                if (chosen) choose(chosen);
                return;
              }
            }
            if (event.key !== 'Enter' || event.shiftKey || imeBusy) return;
            event.preventDefault();
            send();
          }}
        />
        {onSend && <IconButton icon="microphone" label="语音输入" onClick={() => unavailable('语音输入')} />}
        {onSend && !model.draft.trim() && (
          <IconButton icon="waveform" label="语音模式" className="chat-composer-float__send" onClick={() => unavailable('语音模式')} />
        )}
        {model.draft.trim().length > 0 && onSend && (
          <IconButton icon={continueLabel ? 'arrow-right' : 'paper-plane-tilt'}
            label={model.sending ? '发送中' : continueLabel ?? '发送'} className="chat-composer-float__send"
            disabled={model.blocked} onClick={send} />
        )}
      </div>
    </form>
  );
}
