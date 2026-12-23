/**
 * The page shown when no session could be established or an open one ended.
 *
 * Decision record (#1649, 2026-12-21)
- SESSION_REQUIRED has two origins. With a status the host refused the session:
  it ended (host exited or restarted, or the view was logged out). Without one
  the page itself had neither a launch grant nor a view credential: the address was
  opened directly. Only the first may say that the session ended.
- The reload button is shown only when a reload can still reach a session
  (`canReload`, decided by `canResumeSession`). A button that always lands on
  this page again is not offered.
- In the desktop app an ended session offers the shell's relaunch instead
  (`onReopen`, #1683). It is a click only: the page never asks by itself.
- The direct-open copy is the owner-approved text of PR-F FIX-004.
 */
import { BrowserBootstrapError } from './backend';
import { Button } from '../components/primitives';
import brandMark from '../assets/brand/mobe-mark.svg';

const DIRECT_OPEN = {
  title: '这个页面不能直接打开',
  body: '请回到 mobe gui 打开的那个标签页。如果它已经关闭，请在终端重新运行 mobe gui（若上一次仍在运行，先在那个终端按 Ctrl-C 停止）。',
};
const SESSION_ENDED = {
  title: '会话已结束',
  body: '这个页面的会话已经结束，刷新不能恢复，请重新打开 mobe。使用桌面应用时，退出应用后再打开；使用终端时，重新运行 mobe gui（若上一次仍在运行，先在那个终端按 Ctrl-C 停止）。',
};
const SESSION_ENDED_IN_APP = {
  title: SESSION_ENDED.title,
  body: '这个页面的会话已经结束。点「重新打开」会重新启动 mobe 界面。',
};
const RECOVERY_TIMEOUT = {
  title: '本机服务连接超时',
  body: '请重新检查；若仍未恢复，请重新打开 mobe。',
};

function sessionEnded(error: unknown): boolean {
  return error instanceof BrowserBootstrapError && error.code === 'SESSION_REQUIRED' && error.status !== null;
}

function copyFor(error: unknown, inApp: boolean) {
  if (!(error instanceof BrowserBootstrapError)) return DIRECT_OPEN;
  if (error.code === 'SESSION_RECOVERY_TIMEOUT') return RECOVERY_TIMEOUT;
  if (error.code === 'SESSION_CONTRACT_UNSUPPORTED') return {
    title: '版本不一致',
    body: '页面和服务不是同一版本，请更新到同一提交。',
  };
  if (error.code === 'LAUNCH_GRANT_INVALID') return {
    title: '启动链接已失效',
    body: '链接无效或已失效，请重新打开 mobe。',
  };
  if (!sessionEnded(error)) return DIRECT_OPEN;
  return inApp ? SESSION_ENDED_IN_APP : SESSION_ENDED;
}

export function BootstrapUnavailable({ error, canReload, onReload, onReopen }: {
  readonly error: unknown;
  readonly canReload: boolean;
  readonly onReload: () => void;
  readonly onReopen?: (() => void) | undefined;
}) {
  const code = error instanceof BrowserBootstrapError ? error.code : 'BOOTSTRAP_FAILED';
  const { title, body } = copyFor(error, onReopen !== undefined);
  return <main className="app app-first-run bootstrap-page">
    <section
      className="bootstrap-card"
      data-page="bootstrap-unavailable"
      aria-labelledby="bootstrap-title"
    >
      <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />
      <h1 className="bootstrap-card__title" id="bootstrap-title">{title}</h1>
      <p className="bootstrap-card__body" role="alert">{body}</p>
      {canReload && <Button variant="primary" className="bootstrap-primary-layout" onClick={onReload}>
        重新检查
      </Button>}
      {onReopen !== undefined && sessionEnded(error)
        && <Button variant="primary" className="bootstrap-primary-layout" onClick={onReopen}>
          重新打开
        </Button>}
      <p className="bootstrap-card__code">
        问题编号：<code data-bootstrap-code={code}>{code}</code>
      </p>
    </section>
  </main>;
}
