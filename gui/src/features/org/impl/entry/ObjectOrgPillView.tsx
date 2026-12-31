/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.7):
 * - The organisation pill on an object panel, rendered through the shell's `objectOrgPill` slot for the panels
 *   P1 and P2 own. It names one organisation (the viewed one when it is among them) and counts the rest as 「+N」;
 *   pressing it opens that organisation's page. The accessible name says the count in words.
 * - An agent in no listed organisation gets 「加入或创建组织」; a group conversation and a person sharing no read
 *   organisation get nothing.
 */
import { Avatar } from '../../../../components/avatar';
import { Button, TruncatedText } from '../../../../components/primitives';
import type { ObjectPanelSubject } from '../../../../state/routes';
import { useObjectOrgPill, type ObjectOrgPillController, type OrgEntryShell } from './use-org-entry-controller';
import './org-entry.css';

export function ObjectOrgPillView({ controller }: { readonly controller: ObjectOrgPillController }) {
  const { model, onOpen, onJoinOrCreate } = controller;
  if (model === null) return null;
  if (model.kind === 'join') {
    return onJoinOrCreate ? (
      <Button variant="secondary" size="sm" className="org-object-pill" onClick={onJoinOrCreate}>
        加入或创建组织
      </Button>
    ) : null;
  }
  const label = model.more > 0 ? `组织 ${model.name}，另有 ${model.more} 个` : `组织 ${model.name}`;
  return (
    <>
      {model.account && <TruncatedText>{`@${model.account}`}</TruncatedText>}
      <Button variant="ghost" size="sm" className="org-object-pill" aria-label={label} onClick={() => onOpen(model.orgId)}>
        <Avatar subject={{ kind: 'org', name: model.name }} size={18} decorative />
        <TruncatedText className="org-object-pill__name">{model.name}</TruncatedText>
        {model.more > 0 ? <span className="org-object-pill__more" aria-hidden="true">+{model.more}</span> : null}
      </Button>
    </>
  );
}

/** The `objectOrgPill` slot wired to the shell. */
export function ObjectOrgPillScreen({ shell, subject }: {
  readonly shell: OrgEntryShell;
  readonly subject: ObjectPanelSubject;
}) {
  return <ObjectOrgPillView controller={useObjectOrgPill(shell, subject)} />;
}
