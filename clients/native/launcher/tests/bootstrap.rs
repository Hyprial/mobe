//! Readiness is reported by the installed CLI for the selected home.

use mobe_shell_launcher::init_service_ready;

#[test]
fn init_exit_zero_is_not_ready_when_service_is_not_ok() {
    assert!(init_service_ready(
        Some(0),
        r#"{"ok":true,"service":{"ok":true}}"#
    ));
    for (exit_code, output) in [
        (Some(0), r#"{"ok":true,"service":{"ok":false}}"#),
        (Some(0), r#"{"ok":true}"#),
        (Some(0), "not JSON"),
        (Some(1), r#"{"ok":true,"service":{"ok":true}}"#),
        (None, r#"{"ok":true,"service":{"ok":true}}"#),
    ] {
        assert!(
            !init_service_ready(exit_code, output),
            "{exit_code:?} {output}"
        );
    }
}
