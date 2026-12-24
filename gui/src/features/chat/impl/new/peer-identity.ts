/**
 * How the picker and the direct conversation tell whose Agent an address is (#1307, #2565).
 *
 * - This account and this device come from the current device's own row in any organisation detail already read, as
 *   the live source converts `org.network`. Without that row (no organisation, or this device not yet published)
 *   nothing is claimed about any Agent.
 * - No data source serves device names yet (`user.device.list` is declared only), so another device shows the last
 *   four characters of its id, which stay the same when the list changes (t1rd ruling, 2026-12-24).
 */
import { useOrgDomain, resolveViewedOrgId, sameUser } from '../../../org';
import type { ConversationPerson } from '../ports';

export interface SelfDevice {
  readonly id: string;
  readonly owner: string;
}

export function useViewedOrgSelf(currentOrgId: string | null) {
  const { snapshot } = useOrgDomain();
  const org = resolveViewedOrgId(currentOrgId, snapshot);
  const detail = org ? snapshot.details?.[org] : undefined;
  const machine = [detail, ...Object.values(snapshot.details ?? {})]
    .flatMap(read => read?.machines ?? []).find(row => row.current);
  const self: SelfDevice | null = machine ? { id: machine.id, owner: machine.ownerLabel } : null;
  return { org, detail, self };
}

export function deviceText(deviceId: string): string {
  return `其他设备 · ${deviceId.slice(-4)}`;
}

export function ownerName(owner: string, people: readonly ConversationPerson[]): string {
  const account = owner.replace(/^user:/, '');
  const person = people.find(row => sameUser(row.owner, account));
  return person?.displayName || person?.nickname || (account.startsWith('u.') ? `成员 · ${account.slice(-4)}` : account);
}
