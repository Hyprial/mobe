import { useCallback, useLayoutEffect, useMemo, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { ConnectedChatController, ConnectedChatSnapshot } from '../../../chat-channels';
import { useOrgDomain } from '../../../org';
import { PrivateExchange, progressText, selectedOrg, type Progress } from './reception';

export function useReception(
  capabilities: GuiCapabilities, controller: ConnectedChatController | null, state: ConnectedChatSnapshot,
  peer: string | null, selected: string | undefined, mark?: () => void,
) {
  const { snapshot } = useOrgDomain();
  const { actor, generation } = capabilities.chatSession ?? {};
  const call = capabilities.groupAdmin?.reception;
  const org = peer && actor && generation && call && !capabilities.hostLink
    ? selectedOrg(state, snapshot, actor, peer, selected) : undefined;
  const [report, setReport] = useState<{ source: PrivateExchange; progress?: Progress }>();
  const exchange = useMemo(() => {
    if (!org || !controller || !peer || !call) return;
    const current: PrivateExchange = new PrivateExchange({ org, recipient: peer }, call,
      () => controller.getSnapshot().entries[peer], progress => setReport({ source: current, progress }),
      () => void controller.refreshDirectory());
    return current;
  }, [org, controller, peer, call, actor, generation, selected]);
  const entry = peer ? state.entries[peer] : undefined;
  useLayoutEffect(() => exchange?.start(), [exchange]);
  useLayoutEffect(() => { exchange?.interrupt(); }, [exchange, entry]);
  const visible = useCallback(() => {
    mark?.();
    exchange?.visible(entry);
  }, [exchange, mark, entry]);
  const progress = report && report.source === exchange ? report.progress : undefined;
  const text = progress && progressText(progress, state);
  return {
    exchange, visible: exchange ? visible : mark, status: progress && text ? { text,
      check: !progress.checking && ['pending', 'approved', 'unknown', 'consumed'].includes(progress.phase)
        ? () => { void exchange?.check(); } : undefined,
    } : undefined,
  };
}
