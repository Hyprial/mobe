import { useEffect, useMemo, useState } from 'react';
import { isCanonicalUserUri } from '../../../../lib/user-address';
import { useOrgDomain } from '../../../org';
import type { GroupCandidateSeed } from '../new/new-view-model';

export function useGroupRoster(orgId: string | null, groupId: string, active: boolean, options?: { keepLoaded: boolean }) {
  const { gateway, snapshot, provided } = useOrgDomain();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ readonly request: object; readonly ok: boolean } | null>(null);
  const available = snapshot.status === 'ready'
    || (options?.keepLoaded && snapshot.status === 'loading' && Boolean(orgId && snapshot.details[orgId]));
  const request = useMemo(() => active && orgId && available
    ? { gateway, orgId, groupId, attempt } : null, [active, orgId, groupId, gateway, attempt, available]);

  useEffect(() => {
    if (!request) return;
    let current = true;
    void request.gateway.loadOrgDetail(request.orgId).then(
      response => { if (current) setResult({ request, ok: response.kind === 'ok' }); },
      () => { if (current) setResult({ request, ok: false }); },
    );
    return () => { current = false; };
  }, [request]);

  const summary = snapshot.orgs?.find(row => row.id === orgId);
  const pending = request !== null && result?.request !== request;
  const people = request && result?.request === request && result.ok ? snapshot.details[request.orgId]?.people : null;
  const scope = useMemo(() => {
    const verified = new Set<string>();
    const mine = people?.filter(person => person.isMe) ?? [];
    if (mine.length === 1 && isCanonicalUserUri(mine[0].chatTargetId)) {
      for (const person of people ?? []) {
        if (!person.isMe && isCanonicalUserUri(person.chatTargetId) && person.chatTargetId !== mine[0].chatTargetId) {
          verified.add(person.id);
        }
      }
    }
    const blocked = !summary ? '请先选择双方所在的组织。'
      : summary.lifecycle !== 'active' ? '请先核对组织状态。'
      : summary.role !== 'owner' || summary.authorityDevice !== true
        ? '请由组织所有者在管理该组织并创建此群的设备上添加。'
      : pending ? '正在读取组织成员。'
      : !people ? '暂时无法读取组织成员，请重新读取。' : null;
    const reason = (seed: GroupCandidateSeed) => {
      if (seed.kind !== 'user') return undefined;
      if (blocked) return blocked;
      if (!seed.reference || !verified.has(seed.id)) return '成员身份尚未核验，请重新读取组织成员。若仍未核验，请联系组织所有者核对入组账号。';
    };
    const hint = !provided ? undefined : blocked ?? `可搜索「${summary?.name}」中的成员和可添加的 Agent。找不到时请确认双方选中了同一组织。`;
    return { reason, hint };
  }, [people, provided, pending, summary]);

  return { ...scope, pending, reload: request && !pending ? () => setAttempt(value => value + 1) : undefined };
}
