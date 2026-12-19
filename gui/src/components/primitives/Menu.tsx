/**
 * Decision record (GUI rework F, 2026-12-08):
 * - Menu is the content of the ＋ menu, the account menu and filter menus; the shell's popover frame positions
 *   it and closes it. Items call back and never navigate by themselves.
 * - ConfirmDialog wraps Dialog for the one-question confirmations (退出登录, 删除 Agent, 移除设备); the caller runs
 *   the action and passes `busy` while it is in flight.
 * - `confirmDisabled` lets the caller keep the dialog open with the confirm button off when the action cannot
 *   run now, so a click never does nothing silently (GUI rework P4, critic-509 m2, 2026-12-09).
 */
import { Fragment, useLayoutEffect, useRef, type KeyboardEvent, type ReactNode } from 'react';
import { Dialog } from './Dialog';
import { Icon, type IconName } from './Icon';
import { cx } from './types';

export interface MenuItem {
  readonly id: string;
  readonly label: string;
  readonly detail?: string;
  readonly icon?: IconName;
  readonly tone?: 'default' | 'danger';
  readonly separatorBefore?: boolean;
  readonly onSelect: () => void;
}

export interface MenuProps {
  readonly label: string;
  readonly items: readonly MenuItem[];
  readonly header?: ReactNode;
  readonly lead?: ReactNode;
  readonly autoFocus?: boolean;
  readonly className?: string;
}

export function Menu({ label, items, header, lead, autoFocus = false, className }: MenuProps) {
  const listRef = useRef<HTMLDivElement>(null);
  const focusOrigin = useRef<Element | null>(null);
  const hasItems = items.length > 0;
  useLayoutEffect(() => {
    focusOrigin.current = autoFocus ? document.activeElement : null;
  }, [autoFocus]);
  useLayoutEffect(() => {
    if (!autoFocus || !hasItems) return;
    if (focusOrigin.current && document.activeElement === focusOrigin.current) {
      listRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
    }
    focusOrigin.current = null;
  }, [autoFocus, hasItems]);
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const nodes = Array.from(listRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
    if (nodes.length === 0) return;
    event.preventDefault();
    const current = nodes.indexOf(document.activeElement as HTMLButtonElement);
    const step = event.key === 'ArrowDown' ? 1 : -1;
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? nodes.length - 1 : (current + step + nodes.length) % nodes.length;
    nodes[next]?.focus();
  };
  return (
    <div className={cx('ui-menu', className)}>
      {header ? <div className="ui-menu__header">{header}</div> : null}
      <div ref={listRef} role="menu" aria-label={label} onKeyDown={onKeyDown}>
        {lead ? <div className="ui-menu__lead">{lead}</div> : null}
        {lead && items.length > 0 ? <div role="separator" className="ui-menu__separator" /> : null}
        {items.map((item, index) => (
          <Fragment key={item.id}>
          {item.separatorBefore && index > 0 ? <div role="separator" className="ui-menu__separator" /> : null}
          <button
            type="button"
            role="menuitem"
            className={cx('ui-menu__item', item.tone === 'danger' && 'is-danger')}
            onClick={item.onSelect}
          >
            {item.icon ? <Icon name={item.icon} size="sm" /> : null}
            <span className="ui-menu__label">{item.label}</span>
            {item.detail ? <span className="ui-menu__detail">{item.detail}</span> : null}
          </button>
          </Fragment>
        ))}
      </div>
    </div>
  );
}

export interface ConfirmDialogProps {
  readonly open: boolean;
  readonly title: string;
  readonly body?: ReactNode;
  readonly confirmLabel: string;
  readonly cancelLabel?: string;
  readonly tone?: 'default' | 'danger';
  readonly busy?: boolean;
  readonly confirmDisabled?: boolean;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}

export function ConfirmDialog({
  open,
  title,
  body,
  confirmLabel,
  cancelLabel = '取消',
  tone = 'default',
  busy = false,
  confirmDisabled = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  return (
    <Dialog
      open={open}
      title={title}
      onClose={onCancel}
      actions={[
        { label: cancelLabel, onClick: onCancel, variant: 'secondary', disabled: busy },
        { label: confirmLabel, onClick: onConfirm, variant: tone === 'danger' ? 'danger' : 'primary', loading: busy, disabled: confirmDisabled },
      ]}
    >
      {body}
    </Dialog>
  );
}
