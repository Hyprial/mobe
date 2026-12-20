/**
 * Decision record (WP1 composition root, 2026-11-09; deep modules 2026-11-10):
- The entry is the only token-aware file, and it carries no mock code: the
  `__MOBE_DEV_PREVIEW__` and `__MOBE_PARITY__` branches dynamically
  import `dev/parity-composition`, which owns the scenario URL contract, the
  mock kit and both mock entry renderers. With both tokens false the formal
  `dist` runs the same-origin backend composition only, and the dynamic
  imports are dead code — the module, the URL scenario strings and the
  scenario data are all DCE'd out of the release artifact (verified by the
  production copy gate). The dynamic dev import is the single built-in
  exception of the import-boundary gate.
- Build shapes: `__MOBE_DEV_PREVIEW__` mounts the development preview
  (product tree in `#root`, floating tools portal outside it) around the same
  `App`; `__MOBE_PARITY__` builds the separate `dist-parity` TEST artifact
  with exactly the same mock composition and no development tooling. The
  parity artifact registers the chat mock port like the development entry;
  the formal artifact gate scans only the formal `dist`.
- Mock input contract (WP6), consumed inside the parity module by both mock
  entries: the scenario URL query;
  a present scenario id selects the pure URL-derived composition so identical
  ids render identical trees; absent parameters keep the default entry
  behaviour. Product components never read the environment or the URL.
  Retired input (GUI rework F-d1, 2026-12-08): the first-run gate query left
  with the first-run wizard.
- Developer tools (PR 4b-G, 2026-11-15): the formal entry loads the tool layer
  with one dynamic import of `./dev/tools`, only after the session response
  carries `devTools`. The host alone reports that capability; no URL
  parameter, storage key, global or build flag turns it on here. The import
  is a separate chunk emitted under `dist/dev-tools/`, so a launch without the
  capability never requests it. The layer is independent of the session
  generation and is not remounted on refresh. The second allowed specifier in
  the parity gate is this one.
- PR-F FIX-004: the production failure page keeps the owner-approved copy and
  the bootstrap code; bootstrap judgement and DCE/host logic are unchanged.
 */
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { browserDrafts } from './app/browser-drafts';
import { Button, LoadingState } from './components/primitives';
import brandMark from './assets/brand/mobe-mark.svg';
import {
  BrowserBootstrapError,
  MobileShellRoot,
  connectBrowserBackend,
  getMobileShellBridge,
  watchBrowserSession,
  type BrowserBackendBootstrap,
  type BackendTransition,
} from './app/backend';
import { landingRoute, type GuiRoute } from './state/routes';

/** Declared by the build (vite define, dev tooling group); module-local on purpose. */
declare const __MOBE_PARITY__: boolean;

import './styles/tokens.css';
import './styles/app.css';
import './styles/workspace-pages.css';
import './styles/shadcn.css';
import './styles/bootstrap-unavailable.css';
import './styles/bootstrap-transition.css';

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Missing #root element');
}
const root: HTMLElement = rootElement;

// PR-F FIX-004：production 无可信启动器会话时的正式失败页（v13 视觉 + owner 文案）。
// 只渲染 owner 批准的文案与问题编号；bootstrap 判定与 DCE/host 逻辑不变。
function BootstrapUnavailable({ error }: { readonly error: unknown }) {
  const code = error instanceof BrowserBootstrapError ? error.code : 'BOOTSTRAP_FAILED';
  const recoveryTimeout = code === 'SESSION_RECOVERY_TIMEOUT';
  return <main className="app app-first-run bootstrap-page">
    <section
      className="bootstrap-card"
      data-page="bootstrap-unavailable"
      aria-labelledby="bootstrap-title"
    >
      <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />
      <h1 className="bootstrap-card__title" id="bootstrap-title">
        {recoveryTimeout ? '本机服务连接超时' : '这个页面不能直接打开'}
      </h1>
      <p className="bootstrap-card__body" role="alert">
        {recoveryTimeout
          ? '请重新检查；若仍未恢复，请重新打开 mobe。'
          : '请回到 mobe gui 打开的那个标签页。如果它已经关闭，请在终端重新运行 mobe gui（若上一次仍在运行，先在那个终端按 Ctrl-C 停止）。'}
      </p>
      <Button variant="primary" className="bootstrap-primary-layout" onClick={() => window.location.reload()}>
        重新检查
      </Button>
      <p className="bootstrap-card__code">
        问题编号：<code data-bootstrap-code={code}>{code}</code>
      </p>
    </section>
  </main>;
}

