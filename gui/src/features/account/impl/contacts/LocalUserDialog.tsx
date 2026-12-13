import { useEffect, useId, useRef, useState } from 'react';
import { Button, Dialog, Field, Notice } from '../../../../components/primitives';
import type { IdentityUsersAddParams } from '../../../../client/generated/types';
import { UNKNOWN_LOCAL_USER_ADD, type AddLocalUser, type AddLocalUserResult } from './contact-users';

export function LocalUserDialog({ add, onClose, onRefresh }: {
  readonly add: AddLocalUser;
  readonly onClose: () => void;
  readonly onRefresh: () => void;
}) {
  const id = useId();
  const [kind, setKind] = useState<IdentityUsersAddParams['kind']>('member');
  const [owner, setOwner] = useState('');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Exclude<AddLocalUserResult, { kind: 'ok' }> | null>(null);
  const pending = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const displayName = name.trim();
  const account = owner.trim();
  const valid = kind === 'member' ? account.length > 0 : displayName.length > 0;
  const unknown = outcome?.kind === 'unknown';
  const submit = async () => {
    if (!valid || pending.current || unknown) return;
    pending.current = true;
    setBusy(true);
    setOutcome(null);
    try {
      const params = {
        kind,
        ...(kind === 'member' ? { owner: account } : {}),
        ...(displayName ? { displayName } : {}),
      };
      const result = await add(params).catch(() => UNKNOWN_LOCAL_USER_ADD);
      if (!mounted.current) return;
      if (result.kind === 'ok') {
        onRefresh();
        onClose();
      } else {
        setOutcome(result);
      }
    } finally {
      pending.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  const close = () => {
    if (!pending.current) onClose();
  };
  return (
    <Dialog
      open
      title="新增本地用户"
      description="只登记到此设备的通讯录，不会邀请用户加入组织，也不会创建账号。"
      onClose={close}
    >
      <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <Field label="用户类型" htmlFor={`${id}-kind`}>
          <select id={`${id}-kind`} value={kind} disabled={busy || unknown} onChange={(event) => setKind(event.target.value === 'guest' ? 'guest' : 'member')}>
            <option value="member">有账号的用户</option>
            <option value="guest">访客（无账号）</option>
          </select>
        </Field>
        {kind === 'member' ? (
          <Field label="用户账号" htmlFor={`${id}-owner`} required>
            <input id={`${id}-owner`} value={owner} disabled={busy || unknown} autoComplete="off" onChange={(event) => setOwner(event.target.value)} />
          </Field>
        ) : null}
        <Field label="显示名称" htmlFor={`${id}-name`} required={kind === 'guest'}>
          <input id={`${id}-name`} value={name} disabled={busy || unknown} autoComplete="off" onChange={(event) => setName(event.target.value)} />
        </Field>
        {outcome ? <Notice tone={unknown ? 'warning' : 'danger'} role="alert">{outcome.text}</Notice> : null}
        <div className="ui-dialog__actions">
          {unknown ? (
            <>
              <Button onClick={close}>关闭</Button>
              <Button variant="primary" onClick={() => { onRefresh(); onClose(); }}>重读本地用户</Button>
            </>
          ) : (
            <>
              <Button disabled={busy} onClick={close}>取消</Button>
              <Button type="submit" variant="primary" loading={busy} disabled={!valid}>新增</Button>
            </>
          )}
        </div>
      </form>
    </Dialog>
  );
}
