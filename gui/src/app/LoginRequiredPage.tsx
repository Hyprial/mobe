/**
 * The signed-out section owns the page marker and the proxy dialog. The shared welcome flow
 * renders the account steps without mounting signed-in controllers or triggering a login.
 */
import { useState } from 'react';
import { Button, PageHeader } from '../components/primitives';
import { DaemonProxyDialog, type DaemonProxyApi } from '../features/settings';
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
  const [proxyOpen, setProxyOpen] = useState(false);

  return <section className="page first-use-page" data-page={page}>
    <PageHeader title={titles[page] ?? '聊天'} />
    <FirstUseWelcome confirmed={confirmed} onLogin={onLogin} onRefresh={onRefresh} />
    <div className="daemon-proxy-prelogin-actions">
      <Button variant="secondary" onClick={() => setProxyOpen(true)}>网络代理</Button>
    </div>
    <DaemonProxyDialog open={proxyOpen} onClose={() => setProxyOpen(false)} api={daemonProxy} />
  </section>;
}
