/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §3.2 R10, layer E):
 * - A served find owns target-to-conversation resolution. Only a definite null starts a new conversation;
 *   read failures stay on the route and are retryable. No find port preserves the existing daemon entry path.
 */
import { useEffect, useState } from 'react';
import { methodRefusal } from '../../../../client';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { ConnectedChatController } from '../../../chat-channels';
import type { ConversationPorts } from '../ports';

type Find = NonNullable<ConversationPorts['find']>;
type Report = (subject: string, detail: UnavailableDetail) => void;
type Result = { readonly kind: 'found'; readonly id: string } | { readonly kind: 'new' } | { readonly kind: 'error' };

type TargetResolution = Result | { readonly kind: 'loading' } | { readonly kind: 'legacy' };

export function useMemberDirectory(controller: ConnectedChatController | null, target?: string, orgId?: string) {
  const [attempt, setAttempt] = useState(0);
  const [checked, setChecked] = useState<{
    controller: ConnectedChatController; target: string; orgId?: string; attempt: number;
  } | null>(null);
  useEffect(() => {
    if (!controller || !target) {
      setChecked(null);
      return;
    }
    let active = true;
    async function check(chat: ConnectedChatController, uri: string) {
      if (chat.getSnapshot().status === 'ready') {
        await chat.refreshTargets();
        if (active && chat.getSnapshot().targets.some(row => row.id === uri && (!orgId || row.orgs?.includes(orgId)))) {
          await chat.refreshDirectory();
        }
      }
      if (active) setChecked({ controller: chat, target: uri, orgId, attempt });
    }
    void check(controller, target);
    return () => { active = false; };
  }, [controller, target, orgId, attempt]);
  return {
    pending: Boolean(controller && target && (checked?.controller !== controller || checked.target !== target
      || checked.orgId !== orgId || checked.attempt !== attempt)),
    retry: () => setAttempt(value => value + 1),
  };
}

export function useTargetConversation(find: Find | undefined, target: string | undefined, report: Report): {
  readonly resolution: TargetResolution;
  readonly retry: () => void;
} {
  const [attempt, setAttempt] = useState(0);
  const [settled, setSettled] = useState<{ find: Find; target: string; attempt: number; result: Result } | null>(null);

  useEffect(() => {
    if (!find || !target) {
      setSettled(null);
      return;
    }
    let active = true;
    void find(target).then((id) => {
      const result: Result = id === null ? { kind: 'new' }
        : typeof id === 'string' && id ? { kind: 'found', id } : { kind: 'error' };
      if (active) setSettled({ find, target, attempt, result });
    }, (error: unknown) => {
      if (!active) return;
      setSettled({ find, target, attempt, result: { kind: 'error' } });
      const refusal = methodRefusal(error);
      if (refusal) report('查找对话', refusal);
    });
    return () => { active = false; };
  }, [find, target, attempt, report]);

  return {
    retry: () => setAttempt(value => value + 1),
    resolution: !find || !target ? { kind: 'legacy' }
      : settled?.find === find && settled.target === target && settled.attempt === attempt ? settled.result
      : { kind: 'loading' },
  };
}
