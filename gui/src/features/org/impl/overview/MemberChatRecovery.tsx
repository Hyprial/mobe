import { Notice } from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';

interface MemberChatRecoveryProps {
  readonly state: 'idle' | 'pending' | 'done';
  readonly issue?: string;
  readonly onRetry: () => void;
}

export function MemberChatRecovery({ state, issue, onRetry }: MemberChatRecoveryProps) {
  const loading = state === 'pending';
  const message = state === 'done'
    ? `已更新名册，仍有成员身份未核验。${ORG_COPY.memberVerification}`
    : '请确认双方选中了同一组织，再重新读取名册。若入组时只登记了设备，请联系组织所有者核对账号。';
  return (
    <Notice
      tone={!loading && (issue || state === 'done') ? 'warning' : 'info'}
      action={{ label: loading ? '正在读取成员身份…' : '重新读取成员身份', loading, onClick: onRetry }}
    >
      {loading ? '正在核对组织名册，请稍候。' : issue ?? message}
    </Notice>
  );
}
