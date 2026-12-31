/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, F v3 §9.1, §9.3, §9.4, §9.8):
 * - The page is a `ShellPage` titled 通讯录; the back control is the shell's. `data-page="contacts"` sits on the
 *   body's root and each group carries `data-contacts-group` for the browser helpers.
 * - 创建 Agent is the header action, shown only where the create page exists.
 * - A row opens the object panel or, for a remote Agent, a read-only identity dialog. If the local directory
 *   subsequently confirms the selected Agent, the same selection moves to the object panel. 发消息 is separate.
 * - Each group draws its own loading, failure (with 重新读取) and empty state. With no organisation the member group
 *   says what it will show and offers 加入 / 创建组织 when the organisation dialog has a mode.
 */
import { useLayoutEffect, useState, type ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, Dialog, EmptyState, ErrorState, ListRow, LoadingState, Notice } from '../../../../components/primitives';
import { readableName, unnamedPerson } from '../../../../lib/user-address';
import { WaitingNotice } from '../../../agents';
import { MemberChatRecovery } from '../../../org';
import { ShellPage } from '../../../../components/shell';
import type { AvatarKey, ResolvedAvatar } from '../../../avatar';
import { searchContacts, type ContactRow, type ContactsGroup } from './contacts-view-model';
import { localUserName, type AddLocalUser } from './contact-users';
import { LocalUserDialog } from './LocalUserDialog';
import {
  useContactsController,
  type ContactsAccess,
  type ContactsController,
  type ContactsShell,
  type ContactsSources,
} from './use-contacts-controller';
import './contacts.css';

export const NO_ORG_MEMBERS = '加入组织后，这里会显示 OrgFS 空间中可达的成员。';

