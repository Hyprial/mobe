/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.2, §8.3, §8.8; prototype screens 01–07):
 * - The sidebar is a pure view: the shell passes slot content, counts and callbacks; it reads no state.
 * - Toolbar: theme toggle, search, notifications, ＋ menu, collapse. Search and notifications appear only when
 *   a route module supplies their popover. Collapsed, only the tool buttons remain (plus expand).
 *   The collapse control is a desktop control: on a phone the sidebar is the home screen and has no
 *   collapsed state, so the control is not rendered there (`collapsible`).
 * - Middle: mobe card, organisation pill and recent list come from route modules; absent slots render nothing.
 *   When a module supplies the `org-switcher` popover the pill is its anchor, as the devices button is for
 *   `devices` (GUI rework line ruling, 2026-12-09); the pill itself stays the module's.
 * - Bottom: my account (avatar → account menu with 设置 and 退出本机登录), 动态, and the device button. The
 *   account menu's organisation line comes only from a slice (`sidebar.accountOrgLine`): without one the line is
 *   not drawn. The prototype's 「个人账号 · 还没有组织」 is demo copy and must not stand in for the user's facts. The device
 *   button opens the devices popover when a module supplies it, otherwise it opens the device page, and is
 *   absent when neither exists.
 * - The bell sits in the footer next to the account, as in the previous shell; with the sidebar collapsed the
 *   footer is not rendered and the bell moves into the toolbar.
 * - Unread: a positive number shows a count, `true` shows a dot; both are part of the accessible name.
 */
import type { ReactNode } from 'react';
import { Avatar, type MobeLook } from '../../components/avatar';
import { Button, Icon, IconButton, Menu, TruncatedText, type MenuItem } from '../../components/primitives';
import type { ShellPopover } from '../../state/routes';
import type { ResolvedTheme } from '../theme';
import { Anchored } from './Anchored';
import './shell.css';

export type Unread = number | boolean;

export interface SidebarAccount {
  readonly name: string;
  readonly image?: string | null;
  readonly look?: MobeLook | null;
  readonly orgLine: string | null;
  readonly onContacts?: () => void;
  readonly onSettings: () => void;
  readonly onLogout?: () => void;
}

export interface SidebarProps {
  readonly collapsed: boolean;
  readonly collapsible?: boolean;
  readonly onToggleCollapsed: () => void;
  readonly theme: ResolvedTheme;
  readonly onToggleTheme: () => void;
  readonly popover: ShellPopover | null;
  readonly onPopover: (popover: ShellPopover | null) => void;
  readonly hasPopover: (popover: ShellPopover) => boolean;
  readonly renderPopover: (popover: ShellPopover) => ReactNode;
  readonly notificationsUnread: Unread;
  readonly showBellInToolbar?: boolean;
  readonly plusItems: readonly MenuItem[];
  readonly mobeCard?: ReactNode;
  readonly orgPill?: ReactNode;
  readonly recents?: ReactNode;
  readonly account: SidebarAccount;
  readonly feed: { readonly shown: boolean; readonly current: boolean; readonly unread: Unread; readonly onOpen: () => void };
  readonly services?: { readonly current: boolean; readonly onOpen: () => void };
  readonly device: { readonly shown: boolean; readonly label: string | null; readonly current: boolean; readonly onOpen: () => void };
}

function unreadName(label: string, unread: Unread, dotText: string): string {
  if (typeof unread === 'number') return unread > 0 ? `${label}，${unread} 条未读` : label;
  return unread ? `${label}，${dotText}` : label;
}

