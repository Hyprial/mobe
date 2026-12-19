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
//!   navigation stops it here. Any failure, and a child exit after startup,
//!   navigates to the status page with `#error=…`. The grant only reaches
//!   `navigate`.
//! - Guards: main frame = the record's origin or the status page. WKWebView
//!   can reject a target before it requests a new window, so on macOS a
//!   primary link click requests an external open separately from navigation.
//!   External HTTP(S) targets open in the system browser; new windows are
//!   denied. No IPC command or capability; `withGlobalTauri` is false.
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

#[cfg(all(not(mobile), not(target_os = "macos")))]
use mobe_shell_launcher::resolve_bundled_command;
#[cfg(not(mobile))]
use mobe_shell_launcher::{
    allowed_main_frame, app_environment, ensure_app_home, external_target, spawn, start,
    status_page_url, ChildProcess, LauncherError, StopBudget, STARTUP_TIMEOUT,
};
#[cfg(all(not(mobile), target_os = "macos"))]
use mobe_shell_launcher::{prepare_gui, BootstrapConfig, TerminationSignals};
#[cfg(all(not(mobile), any(target_os = "macos", windows)))]
use mobe_shell_launcher::{BootstrapChildSlot, BootstrapError, SupervisedChildProcessRunner};
#[cfg(not(mobile))]
use std::path::PathBuf;
#[cfg(not(mobile))]
use std::sync::atomic::{AtomicBool, Ordering};
#[cfg(not(mobile))]
use std::sync::{Arc, Mutex, MutexGuard};
#[cfg(not(mobile))]
use std::thread;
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
    retry: Mutex<Option<&'static str>>,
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

#[cfg(target_os = "macos")]
fn clicked_external_target(request: &Url, origin: Option<&Url>) -> Option<Url> {
    let origin = origin?;
    if request.scheme() != "mobe-external"
        || request.host_str() != Some("open")
        || !request.username().is_empty()
        || request.password().is_some()
        || request.port().is_some()
        || request.path() != "/"
        || request.fragment().is_some()
    {
        return None;
    }
    let mut pairs = request.query_pairs();
    let (key, value) = pairs.next()?;
    if key != "url" || pairs.next().is_some() {
        return None;
    }
    let target = Url::parse(&value).ok()?;
    if !target.username().is_empty() || target.password().is_some() {
        return None;
    }
    external_target(&target, Some(origin))
}

