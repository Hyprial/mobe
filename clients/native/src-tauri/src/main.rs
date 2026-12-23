//! mobe native shell: one window around `mobe gui`, nothing else.
//!
//! Decisions (shell-6.md §B.3 run-time sequence, §D.3 6b-5; review findings
//! 3, 4, 5, 7, 8):
//! - Single instance: a second start focuses the existing window and exits.
//! - The window opens on the bundled status page. On macOS, `prepare_gui`
//!   adopts or installs the shared script runtime and resumes service
//!   initialization. Windows and Linux retain their packaged runtime selected
//!   from `resource_dir`. `MOBE_SHELL_LAUNCHER` remains the highest-priority
//!   development/test override on every platform; no path uses PATH Python.
//!   stderr goes to `<app log dir>/launcher.log`.
//! - App and CLI share one mobe home: `app_environment` keeps an explicit
//!   `MOBE_HOME` from the app's environment, otherwise sets
//!   `<user home>/.mobe` (created 0700 when missing) and drops
//!   `HARNESS_STATE_DIR` (decision and socket-length reasoning in
//!   `launcher/src/home.rs`). macOS receipt/state paths follow XDG config
//!   settings; tool discovery follows the narrow UV/XDG/conventional order.
//! - Spawning, the startup read and the session watch run on one background
//!   thread. A failed start has already stopped the child (`start`); a failed
//!   navigation stops it here. Any failure navigates to the status page with
//!   `#error=…`. The grant only reaches `navigate`.
//! - #1683: a child that exits while the app is open is relaunched once
//!   automatically, bounded by `relaunch.rs`; otherwise, and when that relaunch
//!   fails, the status page shows the code and a button. The old child is
//!   stopped and `origin` is cleared first, so its address is refused and
//!   `?retry` is accepted. `retry` holds the code the button was offered for and
//!   is taken once. After a first session every failure offers it, so a failed
//!   click is not a dead end. The shell alone decides on the button (`&reopen=` in the
//!   fragment), the page only draws it. The page's own `/relaunch` request is a
//!   click for a session lost on a live host: it stops the child and the same
//!   loop starts the next one. Nothing else stops a live host, so a logout does
//!   not relaunch.
//! - Guards: main frame = the record's origin or the status page. WKWebView
//!   can reject a target before it requests a new window, so a primary link
//!   click requests an external open separately from navigation, on every
//!   desktop platform. External HTTP(S) targets open in the system browser;
//!   new windows are denied. No IPC command or capability; `withGlobalTauri`
//!   is false.
//! - #1301: the injected script also defines `window.mobeNativeShell` with
//!   `openAuthorization(url)`, the shared GUI's native authorization opener.
//!   Requests use the refused `mobe-shell.invalid` navigation channel
//!   (`launcher/src/origin.rs`); an authorization target must be `https`
//!   without userinfo and not the record origin, then opens with
//!   `open::that_detached`, and the real outcome is settled back into the page
//!   with `eval`. Channel requests are honoured only once the record origin is
//!   known.
//! - Quit or last window closed: exit is prevented once, the planned stop
//!   (close stdin, 8 s, SIGTERM to the group, 7 s, SIGKILL) covers both an active
//!   bootstrap child and the GUI child on a separate thread, then the app
//!   exits. `RunEvent::Exit` without that stop (an exit path that skipped
//!   `ExitRequested`) runs the same stop synchronously.
//! - On macOS, SIGTERM and SIGINT are blocked before Tauri creates threads and
//!   consumed by `sigwait` on a dedicated thread. Either signal runs the same
//!   planned bootstrap+GUI stop and then exits through Tauri; stdin EOF is not
//!   relied on. SIGKILL cannot be handled, and macOS has no parent-death signal
//!   for bootstrap descendants, so forced-kill residue needs separate acceptance.
//! - Windows WebView2 serves Tauri bundled assets on `http://tauri.localhost/`
//!   rather than `tauri://localhost/`, so `STATUS_PAGE` uses the platform's
//!   scheme/host so status and error navigation are allowed by `on_navigation`.

#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

#[cfg(not(mobile))]
mod relaunch;

