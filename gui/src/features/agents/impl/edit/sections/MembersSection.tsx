/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.2):
 * - Harness members and adapter members are listed apart; each row opens its editor.
 * - 「＋ 添加 harness 成员」 is rendered only when the model binding port backs it (§3.4); 「＋ 添加平台接入」 only when
 *   `adapter.list` is reachable. The entry picker appears only with two or more harness members.
 * - A read-only cell retains the member rows and entry label without controls that can change them.
 */
import { useId } from 'react';
import { Button, Chip, ListRow, Select } from '../../../../../components/primitives';
import { RUNTIME_LABEL, type AgentEditActions, type AgentEditViewModel } from '../agent-edit-view-model';

export interface MembersSectionProps {
  readonly members: AgentEditViewModel['members'];
  readonly readOnlyStructure: boolean;
  readonly actions: Pick<AgentEditActions, 'onAddHarness' | 'onAddAdapter' | 'onOpenMember' | 'onSetEntry'>;
}

export function MembersSection({ members, readOnlyStructure, actions }: MembersSectionProps) {
  const id = useId();
  const { onAddHarness, onAddAdapter, onOpenMember, onSetEntry } = readOnlyStructure ? {} : actions;
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">
        这个 Agent 由哪些部件组成：harness 成员负责思考和执行，平台接入把外部平台的消息接进来。多个 harness 时由入口成员先接消息。
      </p>
      <section className="agent-edit__group" aria-labelledby={`${id}-harness`}>
        <h2 id={`${id}-harness`} className="agent-edit__group-title">运行</h2>
        {members.harness.length === 0 ? <p className="agent-edit__empty">还没有 harness 成员</p> : null}
        {members.harness.map((row) => (
          <ListRow
            key={row.ref}
            title={row.ref}
            subtitle={`${row.kindLabel} · ${row.model ?? '未选模型'}${row.lastError ? ` · ${row.lastError}` : ''}`}
            meta={<span className={`agent-edit__runtime agent-edit__runtime--${row.runtime}`}>{RUNTIME_LABEL[row.runtime]}</span>}
            leading={<Chip label={row.isEntry ? 'harness · 入口' : 'harness'} />}
            onClick={onOpenMember ? () => onOpenMember(row.ref) : undefined}
          />
        ))}
        {onAddHarness ? (
          <Button variant="ghost" size="sm" onClick={onAddHarness}>＋ 添加 harness 成员</Button>
        ) : null}
      </section>
      {members.entry && onSetEntry ? (
        <section className="agent-edit__group" aria-labelledby={`${id}-entry`}>
          <h2 id={`${id}-entry`} className="agent-edit__group-title">入口</h2>
          <label className="agent-edit__label" htmlFor={`${id}-entry-select`}>入口成员</label>
          <Select
            id={`${id}-entry-select`}
            value={members.entry.value ?? ''}
            options={[
              { value: '', label: '选择入口成员', disabled: true },
              ...members.entry.options.map((ref) => ({ value: ref, label: ref })),
            ]}
            onValueChange={onSetEntry}
          />
        </section>
      ) : null}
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
        {onAddAdapter ? (
          <Button variant="ghost" size="sm" onClick={onAddAdapter}>＋ 添加平台接入</Button>
        ) : null}
      </section>
    </div>
  );
}
