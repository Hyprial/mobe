use std::sync::Arc;

use mobe_mobile_bridge::{
    AtomicJsonStore, BridgeError, MobileController, PlatformVault, ShellState,
    TailcatMobileTransport,
};
use serde_json::Value;

pub(super) type SharedController =
    Arc<MobileController<TailcatMobileTransport, PlatformVault, AtomicJsonStore>>;

async fn run_blocking<T, F>(controller: &SharedController, f: F) -> Result<T, BridgeError>
where
    T: Send + 'static,
    F: FnOnce(SharedController) -> Result<T, BridgeError> + Send + 'static,
{
    let controller = Arc::clone(controller);
    tauri::async_runtime::spawn_blocking(move || f(controller))
        .await
        .map_err(|err| {
            BridgeError::not_dispatched(
                "BRIDGE_TASK_FAILED",
                format!("mobile bridge worker failed: {err}"),
            )
        })?
}

pub(super) async fn shell_state(controller: &SharedController) -> Result<ShellState, BridgeError> {
    run_blocking(controller, |c| Ok(c.shell_state())).await
}

pub(super) async fn import_intro(
    controller: &SharedController,
    raw_intro_json: String,
    label: Option<String>,
) -> Result<ShellState, BridgeError> {
    run_blocking(controller, move |c| {
        c.import_intro(&raw_intro_json, label.as_deref())
    })
    .await
}

pub(super) async fn start_pairing(
    controller: &SharedController,
    target_host: Option<String>,
    secret_or_short_code: String,
    installation_name: String,
) -> Result<ShellState, BridgeError> {
    run_blocking(controller, move |c| {
        c.start_pairing(
            target_host.as_deref(),
            &secret_or_short_code,
            &installation_name,
        )
    })
    .await
}

pub(super) async fn poll_pairing(controller: &SharedController) -> Result<ShellState, BridgeError> {
    run_blocking(controller, |c| c.poll_pairing()).await
}

pub(super) async fn connect_host(
    controller: &SharedController,
    target_host: String,
) -> Result<ShellState, BridgeError> {
    run_blocking(controller, move |c| c.connect_host(&target_host)).await
}

pub(super) async fn switch_host(
    controller: &SharedController,
    target_host: String,
) -> Result<ShellState, BridgeError> {
    run_blocking(controller, move |c| c.switch_host(&target_host)).await
}

pub(super) async fn disconnect_host(
    controller: &SharedController,
) -> Result<ShellState, BridgeError> {
    run_blocking(controller, |c| c.disconnect_host()).await
}

pub(super) async fn invoke(
    controller: &SharedController,
    target_host: String,
    generation: String,
    method: String,
    params: Value,
) -> Result<Value, BridgeError> {
    run_blocking(controller, move |c| {
        c.invoke(&target_host, &generation, &method, params)
    })
    .await
}

pub(super) async fn stream_open(
    controller: &SharedController,
    target_host: String,
    generation: String,
    method: String,
    params: Value,
) -> Result<String, BridgeError> {
    run_blocking(controller, move |c| {
        c.stream_open(&target_host, &generation, &method, params)
    })
    .await
}

pub(super) async fn stream_read(
    controller: &SharedController,
    stream_id: String,
) -> Result<Option<Vec<u8>>, BridgeError> {
    run_blocking(controller, move |c| c.stream_read(&stream_id)).await
}

pub(super) async fn stream_close(
    controller: &SharedController,
    stream_id: String,
) -> Result<(), BridgeError> {
    run_blocking(controller, move |c| {
        c.stream_close(&stream_id);
        Ok(())
    })
    .await
}

pub(super) async fn suspend(controller: &SharedController) -> Result<(), BridgeError> {
    run_blocking(controller, |c| {
        c.suspend();
        Ok(())
    })
    .await
}
