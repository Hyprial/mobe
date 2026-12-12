/**
 * Decision record (first-use onboarding, #522 F01/B01, 2026-12-12):
 * - Shared signed-out page state; protected controllers are mounted only after account
 *   confirmation. Delegates to FirstUseWelcome so signed-out confirmed users get the
 *   welcoming transition and setup progress while unconfirmed accounts keep the honest
 *   verification gate.
 */
import type { GuiPage } from '../state/gui-view-model';
import { FirstUseWelcome } from './first-use';

export function LoginRequiredPage({ page, confirmed, onLogin, onRefresh }: {
  readonly page: GuiPage; readonly confirmed: boolean;
  readonly onLogin: () => void; readonly onRefresh: () => void;
}) {
  return <FirstUseWelcome page={page} confirmed={confirmed} onLogin={onLogin} onRefresh={onRefresh} />;
}
