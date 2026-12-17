import { useState } from 'react';
import { Button } from '../components/primitives';
import { DaemonProxyDialog, type DaemonProxyApi } from '../features/settings';

export function PreloginProxy({ daemonProxy }: { readonly daemonProxy: DaemonProxyApi | undefined }) {
  const [proxyOpen, setProxyOpen] = useState(false);
  return <>
    <div className="daemon-proxy-prelogin-actions">
      <Button variant="secondary" onClick={() => setProxyOpen(true)}>网络代理</Button>
    </div>
    <DaemonProxyDialog open={proxyOpen} onClose={() => setProxyOpen(false)} api={daemonProxy} />
  </>;
}