#[cfg(all(not(mobile), not(target_os = "macos")))]
use mobe_shell_launcher::resolve_bundled_command;
#[cfg(not(mobile))]
use mobe_shell_launcher::{
    allowed_main_frame, app_environment, authorization_answer, authorization_target,
    ensure_app_home, external_target, shell_request, spawn, start, status_page_url, ChildProcess,
    LauncherError, ShellRequest, StopBudget, STARTUP_TIMEOUT,
};
#[cfg(all(not(mobile), target_os = "macos"))]
use mobe_shell_launcher::{
    prepare_gui, try_app_update, AppUpdateOutcome, BootstrapConfig, TerminationSignals,
};
#[cfg(all(not(mobile), any(target_os = "macos", windows)))]
use mobe_shell_launcher::{BootstrapChildSlot, BootstrapError, SupervisedChildProcessRunner};
#[cfg(not(mobile))]
use relaunch::{public_code, AutomaticRelaunch};
#[cfg(not(mobile))]
use std::path::PathBuf;
#[cfg(not(mobile))]
use std::sync::atomic::{AtomicBool, Ordering};
#[cfg(not(mobile))]
use std::sync::{Arc, Mutex, MutexGuard};
#[cfg(not(mobile))]
use std::thread;
#[cfg(not(mobile))]
use std::time::Instant;
#[cfg(not(mobile))]
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder};

#[cfg(all(not(mobile), windows))]
const STATUS_PAGE: &str = "http://tauri.localhost/index.html";
#[cfg(all(not(mobile), not(windows)))]
const STATUS_PAGE: &str = "tauri://localhost/index.html";
#[cfg(not(mobile))]
const WINDOW: &str = "main";

#[cfg(not(mobile))]
#[derive(Default)]
struct Shell {
    child: Mutex<Option<ChildProcess>>,
    #[cfg(any(target_os = "macos", windows))]
    bootstrap: BootstrapChildSlot,
    origin: Mutex<Option<Url>>,
    retry: Mutex<Option<String>>,
    relaunch: Mutex<AutomaticRelaunch>,
    reopen_requested: AtomicBool,
    had_session: AtomicBool,
    stop_lock: Mutex<()>,
    stopping: AtomicBool,
    stopped: AtomicBool,
}

#[cfg(not(mobile))]
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[cfg(not(mobile))]
fn status_page() -> Url {
    Url::parse(STATUS_PAGE).expect("static status page URL")
}

#[cfg(not(mobile))]
fn answer_shell_request(
    app: &AppHandle,
    shell: &Arc<Shell>,
    request: ShellRequest,
    origin: Option<&Url>,
) {
    match request {
        ShellRequest::Link(target) => {
            if let Some(target) = external_target(&target, origin) {
                let _ = open::that_detached(target.as_str());
            }
        }
        ShellRequest::Authorize { id, target } => {
            let target = authorization_target(&target, origin);
            let opened = target
                .as_ref()
                .is_some_and(|target| open::that_detached(target.as_str()).is_ok());
            let answer = authorization_answer(target.as_ref(), opened);
            if let Some(window) = app.get_webview_window(WINDOW) {
                let _ = window.eval(format!(
                    "window.__mobeShellSettle && window.__mobeShellSettle({id}, {answer})"
                ));
            }
        }
        ShellRequest::Relaunch => {
            if request_reopen(shell) {
                let process = lock(&shell.child).clone();
                thread::spawn(move || process.map(|process| process.stop()));
            }
        }
    }
}

#[cfg(not(mobile))]
fn request_reopen(shell: &Shell) -> bool {
    !shell.stopping.load(Ordering::SeqCst) && !shell.reopen_requested.swap(true, Ordering::SeqCst)
}

#[cfg(not(mobile))]
#[derive(Debug, PartialEq)]
struct Failure {
    code: String,
    retry: bool,
}

#[cfg(not(mobile))]
impl Failure {
    fn fixed(code: &str) -> Self {
        Self {
            code: code.to_owned(),
            retry: false,
        }
    }

    fn retryable(code: &str) -> Self {
        Self {
            code: code.to_owned(),
            retry: true,
        }
    }
}

