/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.6):
 * - 「检查并发布」 is a state inside the edit page, not a route. It shows the grouped diff with 「发布」, or 「没有改动」
 *   when publishing would change nothing.
 * - The way back is 「返回修改」 in both cases, never 「返回」: on phones the shell's own back control is named 「返回」 and
 *   a page button with the same name would be found in its place.
 * - After readback confirms an absent or prepared model operation, recovery offers explicit same-request retry and
 *   a way back to editing. Other unknown outcomes still offer readback only; nothing is resent automatically.
 */
import { Button, Notice } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditPublish, AgentEditReview } from '../agent-edit-view-model';

export interface ReviewSheetProps {
  readonly review: NonNullable<AgentEditReview>;
  readonly publish: AgentEditPublish;
  readonly observedCwd: string | null;
  readonly observedCellRevision: number | null;
  readonly modelSaveBlocked: string | null;
  readonly actions: Pick<AgentEditActions, 'onPublish' | 'onPublishAndStart' | 'onBackToEdit' | 'onRefresh' | 'onRetryModel' | 'onAbandonModel'>;
}

function PublishState({ publish, onRefresh, observedCwd, observedCellRevision }: {
  readonly publish: AgentEditPublish;
  readonly onRefresh: () => void;
  readonly observedCwd: string | null;
  readonly observedCellRevision: number | null;
}) {
  const readback = observedCwd !== null || observedCellRevision !== null
    ? `已回读目录：${observedCwd ?? '未知'}，cell 版本：${observedCellRevision === null ? '未知' : `r${observedCellRevision}`}。`
    : null;
  if (publish.state === 'conflict') {
    const text = publish.message ?? `发布失败：cell 已是 r${publish.current ?? '?'}。刷新后草稿还在，请重新确认。`;
    return <Notice tone="warning" role="alert" title="版本冲突" action={{ label: '刷新', onClick: onRefresh }}>{text}{readback ? <div>{readback}</div> : null}</Notice>;
  }
  if (publish.state === 'unknown') {
    const title = publish.message?.startsWith('新目录 ')
      ? '新目录已保存，启动失败'
      : publish.message?.startsWith('会话恢复失败，已恢复原目录')
        ? '会话恢复失败，已恢复原目录'
        : '启动结果待核实';
    return (
      <Notice tone="warning" role="alert" title={title} action={{ label: '刷新', onClick: onRefresh }}>
        {publish.message ?? '请求已发出但没有收到结果，不会自动重发。刷新后核对 cell 当前版本。'}
        {readback ? <div>{readback}</div> : null}
      </Notice>
    );
  }
  return null;
}

function ModelRecoveryActions({ onRetryModel, onAbandonModel }: ReviewSheetProps['actions']) {
  return <>
    {onRetryModel ? <Button variant="primary" onClick={onRetryModel}>用同一请求重试</Button> : null}
    {onAbandonModel ? <Button variant="secondary" onClick={onAbandonModel}>放弃并返回修改</Button> : null}
  </>;
}

export function ReviewSheet({ review, publish, observedCwd, observedCellRevision, modelSaveBlocked, actions }: ReviewSheetProps) {
  if (review.kind === 'no-change') {
    return (
      <div className="agent-edit__review">
        <h2 className="agent-edit__review-title">没有改动</h2>
        <p className="agent-edit__lead">
          {review.revision === null ? '草稿是空的，不需要发布。' : `草稿和 cell 当前版本 r${review.revision} 一样，不需要发布。`}
        </p>
        <PublishState publish={publish} onRefresh={actions.onRefresh} observedCwd={observedCwd} observedCellRevision={observedCellRevision} />
        <div className="agent-edit__footer">
          {publish.state !== 'unknown' ? <Button variant="secondary" onClick={actions.onBackToEdit}>返回修改</Button>
            : <ModelRecoveryActions {...actions} />}
        </div>
      </div>
    );
  }
  const busy = publish.state === 'busy';
  const blocked = publish.state === 'conflict' || publish.state === 'unknown';
  return (
    <div className="agent-edit__review">
      <h2 className="agent-edit__review-title">{actions.onPublishAndStart ? '保存前确认' : '发布前确认'}</h2>
      {review.overlaps?.length ? (
        <Notice tone="warning" title="双方都修改了这些内容">
          {`${review.overlaps.join('、')}。草稿保留了你的改动，请核对。`}
        </Notice>
      ) : null}
      {review.groups.map((group) => (
        <section key={group.section} className="agent-edit__group" aria-label={group.title}>
          <h3 className="agent-edit__group-title">{group.title}</h3>
          <ul className="agent-edit__diff">
            {group.lines.map((line, index) => (
              <li key={`${line.label}:${index}`}>
                <span className="agent-edit__diff-label">{line.label}</span>
                <span className="agent-edit__diff-value">{line.value}</span>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {actions.onPublishAndStart && !blocked ? (
        <p className="agent-edit__note">启动成功后会回到对话，草稿不会自动发送。</p>
      ) : review.from !== null ? (
        <p className="agent-edit__note">
          {`当前 cell 版本为 r${review.from}。发布后会显示实际版本。如果版本冲突，草稿会保留，请刷新后重新确认。`}
        </p>
      ) : null}
      <PublishState publish={publish} onRefresh={actions.onRefresh} observedCwd={observedCwd} observedCellRevision={observedCellRevision} />
      {modelSaveBlocked && !blocked ? <Notice tone="warning" role="status">{modelSaveBlocked}</Notice> : null}
      <div className="agent-edit__footer">
        {actions.onPublishAndStart && !blocked ? (
          <>
            <Button variant="primary" loading={busy} disabled={modelSaveBlocked !== null} onClick={actions.onPublishAndStart}>保存并启动</Button>
            {actions.onPublish ? (
              <Button variant="secondary" disabled={busy || modelSaveBlocked !== null} onClick={actions.onPublish}>仅保存</Button>
            ) : null}
          </>
        ) : actions.onPublish && !blocked ? (
          <Button variant="primary" loading={busy} disabled={modelSaveBlocked !== null} onClick={actions.onPublish}>发布</Button>
        ) : null}
        {publish.state !== 'unknown' ? (
          <Button variant="secondary" disabled={busy} onClick={actions.onBackToEdit}>返回修改</Button>
        ) : <ModelRecoveryActions {...actions} />}
      </div>
    </div>
  );
}
