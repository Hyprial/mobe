/**
 * How the picker and the direct conversation tell whose Agent an address is (#1307, #2565).
 *
 * - `agent.list` is this daemon's own registry, so a listed Agent is on this device and its address names this
 *   account and device, with or without an organisation. When it is not served or empty, the current device's row in
 *   any organisation detail already read says the same. With neither, nothing is claimed about any Agent.
 * - No data source serves device names yet (`user.device.list` is declared only), so another device shows the last
 *   four characters of its id, which stay the same when the list changes (t1rd ruling, 2026-12-24).
 */
import { readableName } from '../../../../lib/user-address';
import type { AgentDirectoryRow } from '../../../agents';
import { useOrgDomain, resolveViewedOrgId, sameUser } from '../../../org';
import type { ConversationPerson } from '../ports';
import { parseAgentUriAttribution } from './group-draft';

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

export function thisDevice(rows: readonly AgentDirectoryRow[], orgSelf: SelfDevice | null) {
  const local = new Set(rows.flatMap(row => (row.agentId ? [row.uri, row.agentId] : [row.uri])).filter(Boolean));
  const address = rows.map(row => parseAgentUriAttribution(row.uri)).find(parsed => parsed.owner && parsed.device);
  const self: SelfDevice | null = address ? { id: address.device!, owner: address.owner! } : orgSelf;
  return { self, local };
}

export function deviceText(deviceId: string): string {
  return `其他设备 · ${deviceId.slice(-4)}`;
}

export function ownerName(owner: string, people: readonly ConversationPerson[]): string {
  const account = owner.replace(/^user:/, '');
  const person = people.find(row => sameUser(account, row.owner));
  return readableName(person?.displayName) ?? readableName(person?.nickname) ?? (account.startsWith('u.') ? `成员 · ${account.slice(-4)}` : account);
}
