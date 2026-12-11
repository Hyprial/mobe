//! Public bootstrap policy: no network, daemon, packaging, or real installer.
//!
//! Decisions (desktop shared-install plan sections 4, 5, 8, and 10):
//! - The decision API is pure. Filesystem discovery and process execution stay
//!   behind it, so these integration tests exercise policy rather than a mock
//!   installer.
//! - A valid installed mobe is adopted regardless of its version. Only a fresh
//!   or app-owned incomplete installation can select installation.
//! - Initialization is ready only after exit zero and a JSON service.ok=true.

use mobe_shell_launcher::{
    bootstrap_decision, init_service_ready, BootstrapDecision, BootstrapFacts, BootstrapState,
    ExistingInstall,
};

fn facts(
    installed_version: Option<&str>,
    interpreter_exists: bool,
    tool_environment_exists: bool,
    state: BootstrapState,
) -> BootstrapFacts {
    BootstrapFacts {
        install: installed_version.map(|version| ExistingInstall {
            installed_version: version.to_owned(),
            interpreter_exists,
        }),
        tool_environment_exists,
        state,
    }
}

#[test]
fn fresh_without_a_receipt_or_tool_environment_installs() {
    let decision = bootstrap_decision(&facts(None, false, false, BootstrapState::Missing));
    assert!(matches!(decision, Ok(BootstrapDecision::Install)));
}

#[test]
fn valid_existing_install_is_initialized_or_launched_without_reinstall() {
    for state in [BootstrapState::Missing, BootstrapState::Installed] {
        let decision = bootstrap_decision(&facts(Some("0.5.6"), true, true, state));
        assert!(matches!(decision, Ok(BootstrapDecision::Initialize)));
    }
    let decision = bootstrap_decision(&facts(Some("0.5.6"), true, true, BootstrapState::Ready));
    assert!(matches!(decision, Ok(BootstrapDecision::Launch)));
}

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

#[test]
fn valid_receipt_of_any_version_never_selects_reinstall() {
    for version in ["0.0.1", "0.5.6", "999.99.99"] {
        for state in [BootstrapState::Missing, BootstrapState::Ready] {
            let decision = bootstrap_decision(&facts(Some(version), true, true, state));
            assert!(
                matches!(
                    decision,
                    Ok(BootstrapDecision::Initialize | BootstrapDecision::Launch)
                ),
                "version {version} selected {decision:?}"
            );
        }
    }
}

#[test]
fn unreceipted_tool_environment_requires_repair_instead_of_force_install() {
    let decision = bootstrap_decision(&facts(None, false, true, BootstrapState::Missing));
    assert!(decision.is_err());
}

#[test]
fn valid_receipt_with_missing_interpreter_requires_repair_even_when_ready() {
    for state in [BootstrapState::Missing, BootstrapState::Ready] {
        let decision = bootstrap_decision(&facts(Some("0.5.6"), false, true, state));
        assert!(decision.is_err());
    }
}
