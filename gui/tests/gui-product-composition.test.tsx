import { authenticatedTestActions, signedInDeviceCapabilities } from './support/demo-baseline';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { App } from '../src/App';
import type { GuiCapabilities } from '../src/app/capabilities';
import {
  FIXTURE_AGENTS,
  FIXTURE_CONNECTIONS,
  FIXTURE_THREADS,
} from '../src/dev/fixtures/demo';
import type { StateBaseline } from '../src/state/appReducer';
import type { StateSeed } from '../src/state/types';
import type { SessionAgent as ChatTarget } from '../src/state/gui-view-model';

const DEMO_BASELINE: StateBaseline = {
  targets: FIXTURE_AGENTS,
  connections: FIXTURE_CONNECTIONS,
  threads: FIXTURE_THREADS,
};

const DEVICE_PORT: GuiCapabilities = signedInDeviceCapabilities();

function fixtureComposition(capabilities: GuiCapabilities = DEVICE_PORT) {
  return <App baseline={DEMO_BASELINE} capabilities={capabilities} />;
}

function plainComposition(capabilities: GuiCapabilities = DEVICE_PORT) {
  return <App capabilities={capabilities} />;
}

async function openSettings(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  await user.click(screen.getByRole('button', { name: '用户设置' }));
}

afterEach(cleanup);

describe('converged settings carry no retired entry', () => {
  it('keeps the converged settings free of a first-run entry in the fixture composition', async () => {
    const user = userEvent.setup();
    render(fixtureComposition());

    await openSettings(user);

    expect(screen.queryByRole('button', { name: '打开首次设置' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '当前设备' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '设备' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '组织' })).toBeNull();
  });

  it('keeps the converged settings free of a first-run entry in the plain composition', async () => {
    const user = userEvent.setup();
    render(plainComposition());

    await openSettings(user);

    expect(screen.queryByRole('button', { name: '打开首次设置' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '当前设备' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '设备' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '组织' })).toBeNull();
  });
});

describe('same inputs render the same product tree', () => {
  it('renders identical markup for identical composition props across mounts', () => {
    const props = { baseline: DEMO_BASELINE } as const;
    const first = render(<App {...props} />).container.innerHTML;
    cleanup();
    const second = render(<App {...props} />).container.innerHTML;

    expect(second).toBe(first);
  });

  it('renders the same shell for the same injected capabilities across mounts', () => {
    const props = { capabilities: DEVICE_PORT };
    const first = render(<App {...props} />).container.innerHTML;
    cleanup();
    const second = render(<App {...props} />).container.innerHTML;

    expect(second).toBe(first);
  });

  it('keeps development tooling out of the product tree', () => {
    const { container } = render(fixtureComposition());

    expect(container.querySelector('.dev-preview-frame')).toBeNull();
    expect(container.querySelector('.dev-preview-toolbar')).toBeNull();
    expect(container.querySelector('[data-dev-label]')).toBeNull();
    expect(document.body).not.toHaveTextContent(/演示数据|隔离预览/);
  });
});

describe('composition-owned state seeds', () => {
  it('keeps seeded targets out of the conversation directory without a read port', async () => {
    const seededTarget: ChatTarget = {
      id: 'agent-seeded',
      kind: 'agent',
      displayName: '注入目标',
      role: '组合根种子',
      availability: 'available',
      avatarTone: 'lilac',
      modelLabel: '种子模型',
      capabilities: [],
    };
    const stateSeed: StateSeed = { targets: [seededTarget] };
    render(
      <App
        baseline={DEMO_BASELINE}
        capabilities={{ account: authenticatedTestActions() }}
        stateSeed={stateSeed}
      />,
    );

    const main = await screen.findByRole('main');
    expect(await screen.findByText('当前连接不能读取对话。')).toBeInTheDocument();
    expect(main).not.toHaveTextContent(/注入目标|Squire/);
    expect(screen.queryByRole('navigation', { name: '最近对话' })).not.toBeInTheDocument();
  });
});
