import { useEffect, useEffectEvent, useState } from 'react';
import { useGuiCapabilities } from '../../../../app/capabilities';
import { usePageAvailable } from '../../../../app/page-availability';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, Icon, ListRow, LoadingState } from '../../../../components/primitives';
import type { GuiRoute } from '../../../../state/routes';
import type { AgentDirectoryRow } from '../../../agents';
import type { ConnectedChatController, RecapDraft } from '../../../chat-channels';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';

interface Choice {
  readonly id: string;
  readonly uri: string;
  readonly actor: string;
  readonly name: string;
}

type Selection = { readonly choice?: Choice };
type Result = { readonly choices: readonly Choice[] } | { readonly error: string };

async function personalAgents(chat: ConnectedChatController, list: () => Promise<readonly AgentDirectoryRow[]>) {
  await chat.start();
  const [agents] = await Promise.all([
    list(), chat.getSnapshot().status === 'error' ? chat.retry() : chat.refreshTargets(),
  ]);
  const { status, targets, targetRefresh } = chat.getSnapshot();
  if (status !== 'ready' || targetRefresh) return null;
  const choices: Choice[] = [];
  for (const { uri, actor, displayName, agentId } of agents) {
    if (!agentId || agents.filter(row => row.uri === uri || row.agentId === agentId).length !== 1) continue;
    const matches = targets.filter(row => row.id === uri);
    if (matches.length !== 1 || matches[0].kind !== 'agent' || matches[0].agentId !== agentId) continue;
    choices.push({ id: agentId, uri, actor, name: displayName || actor });
  }
  return choices;
}

export function QuestionPicker({ draft, recap, onBack, onOpen, onSetup }: {
  readonly onSetup?: () => void;
  readonly draft: string;
  readonly recap: RecapDraft;
  readonly onBack: () => void;
  readonly onOpen: (route: GuiRoute) => void;
}) {
  const capabilities = useGuiCapabilities();
  const chat = useSharedConnectedChat(capabilities);
  const create = usePageAvailable('agent-create');
  const contacts = usePageAvailable('contacts');
  const available = usePageAvailable('chat') && Boolean(chat && capabilities.chatSend && capabilities.chatTargets
    && capabilities.agents?.list && capabilities.chatSession?.actor);
  const open = useEffectEvent(onOpen);
  const [selection, setSelection] = useState<Selection>({});
  const [result, setResult] = useState<Result>();
  const read = (choice?: Choice) => {
    setResult(undefined);
    setSelection({ choice });
  };

  useEffect(() => {
    const list = capabilities.agents?.list;
    if (!available || !chat || !list) return;
    let closed = false;
    const choice = selection.choice;
    const failure = () => {
      if (!closed) setResult({ error: '无法读取个人 Agent，请检查连接后重试。' });
    };
    void personalAgents(chat, list).then(choices => {
      if (closed) return;
      if (!choices) return failure();
      if (!choice) {
        setResult({ choices });
        return;
      }
      if (!choices.some(row => row.uri === choice.uri && row.id === choice.id && row.name === choice.name)) {
        setResult({ error: '选择的 Agent 已变化，请重新选择。' });
        return;
      }
      const state = chat.getSnapshot();
      const operation = state.entries[choice.uri]?.operation?.status;
      if (state.recoveryPending || operation === 'in-flight' || operation === 'unknown') {
        setResult({ error: '还有消息正在确认，请稍后再试。' });
        return;
      }
      const draftId = chat.tabDrafts.create(choice.uri, { text: draft, recap });
      open({ page: 'chat', targetUri: choice.uri, draftId });
    }, failure);
    return () => { closed = true; };
  }, [available, capabilities, chat, draft, recap, selection]);

  return <section className="question-picker">
    <h3>选择接收问题的 Agent</h3>
    <p className="question-hint">{draft}</p>
    {!available ? <EmptyState title="当前连接缺少聊天功能" description="请检查登录状态和聊天权限。" />
      : !result ? <LoadingState title={selection.choice ? '正在核对 Agent' : '正在读取个人 Agent'} />
      : 'error' in result ? <ErrorState title="问题尚未发送" message={result.error} retryable onRetry={() => read()} />
      : !result.choices.length ? <EmptyState title="没有可用的个人 Agent"
        description="请先创建个人 Agent，选好模型并启用。已有 Agent 可在通讯录检查启用状态。" />
      : <>
        <p className="question-hint">选择后会打开一份新草稿。发送前请确认已启用 Agent。</p>
        {result.choices.map(row => <ListRow key={row.id} title={row.name} subtitle={`个人 Agent · ${row.actor}`}
          leading={<Avatar subject={{ kind: 'agent', name: row.actor }} size={36} decorative />}
          trailing={<Icon name="caret-right" />} onClick={() => read(row)} />)}
      </>}
    <div className="question-actions">
      <Button variant="secondary" onClick={onBack}>返回修改</Button>
      {onSetup && result && 'choices' in result && !result.choices.length &&
        <Button onClick={onSetup}>配置 AI 引擎</Button>}
      {contacts && <Button variant="ghost" onClick={() => onOpen({ page: 'contacts' })}>去通讯录</Button>}
      {create && result && 'choices' in result && !result.choices.length && <Button variant="ghost" onClick={() => onOpen({ page: 'agent-create' })}>创建 Agent</Button>}
    </div>
  </section>;
}
