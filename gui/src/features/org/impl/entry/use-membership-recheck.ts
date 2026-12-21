import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useOrgDomain } from '../domain/context';
import { needsMembershipCheck } from '../domain/membership';
import type { OrgEntryShell } from './use-org-entry-controller';

export function useMembershipRecheck(shell: OrgEntryShell, openDialog?: () => void) {
  const { autoload, gateway, guard, currentSnapshot, refusal } = useOrgDomain();
  const previous = useRef(shell.route?.page);
  const turn = useRef(0);
  const reading = useRef(false);
  const [phase, setPhase] = useState<'idle' | 'checking' | 'error'>('idle');

  useLayoutEffect(() => {
    reading.current = false;
    setPhase('idle');
    return () => { turn.current++; };
  }, [gateway, shell.route, shell.popover]);

  useEffect(() => {
    const entered = shell.route?.page === 'chat' && previous.current !== 'chat';
    previous.current = shell.route?.page;
    if (entered && autoload && !refusal('refresh') && needsMembershipCheck(currentSnapshot())) {
      void gateway.refresh(shell.currentOrgId, { checkEmpty: true });
    }
  }, [shell.route?.page, autoload, gateway, refusal, currentSnapshot, shell.currentOrgId]);

  async function check() {
    if (reading.current || !guard('重新读取组织', 'refresh')) return;
    const id = turn.current;
    reading.current = true;
    setPhase('checking');
    const result = await gateway.refresh(shell.currentOrgId, { checkEmpty: true });
    if (turn.current !== id) return;
    reading.current = false;
    setPhase(result.kind === 'failed' ? 'error' : 'idle');
    const snapshot = currentSnapshot();
    if (result.kind !== 'ok' || snapshot.status !== 'ready' || !snapshot.orgs) return;
    if (snapshot.orgs.length) shell.openPopover('org-switcher');
    else openDialog?.();
  }

  return { phase, join: autoload && openDialog ? check : openDialog };
}
