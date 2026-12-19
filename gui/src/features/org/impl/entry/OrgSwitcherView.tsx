/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.2):
 * - The switcher is `PopoverFrame label="切换组织"` with the heading 「你所在的组织」. Rows follow tree order,
 *   with child status in the subtitle. The viewed row carries `aria-current` and the selected
 *   surface. A row's button is named by the organisation alone, its role subtitle is its description.
 * - 「管理」 is drawn only on rows the user owns; its accessible name carries the organisation so rows stay
 *   distinguishable. 「加入或创建组织」 sits after a divider and is absent when neither mode is offered.
 */
import { useId } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, IconButton, TruncatedText } from '../../../../components/primitives';
import { PopoverFrame } from '../../../../components/shell';
import type { OrgSwitcherRow } from './org-entry-view-model';
import { useOrgSwitcher, type OrgEntryShell, type OrgSwitcherController } from './use-org-entry-controller';
import './org-entry.css';

function SwitcherRow({ row, onSelect, onRoster, onManage }: {
  readonly row: OrgSwitcherRow;
  readonly onRoster?: (orgId: string) => void;
  readonly onSelect: (orgId: string) => void;
  readonly onManage?: (orgId: string) => void;
}) {
  const subtitleId = useId();
  return (
    <li
      className={row.current ? 'org-switcher__row org-switcher__row--current' : 'org-switcher__row'}
      data-org={row.id}
      data-depth={row.depth}
    >
      <Button
        variant="ghost"
        className="org-switcher__select"
        aria-label={row.name}
        leadingIcon={<Avatar subject={{ kind: 'org', name: row.name }} size={28} decorative />}
        aria-describedby={subtitleId}
        aria-current={row.current ? 'true' : undefined}
        onClick={() => onSelect(row.id)}
      >
        <span className="org-switcher__text">
          <TruncatedText className="org-switcher__name">{row.name}</TruncatedText>
          <span className="org-switcher__role" id={subtitleId}>
            {row.roleLabel}{row.depth > 0 && ' · 子组织'}
          </span>
        </span>
      </Button>
      {onRoster && <IconButton icon="gear" label={`组织名册 · ${row.name}`} onClick={() => onRoster(row.id)} />}
      {row.manageable && onManage ? (
        <Button
          variant="ghost"
          size="compact"
          className="org-switcher__manage"
          aria-label={`管理 ${row.name}`}
          onClick={() => onManage(row.id)}
        >
          管理
        </Button>
      ) : null}
    </li>
  );
}

export function OrgSwitcherView({ controller }: { readonly controller: OrgSwitcherController }) {
  const { rows, onSelect, onManage, onJoinOrCreate } = controller;
  return (
    <PopoverFrame
      label="切换组织"
      footer={onJoinOrCreate ? (
        <Button variant="ghost" size="sm" fullWidth onClick={onJoinOrCreate}>加入或创建组织</Button>
      ) : undefined}
    >
      <h2 className="org-switcher__heading">你所在的组织</h2>
      <ul className="org-switcher__list">
        {rows.map((row) => <SwitcherRow key={row.id} row={row} onSelect={onSelect} onRoster={controller.onRoster} onManage={onManage} />)}
      </ul>
    </PopoverFrame>
  );
}

/** The `org-switcher` popover wired to the shell. */
export function OrgSwitcherScreen({ shell, manage, roster }: { readonly shell: OrgEntryShell; readonly manage: boolean; readonly roster: boolean }) {
  return <OrgSwitcherView controller={useOrgSwitcher(shell, manage, roster)} />;
}
