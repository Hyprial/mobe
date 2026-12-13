"""Layer 2 mobile Rust source guard self-tests and negative controls.

Decision record (2026-12-09, mobile regression guard CI):
- Verifies scripts/ci/check_mobile_rust_source.py passes across the real
  mobile-reachable Rust tree.
- Proves comment and cfg isolation: comments (line, doc, nested block) and
  #[cfg(not(mobile))] / #[cfg(test)] items mentioning Command or harness names
  never false-positive.
- Proves negative controls fail closed when process spawning, desktop launcher
  symbols, harness launch/install identifiers or string literals, or non-mobile
  Tauri commands enter mobile-reachable Rust code.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "check_mobile_rust_source.py"

sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import check_mobile_rust_source as guard  # noqa: E402


def test_real_repo_mobile_rust_sources_pass() -> None:
    """Real repository mobile-reachable Rust sources pass Layer 2 with zero findings."""

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS"
    assert payload["filesScanned"] >= 10
    assert payload["violations"] == []


def test_comments_and_non_mobile_cfg_blocks_do_not_false_positive() -> None:
    """Comments (including nested block comments) and cfg(not(mobile))/cfg(test) blocks are ignored."""

    source = """\
/// Never use std::process::Command::new("claude") or mobe_shell_launcher on mobile.
// Do not spawn codex, pi, kimi, agy, or ~/.claude installers here.
/* Outer comment /* nested std::process::Command::new("pi") */ still comment "claude" */
#[cfg(not(mobile))]
fn desktop_only() {
    let _ = std::process::Command::new("claude");
    let _ = mobe_shell_launcher::launch();
}

#[cfg(test)]
mod tests {
    #[test]
    fn desktop_test_fixture() {
        let _ = std::process::Command::new("codex");
    }
}

pub fn mobile_ok() -> &'static str {
    "status-ok"
}
"""
    assert guard.scan_rust_source(source, "crates/mobe-client-core/src/sample.rs") == []


@pytest.mark.parametrize(
    "case_id,snippet,expected_kind",
    [
        ("std-command", 'pub fn bad() { let _ = std::process::Command::new("echo"); }', "forbidden-process-api"),
        ("tokio-command", 'pub fn bad() { let _ = tokio::process::Command::new("sh"); }', "forbidden-process-api"),
        ("libc-spawn", "pub fn bad() { unsafe { libc::posix_spawn(); } }", "forbidden-process-api"),
        ("open-that", 'pub fn bad() { let _ = open::that("https://example.invalid"); }', "forbidden-process-api"),
        ("launcher-use", "use mobe_shell_launcher::DesktopLauncher;", "forbidden-launcher-symbol"),
        ("harness-fn", "pub fn install_claude_cli() {}", "forbidden-harness-symbol"),
        ("harness-launch", "pub fn launch_harness() {}", "forbidden-harness-symbol"),
        ("literal-claude", 'pub const BIN: &str = "claude";', "forbidden-harness-literal"),
        ("literal-codex", 'pub const BIN: &str = "codex";', "forbidden-harness-literal"),
        ("literal-pi", 'pub const BIN: &str = "pi";', "forbidden-harness-literal"),
        ("literal-kimi", 'pub const BIN: &str = "kimi";', "forbidden-harness-literal"),
        ("literal-agy", 'pub const BIN: &str = "agy";', "forbidden-harness-literal"),
        ("raw-dot-claude", 'pub const CFG: &str = r#"~/.claude/settings.json"#;', "forbidden-harness-path"),
        ("npm-installer", 'pub const CMD: &str = "npm install -g @anthropic-ai/claude-code";', "forbidden-harness-path"),
        ("mobe-gui-cmd", 'pub const CMD: &str = "mobe gui --no-open";', "forbidden-harness-path"),
    ],
)
def test_negative_control_mobile_rust_violations_turn_layer2_red(
    case_id: str,
    snippet: str,
    expected_kind: str,
) -> None:
    """Intentional process, launcher, or harness code in mobile Rust fails Layer 2."""

    violations = guard.scan_rust_source(snippet, "clients/native/mobile-bridge/src/bad.rs")
    assert any(item["kind"] == expected_kind for item in violations), (case_id, violations)


def test_negative_control_tauri_lib_command_and_entry_point_guards() -> None:
    """Adding a non-mobile_* Tauri command or dropping mobile_entry_point fails Layer 2."""

    bad_command = """\
#[cfg(mobile)]
mod mobile_entry {
    pub fn run_mobile() {
        let _ = tauri::generate_handler![mobile_shell_state, launch_desktop_harness];
    }
}
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {}
"""
    cmd_violations = guard.scan_rust_source(bad_command, guard.TAURI_LIB_REL)
    assert any(item["kind"] == "non-mobile-tauri-command" for item in cmd_violations), cmd_violations

    no_entry = """\
#[cfg(mobile)]
mod mobile_entry {
    pub fn run_mobile() {
        let _ = tauri::generate_handler![mobile_shell_state];
    }
}
pub fn run() {}
"""
    entry_violations = guard.scan_rust_source(no_entry, guard.TAURI_LIB_REL)
    assert any(item["kind"] == "missing-mobile-entry-point" for item in entry_violations), entry_violations
