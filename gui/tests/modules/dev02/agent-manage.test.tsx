import { getAgentExtension } from '../../../src/features/agents/impl/agent-extensions';

describe('agent-extensions 视图模型', () => {
  it('缺省扩展全部落在状态未确认', () => {
    const view = getAgentExtension(undefined, 'agent-anyone');
    expect(view.runtime).toBe('unknown');
    expect(view.providerGrants).toEqual([]);
    expect(view.capabilityGrants).toEqual([]);
    expect(view.preset).toBe(false);
  });

  it('Squire 按 fixture id 识别为预配置', () => {
    expect(getAgentExtension(undefined, 'agent-squire').preset).toBe(true);
    expect(getAgentExtension({}, 'agent-squire').preset).toBe(true);
  });
});
