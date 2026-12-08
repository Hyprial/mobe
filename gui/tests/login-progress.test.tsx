import { describe, expect, it } from 'vitest';
import type { AccountProgress } from '../src/features/account';
import {
  LONG_WAIT_SECONDS,
  WAIT_TIMEOUT_SECONDS,
  accountProgressCopy,
  waitNotice,
} from '../src/features/account/impl/AccountProgressPanel';

describe('login progress copy', () => {
  it('maps real events without inventing saving or success', () => {
    const events: AccountProgress['event'][] = [
      'device',
      'authenticated',
      'committed',
      'unknown',
    ];
    for (const event of events) {
      const copy = accountProgressCopy({ event }, true);
      const text = `${copy.title} ${copy.detail}`;
      expect(text).not.toMatch(/正在保存|保存登录|已成功登录|账号已登录/);
    }
    expect(accountProgressCopy({ event: 'device' }, true).title)
      .toContain('请在浏览器完成登录或注册');
    expect(accountProgressCopy({ event: 'unknown' }, true).detail)
      .toContain('不视为登录成功');
  });

  it('describes long waits and timeouts without claiming success', () => {
    expect(waitNotice(LONG_WAIT_SECONDS - 1)).toBeNull();
    expect(waitNotice(LONG_WAIT_SECONDS)).toContain('仍在等待登录结果');
    expect(waitNotice(WAIT_TIMEOUT_SECONDS)).toContain('仍未确认');
    expect(waitNotice(WAIT_TIMEOUT_SECONDS)).toContain('可取消或重试');
  });
});