export function Sidebar(props: SidebarProps) {
  const { collapsed, popover, onPopover, hasPopover, renderPopover } = props;
  const toggle = (target: ShellPopover) => onPopover(popover === target ? null : target);
  const close = () => onPopover(null);
  const notificationCount = typeof props.notificationsUnread === 'number' ? props.notificationsUnread : props.notificationsUnread ? 1 : 0;

  const toolbar = (
    <div className="app-sidebar__toolbar" role="toolbar" aria-label="工具">
      <IconButton
        icon={props.theme === 'dark' ? 'sun' : 'moon'}
        label={props.theme === 'dark' ? '切换到浅色' : '切换到深色'}
        onClick={props.onToggleTheme}
        className="app-sidebar__round"
      />
      {hasPopover('search') ? (
        <Anchored open={popover === 'search'} onClose={close} trigger={
          <IconButton icon="magnifying-glass" label="搜索" expanded={popover === 'search'} onClick={() => toggle('search')} className="app-sidebar__round" />
        }>{popover === 'search' ? renderPopover('search') : null}</Anchored>
      ) : null}
      {hasPopover('notifications') && props.showBellInToolbar ? (
        <Anchored open={popover === 'notifications'} onClose={close} trigger={
          <IconButton icon="bell" label="通知" badge={notificationCount} expanded={popover === 'notifications'}
            onClick={() => toggle('notifications')} className="app-sidebar__round" />
        }>{popover === 'notifications' ? renderPopover('notifications') : null}</Anchored>
      ) : null}
      {props.plusItems.length > 0 ? (
        <Anchored open={popover === 'plus'} onClose={close} trigger={
          <IconButton icon="plus" label="新建" expanded={popover === 'plus'} onClick={() => toggle('plus')} className="app-sidebar__round" />
        }>
          <Menu label="新建" items={props.plusItems} autoFocus />
        </Anchored>
      ) : null}
      {props.collapsible === false ? null : (
        <IconButton
          icon="sidebar"
          label={collapsed ? '展开侧栏' : '收起侧栏'}
          pressed={collapsed}
          onClick={props.onToggleCollapsed}
          className="app-sidebar__collapse"
        />
      )}
    </div>
  );

  if (collapsed) {
    return <nav className="app-sidebar app-sidebar--collapsed" aria-label="侧栏">{toolbar}</nav>;
  }

  const account = props.account;
  const accountMenuItems: MenuItem[] = [];
  if (account.onContacts) accountMenuItems.push({ id: 'contacts', label: '通讯录', icon: 'user', onSelect: account.onContacts });
  if (account.onLogout) accountMenuItems.push({ id: 'logout', label: '退出本机登录', icon: 'sign-out', onSelect: account.onLogout });
  const feedName = unreadName('动态', props.feed.unread, '有未读动态');
  const deviceName = props.device.label ? `设备：${props.device.label}` : '设备';

  return (
    <nav className="app-sidebar" aria-label="侧栏">
      {toolbar}
      <div className="app-sidebar__identity">
        {props.mobeCard}
        {hasPopover('org-switcher') ? (
          <Anchored open={popover === 'org-switcher'} onClose={close} trigger={props.orgPill}>
            {popover === 'org-switcher' ? renderPopover('org-switcher') : null}
          </Anchored>
        ) : props.orgPill}
      </div>
      <div className="app-sidebar__recents">{props.recents}</div>
      <div className="app-sidebar__footer">
        <Anchored open={popover === 'account'} onClose={close} placement="above-start" trigger={
          <Button variant="ghost" size="compact" className="app-sidebar__account" aria-label="我的账号"
            aria-haspopup="menu" aria-expanded={popover === 'account'} onClick={() => toggle('account')}>
            <Avatar subject={{ kind: 'person', name: account.name, image: account.image ?? null, look: account.look ?? null }} size={32} decorative />
          </Button>
        }>
          <Menu label="账号" items={accountMenuItems} className="app-account-menu" lead={
            <div className="app-account-menu__head">
              <Avatar subject={{ kind: 'person', name: account.name, image: account.image ?? null, look: account.look ?? null }} size={36} decorative />
              <div className="app-account-menu__who">
                <TruncatedText className="app-account-menu__name">{account.name}</TruncatedText>
                {account.orgLine ? <TruncatedText className="app-account-menu__line">{account.orgLine}</TruncatedText> : null}
              </div>
              <Button variant="ghost" size="compact" className="app-account-menu__settings" aria-label="用户设置" onClick={account.onSettings}>
                <Icon name="gear" size="sm" />
                <span>设置</span>
              </Button>
            </div>
          } autoFocus />
        </Anchored>
        {hasPopover('notifications') && !props.showBellInToolbar ? (
          <Anchored open={popover === 'notifications'} onClose={close} placement="above-start" trigger={
            <IconButton icon="bell" label="通知" badge={notificationCount} expanded={popover === 'notifications'}
              onClick={() => toggle('notifications')} className="app-sidebar__round app-sidebar__notifications" />
          }>{popover === 'notifications' ? renderPopover('notifications') : null}</Anchored>
        ) : null}
        {props.feed.shown ? (
          <Button
            variant="ghost"
            size="compact"
            className="app-sidebar__feed"
            aria-label={feedName}
            aria-current={props.feed.current ? 'page' : undefined}
            onClick={props.feed.onOpen}
          >
            <Icon name="sparkle" size="sm" />
            <span aria-hidden="true">动态</span>
            {typeof props.feed.unread === 'number' && props.feed.unread > 0 ? (
              <span className="app-sidebar__count" aria-hidden="true">{props.feed.unread > 99 ? '99+' : props.feed.unread}</span>
            ) : props.feed.unread === true ? <span className="app-sidebar__dot" aria-hidden="true" /> : null}
          </Button>
        ) : null}
        {props.services && <IconButton icon="plugs-connected" label="服务" current={props.services.current}
          onClick={props.services.onOpen} className="app-sidebar__round" />}
        {hasPopover('devices') ? (
          <Anchored open={popover === 'devices'} onClose={close} placement="above-start" trigger={
            <IconButton icon="devices" label={deviceName} expanded={popover === 'devices'}
              onClick={() => toggle('devices')} className="app-sidebar__round" />
          }>{popover === 'devices' ? renderPopover('devices') : null}</Anchored>
        ) : props.device.shown ? (
          <IconButton icon="devices" label={deviceName} current={props.device.current} onClick={props.device.onOpen} className="app-sidebar__round" />
        ) : null}
      </div>
    </nav>
  );
}
