/**
 * Decision record (first-use onboarding, #522 F01/B01, 2026-12-12):
 * - Shared signed-out page state; protected controllers are mounted only after account
 *   confirmation. Delegates to FirstUseWelcome so signed-out confirmed users get the
 *   welcoming transition and setup progress while unconfirmed accounts keep the honest
 *   verification gate.
 */
import { PageHeader } from '../components/primitives';
import type { GuiPage } from '../state/gui-view-model';
import { FirstUseWelcome } from './first-use';

const TITLES: Partial<Record<GuiPage, string>> = {
  contacts: 'Agent',
  chat: '聊天',
  org: '组织',
};

export function LoginRequiredPage({ page, confirmed, onLogin, onRefresh }: {
  readonly page: GuiPage; readonly confirmed: boolean;
  readonly onLogin: () => void; readonly onRefresh: () => void;
}) {
  return (
    <section className="page first-use-page" data-page={page}>
      <PageHeader title={TITLES[page] ?? '聊天'} />
      <FirstUseWelcome confirmed={confirmed} onLogin={onLogin} onRefresh={onRefresh} />
    </section>
  );
}
