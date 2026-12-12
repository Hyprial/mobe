/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4):
 * - Pure view inside the shell's PopoverFrame. Rows are not buttons; the trailing gear 「<名字> 的设置」 opens the
 *   device page, so there is one control per row and no nested buttons.
 * - There is no 「添加设备」 control (owner ruling 31: the prototype's toast is an explanation, not an action).
 */
import { Button, ErrorState, IconButton, ListRow, LoadingState } from '../../../../components/primitives';
import { PopoverFrame } from '../../../../components/shell';
import type { DevicesActions, DevicesViewModel } from './devices-view-model';

export interface DevicesPopoverViewProps {
  readonly onReadOthers?: () => void;
  readonly model: DevicesViewModel;
  readonly actions: DevicesActions;
}

export function DevicesPopoverView({ model, actions, onReadOthers }: DevicesPopoverViewProps) {
  return (
    <PopoverFrame label={model.heading}>
      <div className="device-popover">
        <h2 className="device-popover__heading">{model.heading}</h2>
        {model.status === 'loading' ? <LoadingState title="正在读取设备" /> : null}
        {model.status === 'error' ? (
          <ErrorState title="设备列表读取失败" message="这次没有拿到设备列表，请重试。" retryable retryLabel="重试" onRetry={actions.onRetry} />
        ) : null}
        {model.status === 'ready' ? (
          <ul className="device-popover__list" aria-label="设备列表">
            {model.rows.map((row) => (
              <li key={row.deviceId ?? 'current'}>
                <ListRow
                  className={`device-row device-row--${row.presence}`}
                  leading={<span className="device-dot" data-presence={row.presence} aria-hidden="true" />}
                  title={(
                    <>
                      {row.title}
                      {row.current ? <span className="device-row__current">当前</span> : null}
                    </>
                  )}
                  subtitle={row.subtitle || undefined}
                  trailing={<IconButton icon="gear" label={row.settingsLabel} onClick={() => actions.onOpenDevice(row.current ? null : row.deviceId)} />}
                />
              </li>
            ))}
          </ul>
        ) : null}
        {onReadOthers && <Button size="sm" variant="ghost" onClick={onReadOthers}>查看其他设备</Button>}
      </div>
    </PopoverFrame>
  );
}
