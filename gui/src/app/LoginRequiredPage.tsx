/**
 * The signed-out section owns the page marker and the proxy dialog. The shared welcome flow
 * renders the account steps without mounting signed-in controllers or triggering a login.
 */
import { useId, useState } from 'react';
import { Button, Card, Field, PageHeader } from '../components/primitives';
import { invitationVersion } from '../features/org';
import { DaemonProxyDialog, type DaemonProxyApi } from '../features/settings';
import type { GuiPage } from '../state/gui-view-model';
import { FirstUseWelcome } from './first-use';

const titles: Partial<Record<GuiPage, string>> = {
  contacts: 'Agent', chat: '聊天', org: '组织',
};

export function LoginRequiredPage({ page, confirmed, onLogin, onRefresh, daemonProxy, onInvite }: {
  readonly page: GuiPage; readonly confirmed: boolean;
  readonly onLogin: () => void; readonly onRefresh: () => void;
  readonly daemonProxy?: DaemonProxyApi;
  readonly onInvite?: ((link: string) => void) | undefined;
}) {
  const [proxyOpen, setProxyOpen] = useState(false);

  const proxy = (
    <div className="daemon-proxy-prelogin-actions">
      <Button variant="secondary" onClick={() => setProxyOpen(true)}>网络代理</Button>
    </div>
  );

  return <section className="page first-use-page" data-page={page}>
    <PageHeader title={titles[page] ?? '聊天'} />
    <FirstUseWelcome confirmed={confirmed} onLogin={onLogin} onRefresh={onRefresh}>
      {onInvite && <InviteForm onInvite={onInvite} />}
      {proxy}
    </FirstUseWelcome>
    {!confirmed && proxy}
    <DaemonProxyDialog open={proxyOpen} onClose={() => setProxyOpen(false)} api={daemonProxy} />
  </section>;
}

function InviteForm({ onInvite }: { readonly onInvite: (link: string) => void }) {
  const [inviteError, setInviteError] = useState<string>();
  const inviteId = useId();

  return <Card padding="lg" className="first-use-welcome">
    <form className="first-use__guide" onSubmit={event => {
      event.preventDefault();
      const link = String(new FormData(event.currentTarget).get('invitation') ?? '').trim();
      if (invitationVersion(link) !== 'v4') {
        setInviteError('请输入账号核验邀请链接。');
        return;
      }
      event.currentTarget.reset();
      setInviteError(undefined);
      onInvite(link);
    }}>
      <Field label="邀请码或邀请链接" htmlFor={inviteId} error={inviteError}
        hint="加入时将向组织提供账号和设备证明。">
        <input id={inviteId} name="invitation" type="password" autoComplete="off" spellCheck={false} />
      </Field>
      <div className="first-use__actions"><Button type="submit" variant="primary">登录后加入组织</Button></div>
    </form>
  </Card>;
}
