/** Confirmed signed-out users start at login. Authorization still requires a click. */
import { Button, Card, EmptyState } from '../../components/primitives';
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
        <h2 className="first-use-welcome__title">
          登录 mobe 账号
        </h2>
        <p className="first-use-welcome__cue">请先登录</p>
        <p className="first-use-welcome__body">
          前往用户设置登录或注册。
        </p>
        <div className="first-use__actions">
          <Button variant="primary" onClick={onLogin}>去登录</Button>
        </div>
      </div>
    </Card>
  );
}
