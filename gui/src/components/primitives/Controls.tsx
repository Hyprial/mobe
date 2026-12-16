/**
 * Decision record (GUI rework F, 2026-12-08):
 * - Small shared controls the prototype uses everywhere: round toolbar buttons with an unread badge, switches,
 *   page tabs, tag chips and list rows. Pages pass state and callbacks; these hold no business state.
 * - An IconButton's label is its accessible name; a non-zero badge is added to the name ("通知，2 条未读").
 * - Tabs follow the WAI-ARIA tabs pattern with arrow-key movement; selection is reported, not kept.
 * - (P1, 2026-12-09, coordinator-approved) An IconButton may be `disabled`; it then carries the attribute and takes
 *   no clicks. Left out, it behaves as before.
 */
import { useRef, type KeyboardEvent, type MouseEventHandler, type ReactNode } from 'react';
import { Icon, type IconName } from './Icon';
import { cx } from './types';

export interface IconButtonProps {
  readonly icon: IconName;
  readonly label: string;
  readonly badge?: number;
  readonly pressed?: boolean;
  readonly expanded?: boolean;
  readonly controls?: string;
  readonly current?: boolean;
  readonly disabled?: boolean;
  readonly onClick?: MouseEventHandler<HTMLButtonElement>;
  readonly className?: string;
}

export function IconButton({ icon, label, badge = 0, pressed, expanded, controls, current, disabled, onClick, className }: IconButtonProps) {
  const name = badge > 0 ? `${label}，${badge} 条未读` : label;
  return (
    <button
      type="button"
      className={`ui-icon-button${className ? ` ${className}` : ''}`}
      aria-label={name}
      title={label}
      aria-pressed={pressed}
      aria-expanded={expanded}
      aria-controls={controls}
      aria-current={current ? 'page' : undefined}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon name={icon} size="sm" />
      {badge > 0 ? <span className="ui-icon-button__badge" aria-hidden="true">{badge > 99 ? '99+' : badge}</span> : null}
    </button>
  );
}

export interface SwitchProps {
  readonly label: string;
  readonly checked: boolean;
  readonly onChange: (checked: boolean) => void;
  readonly disabled?: boolean;
  readonly hideLabel?: boolean;
}

export function Switch({ label, checked, onChange, disabled = false, hideLabel = false }: SwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={hideLabel ? label : undefined}
      disabled={disabled}
      className="ui-switch"
      onClick={() => onChange(!checked)}
    >
      <span className="ui-switch__track" aria-hidden="true"><span className="ui-switch__thumb" /></span>
      {hideLabel ? null : <span className="ui-switch__label">{label}</span>}
    </button>
  );
}

export interface TabItem<T extends string> {
  readonly id: T;
  readonly label: string;
}

export interface TabsProps<T extends string> {
  readonly label: string;
  readonly value: T;
  readonly items: readonly TabItem<T>[];
  readonly onChange: (value: T) => void;
  readonly className?: string;
}

export function Tabs<T extends string>({ label, value, items, onChange, className }: TabsProps<T>) {
  const listRef = useRef<HTMLDivElement>(null);
  const move = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (step === 0 || items.length === 0) return;
    event.preventDefault();
    const next = items[(index + step + items.length) % items.length]!;
    onChange(next.id);
    listRef.current?.querySelector<HTMLButtonElement>(`[data-tab-id="${next.id}"]`)?.focus();
  };
  return (
    <div ref={listRef} role="tablist" aria-label={label} className={cx('ui-tabs', className)}>
      {items.map((item, index) => {
        const selected = item.id === value;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            data-tab-id={item.id}
            title={item.label}
            aria-selected={selected}
            tabIndex={selected ? 0 : -1}
            className="ui-tabs__tab"
            onClick={() => onChange(item.id)}
            onKeyDown={(event) => move(event, index)}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}

export function TruncatedText({ children, className }: { readonly children: ReactNode; readonly className?: string }) {
  return (
    <span
      className={cx('ui-truncate', className)}
      title={typeof children === 'string' ? children : undefined}
      ref={typeof children === 'string' ? undefined : element => {
        if (element) element.title = element.textContent;
      }}
    >
      {children}
    </span>
  );
}

export interface ChipProps {
  readonly label: string;
  readonly onRemove?: () => void;
  readonly onClick?: () => void;
}

export function Chip({ label, onRemove, onClick }: ChipProps) {
  return (
    <span className="ui-chip">
      {onClick ? <button type="button" className="ui-chip__label" onClick={onClick}><TruncatedText>{label}</TruncatedText></button>
        : <TruncatedText className="ui-chip__label">{label}</TruncatedText>}
      {onRemove ? (
        <button type="button" className="ui-chip__remove" aria-label={`移除 ${label}`} onClick={onRemove}>
          <Icon name="x" size="sm" />
        </button>
      ) : null}
    </span>
  );
}

export interface ListRowProps {
  readonly title: ReactNode;
  readonly titleSuffix?: ReactNode;
  readonly subtitle?: ReactNode;
  readonly meta?: ReactNode;
  readonly leading?: ReactNode;
  readonly trailing?: ReactNode;
  readonly badge?: number;
  readonly selected?: boolean;
  readonly onClick?: () => void;
  readonly className?: string;
}

export function ListRow({ title, titleSuffix, subtitle, meta, leading, trailing, badge = 0, selected = false, onClick, className }: ListRowProps) {
  const heading = <TruncatedText className="ui-list-row__title">{title}</TruncatedText>;
  const content = (
    <>
      {leading ? <span className="ui-list-row__leading">{leading}</span> : null}
      <span className="ui-list-row__text">
        {titleSuffix ? <span className="ui-list-row__heading">{heading}{titleSuffix}</span> : heading}
        {subtitle ? <TruncatedText className="ui-list-row__subtitle">{subtitle}</TruncatedText> : null}
      </span>
      {meta || trailing || badge > 0 ? (
        <span className="ui-list-row__end">
          {meta ? <span className="ui-list-row__meta">{meta}</span> : null}
          {badge > 0 ? (
            <span className="ui-list-row__badge">
              <span aria-hidden="true">{badge > 99 ? '99+' : badge}</span>
              <span className="ui-visually-hidden">{`，${badge} 条未读`}</span>
            </span>
          ) : null}
          {trailing}
        </span>
      ) : null}
    </>
  );
  const state = selected ? ' is-selected' : '';
  return onClick
    ? <button type="button" className={`ui-list-row${state}${className ? ` ${className}` : ''}`} aria-current={selected ? 'true' : undefined} onClick={onClick}>{content}</button>
    : <div className={cx('ui-list-row', state && 'is-selected', className)}>{content}</div>;
}
