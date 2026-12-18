//! Tauri 2.12.3 mobile shell entry point and narrow command bridge.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Desktop entry remains unchanged in `main.rs` under `#[cfg(not(mobile))]`;
//!   mobile targets (`ios` and `android`) enter through `#[tauri::mobile_entry_point]`.
//! - Exposes only the fixed narrow bridge commands backed by `MobileController`,
//!   `PlatformVault` (iOS Keychain / AndroidKeyStore), and WP5 `TailcatMobileTransport`.
//! - Freezes `window.__MOBE_MOBILE_BRIDGE__` via `initialization_script` and
//!   denies all external navigation origins so the bundled `gui/dist` cannot
//!   reach arbitrary URLs, sockets, files, or shell processes.

#[cfg(mobile)]
mod mobile_entry {
    use std::sync::Arc;

    use mobe_mobile_bridge::{
        AtomicJsonStore, BridgeError, MobileController, MobileControllerConfig, PlatformVault,
        ShellState, TailcatMobileTransport,
    };
    use serde_json::Value;
    use tauri::{Manager, State, Url, WebviewUrl, WebviewWindowBuilder};

    const WINDOW_LABEL: &str = "main";

    const MOBILE_BRIDGE_INIT_SCRIPT: &str = r#"(function () {
  if (Object.prototype.hasOwnProperty.call(window, '__MOBE_MOBILE_BRIDGE__')) {
    return;
  }
  const invoke = (cmd, args) => window.__TAURI_INTERNALS__.invoke(cmd, args);
  const bridge = Object.freeze({
    shellState: () =>
      invoke('mobile_shell_state', {}).then((res) => {
        console.info(
          'mobe-mobile-ipc: shellState=' + (res && res.status ? String(res.status) : 'unknown')
        );
        return res;
      }),
    importIntro: (rawIntroJson, label) =>
      invoke('mobile_import_intro', { rawIntroJson, label: label ?? null }),
    startPairing: (targetHost, secretOrShortCode, installationName) =>
      invoke('mobile_start_pairing', {
        targetHost: targetHost ?? null,
        secretOrShortCode,
        installationName,
      }),
    pollPairing: () => invoke('mobile_poll_pairing', {}),
    connectHost: (targetHost) => invoke('mobile_connect_host', { targetHost }),
    switchHost: (targetHost) => invoke('mobile_switch_host', { targetHost }),
    disconnectHost: () => invoke('mobile_disconnect_host', {}),
    invoke: (targetHost, generation, method, params) =>
      invoke('mobile_invoke', { targetHost, generation, method, params }),
    streamOpen: (targetHost, generation, method, params) =>
      invoke('mobile_stream_open', { targetHost, generation, method, params }),
    streamRead: (streamId) => invoke('mobile_stream_read', { streamId }),
    streamClose: (streamId) => invoke('mobile_stream_close', { streamId }),
    suspend: () => invoke('mobile_suspend', {}),
  });
  Object.defineProperty(window, '__MOBE_MOBILE_BRIDGE__', {
    value: bridge,
    writable: false,
    configurable: false,
    enumerable: false,
  });
})();"#;

    type SharedController =
        Arc<MobileController<TailcatMobileTransport, PlatformVault, AtomicJsonStore>>;

    struct MobileState {
        controller: SharedController,
    }

    fn allowed_mobile_navigation(url: &Url) -> bool {
        let scheme = url.scheme();
        let host = url.host_str().unwrap_or_default();
        matches!(
            (scheme, host),
            ("tauri", "localhost")
                | ("http", "tauri.localhost")
                | ("https", "tauri.localhost")
                | ("asset", "localhost")
        )
    }

    async fn run_blocking<T, F>(controller: SharedController, f: F) -> Result<T, BridgeError>
    where
        T: Send + 'static,
        F: FnOnce(SharedController) -> Result<T, BridgeError> + Send + 'static,
    {
        tauri::async_runtime::spawn_blocking(move || f(controller))
            .await
            .map_err(|err| {
                BridgeError::not_dispatched(
                    "BRIDGE_TASK_FAILED",
                    format!("mobile bridge worker failed: {err}"),
                )
            })?
    }

    #[cfg(target_os = "android")]
    fn android_log_info(message: &str) {
        use std::ffi::{c_char, CString};

        extern "C" {
            fn __android_log_write(prio: i32, tag: *const c_char, text: *const c_char) -> i32;
        }

        const ANDROID_LOG_INFO: i32 = 4;
        if let Ok(text) = CString::new(message) {
            unsafe {
                __android_log_write(ANDROID_LOG_INFO, c"MobeMobileShell".as_ptr(), text.as_ptr());
            }
        }
    }

    #[cfg(target_os = "ios")]
    fn android_log_info(message: &str) {
        eprintln!("MobeMobileShell: {message}");
    }

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    fn android_log_info(_message: &str) {}

    fn shell_state_label(state: &ShellState) -> (&'static str, usize) {
        match state {
            ShellState::Unpaired { hosts, .. } => ("unpaired", hosts.len()),
            ShellState::PairingPending { hosts, .. } => ("pairing_pending", hosts.len()),
            ShellState::Connected { hosts, .. } => ("connected", hosts.len()),
            ShellState::Disconnected { hosts, .. } => ("disconnected", hosts.len()),
        }
    }

    #[tauri::command]
    async fn mobile_shell_state(state: State<'_, MobileState>) -> Result<ShellState, BridgeError> {
        let current = run_blocking(Arc::clone(&state.controller), |c| Ok(c.shell_state())).await?;
        let (status, host_count) = shell_state_label(&current);
        android_log_info(&format!(
            "ipc mobile_shell_state status={status} hosts={host_count}"
        ));
        Ok(current)
    }

    #[tauri::command]
    async fn mobile_import_intro(
        state: State<'_, MobileState>,
        raw_intro_json: String,
        label: Option<String>,
    ) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.import_intro(&raw_intro_json, label.as_deref())
        })
        .await
    }

    #[tauri::command]
    async fn mobile_start_pairing(
        state: State<'_, MobileState>,
        target_host: Option<String>,
        secret_or_short_code: String,
        installation_name: String,
    ) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.start_pairing(
                target_host.as_deref(),
                &secret_or_short_code,
                &installation_name,
            )
        })
        .await
    }

    #[tauri::command]
    async fn mobile_poll_pairing(state: State<'_, MobileState>) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), |c| c.poll_pairing()).await
    }

    #[tauri::command]
    async fn mobile_connect_host(
        state: State<'_, MobileState>,
        target_host: String,
    ) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.connect_host(&target_host)
        })
        .await
    }

    #[tauri::command]
    async fn mobile_switch_host(
        state: State<'_, MobileState>,
        target_host: String,
    ) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.switch_host(&target_host)
        })
        .await
    }

    #[tauri::command]
    async fn mobile_disconnect_host(
        state: State<'_, MobileState>,
    ) -> Result<ShellState, BridgeError> {
        run_blocking(Arc::clone(&state.controller), |c| c.disconnect_host()).await
    }

    #[tauri::command]
    async fn mobile_invoke(
        state: State<'_, MobileState>,
        target_host: String,
        generation: String,
        method: String,
        params: Value,
    ) -> Result<Value, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.invoke(&target_host, &generation, &method, params)
        })
        .await
    }

    #[tauri::command]
    async fn mobile_stream_open(
        state: State<'_, MobileState>,
        target_host: String,
        generation: String,
        method: String,
        params: Value,
    ) -> Result<String, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.stream_open(&target_host, &generation, &method, params)
        })
        .await
    }

    #[tauri::command]
    async fn mobile_stream_read(
        state: State<'_, MobileState>,
        stream_id: String,
    ) -> Result<Option<Vec<u8>>, BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.stream_read(&stream_id)
        })
        .await
    }

    #[tauri::command]
    async fn mobile_stream_close(
        state: State<'_, MobileState>,
        stream_id: String,
    ) -> Result<(), BridgeError> {
        run_blocking(Arc::clone(&state.controller), move |c| {
            c.stream_close(&stream_id);
            Ok(())
        })
        .await
    }

    #[tauri::command]
    async fn mobile_suspend(state: State<'_, MobileState>) -> Result<(), BridgeError> {
        run_blocking(Arc::clone(&state.controller), |c| {
            c.suspend();
            Ok(())
        })
        .await
    }

    pub fn run_mobile() {
        let built = tauri::Builder::default()
            .setup(|app| {
                let data_dir = app.path().app_data_dir()?;
                let vault = PlatformVault::new(data_dir.clone())?;
                let controller = MobileController::open_in_dir(
                    TailcatMobileTransport::default(),
                    vault,
                    &data_dir,
                    MobileControllerConfig::default(),
                )?;
                app.manage(MobileState {
                    controller: Arc::new(controller),
                });
                WebviewWindowBuilder::new(app, WINDOW_LABEL, WebviewUrl::App("index.html".into()))
                    .use_https_scheme(true)
                    .initialization_script(MOBILE_BRIDGE_INIT_SCRIPT)
                    .on_navigation(allowed_mobile_navigation)
                    .build()?;
                android_log_info("mobile_entry initialized window=main");
                Ok(())
            })
            .invoke_handler(tauri::generate_handler![
                mobile_shell_state,
                mobile_import_intro,
                mobile_start_pairing,
                mobile_poll_pairing,
                mobile_connect_host,
                mobile_switch_host,
                mobile_disconnect_host,
                mobile_invoke,
                mobile_stream_open,
                mobile_stream_read,
                mobile_stream_close,
                mobile_suspend,
            ])
            .build(tauri::generate_context!());
        match built {
            Ok(app) => app.run(|_, _| {}),
            Err(error) => eprintln!("mobe mobile shell failed to start: {error}"),
        }
    }
}

/// Mobile library entry point invoked by iOS and Android Tauri hosts.
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(mobile)]
    mobile_entry::run_mobile();
}
