import { useEffect, useRef, useState } from 'react';
import { Button, Dialog } from '../../../components/primitives';
import type { GroupChatReadApi, HistoryPage, MessageReadApi } from '../../chat-channels';

type Filter = '全部' | '私聊' | '群聊';
type Criteria = { query: string; filter: Filter };
export interface LookupMemory {
  readonly scopeKey?: string;
  destination?: { id: string; messageId: string; groupId?: string };
  settings?: Criteria;
  group?: Criteria & { id: string };
}

interface Props {
  readonly returning?: boolean;
  readonly read?: MessageReadApi;
  readonly groups?: GroupChatReadApi;
  readonly groupId?: string;
  readonly memory?: LookupMemory;
  readonly onOpen: (id: string, messageId: string) => void;
  readonly watch?: (changed: () => void) => () => void;
}

type Source = { id: string; title: string; port: GroupChatReadApi };
type Hit = Source & { cursor?: string; messageId: string; text: string };

function history(source: Source, cursor?: string) {
  return source.port.history(source.id, cursor, cursor ? 'older' : 'tail');
}

function matches(row: HistoryPage['entries'][number], needle: string) {
  return !row.bodyOmitted && row.messageClass !== 'system' && row.message.toLowerCase().includes(needle);
}

export function MessageLookup({ returning, read, groups, groupId, memory, onOpen, watch }: Props) {
  const previous = groupId ? memory?.group?.id === groupId ? memory.group : undefined : memory?.settings;
  const [filter, setFilter] = useState<Filter>(previous?.filter ?? '全部');
  const [query, setQuery] = useState(previous?.query ?? '');
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [results, setResults] = useState<Hit[]>();
  const [notice, setNotice] = useState('');
  const generation = useRef(0);
  function reset() {
    generation.current++;
    setBusy(false);
    setResults(undefined);
    setNotice('');
  }
  useEffect(() => {
    if (!open) return;
    const leave = watch?.(reset);
    return () => {
      generation.current++;
      leave?.();
    };
  }, [open, watch]);

  async function search() {
    const needle = query.trim().toLowerCase();
    if (!needle || busy) return;
    reset();
    const token = generation.current;
    setBusy(true);
    const hits: Hit[] = [];
    let incomplete = false;
    let budget = 60;
    const scan = async (source: Source) => {
      const seen = new Set<string>();
      let cursor: string | undefined;
      do {
        if (token !== generation.current || !budget || hits.length >= 50) {
          incomplete = true;
          return;
        }
        budget--;
        const page = await history(source, cursor);
        if (page.recordAvailable === false) throw new Error();
        if (page.pageCompleteness && page.pageCompleteness !== 'complete') incomplete = true;
        for (const row of page.entries) {
          if (!matches(row, needle)) continue;
          if (hits.length >= 50) { incomplete = true; return; }
          hits.push({ ...source, cursor, messageId: row.messageId, text: row.message });
        }
        cursor = (page.nextOlderCursor === undefined ? page.nextCursor : page.nextOlderCursor) ?? undefined;
        if (cursor && seen.has(cursor)) { incomplete = true; return; }
        if (cursor) seen.add(cursor);
      } while (cursor);
    };
    try {
      if (groupId && groups) await scan({ id: groupId, title: '本群', port: groups });
      else if (!groupId && read) {
        let cursor: string | undefined;
        do {
          budget--;
          const list = await read.conversations(cursor, filter === '全部' ? ['direct', 'group'] : [filter === '私聊' ? 'direct' : 'group']);
          if (token !== generation.current) return;
          if (list.recordAvailable === false) throw new Error();
          const sources: Source[] = [];
          if (filter !== '群聊') for (const item of list.entries) {
            sources.push({ id: item.documentId, title: item.peer, port: read });
          }
          if (filter !== '私聊' && groups) for (const item of list.groups ?? []) {
            sources.push({ id: item.conversationId, title: item.title, port: groups });
          }
          for (const source of sources) {
            const before = hits.length;
            try { await scan(source); } catch { hits.length = before; incomplete = true; }
            if (token !== generation.current) return;
          }
          cursor = list.nextCursor ?? undefined;
          if (cursor && !budget) incomplete = true;
        } while (cursor && budget && hits.length < 50);
      }
      if (token !== generation.current) return;
      setResults(hits);
      if (incomplete || hits.length === 50) setNotice('仅显示部分结果，请缩小范围或稍后重试。');
    } catch {
      if (token === generation.current) setNotice('无法确认阅读权限或读取消息，请重新搜索。');
    } finally {
      if (token === generation.current) setBusy(false);
    }
  }

  async function locate(hit: Hit) {
    reset();
    const token = generation.current;
    setBusy(true);
    try {
      const page = await history(hit, hit.cursor);
      if (token !== generation.current) return;
      if (page.recordAvailable === false || !page.entries.some(row => row.messageId === hit.messageId
        && row.message === hit.text && matches(row, query.trim().toLowerCase()))) throw new Error();
      if (memory) {
        memory.destination = { id: hit.id, messageId: hit.messageId, groupId };
        if (groupId) memory.group = { id: groupId, query, filter };
        else memory.settings = { query, filter };
      }
      setOpen(false);
      onOpen(hit.id, hit.messageId);
    } catch {
      if (token === generation.current) setNotice('无法确认阅读权限或消息已变更，请重新搜索。');
    } finally {
      if (token === generation.current) setBusy(false);
    }
  }

  if (groupId ? !groups : !read) return null;
  return <>
    <Button variant="ghost" onClick={() => {
      if (returning) {
        reset();
        setQuery(previous?.query ?? '');
        setFilter(previous?.filter ?? '全部');
      }
      setOpen(true);
    }}>{returning ? '返回搜索' : '搜索消息'}</Button>
    <Dialog open={open} title="搜索消息" onClose={() => { reset(); setOpen(false); }}>
      <form onSubmit={event => { event.preventDefault(); void search(); }}>
        <input type="search" className="ui-input" aria-label="消息正文" autoComplete="off" placeholder="输入消息关键词"
          value={query} maxLength={160} onChange={event => { reset(); setQuery(event.target.value); }} />
        {!groupId && groups && <div role="group" aria-label="搜索范围">
          {(['全部', '私聊', '群聊'] as const).map(item => (
            <Button key={item} type="button" variant="ghost" aria-pressed={filter === item}
              onClick={() => { reset(); setFilter(item); }}>{item}</Button>
          ))}
        </div>}
        <Button type="submit" disabled={!query.trim() || busy}>搜索</Button>
      </form>
      {busy && <p role="status">正在核对消息…</p>}
      {notice && <p role="alert">{notice}</p>}
      {!notice && results?.length === 0 && <p role="status">没有匹配的消息。</p>}
      {results?.map(hit => <div key={JSON.stringify([hit.id, hit.messageId])}>
        <Button variant="ghost" disabled={busy} onClick={() => void locate(hit)}>
          {hit.title} · {hit.text.slice(0, 120)}
        </Button>
      </div>)}
    </Dialog>
  </>;
}