function BootstrapTransition({ reason }: { readonly reason: BackendTransition }) {
  const title = reason === 'logout' ? '正在退出本机登录'
    : reason === 'initialize' ? '正在启动本机服务' : '正在连接本机服务';
  return <main className="app app-first-run bootstrap-page bootstrap-transition">
    <section className="bootstrap-card bootstrap-transition__card" aria-label="mobe" data-page="bootstrap-transition">
      <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />
      <LoadingState title={title} className="bootstrap-transition__status" />
    </section>
  </main>;
}

async function renderApp(): Promise<void> {
  if (__MOBE_DEV_PREVIEW__) {
    const { renderDevEntry } = await import('./dev/parity-composition');
    await renderDevEntry(root);
    return;
  }
  if (__MOBE_PARITY__) {
    const { renderParityEntry } = await import('./dev/parity-composition');
    await renderParityEntry(root);
    return;
  }

  const mobileBridge = getMobileShellBridge();
  if (mobileBridge) {
    const application = createRoot(root);
    application.render(
      <StrictMode>
        <MobileShellRoot
          bridge={mobileBridge}
          brandMark={brandMark}
          renderConnected={({ hostKey, connection, capabilities, initialPage, onPageChange }) => (
            <App
              key={hostKey}
              backend={{ status: 'connected', connection }}
              capabilities={capabilities}
              initialPage={initialPage}
              onPageChange={onPageChange}
            />
          )}
        />
      </StrictMode>,
    );
    return;
  }

  const application = createRoot(root);
  const drafts = browserDrafts();
  const changing = (reason: BackendTransition) => {
    drafts?.change(reason);
    application.render(<BootstrapTransition reason={reason} />);
  };
  changing('reconnect');
  let route: GuiRoute | undefined;
  const rememberRoute = (next: GuiRoute) => {
    route = next.page === 'chat' && !next.draftId
      ? { page: 'chat', conversationId: next.conversationId, targetUri: next.targetUri, orgId: next.orgId }
      : landingRoute(next.page);
  };
  const connected = (bootstrap: BrowserBackendBootstrap, restoreNavigation = false) => {
    if (route && !restoreNavigation) route = landingRoute(route.page);
    application.render(
      <StrictMode>
        <App
          key={bootstrap.session.generation}
          chatDrafts={drafts?.connect(bootstrap.session)}
          backend={{ status: 'connected', connection: bootstrap.connection }}
          initialRoute={route}
          onRouteChange={rememberRoute}
        />
      </StrictMode>,
    );
  };
  const failed = (error: unknown) => {
    if (error instanceof BrowserBootstrapError && (error.status === 401 || error.status === 403
      || error.code === 'SESSION_VIEW_MISMATCH' || error.code === 'SESSION_REQUIRED')) drafts?.clear();
    application.render(<StrictMode><BootstrapUnavailable error={error} /></StrictMode>);
  };
  try {
    const bootstrap = await connectBrowserBackend();
    connected(bootstrap);
    const devTools = bootstrap.session.devTools;
    if (devTools) {
      const { ensureDevToolsContainer, mountDevTools } = await import('./dev/tools');
      mountDevTools(ensureDevToolsContainer(root), { dataSource: 'backend', apiDocs: devTools.apiDocs });
    }
    const stop = watchBrowserSession(bootstrap, {
      connected,
      changing,
      failed,
    });
    window.addEventListener('pagehide', () => { drafts?.leave(); stop(); }, { once: true });
    window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
  } catch (error) {
    failed(error);
  }
}

void renderApp();