function Rows({ rows, avatars, onOpen, onMessage, onChooseModel }: {
  readonly rows: readonly ContactRow[];
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly onOpen: (row: ContactRow) => void;
  readonly onMessage?: ContactsController['onMessage'];
  readonly onChooseModel?: ContactsController['onChooseModel'];
}) {
  return (
    <ul className="contacts__list">
      {rows.map((row) => {
        const avatar = avatars.get(row.avatarKey);
        const target = row.messageTarget;
        const noTarget = target === undefined ? '消息地址尚未确认' : '没有可发消息的地址';
        return (
          <li key={`${row.kind}:${row.id}`} className="contacts__row">
            <ListRow
              leading={<Avatar subject={{ kind: row.kind, name: row.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={32} decorative />}
              title={row.name}
              subtitle={row.subtitle}
              onClick={() => onOpen(row)}
            />
            {target === undefined && row.kind === 'person' && onMessage && <span>成员身份尚未核验，暂时无法私聊</span>}
            {target && onMessage ? (
              <Button variant="secondary" size="sm" aria-label={`给 ${row.name} 发消息`} onClick={() => onMessage(row, target)}>
                发消息
              </Button>
            ) : row.kind === 'agent' && onMessage ? (
              <span className="contacts__message-unconfirmed">
                <Button variant="secondary" size="sm" disabled={row.kind === 'agent' && target == null} aria-label={`给 ${row.name} 发消息 · ${noTarget}`} title={noTarget}>
                  发消息
                </Button>
                <span>{noTarget}</span>
              </span>
            ) : null}
            {row.kind === 'agent' && !row.remote && (
              <span className="contacts__provider">所属账号 · {row.account ? `@${row.account}` : '账号未确认'}</span>
            )}
            {row.waiting && <WaitingNotice text={row.waiting.text} command={row.waiting.command}
              onChooseModel={onChooseModel && (() => onChooseModel(row.id))} />}
          </li>
        );
      })}
    </ul>
  );
}

function GroupBody({ group, loading, failed, empty, onRetry, retrying, children }: {
  readonly group: ContactsGroup;
  readonly loading: string;
  readonly failed: string;
  readonly empty: string;
  readonly onRetry: () => void;
  readonly retrying?: boolean;
  readonly children: ReactNode;
}) {
  const hasRows = group.rows.length > 0;
  return <>
    {group.status === 'loading' ? <LoadingState title={loading} />
      : group.status === 'error' ? <ErrorState title={failed} message={retrying ? loading : group.error ?? ''}
        retryable retryLabel="重新读取" onRetry={() => { if (!retrying) onRetry(); }} />
        : !hasRows ? <EmptyState title={empty} /> : null}
    {hasRows ? children : null}
  </>;
}

function LocalUsers({ state, onReload }: {
  readonly state: ContactsController['localUsers'];
  readonly onReload: () => void;
}) {
  if (state.status === 'unavailable') return null;
  return (
    <section className="contacts__group" aria-labelledby="contacts-local-users" data-contacts-group="local-users">
      <h2 id="contacts-local-users" className="contacts__heading">本地用户</h2>
      {state.status === 'loading' && <LoadingState title="正在读取本地用户" />}
      {state.status === 'error' && <ErrorState title="本地用户读取失败" message="请重新读取本地用户目录。" retryable retryLabel="重新读取" onRetry={onReload} />}
      {state.status === 'ready' && (state.rows.length === 0 ? <EmptyState title="还没有本地用户" /> : (
        <ul className="contacts__list">
          {state.rows.map((user) => {
            const name = localUserName(user);
            return (
              <li key={user.userKey}>
                <ListRow title={name ?? (user.owner ? readableName(user.owner) ?? unnamedPerson(user.owner) : '访客')} subtitle={name ? readableName(user.owner) : undefined} />
              </li>
            );
          })}
        </ul>
      ))}
    </section>
  );
}

type RenderRemoteAgentDetails = (agent: Pick<ContactRow, 'id' | 'name'> & { readonly owner: string }) => ReactNode;

const filters = [
  ['all', '全部'],
  ['person', '只看成员'],
  ['agent', '只看 Agent'],
] as const;

export function ContactsView({ controller, renderRemoteAgentDetails }: {
  readonly controller: ContactsController;
  readonly renderRemoteAgentDetails?: RenderRemoteAgentDetails;
}) {
  const { model, avatars, addLocalUser, onOpen } = controller;
  const [openedFor, setOpenedFor] = useState<AddLocalUser | null>(null);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<typeof filters[number][0]>('all');
  const [selection, setSelection] = useState<ContactRow | null>(null);
  const agents = searchContacts(model.agents, query);
  const members = searchContacts(model.members, query);
  const searching = !!query.trim();
  const selectedAgent = controller.memberIssue ? null : selection && agents.rows.find(row => row.id === selection.id && row.account === selection.account
    && (!row.remote || (row.remote.orgId === selection.remote?.orgId && row.remote.device === selection.remote.device)));
  useLayoutEffect(() => {
    if (!selection || selectedAgent?.remote) return;
    setSelection(null);
    if (selectedAgent) onOpen(selectedAgent.panel);
  }, [selection, selectedAgent, onOpen]);

  function openContact(row: ContactRow) {
    if (row.remote) setSelection(row);
    else onOpen(row.panel);
  }

  return (
    <ShellPage
      title="通讯录"
      className="contacts"
      actions={controller.onCreateAgent || addLocalUser ? <>
        {controller.onCreateAgent && <Button onClick={controller.onCreateAgent}>创建 Agent</Button>}
        {addLocalUser && <Button variant="secondary" onClick={() => setOpenedFor(() => addLocalUser)}>新增本地用户</Button>}
      </> : undefined}
    >
      <div className="contacts__body" data-page="contacts">
        <div className="contacts__filters">
          <input className="ui-native-control" type="search" aria-label="搜索通讯录" placeholder="搜索显示名或账号"
            value={query} autoComplete="off" onChange={event => setQuery(event.target.value)} />
          {filters.map(([kind, label]) => (
            <Button key={kind} size="sm" variant={filter === kind ? 'primary' : 'secondary'}
              aria-pressed={filter === kind} onClick={() => setFilter(kind)}>{label}</Button>
          ))}
        </div>
        {filter !== 'person' && agents.status !== 'unavailable' ? (
          <section className="contacts__group" aria-labelledby="contacts-agents" data-contacts-group="agents">
            <h2 id="contacts-agents" className="contacts__heading">Agent</h2>
            {controller.orgDirectoryPartial && <>
              <Notice tone="warning">部分组织的 Agent 列表尚未确认。</Notice>
              <Button size="sm" variant="secondary" onClick={controller.onRetryDirectory}>重新读取组织 Agent</Button>
            </>}
            <GroupBody group={agents} loading="正在读取 Agent" failed="Agent 读取失败"
              empty={controller.orgDirectoryPartial ? '没有已确认的 Agent' : searching ? '没有匹配的 Agent' : '还没有 Agent'}
              onRetry={controller.onRetryAgents} retrying={controller.retryingAgents}>
              <Rows rows={agents.rows} avatars={avatars} onOpen={openContact} onMessage={controller.onMessage}
                onChooseModel={controller.onChooseModel} />
            </GroupBody>
          </section>
        ) : null}
        {filter !== 'agent' && members.status !== 'unavailable' ? (
          <section className="contacts__group" aria-labelledby="contacts-members" data-contacts-group="members">
            <h2 id="contacts-members" className="contacts__heading">
              {members.orgName === null ? '成员' : `成员 · ${members.orgName}`}
            </h2>
            {members.status === 'no-org' ? (
              <EmptyState
                title="还没有组织"
                description={NO_ORG_MEMBERS}
                action={controller.onJoinOrCreate ? { label: '加入 / 创建组织', onClick: controller.onJoinOrCreate } : undefined}
              />
            ) : controller.memberIssue ? (
              <MemberChatRecovery state={controller.memberRetryState} issue={controller.memberIssue} onRetry={controller.onRetryMembers} />
            ) : (
              <GroupBody group={members} loading="正在读取成员" failed="成员读取失败"
                empty={searching ? '没有匹配的成员' : '组织里还没有成员'} onRetry={controller.onRetryMembers}>
                {controller.onMessage && members.rows.some(row => row.messageTarget === undefined) && (
                  <MemberChatRecovery
                    state={controller.memberRetryState}
                    onRetry={controller.onRetryMembers}
                  />
                )}
                <Rows rows={members.rows} avatars={avatars} onOpen={openContact} onMessage={controller.onMessage} />
              </GroupBody>
            )}
          </section>
        ) : null}
        {filter === 'all' && !searching && <LocalUsers state={controller.localUsers} onReload={controller.onReloadUsers} />}
      </div>
      {selectedAgent?.remote && (
        <Dialog open title={selectedAgent.name} onClose={() => setSelection(null)}>
          <p>所属账号 · {selectedAgent.account || '账号未确认'}</p>
          <p>所属组织 · {selectedAgent.remote.orgName}</p>
          <p>设备 · {selectedAgent.remote.device}</p>
          <p>{selectedAgent.remote.role ? `职责 · ${selectedAgent.remote.role}` : '职责未确认'}</p>
          <p>消息权限 · {selectedAgent.messageTarget ? '可发消息' : selectedAgent.messageTarget === null ? '不可发消息' : '未确认'}</p>
          {renderRemoteAgentDetails?.({ id: selectedAgent.id, name: selectedAgent.name, owner: selectedAgent.account })}
        </Dialog>
      )}
      {openedFor && addLocalUser === openedFor && (
        <LocalUserDialog add={openedFor} onClose={() => setOpenedFor(null)} onRefresh={controller.onReloadUsers} />
      )}
    </ShellPage>
  );
}

export interface ContactsScreenProps extends ContactsSources {
  readonly shell: ContactsShell;
  readonly access: ContactsAccess;
  readonly renderRemoteAgentDetails?: RenderRemoteAgentDetails;
}

export function ContactsScreen({ shell, access, renderRemoteAgentDetails, ...sources }: ContactsScreenProps) {
  return <ContactsView controller={useContactsController(shell, sources, access)} renderRemoteAgentDetails={renderRemoteAgentDetails} />;
}
