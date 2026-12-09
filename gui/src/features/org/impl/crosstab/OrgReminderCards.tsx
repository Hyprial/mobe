/**
 * Decision record (dev-invite-link, 2026-12-09):
 * - Removed PostLoginInvites and the received-invite reminder card because
 *   account-targeted received invites / claimInvite have no P1 daemon contract.
 */
import type { Dispatch } from 'react';
import { usePageAvailable } from '../../../../app/page-availability';
import { Button, Card } from '../../../../components/primitives';
import type { AppAction } from '../../../../state/types';
import { ORG_COPY } from '../domain/copy';
import { useOrgDomain } from '../domain/context';
import { orgDataReady } from './agent-org';
import '../styles/org-header.css';
import '../styles/org-content.css';
import '../styles/org-dialogs.css';

/**
 * 开始页的组织提醒（第 9 节）：迁入请求。数字只来自后端，
 * 没有数据时不显示卡片，不用 0 冒充“已确认没有”。
 */
export function OrgReminderCards({ dispatch }: { readonly dispatch: Dispatch<AppAction> }) {
  const domain = useOrgDomain();
  const orgPageAvailable = usePageAvailable('org');
  const { snapshot } = domain;
  if (!orgPageAvailable || !orgDataReady(domain.provided, snapshot)) {
    return null;
  }
  const inbound =
    snapshot.inboundMigrations?.filter((ticket) => ticket.status === 'awaiting-target').length ?? 0;
  const inboundShown = inbound > 0 && domain.tabShown('machines');
  if (!inboundShown) {
    return null;
  }
  return (
    <div className="org-reminders" data-dev-ui="DEV-UI-ORG-018" aria-label="组织提醒">
      <Card as="section" padding="md" className="org-reminder" aria-label="迁入请求提醒">
        <p className="org-reminder__title">{ORG_COPY.inboundReminder(inbound)}</p>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => {
            domain.requestOrgView({ tab: 'members', segment: 'machines', panel: 'this-computer' });
            dispatch({ type: 'navigate', page: 'org' });
          }}
        >
          查看迁入请求
        </Button>
      </Card>
    </div>
  );
}
