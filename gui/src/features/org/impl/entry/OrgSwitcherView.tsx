/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.2):
 * - The switcher is `PopoverFrame label="切换组织"` with the heading 「你所在的组织」. Rows follow tree order.
 *   The viewed row carries `aria-current` and the selected surface. A row's button is named by the organisation
 *   alone, its role subtitle is its description.
 * - 「管理」 is drawn only on rows the user owns; its accessible name carries the organisation so rows stay
 *   distinguishable. 「加入或创建组织」 sits after a divider and is absent when neither mode is offered.
 * Decision record (#1342 batch 1b, 2026-12-20):
 * - A row followed by deeper rows has a disclosure button before its select button, named 「<组织> 的子组织」
 *   whatever its state, with `aria-expanded` and `aria-controls` naming every descendant row. Rows start expanded;
 *   the open/closed set is local presentation state, derived from the flat rows' depth, never written anywhere.
 *   A collapsed ancestor hides all its descendants, including the viewed row. A list without sub-organisations
 *   keeps the earlier row DOM and columns: no chevron column and no placeholder.
 * - Hierarchy is drawn by weight, muted ink and the chevron column, not by indenting: every row keeps the same
 *   avatar, title, roster and manage columns. A child's description adds 「<父组织> 的子组织」 for assistive tech.
 */
import { useId, useState } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, IconButton, TruncatedText } from '../../../../components/primitives';
import { PopoverFrame } from '../../../../components/shell';
import type { OrgSwitcherRow } from './org-entry-view-model';
import { useOrgSwitcher, type OrgEntryShell, type OrgSwitcherController } from './use-org-entry-controller';
import './org-entry.css';

interface TreeRow {
  readonly row: OrgSwitcherRow;
  readonly descendants: readonly string[];
  readonly parentName: string | null;
  readonly hidden: boolean;
}

function treeRows(rows: readonly OrgSwitcherRow[], collapsed: ReadonlySet<string>): readonly TreeRow[] {
  let hideBelow: number | null = null;
  return rows.map((row, index) => {
    const descendants: string[] = [];
    for (const next of rows.slice(index + 1)) {
      if (next.depth <= row.depth) break;
      descendants.push(next.id);
    }
    const parent = rows.slice(0, index).reverse().find((before) => before.depth < row.depth);
    const hidden = hideBelow !== null && row.depth > hideBelow;
    if (!hidden) hideBelow = collapsed.has(row.id) && descendants.length > 0 ? row.depth : null;
    return { row, descendants, parentName: row.depth > 0 && parent ? parent.name : null, hidden };
  });
}

function SwitcherRow({ item, tree, rowId, expanded, onToggle, onSelect, onRoster, onManage }: {
  readonly item: TreeRow;
  readonly tree: boolean;
  readonly rowId: (orgId: string) => string;
  readonly expanded: boolean;
  readonly onToggle: (orgId: string) => void;
  readonly onRoster?: (orgId: string) => void;
  readonly onSelect: (orgId: string) => void;
  readonly onManage?: (orgId: string) => void;
}) {
  const { row, descendants, parentName, hidden } = item;
  const subtitleId = useId();
  const parentHintId = useId();
  return (
    <li
      id={rowId(row.id)}
      className={row.current ? 'org-switcher__row org-switcher__row--current' : 'org-switcher__row'}
      data-org={row.id}
      data-depth={row.depth}
      hidden={hidden}
    >
      {descendants.length > 0 ? (
        <IconButton
          icon="caret-right"
          className="org-switcher__toggle"
          label={`${row.name} 的子组织`}
          expanded={expanded}
          controls={descendants.map(rowId).join(' ')}
          onClick={() => onToggle(row.id)}
        />
      ) : tree && <span className="org-switcher__lead" aria-hidden="true" />}
      <Button
        variant="ghost"
        className="org-switcher__select"
        aria-label={row.name}
        leadingIcon={<Avatar subject={{ kind: 'org', name: row.name }} size={28} decorative />}
        aria-describedby={parentName === null ? subtitleId : `${subtitleId} ${parentHintId}`}
        aria-current={row.current ? 'true' : undefined}
        onClick={() => onSelect(row.id)}
      >
        <span className="org-switcher__text">
          <TruncatedText className="org-switcher__name">{row.name}</TruncatedText>
          <span className="org-switcher__role" id={subtitleId}>{row.roleLabel}</span>
        </span>
      </Button>
      {parentName !== null && <span className="ui-visually-hidden" id={parentHintId}>{parentName} 的子组织</span>}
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
  const listId = useId();
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const rowId = (orgId: string) => `${listId}-${orgId}`;
  const toggle = (orgId: string) => setCollapsed((open) => {
    const next = new Set(open);
    if (!next.delete(orgId)) next.add(orgId);
    return next;
  });
  const items = treeRows(rows, collapsed);
  const tree = items.some((item) => item.descendants.length > 0);
  return (
    <PopoverFrame
      label="切换组织"
      footer={onJoinOrCreate ? (
        <Button variant="ghost" size="sm" fullWidth onClick={onJoinOrCreate}>加入或创建组织</Button>
      ) : undefined}
    >
      <h2 className="org-switcher__heading">你所在的组织</h2>
      <ul className={tree ? 'org-switcher__list org-switcher__list--tree' : 'org-switcher__list'}>
        {items.map((item) => (
          <SwitcherRow
            key={item.row.id}
            item={item}
            tree={tree}
            rowId={rowId}
            expanded={!collapsed.has(item.row.id)}
            onToggle={toggle}
            onSelect={onSelect}
            onRoster={controller.onRoster}
            onManage={onManage}
          />
        ))}
      </ul>
    </PopoverFrame>
  );
}

/** The `org-switcher` popover wired to the shell. */
export function OrgSwitcherScreen({ shell, manage, roster }: { readonly shell: OrgEntryShell; readonly manage: boolean; readonly roster: boolean }) {
  return <OrgSwitcherView controller={useOrgSwitcher(shell, manage, roster)} />;
}
