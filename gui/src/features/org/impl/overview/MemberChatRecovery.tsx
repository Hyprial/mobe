import { Notice } from '../../../../components/primitives';

export function MemberChatRecovery({ onRetry }: { readonly onRetry: () => void }) {
  return (
    <Notice action={{ label: '重新读取成员身份', onClick: onRetry }}>
      请确认双方已选中同一组织。若重新读取后仍无法核验，请联系组织所有者确认入组时是否核验了账号。
    </Notice>
  );
}