#[cfg(not(mobile))]
#[derive(Debug, PartialEq)]
enum Ended {
    Closing,
    Failed(Failure),
    Session(String),
}

#[cfg(not(mobile))]
#[derive(Clone, Copy, Debug, PartialEq)]
enum Reopen {
    Startup,
    Session,
}

#[cfg(not(mobile))]
fn error_page(code: &str, reopen: Option<Reopen>) -> Url {
    let mut url = status_page_url(&status_page(), Some(code));
    if let Some(reopen) = reopen {
        let kind = match reopen {
            Reopen::Startup => "startup",
            Reopen::Session => "session",
        };
        let fragment = format!("{}&reopen={kind}", url.fragment().unwrap_or_default());
        url.set_fragment(Some(&fragment));
    }
    url
}

#[cfg(not(mobile))]
fn show_error(app: &AppHandle, shell: &Shell, code: &str, reopen: Option<Reopen>) {
    *lock(&shell.retry) = reopen.map(|_| code.to_owned());
    if let Some(window) = app.get_webview_window(WINDOW) {
        let _ = window.navigate(error_page(code, reopen));
    }
}

#[cfg(not(mobile))]
fn show_stage(app: &AppHandle, stage: &str) {
    if let Some(window) = app.get_webview_window(WINDOW) {
        let mut url = status_page();
        url.set_fragment(Some(stage));
        let _ = window.navigate(url);
    }
}

#[cfg(not(mobile))]
fn launcher_log(app: &AppHandle) -> Option<PathBuf> {
    let dir = app.path().app_log_dir().ok()?;
    std::fs::create_dir_all(&dir).ok()?;
    Some(dir.join("launcher.log"))
}

#[cfg(not(mobile))]
fn take_retry(shell: &Shell, request: &Url) -> Option<bool> {
    let mut page = status_page();
    let once = match request.query()? {
        "retry" => false,
        "once" => true,
        _ => return None,
    };
    page.set_query(request.query());
    if request != &page || shell.stopping.load(Ordering::SeqCst) {
        return None;
    }
    let mut failure = lock(&shell.retry);
    if once && failure.as_deref() != Some("SERVICE_INSTALL_FAILED") {
        return None;
    }
    failure.take().map(|_| once)
}

#[cfg(not(mobile))]
fn gui_error_code(error: &LauncherError) -> String {
    let code = match error {
        LauncherError::Failure { code, .. } => code.as_deref(),
        _ => None,
    };
    public_code(code, "GUI_START_FAILED")
}

#[cfg(not(mobile))]
#[derive(Debug, PartialEq)]
enum Next {
    Quit,
    Launch,
    Show(String, Option<Reopen>),
}

#[cfg(not(mobile))]
fn after(shell: &Shell, ended: Ended, now: Instant) -> Next {
    let clicked = shell.reopen_requested.swap(false, Ordering::SeqCst);
    if shell.stopping.load(Ordering::SeqCst) {
        return Next::Quit;
    }
    match ended {
        Ended::Closing => Next::Quit,
        Ended::Failed(failure) => {
            let reopen = if shell.had_session.load(Ordering::SeqCst) {
                Some(Reopen::Session)
            } else {
                failure.retry.then_some(Reopen::Startup)
            };
            Next::Show(failure.code, reopen)
        }
        Ended::Session(_) if clicked || lock(&shell.relaunch).take(now) => Next::Launch,
        Ended::Session(code) => Next::Show(code, Some(Reopen::Session)),
    }
}

#[cfg(not(mobile))]
fn run_launcher(app: AppHandle, shell: Arc<Shell>, mut once: bool) {
    loop {
        let ended = run_session(&app, &shell, once);
        match after(&shell, ended, Instant::now()) {
            Next::Quit => return,
            Next::Launch => once = false,
            Next::Show(code, reopen) => return show_error(&app, &shell, &code, reopen),
        }
    }
}

