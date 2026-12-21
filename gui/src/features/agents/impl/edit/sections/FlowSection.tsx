/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.3, owner decision #8):
 * - Each connection is one row 「from → to · 推送给你｜完成后交给｜需要帮助时问」 with the route on `user` rows;
 *   a row opens the connection editor.
 * - The empty state names where replies go: the adapter's default route when an adapter member exists, otherwise
 *   only mobe.
 * - 「＋ 添加连接」 requires a writable cell; when the draft has too few members the controller explains with a warning.
 *   Validity is the daemon's call on publish, so no rule from the cell parser is copied here.
 */
import { useId } from 'react';
import { Button, Chip, EmptyState, ListRow } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditViewModel } from '../agent-edit-view-model';

export interface FlowSectionProps {
  readonly flow: AgentEditViewModel['flow'];
  readonly members: AgentEditViewModel['members'];
  readonly actions: Pick<AgentEditActions, 'onAddAdapter' | 'onAddConnection' | 'onOpenConnection' | 'onOpenMember'>;
}

export function FlowSection({ flow, members, actions }: FlowSectionProps) {
  const id = useId();
  const { onAddAdapter, onAddConnection, onOpenConnection, onOpenMember } = actions;
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">平台接入负责连接外部平台，消息流向决定 Agent 如何处理收到的消息。</p>
      <section className="agent-edit__group" aria-labelledby={`${id}-adapters`}>
        <h2 id={`${id}-adapters`} className="agent-edit__group-title">平台接入</h2>
        {members.adapters.length === 0 ? <p className="agent-edit__empty">还没有平台接入</p> : null}
        {members.adapters.map((row) => (
          <ListRow
            key={row.ref}
            title={row.ref}
            subtitle={`${row.adapterName} · ${row.route ?? '默认路由'}${row.online === false ? ' · 离线' : ''}`}
            leading={<Chip label="平台接入" />}
            onClick={onOpenMember ? () => onOpenMember(row.ref) : undefined}
          />
        ))}
        {onAddAdapter ? <Button variant="ghost" size="sm" onClick={onAddAdapter}>＋ 添加平台接入</Button> : null}
      </section>
      <section className="agent-edit__group" aria-labelledby={`${id}-flow`}>
        <h2 id={`${id}-flow`} className="agent-edit__group-title">消息流向</h2>
        {flow.connections.length === 0 ? (
          <EmptyState title="还没有连接" description={flow.emptyHint} />
        ) : (
          <div className="agent-edit__list">
            {flow.connections.map((row) => (
              <ListRow key={`${row.index}:${row.label}`} title={row.label} onClick={onOpenConnection ? () => onOpenConnection(row.index) : undefined} />
            ))}
          </div>
        )}
        {onAddConnection ? <Button variant="ghost" size="sm" onClick={onAddConnection}>＋ 添加连接</Button> : null}
      </section>
    </div>
  );
}
