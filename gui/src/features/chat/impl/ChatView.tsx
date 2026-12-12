/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.5, §2.6, layer A):
 * - The one chat view. It renders `{model, actions}` only; the Contract Mock and the daemon entry differ in data,
 *   never in structure. Every control whose action is undefined is absent.
 * - The page does not use `ShellPage` (its padding would break the edge-to-edge stream, F §9.4). The title row is
 *   the shell's back button (shown when the shell has a back target; the shell then hides its own back bar) and
 *   the centred subject pill, which opens the object panel when one exists for the subject.
 * - The page root keeps `data-page="chat"` (F §9.3).
 * - States: landing (no conversation), loading, first-read failure with retry, empty, ready. A later read failure
 *   keeps the rows and says so in place. The outgoing operation and the recovery key sit under the stream and stay
 *   until settled; they are never a toast.
 * - A group the reader is not in, or a conversation without the send port, draws no input and says why.
 */
import './chat.css';
import { useId, useRef } from 'react';
import { Avatar } from '../../../components/avatar';
import { Button, Chip, EmptyState, ErrorState, LoadingState } from '../../../components/primitives';
import { ShellBackButton } from '../../../components/shell';
import type { ChatActions, ChatViewModel } from './chat-view-model';
import { Composer } from './composer/Composer';
import { MessageList } from './message/MessageList';

const MEMBERSHIP_COPY = {
  'not-member': '你不在这个群聊里，只能查看。',
  removed: '这个群聊已不存在，或你已被移出。',
} as const;

function SubjectPill({ model, onOpenPanel }: { readonly model: ChatViewModel; readonly onOpenPanel?: () => void }) {
  const subject = model.subject;
  if (!subject) return null;
  const avatar = <Avatar subject={subject.avatar} size={28} decorative />;
  const name = <span className="chat-view__subject-name">{subject.title}</span>;
  return onOpenPanel && subject.panel
    ? <Button variant="ghost" className="chat-view__subject" aria-label="打开对象面板" leadingIcon={avatar} onClick={onOpenPanel}>{name}</Button>
    : <div className="chat-view__subject">{avatar}{name}</div>;
}

function Outgoing({ model, actions, onAbandon }: ChatViewProps & { readonly onAbandon: () => void }) {
  const outgoing = model.outgoing;
  if (model.recovery) {
    return (
      <div className="chat-view__line chat-view__line--unknown" role="status">
        <span>{model.recovery.notice}</span>
        {actions.onLookupUnknown && <Button size="sm" onClick={actions.onLookupUnknown}>查询原消息结果</Button>}
        {actions.onAbandonUnknown && <Button size="sm" variant="ghost" onClick={onAbandon}>放弃该操作键</Button>}
      </div>
    );
  }
  if (!outgoing) return null;
  if (outgoing.status === 'pending') return <p className="chat-view__line" role="status">发送中…</p>;
  if (outgoing.status === 'failed') {
    return <p className="chat-view__line chat-view__line--failed" role="alert">{outgoing.error ? `发送失败：${outgoing.error}` : '发送失败'}</p>;
  }
  return (
    <div className="chat-view__line chat-view__line--unknown" role="status">
      <span>{outgoing.error ?? '结果未知'}</span>
      {actions.onDismissUnknown && <Button size="sm" variant="ghost" onClick={actions.onDismissUnknown}>关闭提示</Button>}
    </div>
  );
}

