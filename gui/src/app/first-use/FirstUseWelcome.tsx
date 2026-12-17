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
      <div className="first-use-welcome__hero">
        <h2 className="first-use-welcome__title">你好我是mobe</h2>
        <p className="first-use-welcome__tagline">欢迎加入新世纪的 agent 网络。</p>
        <div className="first-use__actions">
          <Button variant="primary" onClick={onLogin}>立即加入</Button>
        </div>
      </div>
    </Card>
  );
}