#[cfg(not(mobile))]
fn run_session(app: &AppHandle, shell: &Shell, _once: bool) -> Ended {
    if shell.stopping.load(Ordering::SeqCst) {
        return Ended::Closing;
    }
    let launcher_override = std::env::var_os("MOBE_SHELL_LAUNCHER");
    let explicit_home = std::env::var_os("MOBE_HOME");
    let user_home = app.path().home_dir().ok();
    #[cfg(target_os = "macos")]
    let command = {
        let user_home = match user_home {
            Some(path) => path,
            None => return Ended::Failed(Failure::fixed("NO_HOME")),
        };
        let changes = match app_environment(explicit_home.as_deref(), Some(&user_home)) {
            Ok(changes) => changes,
            Err(_) => return Ended::Failed(Failure::fixed("NO_HOME")),
        };
        let selected_home = explicit_home
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        let explicit_home = selected_home.is_some();
        let home = selected_home.unwrap_or_else(|| user_home.join(".mobe"));
        let config_home = std::env::var_os("XDG_CONFIG_HOME")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| user_home.join(".config"));
        let xdg_data_home = std::env::var_os("XDG_DATA_HOME")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        let uv_tool_dir = std::env::var_os("UV_TOOL_DIR")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        let log_dir = match app.path().app_log_dir().ok() {
            Some(path) => path,
            None => return Ended::Failed(Failure::fixed("LOG_PATH_UNAVAILABLE")),
        };
        let resource_dir = app.path().resource_dir().ok();
        let receipt_path = config_home.join("mobe/install.json");
        let config = BootstrapConfig {
            home,
            explicit_home,
            receipt_path: receipt_path.clone(),
            log_dir,
            launcher_override,
            resource_dir,
            uv_tool_dir,
            xdg_data_home,
            user_home: Some(user_home),
            install_service: !_once
                && std::env::var_os("MOBE_SHELL_NO_SERVICE").as_deref()
                    != Some(std::ffi::OsStr::new("1")),
            install_timeout: std::time::Duration::from_secs(15 * 60),
            init_timeout: STARTUP_TIMEOUT,
        };
        show_stage(
            app,
            if receipt_path.exists() {
                "initializing"
            } else {
                "installing"
            },
        );
        let bootstrap_runner = SupervisedChildProcessRunner::new(shell.bootstrap.clone());
        let command = match prepare_gui(&config, &bootstrap_runner) {
            Ok(command) => command.with_environment(changes.clone()),
            Err(error) => return Ended::Failed(bootstrap_failure(&error)),
        };
        if ensure_app_home(&changes).is_err() {
            return Ended::Failed(Failure::fixed("APP_HOME_INVALID"));
        }
        command
    };
    #[cfg(not(target_os = "macos"))]
    let command = {
        let resources = app.path().resource_dir().ok();
        let command = resolve_bundled_command(launcher_override.as_deref(), resources.as_deref())
            .map_err(LauncherError::from)
            .and_then(|command| {
                let changes = app_environment(explicit_home.as_deref(), user_home.as_deref())?;
                ensure_app_home(&changes)?;
                Ok(command.with_environment(changes))
            });
        let command = match command {
            Ok(command) => command,
            Err(error) => return Ended::Failed(Failure::fixed(&error.to_string())),
        };
        #[cfg(windows)]
        if !command.prefix().is_empty()
            && std::env::var("MOBE_NODE_ID")
                .unwrap_or_default()
                .trim()
                .is_empty()
        {
            let home = explicit_home
                .filter(|value| !value.is_empty())
                .map(PathBuf::from)
                .or_else(|| user_home.map(|dir| dir.join(mobe_shell_launcher::APP_HOME_DIR)));
            let Some(home) = home else {
                return Ended::Failed(Failure::fixed("NO_HOME"));
            };
            show_stage(app, "initializing");
            let runner = SupervisedChildProcessRunner::new(shell.bootstrap.clone());
            if let Err(error) =
                mobe_shell_launcher::initialize_bundled_home(&home, &command, &runner)
            {
                return Ended::Failed(bootstrap_failure(&error));
            }
        }
        command
    };
    if shell.stopping.load(Ordering::SeqCst) {
        return Ended::Closing;
    }
    show_stage(app, "starting");
    let log = launcher_log(app);
    let process = {
        let mut slot = lock(&shell.child);
        if shell.stopping.load(Ordering::SeqCst) {
            return Ended::Closing;
        }
        match spawn(&command, log.as_deref()) {
            Ok(process) => {
                *slot = Some(process.clone());
                process
            }
            Err(_) => return Ended::Failed(Failure::fixed("GUI_SPAWN_FAILED")),
        }
    };
    let session = match start(&process, STARTUP_TIMEOUT, StopBudget::PLANNED) {
        Ok(session) => session,
        Err(error) => return Ended::Failed(Failure::retryable(&gui_error_code(&error))),
    };
    shell.reopen_requested.store(false, Ordering::SeqCst);
    shell.had_session.store(true, Ordering::SeqCst);
    *lock(&shell.origin) = Some(session.origin.clone());
    let navigated = Url::parse(session.launch_url.as_str())
        .ok()
        .and_then(|url| app.get_webview_window(WINDOW).map(|window| (window, url)))
        .is_some_and(|(window, url)| window.navigate(url).is_ok());
    if !navigated {
        let _ = process.stop();
        *lock(&shell.origin) = None;
        return Ended::Failed(Failure::fixed("GUI_NAVIGATION_FAILED"));
    }
    let end = process.wait_session_end();
    if shell.stopping.load(Ordering::SeqCst) {
        return Ended::Closing;
    }
    let stopped = process.stop();
    *lock(&shell.origin) = None;
    if stopped.is_err() {
        return Ended::Failed(Failure::retryable("GUI_SESSION_FAILED"));
    }
    Ended::Session(match end {
        Ok(end) => public_code(
            end.failure.and_then(|failure| failure.code).as_deref(),
            "GUI_SESSION_ENDED",
        ),
        Err(_) => "GUI_SESSION_FAILED".to_owned(),
    })
}

