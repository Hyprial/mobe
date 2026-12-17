import { PageHeader } from '../components/primitives';
import type { DaemonProxyApi } from '../features/settings';
import { PreloginProxy } from './PreloginProxy';
import type { GuiPage } from '../state/gui-view-model';
import { FirstUseWelcome } from './first-use';

const titles: Partial<Record<GuiPage, string>> = {
  contacts: 'Agent', chat: '聊天', org: '组织',
};

export function LoginRequiredPage({ page, confirmed, onLogin, onRefresh, daemonProxy }: {
  readonly page: GuiPage; readonly confirmed: boolean;
  readonly onLogin: () => void; readonly onRefresh: () => void;
  readonly daemonProxy?: DaemonProxyApi;
}) {
  return <section className="page first-use-page" data-page={page}>
    {!confirmed && <PageHeader title={titles[page] ?? '聊天'} />}
    <FirstUseWelcome confirmed={confirmed} onLogin={onLogin} onRefresh={onRefresh} />
    {!confirmed && <PreloginProxy daemonProxy={daemonProxy} />}
  </section>;
}
