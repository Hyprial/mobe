import { Notice } from '../../../../components/primitives';

interface MemberChatRecoveryProps {
  readonly state: 'idle' | 'pending' | 'done';
  readonly issue?: string;
  readonly onRetry: () => void;
}

export function MemberChatRecovery({ state, issue, onRetry }: MemberChatRecoveryProps) {
  const loading = state === 'pending';
  const message = state === 'done'
    ? '已重新读取名册，仍有成员身份未核验。请联系组织所有者确认入组时是否核验了账号。'
    : '请确认双方已选中同一组织。若重新读取后仍无法核验，请联系组织所有者确认入组时是否核验了账号。';
  return (
    <Notice
      tone={!loading && (issue || state === 'done') ? 'warning' : 'info'}
      action={{ label: loading ? '正在读取成员身份…' : '重新读取成员身份', loading, onClick: onRetry }}
    >
      {loading ? '正在核对组织名册，请稍候。' : issue ?? message}
    </Notice>
  );
}