#[cfg(not(mobile))]
fn show_error(app: &AppHandle, code: &str) {
    if let Some(window) = app.get_webview_window(WINDOW) {
        let _ = window.navigate(status_page_url(&status_page(), Some(code)));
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
fn start_error(app: &AppHandle, shell: &Shell, code: &'static str) {
    if matches!(
        code,
        "GUI_RUNTIME_BUSY" | "GUI_START_FAILED" | "RETRY_INIT" | "SERVICE_INSTALL_FAILED"
    ) {
        *lock(&shell.retry) = Some(code);
    }
    show_error(app, code);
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
    if once && *failure != Some("SERVICE_INSTALL_FAILED") {
        return None;
    }
    failure.take().map(|_| once)
}

#[cfg(not(mobile))]
fn gui_error_code(error: &LauncherError) -> &'static str {
    match error {
        LauncherError::Failure {
            code: Some(code), ..
        } if code == "GUI_RUNTIME_BUSY" => "GUI_RUNTIME_BUSY",
        _ => "GUI_START_FAILED",
    }
}

#[cfg(not(mobile))]
fn run_launcher(app: AppHandle, shell: Arc<Shell>, _once: bool) {
    if shell.stopping.load(Ordering::SeqCst) {
        return;
    }
    let launcher_override = std::env::var_os("MOBE_SHELL_LAUNCHER");
    let explicit_home = std::env::var_os("MOBE_HOME");
    let user_home = app.path().home_dir().ok();
    #[cfg(target_os = "macos")]
    let command = {
        let user_home = match user_home {
            Some(path) => path,
            None => return show_error(&app, "NO_HOME"),
        };
        let changes = match app_environment(explicit_home.as_deref(), Some(&user_home)) {
            Ok(changes) => changes,
            Err(_) => return show_error(&app, "NO_HOME"),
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
            None => return show_error(&app, "LOG_PATH_UNAVAILABLE"),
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
            &app,
            if receipt_path.exists() {
                "initializing"
            } else {
                "installing"
            },
        );
        let bootstrap_runner = SupervisedChildProcessRunner::new(shell.bootstrap.clone());
        let command = match prepare_gui(&config, &bootstrap_runner) {
            Ok(command) => command.with_environment(changes.clone()),
            Err(error) => return start_error(&app, &shell, bootstrap_error_code(&error)),
        };
        if ensure_app_home(&changes).is_err() {
            return show_error(&app, "APP_HOME_INVALID");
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
            Err(error) => return show_error(&app, &error.to_string()),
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
                return show_error(&app, "NO_HOME");
            };
            show_stage(&app, "initializing");
            let runner = SupervisedChildProcessRunner::new(shell.bootstrap.clone());
            if let Err(error) =
                mobe_shell_launcher::initialize_bundled_home(&home, &command, &runner)
            {
                return start_error(&app, &shell, bootstrap_error_code(&error));
            }
        }
        command
    };
    if shell.stopping.load(Ordering::SeqCst) {
        return;
    }
    show_stage(&app, "starting");
    let log = launcher_log(&app);
    let process = {
        let mut slot = lock(&shell.child);
        if shell.stopping.load(Ordering::SeqCst) {
            return;
        }
        match spawn(&command, log.as_deref()) {
            Ok(process) => {
                *slot = Some(process.clone());
                process
            }
            Err(_) => return show_error(&app, "GUI_SPAWN_FAILED"),
        }
    };
    let session = match start(&process, STARTUP_TIMEOUT, StopBudget::PLANNED) {
        Ok(session) => session,
        Err(error) => {
            if !shell.stopping.load(Ordering::SeqCst) {
                start_error(&app, &shell, gui_error_code(&error));
            }
            return;
        }
    };
    *lock(&shell.origin) = Some(session.origin.clone());
    let navigated = Url::parse(session.launch_url.as_str())
        .ok()
        .and_then(|url| app.get_webview_window(WINDOW).map(|window| (window, url)))
        .is_some_and(|(window, url)| window.navigate(url).is_ok());
    if !navigated {
        let _ = process.stop();
        return show_error(&app, "GUI_NAVIGATION_FAILED");
    }
    let end = process.wait_session_end();
    if shell.stopping.load(Ordering::SeqCst) {
        return;
    }
    let _ = process.stop();
    match end {
        Ok(_) => show_error(&app, "GUI_SESSION_ENDED"),
        Err(_) => show_error(&app, "GUI_SESSION_FAILED"),
    }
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
            let window = window.initialization_script(include_str!("external-links.js"));
            window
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
                    #[cfg(target_os = "macos")]
                    if let Some(target) = clicked_external_target(candidate, origin.as_ref()) {
                        let _ = open::that_detached(target.as_str());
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
    use super::*;

    #[test]
    fn retry_requires_a_failed_launch_and_an_exact_status_page_action() {
        let shell = Shell::default();
        let retry = status_page().join("?retry").unwrap();
        let once = status_page().join("?once").unwrap();
        assert_eq!(take_retry(&shell, &retry), None);
        *lock(&shell.retry) = Some("GUI_RUNTIME_BUSY");
        assert_eq!(take_retry(&shell, &once), None);
        assert_eq!(
            take_retry(&shell, &Url::parse("https://example.org/?retry").unwrap()),
            None
        );
        assert_eq!(take_retry(&shell, &retry), Some(false));
        assert_eq!(take_retry(&shell, &retry), None);
        *lock(&shell.retry) = Some("SERVICE_INSTALL_FAILED");
        assert_eq!(take_retry(&shell, &once), Some(true));
        assert_eq!(take_retry(&shell, &once), None);
    }

    #[test]
    fn only_the_busy_code_is_exposed_from_gui_failures() {
        for (code, expected) in [
            ("GUI_RUNTIME_BUSY", "GUI_RUNTIME_BUSY"),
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
        *lock(&shell.retry) = Some("GUI_START_FAILED");
        shell.stopping.store(true, Ordering::SeqCst);
        assert_eq!(
            take_retry(&shell, &status_page().join("?retry").unwrap()),
            None
        );
    }
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;

    fn request(target: &str) -> Url {
        let mut request = Url::parse("mobe-external://open/").unwrap();
        request.query_pairs_mut().append_pair("url", target);
        request
    }

    #[test]
    fn link_click_opens_externally_without_allowing_webview_navigation() {
        let origin = Url::parse("http://127.0.0.1:41234/").unwrap();
        let target = "https://verify.example/device?code=a%2Bb&next=%2F#confirm";
        let click = request(target);
        assert_eq!(
            clicked_external_target(&click, Some(&origin))
                .unwrap()
                .as_str(),
            target
        );
        assert!(!allowed_main_frame(&click, Some(&origin), &status_page()));
        assert!(clicked_external_target(&click, None).is_none());
        assert!(clicked_external_target(&Url::parse(target).unwrap(), Some(&origin)).is_none());
    }

    #[test]
    fn link_click_refuses_same_origin_non_http_and_ambiguous_requests() {
        let origin = Url::parse("http://127.0.0.1:41234/").unwrap();
        for target in [
            "http://127.0.0.1:41234/device",
            "https://user@verify.example/device",
            "file:///tmp/test",
            "javascript:alert(1)",
            "about:blank",
        ] {
            assert!(clicked_external_target(&request(target), Some(&origin)).is_none());
        }
        let mut duplicate = request("https://verify.example/device");
        duplicate
            .query_pairs_mut()
            .append_pair("url", "https://other.example/");
        assert!(clicked_external_target(&duplicate, Some(&origin)).is_none());
    }
}
