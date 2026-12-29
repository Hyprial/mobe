/**
 * Decision record (#1487, 2026-12-20): the 「电脑」 block of the device entry on a composition with a host link.
 * The connected computer is one row marked 已连接; each other paired computer has a 「切换到 <名>」 button; 添加电脑
 * and 断开连接 close the block. The computer's address is not shown, as the owner asked. While a switch or
 * disconnect is in flight every control is disabled.
 */
import { Button, ListRow } from '../../../../components/primitives';
import type { HostLinkActions, HostLinkSnapshot } from './host-link';

export interface HostLinkSectionProps {
  readonly snapshot: HostLinkSnapshot;
  readonly actions: HostLinkActions;
}

export function HostLinkSection({ snapshot, actions }: HostLinkSectionProps) {
  const { current, others, busy } = snapshot;
  return (
    <section className="device-popover__hosts" aria-label="电脑">
      <h2 className="device-popover__heading">电脑</h2>
      <ul className="device-popover__list">
        <li>
          <ListRow
            className="device-row device-row--online"
            leading={<span className="device-dot" data-presence="online" aria-hidden="true" />}
            title={current.label}
            titleSuffix={<span className="device-row__current">已连接</span>}
          />
        </li>
        {!snapshot.singleTarget && others.map((host) => (
          <li key={host.targetHost}>
            <ListRow
              className="device-row"
              leading={<span className="device-dot" data-presence="offline" aria-hidden="true" />}
              title={host.label}
              trailing={<Button size="sm" variant="ghost" disabled={busy} aria-label={`切换到 ${host.label}`}
                onClick={() => actions.switchTo(host.targetHost)}>切换</Button>}
            />
          </li>
        ))}
      </ul>
      <div className="device-popover__host-actions">
        {!snapshot.singleTarget && (
          <Button size="sm" variant="secondary" disabled={busy} onClick={actions.addComputer}>添加电脑</Button>
        )}
        <Button size="sm" variant="ghost" disabled={busy} onClick={actions.disconnect}>断开连接</Button>
      </div>
    </section>
  );
}
