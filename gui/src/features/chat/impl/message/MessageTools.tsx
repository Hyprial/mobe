import { useLayoutEffect, useRef, useState } from 'react';
import { Button, Dialog, IconButton } from '../../../../components/primitives';
import type { RecheckMessage } from './recheck-message';
import type { ChatItem, MessageItemModel } from './message-view-model';

export function readable(item: ChatItem): item is MessageItemModel {
  return item.kind === 'message' && !item.delivery && !item.bodyNotRecorded && Boolean(item.text.trim());
}

interface DetailsProps {
  readonly item: MessageItemModel;
  readonly recheck?: RecheckMessage;
  readonly topic: string;
  readonly close: () => void;
  readonly onOpenPublication?: (messageId: string) => void;
  readonly canOpenPublication?: boolean;
}

export function MessageDetails({ item, topic, close, recheck, onOpenPublication, canOpenPublication }: DetailsProps) {
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState('');
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => { request.current?.abort(); }, []);

  async function verify() {
    if (request.current || !recheck) return;
    const current = new AbortController();
    request.current = current;
    setChecking(true);
    setResult('');
    try {
      const evidence = await recheck(item.id, item.text, Boolean(item.receipt), current.signal);
      if (current.signal.aborted) return;
      if (evidence === null) close();
      else setResult(evidence);
    } catch {
      if (!current.signal.aborted) setResult('暂时无法核实，请稍后重试。');
    } finally {
      request.current = null;
      if (!current.signal.aborted) setChecking(false);
    }
  }

  const [state, setState] = useState<'idle' | 'writing' | 'copied' | 'manual'>('idle');
  const generation = useRef(0);
  const field = useRef<HTMLTextAreaElement>(null);
  const original = useRef(item.text);
  useLayoutEffect(() => {
    if (original.current !== item.text) close();
    return () => { generation.current++; };
  }, [item.text, close]);
  useLayoutEffect(() => {
    if (state === 'manual') {
      field.current?.focus({ preventScroll: true });
      field.current?.select();
    }
  }, [state]);

  async function copy() {
    const operation = ++generation.current;
    setState('writing');
    try {
      await navigator.clipboard.writeText(item.text);
      if (operation === generation.current) setState('copied');
    } catch {
      if (operation === generation.current) setState('manual');
    }
  }

  const time = item.atMs == null ? null : new Date(item.atMs);
  return (
    <Dialog open title="消息详情" onClose={close} closeOnBackdrop>
      <dl className="chat-details">
        <dt>发送者</dt><dd>{item.authorName}</dd>
        <dt>发送时间</dt><dd>{time
          ? <time dateTime={time.toISOString()}>{time.toLocaleString('zh-CN')}</time>
          : '未记录'}</dd>
        <dt>所在对话</dt><dd>{topic}</dd>
      </dl>
      {recheck && !item.recap && <>
        <Button variant="secondary" size="sm" onClick={verify} disabled={checking}>
          {checking ? '正在核实…' : '重新核实'}
        </Button>
        {result && <p role="status">{result}</p>}
      </>}
      {state === 'manual' ? (
        <label>请手动复制选中的正文
          <textarea ref={field} aria-label="手动复制正文" className="chat-copy" rows={5} readOnly value={item.text} />
        </label>
      ) : (
        <Button size="sm" onClick={copy} disabled={state === 'writing'}>复制正文</Button>
      )}
      {onOpenPublication && canOpenPublication ? <Button size="sm" onClick={() => { close(); onOpenPublication(item.id); }}>引用到动态</Button> : null}
      {state === 'copied' && <span role="status">已复制</span>}
    </Dialog>
  );
}

interface SearchProps {
  readonly items: readonly ChatItem[];
  readonly locate: (id: string) => void;
  readonly older?: () => void;
  readonly busy: boolean;
}

export function MessageSearch({ items, locate, older, busy }: SearchProps) {
  const [query, setQuery] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const keyword = query?.trim().toLowerCase();
  const hits = keyword ? items.filter(readable).filter(item => item.text.toLowerCase().includes(keyword)) : [];
  const index = hits.findIndex(item => item.id === selected);
  const current = index < 0 ? hits.length - 1 : index;
  const activeId = hits[current]?.id;
  useLayoutEffect(() => {
    if (activeId) locate(activeId);
  }, [activeId, keyword, locate]);

  function move(delta: number) {
    if (hits.length) setSelected(hits[(current + delta + hits.length) % hits.length].id);
  }
  function dismiss() {
    setQuery(null);
    setSelected(null);
  }
  return (
    <div className="chat-find">
      {query === null ? (
        <IconButton icon="magnifying-glass" label="搜索本对话" onClick={() => setQuery('')} />
      ) : (
        <>
          <input autoFocus type="search" aria-label="查找消息" placeholder="查找本对话中已加载的消息" value={query}
            onChange={event => { setSelected(null); setQuery(event.target.value); }}
            onKeyDown={event => {
              if (event.nativeEvent.isComposing) return;
              if (event.key === 'Escape') dismiss();
              if (event.key === 'Enter') move(event.shiftKey ? 1 : -1);
            }} />
          {keyword && <span role="status">{hits.length ? `${current + 1} / ${hits.length}` : '已加载消息中无匹配'}</span>}
          <Button size="sm" variant="ghost" aria-label="上一条匹配" disabled={hits.length < 2} onClick={() => move(-1)}>上一条</Button>
          <Button size="sm" variant="ghost" aria-label="下一条匹配" disabled={hits.length < 2} onClick={() => move(1)}>下一条</Button>
          {older && <Button size="sm" variant="ghost" disabled={busy} onClick={older}>查找更早消息</Button>}
          <Button size="sm" variant="ghost" onClick={dismiss}>关闭搜索</Button>
        </>
      )}
    </div>
  );
}
