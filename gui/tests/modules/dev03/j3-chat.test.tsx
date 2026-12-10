/*
 * The archived J3 entry exercises the product's unavailable state. Conversation behavior is covered through
 * capabilities in chat-channels/, features/chat/, and dev-03/chat-workspace.test.tsx.
 */
import { render, screen, within } from '@testing-library/react';
import { App } from '../../../src/App';
import { AUTHENTICATED_TEST_CAPABILITIES, DEMO_BASELINE } from '../../support/demo-baseline';

function renderApp() {
  return render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} baseline={DEMO_BASELINE} />);
}

describe('J3 archived chat entry', () => {
  it('TC-001 TC-076 opens one chat surface and exposes no seeded conversation or composer without a read port', async () => {
    const { container } = renderApp();
    const main = screen.getByRole('main');
    expect(await within(main).findByText('当前连接不能读取对话。')).toBeInTheDocument();
    expect(container.querySelectorAll('[data-page="chat"]')).toHaveLength(1);
    expect(within(main).getByRole('heading', { level: 1, name: '聊天' })).toBeInTheDocument();
    expect(within(main).queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(within(main).queryByRole('list', { name: '消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '最近对话' })).not.toBeInTheDocument();
    expect(main).not.toHaveTextContent('Squire');
  });

  it('TC-003 TC-037 has no quick-chat launcher in the product shell', () => {
    renderApp();
    expect(screen.queryByRole('button', { name: /快捷对话/ })).not.toBeInTheDocument();
  });
});
