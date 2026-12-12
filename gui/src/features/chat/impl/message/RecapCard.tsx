import { useState, type FormEvent, type ReactNode } from 'react';
import { Button, Chip, ConfirmDialog, Icon } from '../../../../components/primitives';
import { publishedLine, type RecapActions, type RecapItemModel, type RecapShareTarget } from './recap-model';

export function RecapCard({ item, actions, shareTarget, children }: {
  readonly item: RecapItemModel;
  readonly actions: RecapActions;
  readonly shareTarget: RecapShareTarget;
  readonly children: ReactNode;
}) {
  const { record } = item;
  const [adding, setAdding] = useState(false);
  const [tag, setTag] = useState('');
  const [sharingTo, setSharingTo] = useState<RecapShareTarget | null>(null);
  const draft = record.state === 'draft';
  const busy = item.operation === 'tagging' || item.operation === 'sharing';
  const unknown = item.operation === 'share-unknown';
  const postId = record.state === 'shared' ? record.publishedPostId : null;
  const share = draft && actions.onShare;
  function declined(label: string, subject = label) {
    return actions.onDeclined && !busy && !unknown
      ? <Button size="sm" variant="text" onClick={() => actions.onDeclined?.(subject)}>{label}</Button>
      : null;
  }
  const addTag = draft && actions.onAddTag;

  async function submitTag(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!addTag || !tag.trim() || busy || unknown) return;
    if (await addTag(record.recapId, tag)) {
      setTag('');
      setAdding(false);
    }
  }

  return (
    <article className={`chat-recap chat-recap--${record.state}`} aria-label="Recap">
      <header className="chat-recap__head">
        <span><Icon name="sparkle" size="sm" /> 小结</span>
        {record.state === 'superseded' && <span>已更新</span>}
        {record.state === 'shared' && <span>{publishedLine(record)}</span>}
      </header>
      <div className="chat-recap__summary">{children}</div>
      {record.tags.length > 0 && <div className="chat-recap__tags">{record.tags.map(value => <Chip key={value} label={`#${value}`} />)}</div>}
      {addTag && adding && (
        <form className="chat-recap__tag-form" onSubmit={(event) => { void submitTag(event); }}>
          <input className="ui-input" aria-label="新标签" placeholder="新标签" value={tag} disabled={busy || unknown}
            onChange={(event) => setTag(event.target.value)} />
          <Button type="submit" size="sm" loading={item.operation === 'tagging'} disabled={!tag.trim() || busy || unknown}>添加</Button>
        </form>
      )}
      {item.notice && <p className="chat-recap__notice" role="status">{item.notice}</p>}
      <div className="chat-recap__actions">
        {draft && !addTag && declined('＋ 标签', '添加标签')}
        {draft && !share && declined('分享到动态')}
        {record.state !== 'superseded' && declined('重整小结')}
        {postId && declined('发布接续动态')}
        {postId && record.publishedBy?.self && declined('撤销发布')}
        {addTag && !adding && <Button variant="text" size="sm" disabled={busy || unknown} onClick={() => setAdding(true)}>＋ 标签</Button>}
        {draft && unknown && actions.onConfirmShare && <>
          <span role="status">结果未知</span>
          <Button size="sm" onClick={() => actions.onConfirmShare?.(record.recapId)}>重新确认</Button>
        </>}
        {share && !unknown && <Button size="sm" disabled={busy} loading={item.operation === 'sharing'}
          onClick={() => { actions.onClearShareError?.(record.recapId); setSharingTo(shareTarget); }}>分享到动态</Button>}
        {postId && actions.onViewPost && <Button size="sm" onClick={() => actions.onViewPost?.(postId)}>查看动态</Button>}
      </div>
      {share && sharingTo && <ConfirmDialog
        open title="分享到动态" confirmLabel="分享" busy={busy} confirmDisabled={item.shareError !== undefined}
        body={<><p>将分享到：{sharingTo.name}</p>{item.shareError && <p role="alert">{item.shareError}</p>}</>}
        onCancel={() => { if (!busy) setSharingTo(null); }}
        onConfirm={() => { void share(record.recapId, sharingTo.org).then(outcome => { if (outcome === 'close') setSharingTo(null); }); }}
      />}
    </article>
  );
}