#[cfg(all(not(mobile), any(target_os = "macos", windows)))]
fn bootstrap_error_code(error: &BootstrapError) -> &'static str {
    match error {
        BootstrapError::RetryInstall => "RETRY_INSTALL",
        BootstrapError::RetryInit => "RETRY_INIT",
        BootstrapError::ServiceInstallFailed => "SERVICE_INSTALL_FAILED",
        BootstrapError::Repair(_) => "BOOTSTRAP_REPAIR",
        BootstrapError::Home => "APP_HOME_INVALID",
        BootstrapError::Lock => "BOOTSTRAP_LOCK",
    }
}

#[cfg(all(not(mobile), any(target_os = "macos", windows)))]
fn bootstrap_failure(error: &BootstrapError) -> Failure {
    let code = bootstrap_error_code(error);
    Failure {
        code: code.to_owned(),
        retry: matches!(code, "RETRY_INIT" | "SERVICE_INSTALL_FAILED"),
    }
}

#[cfg(not(mobile))]
fn stop_child(shell: &Shell) {
    shell.stopping.store(true, Ordering::SeqCst);
    let _stop_guard = lock(&shell.stop_lock);
    if shell.stopped.load(Ordering::SeqCst) {
        return;
    }
    #[cfg(any(target_os = "macos", windows))]
    shell.bootstrap.stop();
    let process = lock(&shell.child).clone();
    if let Some(process) = process {
        let _ = process.stop();
    }
    shell.stopped.store(true, Ordering::SeqCst);
}

#[cfg(not(mobile))]
fn stop_and_exit(app: &AppHandle, shell: &Arc<Shell>) {
    if shell.stopping.swap(true, Ordering::SeqCst) {
        return;
    }
    stop_child(shell);
    app.exit(0);
}

#[cfg(not(mobile))]
fn on_event(app: &AppHandle, event: RunEvent, shell: &Arc<Shell>) {
    match event {
        RunEvent::ExitRequested { api, .. } => {
            if shell.stopped.load(Ordering::SeqCst) {
                return;
            }
            api.prevent_exit();
            let app = app.clone();
            let shell = Arc::clone(shell);
            thread::spawn(move || stop_and_exit(&app, &shell));
        }
        RunEvent::Exit if !shell.stopped.load(Ordering::SeqCst) => stop_child(shell),
        _ => {}
    }
}

