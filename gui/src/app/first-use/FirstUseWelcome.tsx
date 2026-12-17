/** Confirmed signed-out users start at login. Authorization still requires a click. */
import { Button, Card, EmptyState, Stepper } from '../../components/primitives';
import { SIGNED_OUT_STEPS } from './first-use-model';
import './first-use.css';

export interface FirstUseWelcomeProps {
  readonly confirmed: boolean;
  readonly onLogin: () => void;
  readonly onRefresh: () => void;
}

export function FirstUseWelcome({ confirmed, onLogin, onRefresh }: FirstUseWelcomeProps) {
  if (!confirmed) {
    return (
      <Card padding="lg" className="first-use-welcome">
        <EmptyState title="账号状态未确认" />
        <div className="first-use__actions">
          <Button variant="primary" onClick={onLogin}>去登录</Button>
          <Button variant="secondary" onClick={onRefresh}>刷新账号状态</Button>
        </div>
      </Card>
    );
  }

  return (
    <Card padding="lg" className="first-use-welcome">
      <div className="first-use-welcome__step">
        <Stepper
          ariaLabel="首次设置进度"
          currentId="account"
          steps={SIGNED_OUT_STEPS}
        />
        <h2 className="first-use-welcome__title">
          登录 mobe 账号
        </h2>
        <p className="first-use-welcome__cue">请先登录</p>
        <p className="first-use-welcome__body">
          前往账号设置完成登录或注册；授权通过后再检查当前设备状态并配置 AI 引擎。
        </p>
        <div className="first-use__actions">
          <Button variant="primary" onClick={onLogin}>去登录</Button>
        </div>
      </div>
    </Card>
  );
}
