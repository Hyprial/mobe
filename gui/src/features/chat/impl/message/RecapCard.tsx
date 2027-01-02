/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - Renders a live typed recap block directly inside the chat stream with its last-edited timestamp, tags,
 *   author-only edit form (`conversations.block.edit`), publish/unpublish switch (`feed.blocks.publish`), and a link
 *   to the live block on the feed page. Legacy draft/superseded/re-summarize/continuation controls are removed.
 */
import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { WithdrawPostButton } from '../../../../components/WithdrawPostButton';
import { Button, Chip, Icon } from '../../../../components/primitives';
import { parseRecapTags, publishedLine, type RecapActions, type RecapBlockModel } from './recap-model';

export function RecapCard({ item, text, actions, children }: {
  readonly item: RecapBlockModel;
  readonly text: string;
  readonly actions: RecapActions;
  readonly children: ReactNode;
}) {
  const [editRequested, setEditing] = useState(false);
  const [bodyDraft, setBodyDraft] = useState(text);
  const [tagsDraft, setTagsDraft] = useState(item.tags.join(', '));
  const [editVersion, setEditVersion] = useState<number | null>(item.editedAtMs);
  const busy = item.operation !== undefined;
  const canEdit = !item.published && item.canEdit && Boolean(actions.onEditRecap);
  const editing = editRequested && canEdit;
  useEffect(() => {
    if (!canEdit) setEditing(false);
  }, [canEdit]);
  const canPublish = !item.published && item.canPublish && Boolean(actions.onPublishRecap);
  const canUnpublish = item.published && item.canUnpublish && Boolean(actions.onUnpublishRecap);

  function startEdit() {
    setBodyDraft(text);
    setTagsDraft(item.tags.join(', '));
    setEditVersion(item.editedAtMs);
    setEditing(true);
  }

  async function submitEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = bodyDraft.trim();
    if (!editing || !actions.onEditRecap || !trimmed || busy) return;
    const ok = await actions.onEditRecap(item.blockId, {
      message: trimmed,
      tags: parseRecapTags(tagsDraft),
      expectedEditedAtMs: editVersion,
    });
    if (ok) {
      setEditing(false);
      setEditVersion(item.editedAtMs);
    }
  }

  return (
    <article className={`chat-recap${item.published ? ' chat-recap--shared' : ''}`} aria-label="Recap">
      <header className="chat-recap__head">
        <span><Icon name="sparkle" size="sm" /> 小结</span>
        {item.editedLabel && <span className="chat-recap__edited">编辑于 {item.editedLabel}</span>}
        {item.published && <span>{publishedLine(item)}</span>}
      </header>
      {editing ? (
        <form className="chat-recap__edit-form" onSubmit={(event) => { void submitEdit(event); }}>
          <textarea
            className="ui-input"
            aria-label="小结正文"
            rows={3}
            value={bodyDraft}
            disabled={busy}
            onChange={(event) => setBodyDraft(event.target.value)}
          />
          <input
            className="ui-input"
            aria-label="标签"
            placeholder="用逗号分隔标签"
            value={tagsDraft}
            disabled={busy}
            onChange={(event) => setTagsDraft(event.target.value)}
          />
          <div className="chat-recap__actions">
            <Button type="submit" size="sm" loading={item.operation === 'editing'} disabled={!bodyDraft.trim() || busy}>保存</Button>
            <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => setEditing(false)}>取消</Button>
          </div>
        </form>
      ) : (
        <>
          <div className="chat-recap__summary">{children}</div>
          {item.tags.length > 0 && (
            <div className="chat-recap__tags">
              {item.tags.map(value => <Chip key={value} label={`#${value}`} />)}
            </div>
          )}
        </>
      )}
      {item.notice && <p className="chat-recap__notice" role="status">{item.notice}</p>}
      {!editing && (
        <div className="chat-recap__actions">
          {canEdit && <Button variant="text" size="sm" disabled={busy} onClick={startEdit}>编辑</Button>}
          {canPublish && (
            <Button size="sm" disabled={busy} loading={item.operation === 'publishing'}
              onClick={() => actions.onPublishRecap?.(item.blockId, {
                message: text,
                tags: item.tags,
                editedAtMs: item.editedAtMs,
                publishedAtMs: item.publishedAtMs,
                publishedVersionMs: item.publishedVersionMs,
              })}>发布到动态</Button>
          )}
          {item.published && actions.onViewFeedBlock && (
            <Button size="sm" onClick={() => actions.onViewFeedBlock?.(item.blockId)}>查看动态</Button>
          )}
          {canUnpublish && (
            <WithdrawPostButton key={JSON.stringify([item.blockId, item.publishedAtMs, item.publishedVersionMs])}
              busy={busy} onConfirm={() => actions.onUnpublishRecap?.(item.blockId, {
                message: text,
                tags: item.tags,
                editedAtMs: item.editedAtMs,
                publishedAtMs: item.publishedAtMs,
                publishedVersionMs: item.publishedVersionMs,
              })} />
          )}
        </div>
      )}
    </article>
  );
}
