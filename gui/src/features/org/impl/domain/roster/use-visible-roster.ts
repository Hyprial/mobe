import { useEffect, useState } from 'react';
import { useOrgDomain } from '../context';
import type { PendingRoster } from '../types';

export function useVisibleRoster(orgId: string | null, enabled: boolean) {
  const { autoload, snapshot, gateway } = useOrgDomain();
  const detail = orgId ? snapshot.details[orgId] : undefined;
  const roster = enabled && autoload && snapshot.status === 'ready' && !detail?.pendingRoster
    && (!detail?.identityIssue || detail.previousRoster) ? detail?.rosterScope : undefined;
  const [checking, setChecking] = useState<PendingRoster>();
  const recovering = !!detail?.previousRoster;
  useEffect(() => {
    if (!roster || !orgId) return;
    const controller = new AbortController();
    const signal = controller.signal;
    let reading = false;
    let last = -Infinity;
    const check = () => {
      if (reading || gateway.isDetailReadPending?.(orgId) || document.visibilityState === 'hidden' || performance.now() - last < 750) return;
      reading = true;
      setChecking(roster);
      void gateway.loadOrgDetail(orgId, { roster, signal }).finally(() => {
        if (signal.aborted) return;
        reading = false;
        last = performance.now();
        setChecking(undefined);
      });
    };
    window.addEventListener('focus', check);
    window.addEventListener('online', check);
    document.addEventListener('visibilitychange', check);
    return () => {
      controller.abort();
      window.removeEventListener('focus', check);
      window.removeEventListener('online', check);
      document.removeEventListener('visibilitychange', check);
      setChecking(undefined);
    };
  }, [gateway, orgId, roster, recovering]);
  return !!roster && roster === checking;
}
