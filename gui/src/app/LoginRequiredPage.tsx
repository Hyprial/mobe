/**
 * Decision record (shared signed-out page state; ppx-v2, 2026-12-12):
 * - Protected controllers are mounted only after account confirmation.
 * - Exposes the shared DaemonProxyDialog through the settings public entry before login so an
 *   operator can open local daemon proxy settings without authenticating or issuing backend requests.
 */
import { useState } from 'react';
import { Button, Card, EmptyState, PageHeader } from '../components/primitives';
import { DaemonProxyDialog } from '../features/settings';
import type { GuiPage } from '../state/gui-view-model';

const titles: Partial<Record<GuiPage, string>> = {
  contacts: 'Agent', chat: '聊天', org: '组织',
};

export function LoginRequiredPage({ page, confirmed, onLogin, onRefresh }: {
  readonly page: GuiPage; readonly confirmed: boolean;
  readonly onLogin: () => void; readonly onRefresh: () => void;
}) {
  const [proxyOpen, setProxyOpen] = useState(false);

  return <section className="page" data-page={page}>
    <PageHeader title={titles[page] ?? '聊天'} />
    <Card padding="lg">
      <EmptyState title={confirmed ? '请先登录' : '账号状态未确认'} />
      <div className="daemon-proxy-prelogin-actions">
        <Button variant="primary" onClick={onLogin}>去登录</Button>
        {!confirmed && <Button variant="secondary" onClick={onRefresh}>刷新账号状态</Button>}
        <Button variant="secondary" onClick={() => setProxyOpen(true)}>网络代理</Button>
      </div>
    </Card>
    <DaemonProxyDialog open={proxyOpen} onClose={() => setProxyOpen(false)} />
  </section>;
}
