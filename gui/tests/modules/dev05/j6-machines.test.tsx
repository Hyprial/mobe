/*
 * Decision record (GUI rework F-d1, 2026-12-08): the development machine
 * scenarios that used to build these models were deleted with their preview
 * dimension. The two synthetic models below are the same data inlined as
 * test-owned seeds, so the retained `features/network` machine section keeps
 * its rendering tests until P3 removes the module (Amendment 1: network is
 * P3's, not F's).
 */
import { render, screen, within } from '@testing-library/react';
import { vi } from 'vitest';
import { OrgMachines } from '../../../src/features/network/impl/OrgMachines';
import {
  buildHiddenMachineSectionModel,
  type MachineSectionModel,
  type MachineRecord,
} from '../../../src/features/network/impl/machine-view-model';
import { MACHINE_EMPTY_TEXT, MACHINE_TITLE, MACHINE_CURRENT_LABEL } from '../../../src/features/network';

const M14_MACHINES: readonly MachineRecord[] = [
  {
    id: 'studio-mac',
    hostname: 'studio-mac',
    system: 'macOS 合成系统',
    joinedAt: '2026-10-20 09:30',
    connection: 'online',
    current: true,
  },
  {
    id: 'travel-mac',
    hostname: 'travel-mac',
    system: 'macOS 合成系统',
    joinedAt: '2026-10-21 14:05',
    connection: 'online',
    current: false,
  },
];

const MODEL_BASE = {
  title: MACHINE_TITLE,
  emptyText: null,
  currentLabel: MACHINE_CURRENT_LABEL,
} as const;

const M14_MODEL: MachineSectionModel = { ...MODEL_BASE, scene: 'm14', machines: M14_MACHINES };
const M15_MODEL: MachineSectionModel = { ...MODEL_BASE, scene: 'm15', machines: [], emptyText: MACHINE_EMPTY_TEXT };
const OFFLINE_MODEL: MachineSectionModel = { ...M14_MODEL, machines: [
  M14_MACHINES[0]!,
  { ...M14_MACHINES[1]!, connection: 'offline' as const },
] };
describe('J6 machine section rendering', () => {
  it('renders nothing for the hidden scene', () => {
    const model = buildHiddenMachineSectionModel();
    const { container } = render(<OrgMachines model={model} />);

    expect(container).toBeEmptyDOMElement();
  });

  it('lists two machines with hostname, system, join time and connection state', () => {
    render(<OrgMachines model={M14_MODEL} />);

    const list = screen.getByRole('list', { name: '机器列表' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(2);

    expect(within(list).getByText('studio-mac')).toBeInTheDocument();
    expect(within(list).getByText('travel-mac')).toBeInTheDocument();
    expect(within(list).getAllByText('这台电脑')).toHaveLength(1);
    expect(within(list).getAllByText('在线').length).toBeGreaterThan(0);
    expect(within(list).getAllByText(/合成系统/).length).toBe(2);
    expect(within(list).getAllByText(/2026-10/).length).toBe(2);
  });

  it('never renders a remove action for the current machine', () => {
    render(<OrgMachines model={M14_MODEL} />);

    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByText('移除')).not.toBeInTheDocument();
  });

  it('shows the offline state for a non-current machine', () => {
    render(<OrgMachines model={OFFLINE_MODEL} />);

    expect(screen.getAllByText('离线')).toHaveLength(1);
    expect(screen.getByText('这台电脑')).toBeInTheDocument();
  });

  it('shows the empty text when the joined organization has no machines', () => {
    render(<OrgMachines model={M15_MODEL} />);

    expect(screen.getByText('还没有机器记录')).toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
  });

  it('renders without requests or storage writes', () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);

    render(<OrgMachines model={M14_MODEL} />);

    expect(fetchSpy).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);

    vi.unstubAllGlobals();
  });
});