function Body({ model, actions }: { readonly model: ChatViewModel; readonly actions: ChatActions }) {
  switch (model.status) {
    case 'landing':
      return <EmptyState title="选择一个对话" description="从最近对话里打开一个，或开始新对话。" />;
    case 'loading':
      return <LoadingState title="正在读取消息" />;
    case 'error':
      return <ErrorState title="消息读取失败" message={model.error ?? '对话暂时读不到。'}
        retryable={actions.onRetryRead !== undefined} onRetry={actions.onRetryRead} />;
    case 'empty':
      if (model.suggestions.length && model.subject) {
        return (
          <div className="chat-starters">
            <Avatar subject={model.subject.avatar} size={72} decorative />
            <EmptyState title={`今天想和 ${model.subject.title} 做点什么？`} />
            <div aria-label="建议" className="chat-starters__options">
              {model.suggestions.map(text => <Chip key={text} label={text} onClick={() => actions.onDraftChange(text)} />)}
            </div>
          </div>
        );
      }
      return <EmptyState title="还没有消息" description={model.subject ? `给 ${model.subject.title} 发第一条消息。` : undefined} />;
    case 'ready':
      return (
        <MessageList
          key={model.subject?.id ?? 'none'}
          items={model.items}
          assistantOwner={model.subject?.kind === 'direct' ? actions.assistantOwner : undefined}
          onCreateAssistant={actions.onCreateAssistant}
          canLoadOlder={model.history.canLoadOlder}
          loadingOlder={model.history.loadingOlder}
          historyNotice={model.history.notice}
          onLoadOlder={actions.onLoadOlder}
          onLatestVisible={actions.onLatestVisible}
          onOpenReference={actions.onOpenReference}
          onQuote={actions.onQuote}
          focusMessageId={model.focusMessageId}
          recapActions={actions}
          shareTarget={model.shareTarget}
        />
      );
  }
}

function Summarize({ model, actions }: ChatViewProps) {
  const state = model.summarize;
  if (!state || !actions.onSummarize) return null;
  return (
    <div className="chat-view__line chat-summarize">
      {state.unknown ? <>
        <span role="status">结果未知</span>
        {actions.onConfirmSummarize && <Button size="sm" onClick={actions.onConfirmSummarize}>重新确认</Button>}
      </> : <>
        <Button size="sm" variant="ghost" loading={state.pending} disabled={!state.enabled} onClick={actions.onSummarize}>
          {state.pending ? '正在总结…' : '总结新消息'}
        </Button>
        {!state.pending && state.notice && <span role="status">{state.notice}</span>}
      </>}
    </div>
  );
}

export interface ChatViewProps {
  readonly model: ChatViewModel;
  readonly actions: ChatActions;
}

export function ChatView({ model, actions }: ChatViewProps) {
  const closed = model.membership === 'not-member' || model.membership === 'removed' ? model.membership : null;
  const root = useRef<HTMLElement>(null);
  const composerInput = useRef<HTMLTextAreaElement>(null);
  const headingId = useId();
  function abandon() {
    actions.onAbandonUnknown?.();
    const focusTarget = composerInput.current ?? root.current;
    focusTarget?.focus({ preventScroll: true });
  }
  return (
    <section className="chat-view" data-page="chat" data-chat-status={model.status}
      data-chat-kind={model.subject?.kind ?? 'none'} ref={root} tabIndex={-1} aria-labelledby={headingId}>
      <header className="chat-view__head">
        <ShellBackButton />
        <SubjectPill model={model} onOpenPanel={actions.onOpenPanel} />
      </header>
      <h1 className="sr-only" id={headingId}>{model.subject?.title ?? '聊天'}</h1>
      {model.notice && <p className="chat-view__line" role="status">{model.notice}</p>}
      {model.staleNotice && (
        <div className="chat-view__line chat-view__line--stale">
          <span role="status">{model.staleNotice}</span>
          {actions.onRetryRead && <Button variant="ghost" onClick={actions.onRetryRead}>重试</Button>}
        </div>
      )}
      <div className="chat-view__body">
        <Body model={model} actions={actions} />
      </div>
      <Outgoing model={model} actions={actions} onAbandon={abandon} />
      <Summarize model={model} actions={actions} />
      {closed && <p className="chat-view__line" role="note">{MEMBERSHIP_COPY[closed]}</p>}
      {!closed && model.subject && model.composer.capability === 'readonly' && (
        <p className="chat-view__line" role="note">当前连接不能发消息，只能查看。</p>
      )}
      {model.subject && model.composer.capability === 'ready' && (
        <Composer model={model.composer} inputRef={composerInput} onDraftChange={actions.onDraftChange} onSend={actions.onSend}
          onMentionsNeeded={actions.onMentionsNeeded} onMention={actions.onMention} onCancelQuote={actions.onCancelQuote} />
      )}
    </section>
  );
}
