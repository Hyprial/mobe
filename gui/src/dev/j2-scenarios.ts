import type { AgentSeed } from '../state/agent-selectors';
import { M04_SEED, M05_SEED, M06_SEED } from './fixtures/agents/j2-seeds';

export const J2_SCENARIOS = [
  { value: 'baseline', label: '基线（无 Agent 数据）' },
  { value: 'm04', label: 'M-04 Agent 列表有数据' },
  { value: 'm05', label: 'M-05 Agent 列表为空' },
  { value: 'm06', label: 'M-06 Agent 需连接模型' },
] as const;

export type J2Scenario = (typeof J2_SCENARIOS)[number]['value'];

export function isJ2Scenario(value: string): value is J2Scenario {
  return J2_SCENARIOS.some((option) => option.value === value);
}

export function buildAgentScenario(scenario: J2Scenario): AgentSeed | undefined {
  if (scenario === 'baseline') return undefined;
  return scenario === 'm04' ? M04_SEED : scenario === 'm05' ? M05_SEED : M06_SEED;
}
