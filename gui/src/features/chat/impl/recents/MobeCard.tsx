/**
 * The built-in assistant has no address in the session catalogue. Keep the draft local to the
 * connected account and do not route it to an ordinary Agent that happens to have the same name.
 */
import { useRef, useState } from 'react';
import { useGuiCapabilities } from '../../../../app/capabilities';
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { Button, Chip, Dialog } from '../../../../components/primitives';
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

function AssistantEntry() {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [recapDraft, setRecapDraft] = useState({ enabled: false, tags: '' });
  const input = useRef<HTMLTextAreaElement>(null);
  const unavailable = useNotifyUnavailable();
  const identity = <><Avatar subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }} size={56} decorative />
    <span className="mobe-card__name">mobe</span></>;
  return <>
    <Button variant="ghost" className="mobe-card" data-mobe-card="true" aria-label="和 mobe 对话"
      onClick={() => setOpen(true)}>{identity}</Button>
    <Dialog open={open} title="和 mobe 对话" onClose={() => setOpen(false)} className="assistant-dialog">
      <div className="assistant-intro">
        {identity}
        <h3>今天想和 mobe 做点什么？</h3>
        <div className="chat-starters__options">
          {STARTERS.map(([label, text]) => <Chip key={label} label={label} onClick={() => {
            setDraft(text);
            input.current?.focus();
          }} />)}
        </div>
      </div>
      <Composer inputRef={input} onRecapDraftChange={setRecapDraft} model={{ draft, recapDraft, placeholder: '给 mobe 发消息', capability: 'ready',
        sending: false, blocked: false, quote: null, mentions: [], mentionCandidates: null }}
        onDraftChange={setDraft} onSend={() => unavailable('和 mobe 对话')} />
    </Dialog>
  </>;
}

export function MobeCard({ connected }: { readonly connected?: boolean }) {
  const session = useGuiCapabilities().chatSession;
  if (connected ?? Boolean(session?.actor)) return <AssistantEntry key={session?.actor} />;
  return (
    <div className="mobe-card" data-mobe-card="true">
      <Avatar subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }} size={56} decorative />
      <span className="mobe-card__name">mobe</span>
    </div>
  );
}
