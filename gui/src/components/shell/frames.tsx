/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.4, §8.4, §8.7):
 * - Frames the shell hands to pages: page frame with a title row, object panel frame, popover frame and the
 *   placeholder page. They carry no explanatory copy; a placeholder shows only the page name.
 * - The page frame shows the way back at every width, as in the prototype: 「返回对话」 in the title row of a
 *   desktop page (inventory screens 15, 31, 33), 「返回」 on a phone (screen 47). Where it goes and how it is
 *   named are decided by the shell through ShellLayoutContext, so pages never compute their own back target or
 *   wording. A page may pass `onBack` to override the target, and `backLabel` to name a target that is not the
 *   chat (a sub-page returning to its parent, e.g. 「返回设备」); without `backLabel` the wording is the shell's
 *   at that width: 「返回对话」 on a desktop, 「返回」 on a phone.
 * - The organisation pill inside object panels is rendered by whoever the shell registers (P3); without one it
 *   renders nothing.
 */
import { createContext, useContext, type ReactNode } from 'react';
import type { ObjectPanelSubject } from '../../state/routes';
import { IconButton } from '../primitives';

export interface ShellLayout {
  readonly compact: boolean;
  readonly back: (() => void) | null;
  readonly backLabel: '返回对话' | '返回' | '返回建群';
}

export const ShellLayoutContext = createContext<ShellLayout>({ compact: false, back: null, backLabel: '返回对话' });

export function useShellLayout(): ShellLayout {
  return useContext(ShellLayoutContext);
}

export function ShellBackButton({ onBack, label }: { readonly onBack?: () => void; readonly label?: string }) {
  const layout = useShellLayout();
  const target = onBack ?? layout.back;
  if (!target) return null;
  return <IconButton icon="arrow-left" label={label ?? layout.backLabel} onClick={target} className="ui-shell-back" />;
}

export interface ShellPageProps {
  readonly title: ReactNode;
  readonly titleAlign?: 'start' | 'center';
  readonly focusTitle?: boolean;
  readonly actions?: ReactNode;
  readonly onBack?: () => void;
  readonly backLabel?: string;
  readonly children?: ReactNode;
  readonly className?: string;
}

function focusHeading(heading: HTMLHeadingElement | null) {
  heading?.focus();
}

export function ShellPage({ title, titleAlign = 'start', focusTitle = false, actions, onBack, backLabel, children, className }: ShellPageProps) {
  return (
    <section className={['ui-shell-page', className].filter(Boolean).join(' ')} aria-label={typeof title === 'string' ? title : undefined}>
      <header className={`ui-shell-page__header ui-shell-page__header--${titleAlign}`}>
        <ShellBackButton onBack={onBack} label={backLabel} />
        {typeof title === 'string' ? (
          <h1 className="ui-shell-page__title ui-truncate" title={title} tabIndex={focusTitle ? -1 : undefined} ref={focusTitle ? focusHeading : undefined}>{title}</h1>
        ) : <div className="ui-shell-page__title">{title}</div>}
        {actions ? <div className="ui-shell-page__actions">{actions}</div> : null}
      </header>
      <div className="ui-shell-page__body">{children}</div>
    </section>
  );
}

export function PlaceholderPage({ title }: { readonly title: string }) {
  return <ShellPage title={title} className="ui-shell-page--placeholder" />;
}

export interface ObjectPanelFrameProps {
  readonly title: string;
  readonly onClose: () => void;
  readonly header?: ReactNode;
  readonly actions?: ReactNode;
  readonly tabs?: ReactNode;
  readonly children?: ReactNode;
}

export function ObjectPanelFrame({ title, onClose, header, actions, tabs, children }: ObjectPanelFrameProps) {
  return (
    <aside className="ui-object-panel" aria-label={title}>
      <div className="ui-object-panel__bar">
        <IconButton icon="x" label="关闭面板" onClick={onClose} />
        {actions ? <div className="ui-object-panel__actions">{actions}</div> : null}
      </div>
      <div className="ui-object-panel__head">
        {header ?? <h2 className="ui-object-panel__title">{title}</h2>}
      </div>
      {tabs ? <div className="ui-object-panel__tabs">{tabs}</div> : null}
      <div className="ui-object-panel__body">{children}</div>
    </aside>
  );
}

export interface PopoverFrameProps {
  readonly label: string;
  readonly footer?: ReactNode;
  readonly children?: ReactNode;
}

export function PopoverFrame({ label, footer, children }: PopoverFrameProps) {
  return (
    <div className="ui-popover-frame" role="group" aria-label={label}>
      <div className="ui-popover-frame__body">{children}</div>
      {footer ? <div className="ui-popover-frame__footer">{footer}</div> : null}
    </div>
  );
}

export type ObjectOrgPillRenderer = (subject: ObjectPanelSubject) => ReactNode;

export const ObjectOrgPillContext = createContext<ObjectOrgPillRenderer | null>(null);

export function ObjectOrgPill({ subject }: { readonly subject: ObjectPanelSubject }) {
  const render = useContext(ObjectOrgPillContext);
  return render ? <>{render(subject)}</> : null;
}
