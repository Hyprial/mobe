/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3):
 * - The overview, members, sub-organisations and machines tabs. Rows use F's `ListRow` and `Avatar`; a row's
 *   发消息 is its own button and is absent on my own row and when no chat target or chat page exists.
 * - Write entries (编辑组织) render only for an owner; a member sees the same lists without them.
 * - Prototype subtitles without a data source (「设计」「产品部」) are not drawn.
 */
import { Avatar } from '../../../../components/avatar';
import { Button, ListRow, Notice } from '../../../../components/primitives';
import type { AvatarKey, ResolvedAvatar } from '../../../avatar';
import type { OrgTab } from '../../../../state/routes';
import type { AgentRow, MachinesModel, PersonRow, StatCard, SubOrgRow } from './org-overview-view-model';
import { agentAvatarKey, personAvatarKey } from './use-org-overview-controller';

type Avatars = ReadonlyMap<AvatarKey, ResolvedAvatar>;

function MessageButton({ name, target, pending = false, onMessage }: {
  readonly name: string;
  readonly target: string | null | undefined;
  readonly pending?: boolean;
  readonly onMessage?: (targetUri: string | undefined) => void;
}) {
  if (target === null || !onMessage) return null;
  if (target === undefined) return <span>成员身份尚未核验，暂时无法私聊</span>;
  return (
    <Button variant="secondary" size="sm" loading={pending} aria-label={`给 ${name} 发消息`} onClick={() => onMessage(target)}>
      发消息
    </Button>
  );
}

function PersonRows({ people, avatars, onMessage }: {
  readonly people: readonly PersonRow[];
  readonly avatars: Avatars;
  readonly onMessage?: (targetUri: string | undefined) => void;
}) {
  return (
    <>
      {people.map((person) => {
        const avatar = avatars.get(personAvatarKey(person.owner));
        return (
          <li key={person.id}>
            <ListRow
              leading={<Avatar subject={{ kind: 'person', name: person.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={32} decorative />}
              title={person.name}
              subtitle={person.isMe ? `${person.subtitle} · 我` : person.subtitle}
              trailing={<MessageButton name={person.name} target={person.target} pending={person.chatPending} onMessage={onMessage} />}
            />
          </li>
        );
      })}
    </>
  );
}

function AgentRows({ agents, avatars, onMessage }: {
  readonly agents: readonly AgentRow[];
  readonly avatars: Avatars;
  readonly onMessage?: (targetUri: string | undefined) => void;
}) {
  return (
    <>
      {agents.map((agent) => {
        const avatar = avatars.get(agentAvatarKey(agent.id));
        return (
          <li key={agent.id}>
            <ListRow
              leading={<Avatar subject={{ kind: 'agent', name: agent.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={32} decorative />}
              title={agent.name}
              subtitle={agent.subtitle}
              trailing={<MessageButton name={agent.name} target={agent.target} onMessage={onMessage} />}
            />
          </li>
        );
      })}
    </>
  );
}

function TabActions({ onManage, onInvite }: { readonly onManage?: () => void; readonly onInvite?: () => void }) {
  if (!onManage && !onInvite) return null;
  return (
    <div className="org-overview__actions">
      {onManage ? <Button variant="secondary" size="sm" onClick={onManage}>编辑组织</Button> : null}
      {onInvite ? <Button variant="secondary" size="sm" onClick={onInvite}>邀请成员</Button> : null}
    </div>
  );
}

export function OverviewTab({ stats, people, agents, avatars, onMessage }: {
  readonly stats: readonly StatCard[];
  readonly people: readonly PersonRow[] | null;
  readonly agents: readonly AgentRow[] | null;
  readonly avatars: Avatars;
  readonly onMessage?: (targetUri: string | undefined) => void;
}) {
  const empty = (people?.length ?? 0) + (agents?.length ?? 0) === 0;
  return (
    <>
      <ul className="org-stats">
        {stats.map((stat) => (
          <li key={stat.key} className="org-stat">
            <strong className="org-stat__value">{stat.value}</strong>
            <span className="org-stat__label">{stat.label}</span>
            {stat.note ? <span className="org-stat__note">{stat.note}</span> : null}
          </li>
        ))}
      </ul>
      <h2 className="org-overview__heading">成员与 Agent</h2>
      {empty ? <p className="org-overview__empty">还没有可显示的成员或 Agent。</p> : (
        <ul className="org-overview__list">
          <PersonRows people={people ?? []} avatars={avatars} onMessage={onMessage} />
          <AgentRows agents={agents ?? []} avatars={avatars} onMessage={onMessage} />
        </ul>
      )}
    </>
  );
}

export function MembersTab({ people, avatars, onMessage, onManage, onInvite }: {
  readonly people: readonly PersonRow[];
  readonly avatars: Avatars;
  readonly onMessage?: (targetUri: string | undefined) => void;
  readonly onManage?: () => void;
  readonly onInvite?: () => void;
}) {
  return (
    <>
      <TabActions onManage={onManage} onInvite={onInvite} />
      <ul className="org-overview__list">
        <PersonRows people={people} avatars={avatars} onMessage={onMessage} />
      </ul>
    </>
  );
}

export function SubOrgsTab({ rows, onOpen, onManage }: {
  readonly rows: readonly SubOrgRow[];
  readonly onOpen: (orgId: string) => void;
  readonly onManage?: () => void;
}) {
  return (
    <>
      <TabActions onManage={onManage} />
      {rows.length === 0 ? <p className="org-overview__empty">还没有你已加入的子组织。</p> : (
        <ul className="org-overview__list">
          {rows.map((row) => (
            <li key={row.id}>
              <ListRow
                leading={<Avatar subject={{ kind: 'org', name: row.name }} size={32} decorative />}
                title={row.name}
                subtitle={row.subtitle}
                onClick={() => onOpen(row.id)}
              />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export function MachinesTab({ machines, onOpenOrg }: {
  readonly machines: MachinesModel;
  readonly onOpenOrg: (orgId: string, tab?: OrgTab) => void;
}) {
  if (machines.kind === 'root') {
    return (
      <Notice
        tone="info"
        action={{ label: `查看 ${machines.rootName} 的机器`, onClick: () => onOpenOrg(machines.rootId, 'machines') }}
      >
        {`设备在根组织 ${machines.rootName} 管理`}
      </Notice>
    );
  }
  if (machines.rows.length === 0) return <p className="org-overview__empty">还没有机器记录。</p>;
  return (
    <ul className="org-overview__list">
      {machines.rows.map((row) => (
        <li key={row.id}>
          <ListRow title={row.name} subtitle={row.subtitle} />
        </li>
      ))}
    </ul>
  );
}
