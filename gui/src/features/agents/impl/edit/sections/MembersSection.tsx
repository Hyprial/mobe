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
import { RunSection } from './RunSection';

export interface MembersSectionProps {
  readonly creating: boolean;
  readonly members: AgentEditViewModel['members'];
  readonly run: AgentEditViewModel['run'];
  readonly readOnlyStructure: boolean;
  readonly actions: Pick<AgentEditActions, 'onAddHarness' | 'onOpenMember' | 'onSetEntry' | 'onCwd' | 'onStartAfterCreate' | 'onOpenDevice'>;
}

export function MembersSection({ creating, members, run, readOnlyStructure, actions }: MembersSectionProps) {
  const id = useId();
  const memberName = (ref: string) => {
    const row = members.harness.find((item) => item.ref === ref);
    return row?.isDefault ? '默认 harness' : `附加 harness · ${row?.displayName ?? ref}`;
  };
  const hasEntry = members.harness.some((row) => row.isEntry);
  const description = (row: AgentEditViewModel['members']['harness'][number]) => {
    const optional = row.isDefault && !row.isEntry && hasEntry;
    const model = row.model ?? (optional ? '非入口，可稍后配置' : '未选模型');
    return [row.kindLabel, model, row.lastError].filter(Boolean).join(' · ');
  };
  const { onAddHarness, onOpenMember, onSetEntry } = readOnlyStructure ? {} : actions;
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">
        {creating && members.harness.length === 1
          ? '创建后会列出默认 harness。附加 harness 先接收消息，无需再为默认 harness 选模型。'
          : '入口成员先接收消息，再按消息流向交给其他成员。'}
      </p>
      <section className="agent-edit__group" aria-labelledby={`${id}-harness`}>
        <h2 id={`${id}-harness`} className="agent-edit__group-title">harness</h2>
        {creating && <p className="agent-edit__note">
          可以使用本机已安装的工具和已接入的模型账号。请为新 Agent 单独选择工具和模型，不能直接复用其他 Agent 的 harness 配置或会话。
        </p>}
        {members.harness.length === 0 ? (
          <p className="agent-edit__empty">
            {creating ? '创建后可为默认 harness 选模型，也可以现在添加附加 harness。' : '还没有 harness'}
          </p>
        ) : null}
        {members.harness.map((row) => (
          <ListRow
            key={row.ref}
            title={memberName(row.ref)}
            subtitle={description(row)}
            meta={<span className={`agent-edit__runtime agent-edit__runtime--${row.runtime}`}>{row.waiting ?? RUNTIME_LABEL[row.runtime]}</span>}
            leading={<Chip label={`${row.isDefault ? '默认 harness' : '附加 harness'}${row.isEntry ? ' · 入口' : ''}`} />}
            onClick={onOpenMember ? () => onOpenMember(row.ref) : undefined}
          />
        ))}
        {onAddHarness ? (
          <Button variant="ghost" size="sm" onClick={onAddHarness}>＋ 添加 harness</Button>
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
              ...members.entry.options.map((ref) => ({ value: ref, label: memberName(ref) })),
            ]}
            onValueChange={onSetEntry}
          />
        </section>
      ) : null}
      <RunSection run={run} actions={actions} />
    </div>
  );
}
