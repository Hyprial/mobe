//! Readiness is reported by the installed CLI for the selected home.

use mobe_shell_launcher::init_ready;

#[test]
fn init_exit_zero_is_not_ready_when_service_is_not_ok() {
    assert!(init_ready(
        Some(0),
        r#"{"ok":true,"service":{"ok":true}}"#,
        true,
    ));
    for (exit_code, output) in [
        (Some(0), r#"{"ok":true,"service":{"ok":false}}"#),
        (Some(0), r#"{"ok":true}"#),
        (Some(0), "not JSON"),
        (Some(1), r#"{"ok":true,"service":{"ok":true}}"#),
        (None, r#"{"ok":true,"service":{"ok":true}}"#),
    ] {
        assert!(
            !init_ready(exit_code, output, true),
            "{exit_code:?} {output}"
        );
    }
}

#[test]
fn init_without_a_service_requires_a_successful_init_record() {
    assert!(init_ready(Some(0), r#"{"ok":true}"#, false));
    assert!(!init_ready(Some(0), r#"{"ok":false}"#, false));
    assert!(!init_ready(Some(0), r#"{"service":{"ok":true}}"#, false));
    assert!(!init_ready(Some(1), r#"{"ok":true}"#, false));
}