#[cfg(not(mobile))]
fn main() {
    #[cfg(target_os = "macos")]
    let update_cleanup = match try_app_update() {
        AppUpdateOutcome::Relaunched => return,
        AppUpdateOutcome::Continue(cleanup) => Mutex::new(cleanup),
    };
    #[cfg(target_os = "macos")]
    let termination = match TerminationSignals::block() {
        Ok(termination) => termination,
        Err(error) => {
            eprintln!("mobe could not prepare external termination: {error}");
            return;
        }
    };
    let shell = Arc::new(Shell::default());
    let setup_shell = Arc::clone(&shell);
    let built = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window(WINDOW) {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .setup(move |app| {
            let status = status_page();
            let navigation_shell = Arc::clone(&setup_shell);
            let retry_app = app.handle().clone();
            let window_shell = Arc::clone(&setup_shell);
            let window =
                WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::App("index.html".into()));
            #[cfg(target_os = "macos")]
            let window = {
                let page_shell = Arc::clone(&setup_shell);
                window.on_page_load(move |_, payload| {
                    if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished)
                        && lock(&page_shell.origin).as_ref().is_some_and(|origin| {
                            mobe_shell_launcher::same_origin(payload.url(), origin)
                        })
                    {
                        if let Some(cleanup) = lock(&update_cleanup).take() {
                            thread::spawn(move || cleanup.after_gui_loaded());
                        }
                    }
                })
            };
            window
                .initialization_script(include_str!("external-links.js"))
                .title("mobe")
                .inner_size(1180.0, 820.0)
                .on_navigation(move |candidate| {
                    let origin = lock(&navigation_shell.origin).clone();
                    if origin.is_none() {
                        if let Some(once) = take_retry(&navigation_shell, candidate) {
                            let handle = retry_app.clone();
                            let shell = Arc::clone(&navigation_shell);
                            thread::spawn(move || run_launcher(handle, shell, once));
                            return false;
                        }
                    }
                    if let Some(request) = shell_request(candidate) {
                        if origin.is_some() {
                            answer_shell_request(
                                &retry_app,
                                &navigation_shell,
                                request,
                                origin.as_ref(),
                            );
                        }
                        return false;
                    }
                    allowed_main_frame(candidate, origin.as_ref(), &status)
                })
                .on_new_window(move |candidate, _| {
                    let origin = lock(&window_shell.origin).clone();
                    if let Some(target) = external_target(&candidate, origin.as_ref()) {
                        let _ = open::that_detached(target.as_str());
                    }
                    tauri::webview::NewWindowResponse::Deny
                })
                .build()?;
            let handle = app.handle().clone();
            let launcher_shell = Arc::clone(&setup_shell);
            thread::spawn(move || run_launcher(handle, launcher_shell, false));
            Ok(())
        })
        .build(tauri::generate_context!());
    match built {
        Ok(app) => {
            #[cfg(target_os = "macos")]
            {
                let signal_app = app.handle().clone();
                let signal_shell = Arc::clone(&shell);
                thread::spawn(move || {
                    if let Err(error) = termination.wait() {
                        eprintln!("mobe external termination wait failed: {error}");
                    }
                    stop_and_exit(&signal_app, &signal_shell);
                });
            }
            app.run(move |handle, event| on_event(handle, event, &shell));
        }
        Err(error) => eprintln!("mobe failed to start: {error}"),
    }
}

#[cfg(mobile)]
fn main() {
    mobe_native_shell::run();
}

#[cfg(all(test, not(mobile)))]
mod startup_tests {
    use super::relaunch::AUTOMATIC_INTERVAL;
    use super::*;
    use std::time::Duration;

    #[test]
    fn retry_requires_a_failed_launch_and_an_exact_status_page_action() {
        let shell = Shell::default();
        let retry = status_page().join("?retry").unwrap();
        let once = status_page().join("?once").unwrap();
        assert_eq!(take_retry(&shell, &retry), None);
        *lock(&shell.retry) = Some("GUI_RUNTIME_BUSY".to_owned());
        assert_eq!(take_retry(&shell, &once), None);
        assert_eq!(
            take_retry(&shell, &Url::parse("https://example.org/?retry").unwrap()),
            None
        );
        assert_eq!(take_retry(&shell, &retry), Some(false));
        assert_eq!(take_retry(&shell, &retry), None);
        *lock(&shell.retry) = Some("SERVICE_INSTALL_FAILED".to_owned());
        assert_eq!(take_retry(&shell, &once), Some(true));
        assert_eq!(take_retry(&shell, &once), None);
    }

