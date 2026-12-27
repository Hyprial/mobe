/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.2):
 * - The sidebar organisation pill: nothing while unwired, a skeleton while the first list loads, a re-read button
 *   when the first read failed, a join-or-create button with no organisation, and otherwise the viewed
 *   organisation's avatar and name with 「▾」. Its accessible name is 「当前组织，点击切换」, and the shell's open
 *   popover drives `aria-expanded`; the shell anchors the switcher under it.
 * - An organisation avatar is F's `Avatar kind:'org'` (initial on a square); the avatar loader always falls back
 *   for organisations, so the pill does not ask it.
 */
import { Avatar } from '../../../../components/avatar';
import { Button, TruncatedText } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { useOrgPill, type OrgEntryShell, type OrgPillController } from './use-org-entry-controller';
import './org-entry.css';

export function OrgPill({ controller }: { readonly controller: OrgPillController }) {
  const { model, expanded, onToggle, onJoinOrCreate, onRetry } = controller;
  const { orgTrigger } = useOrgDomain();
  switch (model.status) {
    case 'unwired':
      return null;
    case 'loading':
      return <span className="org-pill org-pill--loading" role="status" aria-label="正在读取组织" />;
    case 'error':
      return (
        <Button ref={orgTrigger} variant="ghost" size="sm" className="org-pill" onClick={onRetry}>
          组织读取失败，重新读取
        </Button>
      );
    case 'none':
      return onJoinOrCreate ? (
        <Button ref={orgTrigger} variant="secondary" size="sm" className="org-pill" onClick={onJoinOrCreate}>
          加入 / 创建组织
        </Button>
      ) : null;
    case 'ready':
      return model.current ? (
        <Button
          ref={orgTrigger}
          variant="ghost"
          size="sm"
          className="org-pill"
          aria-label="当前组织，点击切换"
          aria-description={model.current.name}
          aria-haspopup="true"
          aria-expanded={expanded}
          onClick={onToggle}
        >
          <Avatar subject={{ kind: 'org', name: model.current.name }} size={20} decorative />
          <TruncatedText className="org-pill__name">{model.current.name}</TruncatedText>
          <span className="org-pill__caret" aria-hidden="true">▾</span>
        </Button>
      ) : null;
  }
}

/** The sidebar slot: the pill wired to the shell. */
export function OrgPillScreen({ shell }: { readonly shell: OrgEntryShell }) {
  return <OrgPill controller={useOrgPill(shell)} />;
}
