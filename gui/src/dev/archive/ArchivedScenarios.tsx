/**
 * Historical fixture selectors remain development-only. Draft changes never
 * mutate the active preview store; a separate tab loads the shared App with
 * the existing scenario URL contract. These are data references, not snapshots
 * of historical product layouts or evidence of backend readiness.
- Retired dimensions (GUI rework F-d1, 2026-12-08): the first-run, organization,
  machine, topology and organization-data selectors were deleted with their
  scenario modules; the archive link no longer carries the first-run switch.
 */
import { useState } from 'react';
import type { DevScenarioState } from '../fixture-tools';
import {
  DevAgentScenarioSelector,
  DevChatScenarioSelector,
} from '../DevScenarioSelector';

export function ArchivedScenarios({ scenario, encodeScenario }: {
  readonly scenario: DevScenarioState;
  readonly encodeScenario: (state: DevScenarioState) => string;
}) {
  const [draft, setDraft] = useState<DevScenarioState>(() => ({ ...scenario }));
  const update = (patch: Partial<DevScenarioState>) => setDraft(current => ({ ...current, ...patch }));
  const params = new URLSearchParams({
    mobeScenario: encodeScenario(draft),
  });

  return (
    <div className="dev-tools-scenarios">
      <p className="dev-tools-archive-note">历史模拟数据，仅供参考。新标签页打开，不影响当前旅程。</p>
      <DevAgentScenarioSelector value={draft.j2} onChange={j2 => update({ j2 })} />
      <DevChatScenarioSelector value={draft.j3} onChange={j3 => update({ j3 })} />
      <a className="dev-tools-archive-link" href={`?${params}`} target="_blank" rel="noopener noreferrer">
        打开归档场景 ↗
      </a>
    </div>
  );
}
