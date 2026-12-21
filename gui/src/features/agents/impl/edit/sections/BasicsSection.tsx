/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.1, §1.5):
 * - 基础信息 holds the avatar, the display name, the responsibility cell parameter and the owner line.
 * - 「更换头像」 is rendered only when the avatar page is reachable; the responsibility field only while the view
 *   model carries it (null means the key is not declared, so the field is not shown).
 * - The organisation block of the prototype has no backend and is not rendered.
 */
import { useId } from 'react';
import { Avatar } from '../../../../../components/avatar';
import { Button, Field } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditViewModel } from '../agent-edit-view-model';

export interface BasicsSectionProps {
  readonly basics: AgentEditViewModel['basics'];
  readonly actions: Pick<AgentEditActions, 'onName' | 'onResponsibility' | 'onChangeAvatar'>;
}

export function BasicsSection({ basics, actions }: BasicsSectionProps) {
  const id = useId();
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">Agent 是一个身份，记忆和对话属于 Agent；harness 是它运行的 AI 程序，可以换，也可以有多个。</p>
      <div className="agent-edit__identity">
        <Avatar subject={basics.avatar} size={52} decorative />
        {actions.onChangeAvatar ? (
          <Button variant="secondary" size="sm" onClick={actions.onChangeAvatar}>更换头像</Button>
        ) : null}
      </div>
      <Field label="名字" htmlFor={`${id}-name`} required>
        <input
          id={`${id}-name`}
          type="text"
          value={basics.displayName}
          placeholder="例如：Ops"
          autoComplete="off"
          readOnly={!actions.onName}
          onChange={(event) => actions.onName?.(event.target.value)}
        />
      </Field>
      {basics.responsibility !== null ? (
        <Field label="职责" htmlFor={`${id}-duty`} error={basics.responsibilityError ?? undefined}>
          <textarea
            id={`${id}-duty`}
            rows={2}
            value={basics.responsibility}
            placeholder="一句话说明它负责什么"
            readOnly={!actions.onResponsibility}
            onChange={(event) => actions.onResponsibility?.(event.target.value)}
          />
        </Field>
      ) : null}
      <dl className="agent-edit__facts">
        <div>
          <dt>个人归属</dt>
          <dd>{basics.ownerName}</dd>
        </div>
      </dl>
    </div>
  );
}
