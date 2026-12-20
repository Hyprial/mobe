import { useEffect, useEffectEvent, useMemo, useState } from 'react';
import { useGuiCapabilities } from '../../../../app/capabilities';
import { usePageAvailable } from '../../../../app/page-availability';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, Icon, ListRow, LoadingState } from '../../../../components/primitives';
import type { GuiRoute } from '../../../../state/routes';
import type { RecapDraft } from '../../../chat-channels';
import { useOrgDomain } from '../../../org';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';
import { contacts, contactScope, localCandidate, parseRecipient, sameContact, type Contact } from './contact-draft';

type Check = { readonly choice?: Contact; readonly automatic?: boolean; readonly appendTo?: string; readonly priorRecap?: RecapDraft };
type Result = { choices: ReturnType<typeof contacts>['choices'] } | { error: string } | { conflict: Contact; old: string; priorRecap?: RecapDraft };

export function usePersonDraftAvailable() {
  const capabilities = useGuiCapabilities();
  const { provided, tabShown, snapshot } = useOrgDomain();
  return usePageAvailable('chat') && provided && snapshot.status === 'ready' && Boolean(snapshot.orgs) && tabShown('members') && Boolean(capabilities.chatSend
    && capabilities.chatSession?.actor && capabilities.chatSession.generation && capabilities.messageRead);
}

