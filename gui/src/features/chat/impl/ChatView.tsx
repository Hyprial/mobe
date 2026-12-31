/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.5, §2.6, layer A):
 * - The one chat view. It renders `{model, actions}` only; the Contract Mock and the daemon entry differ in data,
 *   never in structure. The group tab action remains visible pending group conversation support.
 * - The page does not use `ShellPage` (its padding would break the edge-to-edge stream, F §9.4). The title row is
 *   the shell's back button (shown when the shell has a back target; the shell then hides its own back bar) and
 *   the centred subject pill, which opens the object panel when one exists for the subject.
 * - The page root keeps `data-page="chat"` (F §9.3).
 * - States: landing (no conversation), loading, first-read failure with retry, empty, ready. A later read failure
 *   keeps the rows and says so in place. The outgoing operation and the recovery key sit under the stream and stay
 *   until settled; they are never a toast.
 * - A group the reader is not in, or a conversation without the send port, draws no input and says why.
 * - (#2132, 2026-12-24) Only a removal the daemon confirmed says so, in place of the messages, with a way to the
 *   contacts. Any other loss of access stays a read failure with a retry.
 * - (#1307) `application` exists only in a direct conversation with another account's Agent; it adds the title row's
 *   更多 menu, whose one item opens the service-group application above the stream.
 * - (main-agent S3a, 2026-12-20) In the main Agent's conversation the controller supplies `mainAgent`; its harness
 *   setup guidance replaces the composer until first start (#1304). Reading history is independent of setup.
 * - (#2907, 2026-12-25) `waiting` names the Agents of this conversation whose program stands at its own question, with
 *   the way to open the terminal. It leaves by itself with the next directory answer. A starting one is only named.
 * - (#2881, 2026-12-25) The page publishes how much room its composer takes at the bottom (`--ui-composer-height`), so
 *   notices that stay sit directly above it. The assistant dialog's composer does not.
 */
import './chat.css';
import { type ReactNode, useId, useLayoutEffect, useRef, useState } from 'react';
import { Avatar } from '../../../components/avatar';
import { Button, Chip, Dialog, EmptyState, ErrorState, Field, IconButton, LoadingState, Tabs, TruncatedText } from '../../../components/primitives';
import { useRootLength } from '../../../components/notifications';
import { WaitingNotice, type WaitingAgent } from '../../agents';
import { ShellBackButton } from '../../../components/shell';
import { ApplyForGroup } from './admission/Admission';
import { PeerMore } from './admission/PeerMore';
import type { PeerApplication } from './admission/use-peer-application';
import type { ChatActions, ChatTabs, ChatViewModel } from './chat-view-model';
import { PublicationDialog } from './publication/PublicationDialog';
import { Composer } from './composer/Composer';
import { DirectPeer, groupRequestReply } from './message/direct-peer';
import { MessageList } from './message/MessageList';
import { MainAgentAssist } from './main-agent/MainAgentAssist';
import type { MainAgentChat } from './main-agent/use-main-agent-chat';

const MEMBERSHIP_COPY = '请检查网络连接和群成员资格后重试。';

function SubjectPill({ model, onOpenPanel }: { readonly model: ChatViewModel; readonly onOpenPanel?: () => void }) {
  const subject = model.subject;
  if (!subject) return null;
  const avatar = <Avatar subject={subject.avatar} size={28} decorative />;
  const name = <TruncatedText className="chat-view__subject-name">{subject.title}</TruncatedText>;
  return onOpenPanel && subject.panel
    ? <Button variant="ghost" className="chat-view__subject" aria-label="打开对象面板" aria-description={subject.title} leadingIcon={avatar} onClick={onOpenPanel}>{name}</Button>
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
      {model.subject?.kind === 'group' && model.membership !== 'removed' && actions.onRefreshHistory && (
        <Button size="sm" variant="ghost" onClick={actions.onRefreshHistory}
          title="重新读取群聊记录，不会再次发送。请核对原消息。">重新核实</Button>
      )}
      {actions.onDismissUnknown && <Button size="sm" variant="ghost" onClick={actions.onDismissUnknown}>关闭提示</Button>}
    </div>
  );
}

function Body({ model, actions, mainAgent, focusRequest }: ChatViewProps) {
  if (model.membership === 'removed') {
    return (
      <div role="status">
        <EmptyState title="你已被移出该群，无法继续在群内发言" description="你仍是组织成员。"
          action={actions.onOpenContacts ? { label: '组织通讯录', onClick: actions.onOpenContacts } : undefined} />
      </div>
    );
  }
  switch (model.status) {
    case 'landing':
      return <EmptyState title="选择一个对话" description="从最近对话里打开一个，或从通讯录选择对象。" />;
    case 'loading':
      return <LoadingState title="正在读取消息" />;
    case 'error':
      return <ErrorState title="消息读取失败" message={model.error ?? '对话暂时读不到。'}
        retryable={actions.onRetryRead !== undefined} onRetry={actions.onRetryRead} />;
    case 'empty':
      if (mainAgent?.guidance && model.subject) {
        const { title, description, label, onOpen } = mainAgent.guidance;
        return (
          <div className="chat-starters">
            <Avatar subject={model.subject.avatar} size={72} decorative />
            <EmptyState title={title} description={description}
              action={mainAgent.settingUp && onOpen ? { label, onClick: onOpen } : undefined} />
          </div>
        );
      }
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
      return <EmptyState title="还没有消息"
        description={model.subject && model.composer.capability === 'ready' ? `给 ${model.subject.title} 发第一条消息。` : undefined} />;
    case 'ready':
      return (
        <DirectPeer.Provider value={model.subject?.kind === 'direct' && model.subject.avatar.kind === 'agent' ? {
          avatar: model.subject.avatar,
          replyId: actions.onNewGroup ? groupRequestReply(model.items) : null,
          onNewGroup: actions.onNewGroup,
        } : {}}>
        <MessageList
          key={model.subject?.id ?? 'none'}
          scope={JSON.stringify([actions.messageScope, actions.tabs?.selected, model.membership])}
          topic={(model.membership && model.membership !== 'member') || model.staleNotice ? undefined
            : actions.tabs?.items.find(row => row.id === actions.tabs?.selected)?.label ?? model.subject?.title}
          items={model.items}
          onRecheck={actions.onRecheck}
          assistantOwner={model.subject?.kind === 'direct' ? actions.assistantOwner : undefined}
          onCreateAssistant={actions.onCreateAssistant}
          canLoadOlder={model.history.canLoadOlder}
          loadingOlder={model.history.loadingOlder}
          historyNotice={model.history.notice}
          onLoadOlder={actions.onLoadOlder}
          latestReadableId={actions.latestReadableId}
          onLatestVisible={actions.onLatestVisible}
          onOpenReference={actions.onOpenReference}
          onQuote={actions.onQuote}
          focusMessageId={model.focusMessageId}
          focusRequest={focusRequest}
          recapActions={actions}
        />
        </DirectPeer.Provider>
      );
  }
}

function ConversationStrip({ subject, tabs, closed }: {
  subject: NonNullable<ChatViewModel['subject']>; tabs: ChatTabs; closed: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [duplicate, setDuplicate] = useState(false);
  const [title, setTitle] = useState('');
  const [waiting, setWaiting] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const fieldId = useId();
  const strip = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    strip.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [tabs.selected]);
  const pending = useRef(false);
  const group = subject.kind === 'group';
  const add = group && tabs.create ? () => setOpen(true) : tabs.add;
  const close = () => {
    if (pending.current) return;
    setOpen(false);
    setDuplicate(false);
    setTitle('');
    setUnknown(false);
  };
  async function create() {
    if (!title.trim() || !tabs.create || tabs.blocked || pending.current || unknown) return;
    if (tabs.items.some(item => (item.title ?? item.label).trim() === title.trim())) {
      setDuplicate(true);
      return;
    }
    pending.current = true;
    setWaiting(true);
    try {
      if (await tabs.create(title.trim())) {
        setOpen(false);
        setTitle('');
      }
    } catch {
      setUnknown(true);
    } finally {
      pending.current = false;
      setWaiting(false);
    }
  }
  return <>
    <div ref={strip} className="chat-tabs">
      <Tabs label={`${subject.title} 的对话`} items={tabs.items} value={tabs.selected} onChange={tabs.select} />
      {!closed && (add || group) && <>
        <IconButton icon="plus" label={`${group ? '在' : '与'} ${subject.title} 新建对话${add ? '' : ' · 待实现'}`}
          disabled={!add || tabs.blocked} onClick={add} />
        {!add && <span role="note">待实现</span>}
      </>}
    </div>
    {!open && tabs.error && <div className="chat-view__line" role="alert">
      {tabs.error}{tabs.retry && <Button size="sm" onClick={tabs.retry}>重新读取</Button>}
    </div>}
    {open && !closed && <Dialog open title="新建群内对话" description={subject.title} onClose={close} closeOnBackdrop
      actions={[{ label: '取消', disabled: waiting, onClick: close }, { label: '创建对话', variant: 'primary',
        disabled: !tabs.create || !title.trim() || tabs.blocked || waiting || unknown, loading: waiting, onClick: create }]}>
      <Field htmlFor={fieldId} label="对话标题">
        <input id={fieldId} value={title} disabled={waiting} onChange={event => {
          setDuplicate(false);
          setTitle(event.target.value);
        }} />
        {duplicate && <span role="alert">群里已有同名对话，请换个标题。</span>}
      </Field>
      {unknown ? <p role="alert">结果未确认，请重新读取对话列表。</p> : tabs.error && <p role="alert">{tabs.error}</p>}
    </Dialog>}
  </>;
}

function PeerAddress({ address }: { readonly address: string }) {
  const [result, setResult] = useState<string | null>(null);
  async function copy() {
    try {
      await navigator.clipboard.writeText(address);
      setResult('已复制');
    } catch {
      setResult('未能复制，请手动选择地址');
    }
  }
  return <details className="chat-view__line">
    <summary>高级</summary>
    <code>{address}</code>
    <Button size="sm" variant="ghost" onClick={() => { void copy(); }}>复制地址</Button>
    <span role="status">{result}</span>
  </details>;
}

export interface ChatViewProps {
  readonly focusRequest?: object;
  readonly returnSearch?: ReactNode;
  readonly model: ChatViewModel;
  readonly actions: ChatActions;
  readonly mainAgent?: MainAgentChat;
  readonly application?: PeerApplication;
  readonly waiting?: readonly WaitingAgent[];
}

export function ChatView({ model, actions, mainAgent, application, waiting, focusRequest, returnSearch }: ChatViewProps) {
  const [applyingTo, setApplyingTo] = useState<string | null>(null);
  const removed = model.membership === 'removed';
  const closed = model.membership !== null && model.membership !== 'member';
  const root = useRef<HTMLElement>(null);
  const composerInput = useRef<HTMLTextAreaElement>(null);
  const composerShown = !mainAgent?.settingUp && model.subject !== null && model.composer.capability === 'ready';
  const composerForm = useRootLength<HTMLFormElement>('--ui-composer-height', composerShown,
    (form) => (form.parentElement ?? form).getBoundingClientRect().bottom - form.getBoundingClientRect().top);
  const headingId = useId();
  function abandon() {
    actions.onAbandonUnknown?.();
    const focusTarget = composerInput.current ?? root.current;
    focusTarget?.focus({ preventScroll: true });
  }
  return (
    <section className="chat-view" data-page="chat" data-chat-status={model.status}
      onKeyDown={event => {
        if (event.key !== 'Backspace' || event.nativeEvent.isComposing || event.metaKey || event.ctrlKey || event.altKey) return;
        const target = event.target;
        if (target instanceof HTMLElement && !target.isContentEditable && !target.closest('input, textarea, select, [role="textbox"]')) {
          event.preventDefault();
        }
      }}
      data-chat-kind={model.subject?.kind ?? 'none'} ref={root} tabIndex={-1} aria-labelledby={headingId}>
      <header className="chat-view__head">
        <ShellBackButton />
        <SubjectPill model={model} onOpenPanel={removed ? undefined : actions.onOpenPanel} />
        {application && (
          <div className="chat-view__actions">
            <PeerMore key={application.recipient} onApply={() => setApplyingTo(application.recipient)} />
          </div>
        )}
      </header>
      <h1 className="sr-only" id={headingId}>{model.subject?.title ?? '聊天'}</h1>
      {returnSearch && <div className="chat-view__line">{returnSearch}</div>}
      {model.subject && actions.tabs && <ConversationStrip key={model.subject.id} subject={model.subject} tabs={actions.tabs} closed={closed} />}
      {model.historyInterrupted && <p className="chat-view__line" role="status">实时消息更新已中断。
        {actions.onRefreshHistory && <Button variant="ghost" size="sm" onClick={actions.onRefreshHistory}>重新读取消息</Button>}
      </p>}
      {model.notice && <p className="chat-view__line" role="status">{model.notice}</p>}
      {waiting?.map(agent => agent.needsUser
        ? <WaitingNotice key={agent.agentId} text={agent.text} command={agent.command}
          name={model.subject?.kind === 'group' ? agent.name : undefined} />
        : <p key={agent.agentId} className="chat-view__line" role="status">{agent.text}</p>)}
      {model.staleNotice && (
        <div className="chat-view__line chat-view__line--stale">
          <span role="status">{model.staleNotice}</span>
          {actions.onRetryRead && <Button variant="ghost" onClick={actions.onRetryRead}>重试</Button>}
        </div>
      )}
      {application && applyingTo === application.recipient && (
        <ApplyForGroup key={`${application.via.org}:${application.recipient}`} {...application} onClose={() => setApplyingTo(null)} />
      )}
      <div className="chat-view__body">
        <Body focusRequest={focusRequest} model={model} actions={actions} mainAgent={mainAgent} />
      </div>
      {composerShown && actions.publication && <PublicationDialog model={actions.publication} />}
      <Outgoing model={model} actions={actions} onAbandon={abandon} />
      {closed && !removed && <p className="chat-view__line" role="note">{MEMBERSHIP_COPY}</p>}
      {!closed && model.subject && model.composer.capability === 'readonly' && (
        <p className="chat-view__line" role="note">{model.composer.readonlyReason ?? '当前连接不能发消息，只能查看。'}</p>
      )}
      {model.subject?.address && <PeerAddress key={model.subject.address} address={model.subject.address} />}
      {mainAgent && <MainAgentAssist assist={mainAgent} status={model.status} />}
      {composerShown && (
        <Composer model={model.composer} inputRef={composerInput} formRef={composerForm} onDraftChange={actions.onDraftChange} onSend={actions.onSend}
          onRecapDraftChange={actions.onRecapDraftChange} onOpenPublication={actions.onOpenPublication}
          onMentionsNeeded={actions.onMentionsNeeded} onMention={actions.onMention} onCancelQuote={actions.onCancelQuote} />
      )}
    </section>
  );
}
