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
- The production failure page and its copy live in `app/BootstrapUnavailable`;
  this file decides only when it is shown and whether a reload can help.
 */
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { browserDrafts } from './app/browser-drafts';
import { createInviteLogin } from './app/shell/invite-login';
import { BootstrapUnavailable } from './app/BootstrapUnavailable';
import { nativeRelaunch } from './platform/auth';
import { LoadingState } from './components/primitives';
import brandMark from './assets/brand/mobe-mark.svg';
import {
  BrowserBootstrapError,
  canResumeSession,
  MobileShellRoot,
  connectBrowserBackend,
  getMobileShellBridge,
  readMacRemoteBridge,
  watchBrowserSession,
  type BrowserBackendBootstrap,
  type BackendTransition,
} from './app/backend';
import { DEFAULT_ROUTE, landingRoute, type GuiRoute } from './state/routes';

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

  const remote = readMacRemoteBridge();
  if (remote === null) {
    createRoot(root).render(<main className="app app-first-run bootstrap-page" role="alert">
      远程连接初始化失败，请关闭此窗口后重新打开。
    </main>);
    return;
  }
  const mobileBridge = remote ?? getMobileShellBridge();
  if (mobileBridge) {
    const application = createRoot(root);
    application.render(
      <StrictMode>
        <MobileShellRoot
          bridge={mobileBridge}
          macRemote={!!remote}
          brandMark={brandMark}
          renderConnected={({ hostKey, connection, capabilities, chatDrafts, initialPage, onPageChange, initialRoute, onRouteChange }) => (
            <App
              key={hostKey}
              backend={{ status: 'connected', connection }}
              capabilities={capabilities}
              chatDrafts={chatDrafts}
              initialPage={initialPage}
              onPageChange={onPageChange}
              initialRoute={initialRoute}
              onRouteChange={onRouteChange}
            />
          )}
        />
      </StrictMode>,
    );
    return;
  }

  const application = createRoot(root);
  const drafts = browserDrafts();
  const loginLanding = { current: null };
  const inviteLogin = createInviteLogin();
  let route: GuiRoute | undefined;
  let authenticated = false;
  const resetAfterLogout = () => {
    loginLanding.current = null;
    inviteLogin.set(null);
    route = DEFAULT_ROUTE;
  };
  const changing = (reason: BackendTransition, clearInputs = false) => {
    if (reason === 'logout') resetAfterLogout();
    else if (inviteLogin.get()?.kind === 'joining') inviteLogin.set(null);
    if (clearInputs) drafts?.clear();
    else drafts?.change(reason);
    application.render(<BootstrapTransition reason={reason} />);
  };
  changing('reconnect');
  const rememberRoute = (next: GuiRoute) => {
    route = next.page === 'chat' && !next.draftId
      ? { page: 'chat', conversationId: next.conversationId, targetUri: next.targetUri, orgId: next.orgId }
      : landingRoute(next.page);
  };
  const connected = (bootstrap: BrowserBackendBootstrap, restoreNavigation = false) => {
    if (authenticated && bootstrap.session.phase === 'bootstrap') resetAfterLogout();
    authenticated = bootstrap.session.phase === 'ready';
    if (route && !restoreNavigation) route = landingRoute(route.page);
    application.render(
      <StrictMode>
        <App
          key={bootstrap.session.generation}
          loginLanding={loginLanding}
          inviteLogin={inviteLogin}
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
    application.render(<StrictMode>
      <BootstrapUnavailable error={error} canReload={canResumeSession(error)} onReload={() => window.location.reload()} onReopen={nativeRelaunch()} />
    </StrictMode>);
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
    window.addEventListener('pagehide', () => { inviteLogin.set(null); drafts?.leave(); stop(); }, { once: true });
    window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
  } catch (error) {
    failed(error);
  }
}

void renderApp();
