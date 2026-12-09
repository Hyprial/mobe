/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.3, owner decision #8):
 * - Each connection is one row 「from → to · 推送给你｜完成后交给｜需要帮助时问」 with the route on `user` rows;
 *   a row opens the connection editor.
 * - The empty state names where replies go: the adapter's default route when an adapter member exists, otherwise
 *   only mobe.
 * - 「＋ 添加连接」 requires a writable cell; when the draft has too few members the controller explains with a warning.
 *   Validity is the daemon's call on publish, so no rule from the cell parser is copied here.
 */
import { Button, EmptyState, ListRow } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditViewModel } from '../agent-edit-view-model';

export interface FlowSectionProps {
  readonly flow: AgentEditViewModel['flow'];
  readonly actions: Pick<AgentEditActions, 'onAddConnection' | 'onOpenConnection'>;
}

export function FlowSection({ flow, actions }: FlowSectionProps) {
  const { onOpenConnection, onAddConnection } = actions;
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">
        消息在成员之间怎么走：推送给你（发给你的消息同时推到接入的聊天）、完成后交给、需要帮助时问。
      </p>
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
    </div>
  );
}
