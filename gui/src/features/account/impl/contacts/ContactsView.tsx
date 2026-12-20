/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, F v3 §9.1, §9.3, §9.4, §9.8):
 * - The page is a `ShellPage` titled 通讯录; the back control is the shell's. `data-page="contacts"` sits on the
 *   body's root and each group carries `data-contacts-group` for the browser helpers.
 * - 创建 Agent is the header action, shown only where the create page exists.
 * - A row is a `ListRow` button that opens the object panel; 发消息 sits beside it, never inside it, so pressing it
 *   does not open the panel.
 * - Each group draws its own loading, failure (with 重新读取) and empty state. With no organisation the member group
 *   says what it will show and offers 加入 / 创建组织 when the organisation dialog has a mode.
 */
import { useState, type ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, Dialog, EmptyState, ErrorState, ListRow, LoadingState, Notice } from '../../../../components/primitives';
import { MemberChatRecovery } from '../../../org';
import { ShellPage } from '../../../../components/shell';
import type { AvatarKey, ResolvedAvatar } from '../../../avatar';
import type { ContactRow, ContactsGroup } from './contacts-view-model';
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

function Rows({ rows, avatars, onOpen, onMessage }: {
  readonly rows: readonly ContactRow[];
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly onOpen: ContactsController['onOpen'];
  readonly onMessage?: ContactsController['onMessage'];
}) {
  const [remoteId, setRemoteId] = useState<string | null>(null);
  const selected = rows.find((row) => row.id === remoteId && row.remote);
  return <>
    <ul className="contacts__list">
      {rows.map((row) => {
        const avatar = avatars.get(row.avatarKey);
        const target = row.messageTarget;
        return (
          <li key={`${row.kind}:${row.id}`} className="contacts__row">
            <ListRow
              leading={<Avatar subject={{ kind: row.kind, name: row.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={32} decorative />}
              title={row.name}
              subtitle={row.subtitle}
              onClick={() => row.remote ? setRemoteId(row.id) : onOpen(row.panel)}
            />
            {target === undefined && row.kind === 'person' && onMessage && <span>成员身份尚未核验，暂时无法私聊</span>}
            {target && onMessage ? (
              <Button variant="secondary" size="sm" aria-label={`给 ${row.name} 发消息`} onClick={() => onMessage(row, target)}>
                发消息
              </Button>
            ) : row.kind === 'agent' && onMessage ? (
              <span className="contacts__message-unconfirmed">
                <Button variant="secondary" size="sm" disabled={row.kind === 'agent' && target == null} aria-label={`给 ${row.name} 发消息 · 状态未确认`} title="状态未确认">
                  发消息
                </Button>
                <span>状态未确认</span>
              </span>
            ) : null}
          </li>
        );
      })}
    </ul>
    {selected?.remote && (
      <Dialog open title={selected.name} onClose={() => setRemoteId(null)}>
        <p>所属账号 · {selected.remote.owner}</p>
        <p>设备 · {selected.remote.device}</p>
      </Dialog>
    )}
  </>;
}

function GroupBody({ group, loading, failed, empty, onRetry, children }: {
  readonly group: ContactsGroup;
  readonly loading: string;
  readonly failed: string;
  readonly empty: string;
  readonly onRetry: () => void;
  readonly children: ReactNode;
}) {
  switch (group.status) {
    case 'loading':
      return <LoadingState title={loading} />;
    case 'error':
      return <>
        <ErrorState title={failed} message={group.error ?? ''} retryable retryLabel="重新读取" onRetry={onRetry} />
        {group.rows.length > 0 ? children : null}
      </>;
    default:
      return group.rows.length === 0 ? <EmptyState title={empty} /> : <>{children}</>;
  }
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
                <ListRow title={name ?? user.owner ?? '访客'} subtitle={name ? user.owner : undefined} />
              </li>
            );
          })}
        </ul>
      ))}
    </section>
  );
}

export function ContactsView({ controller }: { readonly controller: ContactsController }) {
  const { model, avatars, addLocalUser } = controller;
  const [openedFor, setOpenedFor] = useState<AddLocalUser | null>(null);
  const { agents, members } = model;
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
        {agents.status !== 'unavailable' ? (
          <section className="contacts__group" aria-labelledby="contacts-agents" data-contacts-group="agents">
            <h2 id="contacts-agents" className="contacts__heading">Agent</h2>
            {controller.orgDirectoryPartial && <Notice tone="warning">部分组织的 Agent 列表尚未确认。</Notice>}
            <GroupBody group={agents} loading="正在读取 Agent" failed="Agent 读取失败"
              empty={controller.orgDirectoryPartial ? '没有已确认的 Agent' : '还没有 Agent'} onRetry={controller.onRetryAgents}>
              <Rows rows={agents.rows} avatars={avatars} onOpen={controller.onOpen} onMessage={controller.onMessage} />
            </GroupBody>
          </section>
        ) : null}
        {members.status !== 'unavailable' ? (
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
            ) : (
              <GroupBody group={members} loading="正在读取成员" failed="成员读取失败" empty="组织里还没有成员" onRetry={controller.onRetryMembers}>
                {controller.onMessage && members.rows.some(row => row.messageTarget === undefined) && (
                  <MemberChatRecovery
                    state={controller.memberRetryState}
                    issue={controller.memberIssue}
                    onRetry={controller.onRetryMembers}
                  />
                )}
                <Rows rows={members.rows} avatars={avatars} onOpen={controller.onOpen} onMessage={controller.onMessage} />
              </GroupBody>
            )}
          </section>
        ) : null}
        <LocalUsers state={controller.localUsers} onReload={controller.onReloadUsers} />
      </div>
      {openedFor && addLocalUser === openedFor && (
        <LocalUserDialog add={openedFor} onClose={() => setOpenedFor(null)} onRefresh={controller.onReloadUsers} />
      )}
    </ShellPage>
  );
}

export interface ContactsScreenProps extends ContactsSources {
  readonly shell: ContactsShell;
  readonly access: ContactsAccess;
}

export function ContactsScreen({ shell, access, ...sources }: ContactsScreenProps) {
  return <ContactsView controller={useContactsController(shell, sources, access)} />;
}
