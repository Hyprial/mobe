/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4):
 * - Pure view inside the shell's PopoverFrame. Rows are not buttons; the trailing gear 「<名字> 的设置」 opens the
 *   device page, so there is one control per row and no nested buttons.
 * - There is no 「添加设备」 control (owner ruling 31: the prototype's toast is an explanation, not an action).
 * Decision update (#1487, 2026-12-20):
 * - On a composition with a host link the popover opens with the 「电脑」 block (`HostLinkSection`), whose
 *   「添加电脑」 pairs another computer; that is a real action of the phone, not the prototype's 添加设备.
 * - `model` is null when the composition serves no device read: the popover then holds the 「电脑」 block alone, so
 *   a phone whose computer serves no callable read can still switch or disconnect.
 * Decision update (#1478, 2026-12-24; owner feedback: the phone entry was expected here):
 * - 「连接手机」 stands below the list, outside the rows, so a row keeps its one control. The view only reports the
 *   press: the dialog is a shell modal, because this popover unmounts its content at the first press outside it.
 */
import { Button, ErrorState, IconButton, ListRow, LoadingState } from '../../../../components/primitives';
import { PopoverFrame } from '../../../../components/shell';
import type { DevicesActions, DevicesViewModel } from './devices-view-model';
import type { HostLinkActions, HostLinkSnapshot } from './host-link';
import { HostLinkSection } from './HostLinkSection';

export interface DevicesPopoverViewProps {
  readonly onReadOthers?: () => void;
  readonly onConnectPhone?: () => void;
  readonly model: DevicesViewModel | null;
  readonly localDeviceId?: string | null;
  readonly actions: DevicesActions;
  readonly hostLink?: { readonly snapshot: HostLinkSnapshot; readonly actions: HostLinkActions } | null;
}

export function DevicesPopoverView({ model, actions, onReadOthers, onConnectPhone, hostLink, localDeviceId }: DevicesPopoverViewProps) {
  return (
    <PopoverFrame label={model?.heading ?? '电脑'}>
      <div className="device-popover">
        {hostLink ? <HostLinkSection snapshot={hostLink.snapshot} actions={hostLink.actions} /> : null}
        {model ? <h2 className="device-popover__heading">{model.heading}</h2> : null}
        {model?.status === 'loading' ? <LoadingState title="正在读取设备" /> : null}
        {model?.status === 'error' ? (
          <ErrorState title="设备列表读取失败" message="这次没有拿到设备列表，请重试。" retryable retryLabel="重试" onRetry={actions.onRetry} />
        ) : null}
        {model?.status === 'ready' ? (
          <ul className="device-popover__list" aria-label="设备列表">
            {model.rows.map((row) => (
              <li key={row.deviceId ?? 'current'}>
                <ListRow
                  className={`device-row device-row--${row.presence}`}
                  leading={<span className="device-dot" data-presence={row.presence} aria-hidden="true" />}
                  title={row.title}
                  titleSuffix={row.current ? <span className="device-row__current">当前</span> : null}
                  subtitle={row.subtitle || undefined}
                  trailing={<IconButton icon="gear" label={row.settingsLabel} onClick={() => actions.onOpenDevice(row.current ? null : row.deviceId)} />}
                />
                {localDeviceId && row.current && (row.deviceId === null || row.deviceId === localDeviceId) ? (
                  <div className="device-row__identity">本机标识 <bdi dir="ltr">{localDeviceId}</bdi></div>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
        {model && onReadOthers && <Button size="sm" variant="ghost" onClick={onReadOthers}>查看其他设备</Button>}
        {onConnectPhone ? <Button size="sm" variant="secondary" onClick={onConnectPhone}>连接手机</Button> : null}
      </div>
    </PopoverFrame>
  );
}
