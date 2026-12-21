import { useLayoutEffect } from 'react';
import type { useAccountSettings } from '../../features/account';
import { useMainAgent } from '../../features/chat';
import type { GuiRoute } from '../../state/routes';
import type { GuiCapabilities } from '../capabilities';

export function useLoginLanding(
  account: ReturnType<typeof useAccountSettings>,
  capabilities: GuiCapabilities,
  route: GuiRoute,
  chatAvailable: boolean,
  navigate: (route: GuiRoute) => void,
) {
  const { landing, snapshot, busy, statusLoaded } = account;
  const pending = landing?.current;
  const status = snapshot.account;
  const owner = status.status === 'authenticated' ? status.owner : undefined;
  const session = capabilities.chatSession;
  const eligible = Boolean(pending && owner && session?.actor === 'user:' + owner
    && session.generation && chatAvailable && snapshot.device.status === 'ready'
    && statusLoaded && busy === null && !snapshot.pendingLogin);
  const main = useMainAgent(capabilities, eligible);

  useLayoutEffect(() => {
    if (!landing || !pending || landing.current !== pending) return;
    if (route.page !== 'settings' || route.section || busy === 'logout'
        || (pending.owner && owner && pending.owner !== owner)
        || (statusLoaded && !busy && (status.status === 'unauthenticated' || status.status === 'failed'))) {
      landing.current = null;
      return;
    }
    if (owner) pending.owner = owner;
    if (!eligible || main.status !== 'ready') return;
    landing.current = null;
    navigate({ page: 'chat', targetUri: main.agent.uri });
  }, [landing, pending, route, owner, status.status, statusLoaded, busy, eligible, main, navigate]);
}
