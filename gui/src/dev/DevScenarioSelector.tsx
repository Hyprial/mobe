/**
 * Decision record (dev scenario selectors, gui-dev-product-parity-2026-11-09):
- Selectors are pure controls: they validate the chosen id and hand it to the
  composition, which owns the scenario state.
- Retired dimensions (GUI rework F-d1, 2026-12-08): the first-run (J1),
  organization (J5), machine (J6) and topology (J7) selectors were deleted with
  the pages they previewed. Only the Agent page (J2) and the chat page (J3)
  remain.
 */
import { J3_SCENARIOS, isJ3Scenario, type J3Scenario } from './chat-scenarios';
import { J2_SCENARIOS, isJ2Scenario, type J2Scenario } from './j2-scenarios';

export function DevChatScenarioSelector({
  value,
  onChange,
}: {
  readonly value: J3Scenario;
  readonly onChange: (value: J3Scenario) => void;
}) {
  return (
    <label className="dev-scenario" htmlFor="dev-j3-scenario">
      <span>J3 场景</span>
      <select
        id="dev-j3-scenario"
        data-mock-scenario="j3"
        value={value}
        onChange={(event) => {
          if (isJ3Scenario(event.target.value)) {
            onChange(event.target.value);
          }
        }}
      >
        {J3_SCENARIOS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  );
}

export function DevAgentScenarioSelector({
  value,
  onChange,
}: {
  readonly value: J2Scenario;
  readonly onChange: (value: J2Scenario) => void;
}) {
  return (
    <label className="dev-scenario" htmlFor="dev-j2-scenario">
      <span>J2 场景</span>
      <select
        id="dev-j2-scenario"
        data-mock-scenario="j2"
        value={value}
        onChange={(event) => {
          if (isJ2Scenario(event.target.value)) {
            onChange(event.target.value);
          }
        }}
      >
        {J2_SCENARIOS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  );
}
