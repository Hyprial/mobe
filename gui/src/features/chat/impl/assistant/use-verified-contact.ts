import { useEffect, useMemo, useState } from 'react';
import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConnectedChatController, VerifiedOrgContact } from '../../../chat-channels';
import { useOrgDomain } from '../../../org';
import { contacts, contactScope, localCandidate } from './contact-draft';

type Request = {
  controller: ConnectedChatController;
  target: string;
  orgId?: string;
  generation: string;
};

export function useVerifiedContact(
  controller: ConnectedChatController | null, target: string | undefined, orgId: string | undefined, generation?: string,
) {
  const { gateway, snapshot, currentSnapshot, provided, tabShown } = useOrgDomain();
  const scope = contactScope(snapshot);
  const enabled = provided && tabShown('members') && snapshot.status === 'ready';
  const [attempt, setAttempt] = useState(0);
  const request = useMemo<Request | undefined>(() => enabled && controller && generation && isCanonicalUserUri(target)
    ? { controller, target, orgId, generation } : undefined,
  [controller, target, orgId, generation, enabled, gateway, attempt, scope]);
  const [result, setResult] = useState<{ request: Request; row?: VerifiedOrgContact }>();

  useEffect(() => {
    if (!request) return;
    const { controller: chat, target: uri, orgId: requestedOrg, generation: login } = request;
    let active = true;
    const current = () => active && contactScope(currentSnapshot()) === scope;
    const fail = () => {
      if (active) {
        chat.clearTemporaryHumanTargets();
        setResult({ request });
      }
      return false;
    };
    const read = async (organization?: string) => {
      const before = currentSnapshot();
      if (!current() || chat.getSnapshot().status !== 'ready') return;
      const orgs = before.orgs?.filter(row => row.lifecycle === 'active' && (!organization || row.id === organization)) ?? [];
      for (const org of orgs) {
        const outcome = await gateway.loadOrgDetail(org.id);
        if (!current() || outcome.kind !== 'ok') return;
      }
      const fresh = currentSnapshot();
      if (!orgs.length || orgs.some(org => !fresh.details[org.id] || fresh.details[org.id] === before.details[org.id])) return;
      if (!await chat.confirmLocalInbox(localCandidate(fresh, organization)) || !current()
        || orgs.some(org => fresh.details[org.id] !== currentSnapshot().details[org.id])) return;
      return contacts(fresh, chat.getSnapshot(), '', chat.localInboxUri, { generation: login, orgId: organization })
        .choices.find(row => row.uri === uri)?.verified;
    };
    const verify = async (expected: VerifiedOrgContact) => {
      try {
        const row = await read(expected.orgId);
        if (row && row.uri === expected.uri && row.account === expected.account && row.displayName === expected.displayName
          && row.orgId === expected.orgId && row.loginGeneration === expected.loginGeneration && current()) return true;
      } catch {
        return fail();
      }
      return fail();
    };
    async function open() {
      await chat.start();
      if (!current()) return;
      const row = await read(requestedOrg);
      if (!current()) return;
      if (!row || !chat.localInboxUri || !chat.setTemporaryHumanTargets([row], chat.localInboxUri, login, verify)) {
        fail();
        return;
      }
      setResult({ request: request!, row });
    }
    void open().catch(fail);
    return () => {
      active = false;
      chat.clearTemporaryHumanTargets();
    };
  }, [request, currentSnapshot, gateway, scope]);

  const row = request && result?.request === request ? result.row : undefined;
  const pending = Boolean(request && result?.request !== request);
  return {
    row, pending, retry: () => setAttempt(value => value + 1),
    error: !pending && !row && target && generation ? '组织信息待核对，请重新读取联系人。' : undefined,
  };
}