    #[test]
    fn a_launcher_failure_keeps_its_public_code() {
        for (code, expected) in [
            ("GUI_RUNTIME_BUSY", "GUI_RUNTIME_BUSY"),
            ("DAEMON_UNAVAILABLE", "DAEMON_UNAVAILABLE"),
            ("private", "GUI_START_FAILED"),
        ] {
            let error = LauncherError::Failure {
                code: Some(code.into()),
                error: "private".into(),
            };
            assert_eq!(gui_error_code(&error), expected);
        }
    }

    #[test]
    fn a_closing_window_must_not_launch_a_new_session() {
        let shell = Shell::default();
        *lock(&shell.retry) = Some("GUI_START_FAILED".to_owned());
        shell.stopping.store(true, Ordering::SeqCst);
        assert_eq!(
            take_retry(&shell, &status_page().join("?retry").unwrap()),
            None
        );
    }

    fn ended() -> Ended {
        Ended::Session("GUI_SESSION_ENDED".to_owned())
    }

    fn page(code: &str, reopen: Option<Reopen>) -> Next {
        Next::Show(code.to_owned(), reopen)
    }

    #[test]
    fn a_first_exit_relaunches_and_a_second_one_within_the_interval_shows_the_page() {
        let shell = Shell::default();
        let start = Instant::now();
        assert_eq!(after(&shell, ended(), start), Next::Launch);
        assert_eq!(
            after(&shell, ended(), start + Duration::from_secs(1)),
            page("GUI_SESSION_ENDED", Some(Reopen::Session))
        );
        assert_eq!(
            after(&shell, ended(), start + AUTOMATIC_INTERVAL),
            Next::Launch
        );
    }

    #[test]
    fn after_a_first_session_every_failure_offers_the_button() {
        let shell = Shell::default();
        let failed = || Ended::Failed(Failure::fixed("GUI_SPAWN_FAILED"));
        let busy = || Ended::Failed(Failure::retryable("GUI_RUNTIME_BUSY"));
        let now = Instant::now();
        assert_eq!(after(&shell, failed(), now), page("GUI_SPAWN_FAILED", None));
        assert_eq!(
            after(&shell, busy(), now),
            page("GUI_RUNTIME_BUSY", Some(Reopen::Startup))
        );
        shell.had_session.store(true, Ordering::SeqCst);
        assert_eq!(
            after(&shell, failed(), now),
            page("GUI_SPAWN_FAILED", Some(Reopen::Session))
        );
    }

    #[test]
    fn a_click_is_honoured_once_and_does_not_re_arm_the_automatic_relaunch() {
        let shell = Shell::default();
        let start = Instant::now();
        assert_eq!(after(&shell, ended(), start), Next::Launch);
        assert!(request_reopen(&shell));
        assert!(!request_reopen(&shell));
        assert_eq!(after(&shell, ended(), start), Next::Launch);
        assert_eq!(
            after(&shell, ended(), start + Duration::from_secs(2)),
            page("GUI_SESSION_ENDED", Some(Reopen::Session))
        );
    }

    #[test]
    fn closing_the_app_starts_nothing() {
        let shell = Shell::default();
        shell.stopping.store(true, Ordering::SeqCst);
        assert!(!request_reopen(&shell));
        assert_eq!(after(&shell, ended(), Instant::now()), Next::Quit);
    }

    #[test]
    fn the_error_page_stays_an_allowed_status_page() {
        for (reopen, suffix) in [
            (None, "error=GUI_SESSION_ENDED"),
            (
                Some(Reopen::Session),
                "error=GUI_SESSION_ENDED&reopen=session",
            ),
            (
                Some(Reopen::Startup),
                "error=GUI_SESSION_ENDED&reopen=startup",
            ),
        ] {
            let url = error_page("GUI_SESSION_ENDED", reopen);
            assert_eq!(url.fragment(), Some(suffix));
            assert!(allowed_main_frame(&url, None, &status_page()));
        }
    }
}