export function PersonPicker({ draft, recap, automatic, onBack, onOpen }: {
  readonly draft: string;
  readonly recap: RecapDraft;
  readonly automatic: boolean;
  readonly onBack: () => void;
  readonly onOpen: (route: GuiRoute) => void;
}) {
  const capabilities = useGuiCapabilities();
  const chat = useSharedConnectedChat(capabilities);
  const selection = useMemo(() => capabilities.chatTargets ? undefined : chat?.createDraftSelection(),
    [capabilities.chatTargets, chat]);
  const { gateway, snapshot, currentSnapshot } = useOrgDomain();
  const available = usePersonDraftAvailable();
  const [check, setCheck] = useState<Check>({ automatic });
  const [result, setResult] = useState<Result>();
  const scope = contactScope(snapshot);
  const [initial] = useState({ scope, gateway });
  const parsed = parseRecipient(draft);
  const body = automatic && parsed?.exact ? parsed.text : draft;
  const read = (next: Check) => {
    setResult(undefined);
    setCheck(next);
  };

  const finish = useEffectEvent((before: typeof snapshot.details) => {
    const state = chat?.getSnapshot();
    const invalid = snapshot.orgs?.some(row => row.lifecycle === 'active' && snapshot.details[row.id] === before[row.id]);
    if (!chat || state?.status !== 'ready' || state.targetRefresh || invalid || scope !== initial.scope) {
      setResult({ error: '未能核对最新成员，请重新读取。' });
      return;
    }
    const fallback = capabilities.chatTargets ? undefined : { generation: capabilities.chatSession!.generation };
    const { choices, exact, unverified } = contacts(snapshot, state, parsed?.name ?? '', fallback ? selection?.localUser : chat.localInboxUri, fallback);
    if (unverified) {
      setResult({ error: '组织信息待核对，请重新读取联系人。' });
      return;
    }
    if (!check.choice) {
      if (check.automatic && parsed?.exact && exact) read({ choice: exact, automatic: true });
      else setResult({ choices });
      return;
    }
    const choice = check.choice;
    if (!choices.some(row => sameContact(row, choice)) || (check.automatic && !sameContact(exact, choice))) {
      setResult({ error: '成员信息已变化，请重新选择。' });
      return;
    }
    const { uri, orgId } = choice;
    const operation = state.entries[uri]?.operation?.status;
    if (state.recoveryPending || operation === 'in-flight' || operation === 'unknown') {
      setResult({ error: '还有消息正在确认，请稍后再试。' });
      return;
    }
    const selected = chat.getSnapshot();
    const stored = chat.getStoredDraft(uri);
    if (stored.ambiguous) {
      setResult({ error: '目标会话存在多个未完成草稿，请先打开目标会话后重试。' });
      return;
    }
    const selectedConversationId = selected.entries[uri]?.conversationId ?? null;
    const storedConversationId = stored.conversationId ?? null;
    const sameConversation = selectedConversationId === storedConversationId
      && (stored.conversationId !== undefined || selectedConversationId === null);
    const old = stored.drafts[uri] ?? (sameConversation ? selected.drafts[uri] : '') ?? '';
    const priorRecap = stored.recapDrafts[uri] ?? (sameConversation ? selected.recapDrafts[uri] : undefined);
    const occupied = Boolean(old || priorRecap?.enabled || priorRecap?.tags);
    if (occupied && body && (check.appendTo !== old || check.priorRecap !== priorRecap)) {
      setResult({ conflict: choice, old, priorRecap });
      return;
    }
    const open = () => {
      chat.select(uri, undefined, stored.conversationId);
      if (chat.getSnapshot().activeTargetId !== uri) return;
      if (body) {
        chat.setDraft(uri, old ? old + '\n' + body : body);
        if (!occupied) chat.setRecapDraft(uri, recap);
      }
      onOpen({ page: 'chat', targetUri: uri, orgId });
    };
    if (!fallback) open();
    else if (!choice.verified || !selection?.apply(choice.verified, fallback.generation, open)) {
      setResult({ error: '组织信息待核对，请重新读取联系人。' });
    }
  });

  const currentRoster = useEffectEvent(() => snapshot);
  useEffect(() => {
    if (!available || !chat || snapshot.status !== 'ready' || scope !== initial.scope || gateway !== initial.gateway) return;
    let stopped = false;
    const current = currentRoster();
    const orgs = current.orgs?.filter(row => row.lifecycle === 'active') ?? [];
    async function load() {
      await chat!.start();
      if (stopped) return;
      await (chat!.getSnapshot().status === 'error' ? chat!.retry() : chat!.refreshTargets());
      for (const row of orgs) {
        if (stopped) return;
        const result = await gateway.loadOrgDetail(row.id);
        if (stopped) return;
        if (result.kind !== 'ok') {
          setResult({ error: '无法读取组织成员，请检查连接后重试。' });
          return;
        }
      }
      if (!capabilities.chatTargets && !stopped && !await selection?.confirm(localCandidate(currentSnapshot()))) {
        if (!stopped) setResult({ error: '组织信息待核对，请重新读取联系人。' });
        return;
      }
      if (!stopped) setComplete({ check, before: current.details });
    }
    void load().catch(() => { if (!stopped) setResult({ error: '无法读取组织成员，请检查连接后重试。' }); });
    return () => {
      stopped = true;
      selection?.clear();
    };
  }, [chat, check, available, snapshot.status, gateway, scope, initial, draft, recap, capabilities.chatTargets, currentSnapshot, selection]);

  const [complete, setComplete] = useState<{ check: Check; before: typeof snapshot.details }>();
  useEffect(() => {
    if (complete?.check === check && available && scope === initial.scope && gateway === initial.gateway && snapshot.status === 'ready') {
      finish(complete.before);
    }
  }, [complete, check, available, gateway, scope, initial, snapshot.status]);

  return <section className="question-picker">
    <h3>给联系人发消息</h3>
    <p className="question-hint">{body || '选好联系人后，在私聊里写消息。'}</p>
    {!available ? <EmptyState title="当前连接缺少真人私聊权限" description="请检查登录状态和聊天权限。" />
      : gateway !== initial.gateway || scope !== initial.scope || snapshot.status !== 'ready'
      ? <EmptyState title="组织信息待核对" description="请返回后重新打开联系人。" />
      : !result ? <LoadingState title={check.choice ? '正在核对联系人' : '正在读取联系人'} />
      : 'error' in result ? <ErrorState title="未打开私聊" message={result.error} retryable onRetry={() => read({})} />
      : 'conflict' in result ? <>
        <p>与{result.conflict.name}的私聊已有草稿。要把这段话接在后面吗？</p>
        <Button onClick={() => read({ choice: result.conflict, appendTo: result.old, priorRecap: result.priorRecap })}>接在原草稿后</Button>
      </> : <>
        {result.choices.length ? <p className="question-hint">请核对账号并选择联系人。进入私聊后再确认发送。</p>
          : <EmptyState title="没有可私聊的联系人" description="请检查是否已加入同一组织，且双方成员身份已核验。" />}
        {result.choices.map(row => <ListRow key={row.uri} title={row.name} subtitle={row.subtitle}
          leading={<Avatar subject={{ kind: 'person', name: row.name }} size={36} decorative />}
          trailing={<Icon name="caret-right" />} onClick={() => read({ choice: row })} />)}
        <Button variant="ghost" onClick={() => read({})}>重新读取联系人</Button>
      </>}
    <div className="question-actions"><Button variant="secondary" onClick={onBack}>返回修改</Button></div>
  </section>;
}
