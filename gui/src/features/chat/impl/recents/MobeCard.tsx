/**
 * The built-in assistant has no address in the session catalogue. Keep the draft local to the
 * connected account and do not route it to an ordinary Agent that happens to have the same name.
 */
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { useGuiCapabilities } from '../../../../app/capabilities';
import { usePageAvailable } from '../../../../app/page-availability';
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { Button, Chip, Dialog } from '../../../../components/primitives';
import type { GuiRoute } from '../../../../state/routes';
import { parseRecipient } from '../assistant/contact-draft';
import { PersonPicker, usePersonDraftAvailable } from '../assistant/PersonPicker';
import { QuestionPicker } from '../assistant/QuestionPicker';
import { Composer } from '../composer/Composer';
import './recents.css';

const STARTERS = [
  ['想想晚饭吃什么', '冰箱里有鸡蛋、西红柿和剩米饭，今晚做什么简单又好吃？'],
  ['写一条请假消息', '我明天下午要请半天假，帮我给主管写一条简短、自然的消息。'],
  ['列一份行李清单', '周末去朋友家住一晚，只带一个背包，帮我列一份行李清单。'],
  ['解释一个词', '云存储是什么意思？用一个生活中的例子解释给我听。'],
  ['翻译一句话', '帮我把“我可能会晚到十分钟，你们先点菜吧”翻成自然的英文。'],
  ['安排周末待办', '周末要还书、买菜和洗衣服。图书馆中午关门，帮我排个顺序。'],
] as const;

type Navigation = { readonly setup?: ReactNode; readonly navigate?: (route: GuiRoute) => void };

function AssistantEntry({ navigate, setup }: Navigation) {
  const [configuring, setConfiguring] = useState(false);
  const groupAvailable = usePageAvailable('group-new');
  const personAvailable = usePersonDraftAvailable();
  const [picking, setPicking] = useState<'agent' | 'person' | 'auto' | null>(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [recapDraft, setRecapDraft] = useState({ enabled: false, tags: '' });
  const input = useRef<HTMLTextAreaElement>(null);
  const unavailable = useNotifyUnavailable();
  const openPage = useCallback((route: GuiRoute) => {
    if (route.page === 'chat') {
      setDraft('');
      setRecapDraft({ enabled: false, tags: '' });
    }
    setOpen(false);
    navigate?.(route);
  }, [navigate]);
  const identity = <><Avatar subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }} size={56} decorative />
    <span className="mobe-card__name">mobe</span></>;
  return <>
    <Button variant="ghost" className="mobe-card" data-mobe-card="true" aria-label="和 mobe 对话"
      onClick={() => { setPicking(null); setConfiguring(false); setOpen(true); }}>{identity}</Button>
    <Dialog open={open} title={configuring ? '添加 AI 引擎' : '和 mobe 对话'} onClose={() => setOpen(false)} className="assistant-dialog">
      {open && configuring && setup ? <div className="device-tools">
        <p>消息未发送，草稿已保留。配置后请返回问题并选择接收人。</p>
        {setup}
        <Button onClick={() => { setPicking(null); setConfiguring(false); }}>返回问题</Button>
      </div> : open && navigate && (picking === 'person' || picking === 'auto')
        ? <PersonPicker draft={draft} recap={recapDraft} automatic={picking === 'auto'}
          onBack={() => setPicking(null)} onOpen={openPage} />
        : open && picking === 'agent' && navigate ? <QuestionPicker onSetup={setup ? () => setConfiguring(true) : undefined} draft={draft} recap={recapDraft}
        onBack={() => setPicking(null)} onOpen={openPage} /> : <>
        <div className="assistant-intro">
          {identity}
          <h3>今天想和 mobe 做点什么？</h3>
          {navigate && <p className="question-hint">{personAvailable
            ? '写下「给小林发消息：明天十点见」，在私聊里确认发送。也可以选个人 Agent 回答问题。'
            : '写好问题后选择个人 Agent，在新对话里确认发送。'}</p>}
          <div className="chat-starters__options">
            {STARTERS.map(([label, text]) => <Chip key={label} label={label} onClick={() => {
              setDraft(text);
              input.current?.focus();
            }} />)}
          </div>
          {navigate && personAvailable && <Button variant="secondary" onClick={() => setPicking('person')}>给联系人发消息</Button>}
          {navigate && groupAvailable && <div className="assistant-group">
            <p className="question-hint">个人 Agent 的工具权限各不相同。需要自己建群时，可在表单中选择成员并确认。</p>
            <Button variant="secondary" onClick={() => openPage({ page: 'group-new' })}>新建群聊</Button>
          </div>}
        </div>
        <Composer inputRef={input} onRecapDraftChange={setRecapDraft} continueLabel={navigate ? '选择接收人' : undefined}
          model={{ draft, recapDraft, placeholder: navigate ? '写下你的问题' : '给 mobe 发消息', capability: 'ready',
          sending: false, blocked: false, quote: null, mentions: [], mentionCandidates: null }}
          onDraftChange={setDraft} onSend={() => navigate ? setPicking(personAvailable && parseRecipient(draft) ? 'auto' : 'agent') : unavailable('和 mobe 对话')} />
      </>}
    </Dialog>
  </>;
}

export function MobeCard({ connected, navigate, setup }: Navigation & { readonly connected?: boolean }) {
  const session = useGuiCapabilities().chatSession;
  if (connected ?? Boolean(session?.actor)) return <AssistantEntry key={JSON.stringify([session?.actor, session?.generation])} navigate={navigate} setup={setup} />;
  return (
    <div className="mobe-card" data-mobe-card="true">
      <Avatar subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }} size={56} decorative />
      <span className="mobe-card__name">mobe</span>
    </div>
  );
}
