import { Notice, Stepper, type StepDefinition } from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';
import type { LeavePreview, RemovalPreview } from '../domain/types';

/**
 * 移除成员与离开组织共用的预览：受影响的设备、tailnet、authority，以及影响说明。
 * 预览变化后重新读取时传入上一次的预览，新出现的设备单独标出，便于核对。
 * 离开组织的预览没有修订号（本机离开不改 tailnet），不显示“预览版本”一行，
 * 影响一行标为“离开影响”；移除成员的预览标为“断连影响”。
 */
export function RemovalPreviewView({
  preview,
  previous,
}: {
  readonly preview: RemovalPreview | LeavePreview;
  readonly previous?: RemovalPreview | LeavePreview | null;
}) {
  const isNew = (device: string) => Boolean(previous) && !previous?.devices.includes(device);
  const isRemoval = 'revision' in preview;
  return (
    <>
      <dl className="org-manage-dialog__facts">
        <div>
          <dt>受影响的设备</dt>
          <dd>
            {preview.devices.length > 0 ? (
              <ul className="org-manage-dialog__devices">
                {preview.devices.map((device) => (
                  <li key={device}>
                    {device}
                    {isNew(device) ? <span className="org-manage-dialog__tag">新出现</span> : null}
                  </li>
                ))}
              </ul>
            ) : (
              '没有设备'
            )}
          </dd>
        </div>
        <div>
          <dt>tailnet</dt>
          <dd>{preview.tailnet}</dd>
        </div>
        <div>
          <dt>管理设备</dt>
          <dd>{preview.authority}</dd>
        </div>
        <div>
          <dt>{isRemoval ? ORG_COPY.removalImpactLabel : ORG_COPY.leaveImpactLabel}</dt>
          <dd>{preview.impact}</dd>
        </div>
        {isRemoval ? (
          <div>
            <dt>预览版本</dt>
            <dd>{preview.revision}</dd>
          </div>
        ) : null}
      </dl>
      <Notice tone="warning">{isRemoval ? ORG_COPY.removalRejoinWarning : ORG_COPY.leaveRejoinWarning}</Notice>
    </>
  );
}

const STAGES = ['已确认', '待 authority 或 OrgFS 处理', '待 tailnet 处理', '完成'] as const;

/** 提交后的阶段：只标记已确认；后续阶段以后端事件或刷新为准。 */
export function RemovalStages() {
  const steps: StepDefinition[] = STAGES.map((label, index) => ({
    id: `stage-${index}`,
    label,
    status: index === 0 ? 'completed' : index === 1 ? 'active' : 'pending',
  }));
  return <Stepper steps={steps} currentId="stage-1" ariaLabel="处理阶段" className="org-manage-dialog__stages" />;
}
