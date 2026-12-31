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
 * - Owner review (#1342 batch 1b follow-up, 2026-12-20): hierarchy is drawn by position and guide geometry, never by
 *   muted or lighter names. Each level indents the avatar by one `--ui-space-6` step inside the select column, so
 *   roster and manage stay in shared columns. A child draws an elbow guide from its parent's avatar axis; rails
 *   continue an ancestor's guide past deeper rows while that ancestor has later siblings. Top-level rows share one
 *   avatar axis. Rows open and close through the shared `useHeightPresence` Motion primitive, which renders the
 *   final state directly under reduced motion. A child's description adds 「<父组织> 的子组织」 for assistive tech.
 */
import { useId, useState, type CSSProperties } from 'react';
import { Avatar } from '../../../../components/avatar';
import { useHeightPresence } from '../../../../components/motion';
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
  readonly firstChild: boolean;
  readonly rails: readonly number[];
}

function hasLaterSibling(rows: readonly OrgSwitcherRow[], index: number): boolean {
  const { depth } = rows[index];
  for (const next of rows.slice(index + 1)) {
    if (next.depth < depth) return false;
    if (next.depth === depth) return true;
  }
  return false;
}

function treeRows(rows: readonly OrgSwitcherRow[], collapsed: ReadonlySet<string>): readonly TreeRow[] {
  let hideBelow: number | null = null;
  const continuing: boolean[] = [];
  return rows.map((row, index) => {
    const descendants: string[] = [];
    for (const next of rows.slice(index + 1)) {
      if (next.depth <= row.depth) break;
      descendants.push(next.id);
    }
    const parent = rows.slice(0, index).reverse().find((before) => before.depth < row.depth);
    const hidden = hideBelow !== null && row.depth > hideBelow;
    if (!hidden) hideBelow = collapsed.has(row.id) && descendants.length > 0 ? row.depth : null;
    continuing[row.depth] = hasLaterSibling(rows, index);
    const rails = continuing.slice(1, row.depth + 1).flatMap((more, at) => (more ? [at + 1] : []));
    return {
      row,
      descendants,
      parentName: row.depth > 0 && parent ? parent.name : null,
      hidden,
      firstChild: row.depth > 0 && rows[index - 1]?.depth < row.depth,
      rails,
    };
  });
}

function SwitcherRow({ item, tree, rowId, expanded, onToggle, onSelect, onRoster, onManage, review, onVerify, checking }: {
  readonly item: TreeRow;
  readonly review: OrgSwitcherController['review'];
  readonly onVerify: OrgSwitcherController['onVerify'];
  readonly checking: boolean;
  readonly tree: boolean;
  readonly rowId: (orgId: string) => string;
  readonly expanded: boolean;
  readonly onToggle: (orgId: string) => void;
  readonly onRoster?: (orgId: string) => void;
  readonly onSelect: (orgId: string) => void;
  readonly onManage?: (orgId: string) => void;
}) {
  const { row, descendants, parentName, firstChild, rails } = item;
  const action = row.viewable ? onRoster : row.manageable ? onManage : undefined;
  const actionLabel = row.viewable ? '查看' : '管理';
  const subtitleId = useId();
  const parentHintId = useId();
  const presence = useHeightPresence<HTMLLIElement>(!item.hidden);
  const classes = ['org-switcher__row'];
  if (row.current) classes.push('org-switcher__row--current');
  if (firstChild) classes.push('org-switcher__row--first-child');
  return (
    <li
      ref={presence.ref}
      id={rowId(row.id)}
      className={classes.join(' ')}
      data-org={row.id}
      data-depth={row.depth}
      hidden={presence.hidden}
      inert={presence.inert}
      style={tree ? { '--org-depth': row.depth } as CSSProperties : undefined}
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
      {onRoster && !row.viewable && !row.revoked && <IconButton icon="gear" label={`组织名册 · ${row.name}`} onClick={() => onRoster(row.id)} />}
      {action ? (
        <Button
          variant="ghost"
          size="compact"
          className="org-switcher__manage"
          aria-label={`${actionLabel} ${row.name}`}
          onClick={() => action(row.id)}
        >
          {actionLabel}
        </Button>
      ) : null}
      {onVerify && (
        <div className="org-switcher__review">
          <Button variant="secondary" size="compact" disabled={checking} onClick={() => onVerify(row.id)}>核实名册</Button>
          {!checking && review?.orgId === row.id && (
            <span role="status">{review.confirmed ? '已核实所选组织的当前成员资格，原邀请结果仍未知。' : '待核实，暂时无法确认成员资格。'}</span>
          )}
        </div>
      )}
      {row.depth > 0 && <span className="org-switcher__guide org-switcher__guide--elbow" aria-hidden="true" />}
      {rails.map((level) => (
        <span
          key={level}
          className="org-switcher__guide org-switcher__guide--rail"
          style={{ '--org-guide-level': level } as CSSProperties}
          aria-hidden="true"
        />
      ))}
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
      {controller.checking && <p role="status">正在核对组织成员资格…</p>}
      {controller.onVerify && controller.review && !rows.some(row => row.id === controller.review?.orgId) && (
        <p role="status">待核实，所选组织已不在列表中。</p>
      )}
      {controller.failed && <p role="alert">无法切换组织，请核对账号和设备状态后重试。</p>}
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
            onVerify={controller.onVerify}
            checking={controller.checking}
            review={controller.review}
            onManage={onManage}
          />
        ))}
      </ul>
    </PopoverFrame>
  );
}

/** The `org-switcher` popover wired to the shell. */
export function OrgSwitcherScreen({ shell, manage, roster, owner }: {
  readonly shell: OrgEntryShell; readonly manage: boolean; readonly roster: boolean; readonly owner?: string;
}) {
  return <OrgSwitcherView controller={useOrgSwitcher(shell, manage, roster, owner)} />;
}
