/**
 * Decision record (first-use onboarding, #522 F01 / B01, 2026-12-12):
 * - Welcoming transition and setup progress for signed-out confirmed users on
 *   LoginRequiredPage. Uses the shared Avatar mobe figure and Stepper primitive.
 * - Keeps the direct 去登录 action and 请先登录 cue intact for existing shell routes
 *   and callers, while offering 立即加入 -> 登录 mobe 账号 with 首次设置进度 and
 *   重新开始 back to the welcome hero.
 * - Unconfirmed accounts stay on the honest 账号状态未确认 path with 刷新账号状态.
 */
import { useEffect, useRef, useState } from 'react';
import { Avatar } from '../../components/avatar';
import { Button, Card, EmptyState, PageHeader, Stepper } from '../../components/primitives';
import type { GuiPage } from '../../state/gui-view-model';
import { SIGNED_OUT_STEPS } from './first-use-model';
import './first-use.css';

const TITLES: Partial<Record<GuiPage, string>> = {
  contacts: 'Agent',
  chat: '聊天',
  org: '组织',
};

const MOBE_WELCOME_SUBJECT = {
  kind: 'agent' as const,
  name: 'mobe',
  look: { shape: 'oval' as const, hue: 'amber' as const },
};

export interface FirstUseWelcomeProps {
  readonly page: GuiPage;
  readonly confirmed: boolean;
  readonly onLogin: () => void;
  readonly onRefresh: () => void;
}

export function FirstUseWelcome({ page, confirmed, onLogin, onRefresh }: FirstUseWelcomeProps) {
  const [stage, setStage] = useState<'welcome' | 'login'>('welcome');
  const stageHeadingRef = useRef<HTMLHeadingElement>(null);
  const transitioned = useRef(false);

  useEffect(() => {
    if (!confirmed) {
      setStage('welcome');
      transitioned.current = false;
      return;
    }
    if (transitioned.current) {
      stageHeadingRef.current?.focus();
    }
  }, [confirmed, stage]);

  const moveStage = (next: 'welcome' | 'login') => {
    transitioned.current = true;
    setStage(next);
  };

  if (!confirmed) {
    return (
      <section className="page first-use-page" data-page={page}>
        <PageHeader title={TITLES[page] ?? '聊天'} />
        <Card padding="lg" className="first-use-welcome">
          <EmptyState title="账号状态未确认" />
          <div className="first-use__actions">
            <Button variant="primary" onClick={onLogin}>去登录</Button>
            <Button variant="secondary" onClick={onRefresh}>刷新账号状态</Button>
          </div>
        </Card>
      </section>
    );
  }

  return (
    <section className="page first-use-page" data-page={page}>
      <PageHeader title={TITLES[page] ?? '聊天'} />
      <Card padding="lg" className="first-use-welcome">
        {stage === 'welcome' ? (
          <div className="first-use-welcome__hero">
            <Avatar subject={MOBE_WELCOME_SUBJECT} size={72} decorative />
            <h2 ref={stageHeadingRef} tabIndex={-1} className="first-use-welcome__title">
              你好，我是 mobe
            </h2>
            <p className="first-use-welcome__tagline">欢迎加入新世纪的 agent 网络。</p>
            <p className="first-use-welcome__cue">请先登录</p>
            <div className="first-use__actions">
              <Button variant="primary" onClick={() => moveStage('login')}>立即加入</Button>
              <Button variant="secondary" onClick={onLogin}>去登录</Button>
            </div>
          </div>
        ) : (
          <div className="first-use-welcome__step">
            <Stepper
              ariaLabel="首次设置进度"
              currentId="account"
              steps={SIGNED_OUT_STEPS}
            />
            <h2 ref={stageHeadingRef} tabIndex={-1} className="first-use-welcome__title">
              登录 mobe 账号
            </h2>
            <p className="first-use-welcome__cue">请先登录</p>
            <p className="first-use-welcome__body">
              前往账号设置完成登录或注册；授权通过后再检查当前设备状态并配置 AI 引擎。
            </p>
            <div className="first-use__actions">
              <Button variant="primary" onClick={onLogin}>去登录</Button>
              <Button variant="text" size="compact" onClick={() => moveStage('welcome')}>重新开始</Button>
            </div>
          </div>
        )}
      </Card>
    </section>
  );
}
