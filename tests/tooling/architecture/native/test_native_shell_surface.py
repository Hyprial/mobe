"""Keep the native shell as a capability-free webview wrapper.

Decisions (shell-6.md 6b-7, 2026-11-15; extended by the mobile shell fix,
2026-12-08):

- Desktop stays physically capability-free. `src-tauri/capabilities/` must not
  exist and `tauri.conf.json` must not list `app.security.capabilities`. Both
  assertions are kept at their original strength; neither is relaxed.
- The mobile bridge capability is declared inline, only in the platform configs
  `tauri.ios.conf.json` and `tauri.android.conf.json` (`app.security.capabilities`,
  a Tauri `CapabilityEntry::Inlined`). `tauri-utils 2.10.2` merges a platform
  file into `tauri.conf.json` only for the matching target
  (`src/config/parse.rs` `read_platform`), so a desktop build never resolves a
  capability, and with `capabilities/` gone there is no file for any target to
  pick up. A non-empty inline list replaces the file-parsed set
  (`src/acl/mod.rs` `get_capabilities`).
- The dependency allowlist is audited on the parsed TOML table, not on lines.
  The first line-based reader followed only the top-level `[dependencies]`
  and `[build-dependencies]`, so it saw no `[target.<cfg>.dependencies]`
  dependency and nothing added under an unknown target or under
  `[dev-dependencies]` (measured 2026-12-08: a `reqwest` in each of those three
  places passed). `manifest_dependency_problems` walks every table: an
  unexpected section, an unexpected target or an unauthorized name is a finding.
- The narrow bridge stays narrow and desktop-only: the mobile configs and
  `src/lib.rs` carry no `devtools` and no `remote` capability, no plugin
  configuration, `connect-src 'none'`, and every bridge command sits inside the
  `#[cfg(mobile)]` module.
"""

from __future__ import annotations

import copy
import json
import re
import runpy
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
NATIVE = ROOT / "clients/native"
SRC_TAURI = NATIVE / "src-tauri"
LAUNCHER = NATIVE / "launcher"
BOOTSTRAP = LAUNCHER / "src/bootstrap/mod.rs"

DESKTOP_CFG = 'cfg(not(any(target_os = "android", target_os = "ios")))'
MOBILE_CFG = 'cfg(any(target_os = "android", target_os = "ios"))'
DESKTOP_DEPENDENCIES = frozenset({"mobe-shell-launcher", "open", "tauri-plugin-single-instance"})
MOBILE_DEPENDENCIES = frozenset({"mobe-mobile-bridge", "serde_json"})
DEPENDENCY_SECTIONS = ("build-dependencies", "dependencies", "dev-dependencies")
MOBILE_CONFIGS = ("tauri.ios.conf.json", "tauri.android.conf.json")
MOBILE_COMMANDS = (
    "mobile_shell_state",
    "mobile_import_intro",
    "mobile_start_pairing",
    "mobile_poll_pairing",
    "mobile_connect_host",
    "mobile_switch_host",
    "mobile_disconnect_host",
    "mobile_invoke",
    "mobile_stream_open",
    "mobile_stream_read",
    "mobile_stream_close",
    "mobile_suspend",
)


def _manifest() -> dict:
    return tomllib.loads((SRC_TAURI / "Cargo.toml").read_text())


def _platform_config(name: str) -> dict:
    return json.loads((SRC_TAURI / name).read_text())


def manifest_dependency_problems(manifest: dict) -> list[str]:
    problems = []
    if set(manifest.get("build-dependencies", {})) != {"tauri-build"}:
        problems.append("top-level build-dependencies must be exactly {tauri-build}")
    if set(manifest.get("dependencies", {})) != {"tauri"}:
        problems.append("top-level dependencies must be exactly {tauri}")
    if "dev-dependencies" in manifest:
        problems.append("top-level dev-dependencies are not allowed")
    targets = manifest.get("target", {})
    if set(targets) != {DESKTOP_CFG, MOBILE_CFG}:
        problems.append("target tables must be exactly the desktop and the mobile cfg")
    expected = {DESKTOP_CFG: DESKTOP_DEPENDENCIES, MOBILE_CFG: MOBILE_DEPENDENCIES}
    for cfg, table in targets.items():
        allowed = expected.get(cfg)
        if allowed is None:
            problems.append(f"unknown target {cfg!r}")
            continue
        sections = {section for section in DEPENDENCY_SECTIONS if section in table}
        if sections != {"dependencies"}:
            problems.append(f"{cfg!r} must have only a dependencies table, found {sorted(sections)}")
        names = set(table.get("dependencies", {}))
        if not names <= allowed:
            problems.append(f"{cfg!r} has dependencies outside its allowlist: {sorted(names - allowed)}")
    return problems


def test_tauri_surface_has_no_page_capability_or_plugin() -> None:
    config = _platform_config("tauri.conf.json")
    assert config["identifier"] == "com.hyprial.mobe"
    assert config["productName"] == "mobe"
    assert config["app"]["withGlobalTauri"] is False
    assert config["app"]["windows"] == []
    assert "plugins" not in config
    assert "plugins" not in config["app"]
    assert "ipc:" not in config["app"]["security"]["csp"]
    assert "capabilities" not in config["app"]["security"]
    assert not (NATIVE / "src-tauri/capabilities").exists()


def test_src_tauri_dependencies_are_minimal() -> None:
    assert manifest_dependency_problems(_manifest()) == []


def _dependency_table(manifest: dict, section_path: tuple[str, ...]) -> dict:
    table = manifest
    for key in section_path[:-1]:
        table = table[key]
    return table[section_path[-1]]


def _set_path(manifest: dict, section_path: tuple[str, ...], name: str) -> None:
    table = manifest
    for key in section_path[:-1]:
        table = table.setdefault(key, {})
    table.setdefault(section_path[-1], {})[name] = "1"


def _mutated(manifest: dict, change) -> dict:
    changed = copy.deepcopy(manifest)
    change(changed)
    return changed


def _dependency_variants(manifest: dict) -> dict[str, tuple[dict, str]]:
    """Every smuggled manifest as (changed copy, the finding it must raise)."""
    desktop = ("target", DESKTOP_CFG, "dependencies")
    mobile = ("target", MOBILE_CFG, "dependencies")
    linux = ("target", 'cfg(target_os = "linux")', "dependencies")
    top_dependency = "top-level dependencies must be exactly {tauri}"
    top_build = "top-level build-dependencies must be exactly {tauri-build}"
    top_dev = "top-level dev-dependencies are not allowed"
    desktop_outside = f"{DESKTOP_CFG!r} has dependencies outside its allowlist"
    mobile_outside = f"{MOBILE_CFG!r} has dependencies outside its allowlist"
    desktop_only = f"{DESKTOP_CFG!r} must have only a dependencies table"
    mobile_only = f"{MOBILE_CFG!r} must have only a dependencies table"
    targets = "target tables must be exactly the desktop and the mobile cfg"
    changes = {
        "top-level dependency": (lambda m: _set_path(m, ("dependencies",), "reqwest"), top_dependency),
        "top-level dev-dependencies": (lambda m: _set_path(m, ("dev-dependencies",), "reqwest"), top_dev),
        "top-level build-dependency": (
            lambda m: _set_path(m, ("build-dependencies",), "reqwest"),
            top_build,
        ),
        "desktop dependency": (lambda m: _set_path(m, desktop, "reqwest"), desktop_outside),
        "desktop build-dependencies": (
            lambda m: _set_path(m, desktop[:2] + ("build-dependencies",), "reqwest"),
            desktop_only,
        ),
        "desktop dev-dependencies": (
            lambda m: _set_path(m, desktop[:2] + ("dev-dependencies",), "reqwest"),
            desktop_only,
        ),
        "mobile dependency": (lambda m: _set_path(m, mobile, "reqwest"), mobile_outside),
        "mobile build-dependencies": (
            lambda m: _set_path(m, mobile[:2] + ("build-dependencies",), "reqwest"),
            mobile_only,
        ),
        "mobile dev-dependencies": (
            lambda m: _set_path(m, mobile[:2] + ("dev-dependencies",), "reqwest"),
            mobile_only,
        ),
        "unknown target": (lambda m: _set_path(m, linux, "reqwest"), targets),
        "unknown target with an allowed name": (lambda m: _set_path(m, linux, "open"), targets),
        "desktop name in the mobile target": (lambda m: _set_path(m, mobile, "open"), mobile_outside),
        "mobile name in the desktop target": (lambda m: _set_path(m, desktop, "serde_json"), desktop_outside),
        "desktop target removed": (lambda m: m["target"].pop(DESKTOP_CFG), targets),
        "mobile target removed": (lambda m: m["target"].pop(MOBILE_CFG), targets),
        "top-level tauri removed": (lambda m: m["dependencies"].pop("tauri"), top_dependency),
        "top-level tauri-build removed": (lambda m: m["build-dependencies"].pop("tauri-build"), top_build),
    }
    return {
        label: (_mutated(manifest, change), problem) for label, (change, problem) in changes.items()
    }


def _clean_manifest() -> dict:
    return {
        "build-dependencies": {"tauri-build": {"version": "=2.7.4", "features": []}},
        "dependencies": {"tauri": {"version": "=2.12.3", "features": []}},
        "target": {
            DESKTOP_CFG: {
                "dependencies": {
                    "mobe-shell-launcher": {"path": "../launcher"},
                    "open": "5.3.2",
                    "tauri-plugin-single-instance": {"version": "=2.5.2"},
                }
            },
            MOBILE_CFG: {
                "dependencies": {
                    "mobe-mobile-bridge": {"path": "../mobile-bridge", "features": ["native-tailcat"]},
                    "serde_json": "1",
                }
            },
        },
    }


def test_manifest_dependency_audit_rejects_smuggled_tables() -> None:
    good = _clean_manifest()
    assert manifest_dependency_problems(good) == []
    variants = _dependency_variants(good)
    assert len(variants) == 17
    for label, (changed, problem) in variants.items():
        assert changed != good, label
        problems = manifest_dependency_problems(changed)
        assert problems, label
        assert any(found.startswith(problem) for found in problems), (label, problems)
    assert manifest_dependency_problems(good) == []
    desktop = ("target", DESKTOP_CFG, "dependencies")
    mobile = ("target", MOBILE_CFG, "dependencies")
    for section_path, name in ((desktop, "open"), (mobile, "serde_json")):
        reduced = _mutated(good, lambda m: _dependency_table(m, section_path).pop(name))
        assert reduced != good
        assert manifest_dependency_problems(reduced) == []


def test_single_instance_plugin_does_not_pull_in_deep_link() -> None:
    manifest = _manifest()
    assert "tauri-plugin-single-instance" not in manifest["dependencies"]
    assert "tauri-plugin-single-instance" not in manifest["build-dependencies"]
    assert "tauri-plugin-single-instance" not in manifest["target"][MOBILE_CFG].get("dependencies", {})
    plugin = manifest["target"][DESKTOP_CFG]["dependencies"]["tauri-plugin-single-instance"]
    features = plugin.get("features", []) if isinstance(plugin, dict) else []
    assert "deep-link" not in features
    lock = tomllib.loads((SRC_TAURI / "Cargo.lock").read_text())
    names = {package["name"] for package in lock["package"]}
    assert "tauri-plugin-single-instance" in names
    assert not {name for name in names if "deep-link" in name or "deep_link" in name}


def test_tauri_wiring_has_no_ipc_command_or_network_fetch() -> None:
    main = (SRC_TAURI / "src/main.rs").read_text()
    page = (SRC_TAURI / "ui/index.html").read_text()
    assert "invoke_handler" not in main
    assert "tauri::command" not in main
    assert "remote" not in main
    assert "devtools" not in main
    assert "fetch(" not in page
    assert "<script src=" not in page


def test_launcher_embeds_exact_root_installer_with_fixed_stable_invocation() -> None:
    source = BOOTSTRAP.read_text()
    seed_source = (LAUNCHER / "src/bootstrap/seed.rs").read_text()
    embedded = re.search(
        r'EMBEDDED_INSTALL_SCRIPT[^;]*include_(?:str|bytes)!\("([^"]+)"\)',
        source,
    )
    assert embedded, "bootstrap must expose the compile-time embedded installer"
    embedded_path = (BOOTSTRAP.parent / embedded.group(1)).resolve()
    assert embedded_path == ROOT / "install.sh"
    assert embedded_path.read_bytes() == (ROOT / "install.sh").read_bytes()
    for constant, expected in (
        ("INSTALLER_PROGRAM", "/bin/sh"),
        ("FIRST_INSTALL_TRACK", "stable"),
    ):
        value = re.search(rf'{constant}[^=]*=\s*"([^"]*)"\s*;', source)
        assert value and value.group(1) == expected, constant
        assert (source + seed_source).count(constant) >= 2, f"{constant} is declared but never used"
    arguments = re.search(
        r'#\[cfg\(target_os = "macos"\)\]\s*pub\(crate\) const INSTALLER_ARGS[^=]*=\s*&\[([^]]*)\]\s*;',
        source,
    )
    assert arguments and re.findall(r'"([^"]*)"', arguments.group(1)) == ["-s", "--", "--local-seed"]
    assert '#[cfg(target_os = "macos")]\nmod seed;' in source
    assert seed_source.startswith('#![cfg(target_os = "macos")]\n')
    assert source.count("INSTALLER_ARGS") >= 2, "INSTALLER_ARGS is declared but never used"
    assert source.count("EMBEDDED_INSTALL_SCRIPT") >= 2, "embedded installer is never used"
    codesign_program = re.search(r'CODESIGN_PROGRAM[^=]*=\s*"([^"]*)"\s*;', seed_source)
    assert codesign_program and codesign_program.group(1) == "/usr/bin/codesign"
    codesign_args = re.search(r"CODESIGN_ARGS[^=]*=\s*&\[([^]]*)\]\s*;", seed_source)
    assert codesign_args and re.findall(r'"([^"]*)"', codesign_args.group(1)) == [
        "--verify",
        "--deep",
        "--strict",
    ]
    seed_dir = re.search(r'OFFLINE_SEED_DIR[^=]*=\s*"([^"]*)"\s*;', seed_source)
    assert seed_dir and seed_dir.group(1) == "offline-seed"
    assert '"MOBE_TRACK"' in seed_source
    assert '"MOBE_DL_BASE"' in seed_source


def test_macos_launcher_has_no_bundled_runtime_or_path_python_fallback() -> None:
    bootstrap = (LAUNCHER / "src/bootstrap/process.rs").read_text()
    receipt_resolver = (LAUNCHER / "src/bootstrap/receipt.rs").read_text().partition("#[cfg(test)]")[0]
    installed_command = bootstrap.split("fn installed_command(", 1)[1].split("\n}", 1)[0]
    main = (SRC_TAURI / "src/main.rs").read_text()
    macos_command = main.split('#[cfg(target_os = "macos")]\n    let command = {', 1)[1].split(
        '#[cfg(not(target_os = "macos"))]', 1
    )[0]
    for forbidden in (
        "RUNTIME_INTERPRETER",
        "runtime/bin/python",
        "runtime\\python",
        '"python3.12"',
        '"python3"',
        '"python"',
        'LaunchCommand::new("mobe")',
    ):
        assert forbidden not in receipt_resolver + installed_command, forbidden
    assert "resolve_install(" in bootstrap
    assert '#[cfg(target_os = "macos")]\nfn install(' in bootstrap
    assert "resolve_offline_seed(" in bootstrap
    assert "codesign_invocation(" in bootstrap
    assert "LaunchCommand::new(interpreter).with_prefix(INSTALLED_PREFIX)" in installed_command
    assert "resolve_bundled_command" not in macos_command
    assert "app.path().resource_dir().ok()" in macos_command
    assert "prepare_gui" in macos_command
    assert "shell-bootstrap.json" not in bootstrap + main


def test_macos_quit_uses_the_supervised_bootstrap_runner() -> None:
    main = (SRC_TAURI / "src/main.rs").read_text()
    macos_command = main.split('#[cfg(target_os = "macos")]\n    let command = {', 1)[1].split(
        '#[cfg(not(target_os = "macos"))]', 1
    )[0]
    stop_child = main.split("fn stop_child(shell: &Shell) {", 1)[1].split("\n}", 1)[0]

    assert "bootstrap: BootstrapChildSlot" in main
    assert "SupervisedChildProcessRunner::new(shell.bootstrap.clone())" in macos_command
    assert "prepare_gui(&config, &bootstrap_runner)" in macos_command
    assert "prepare_gui(&config, &ChildProcessRunner)" not in macos_command
    assert "shell.bootstrap.stop()" in stop_child


def test_macos_external_signals_enter_the_shared_stop_before_tauri_threads() -> None:
    main = (SRC_TAURI / "src/main.rs").read_text()
    termination = (LAUNCHER / "src/platform/termination.rs").read_text()
    block = main.index("let termination = match TerminationSignals::block()")
    builder = main.index("tauri::Builder::default()")
    stop_and_exit = main.split("fn stop_and_exit(", 1)[1].split("\n}", 1)[0]
    stop_child = main.split("fn stop_child(shell: &Shell) {", 1)[1].split("\n}", 1)[0]

    assert block < builder
    for signal in ("SIGTERM", "SIGINT"):
        assert f"libc::sigaddset(&mut set, libc::{signal})" in termination
    assert "libc::pthread_sigmask(libc::SIG_BLOCK" in termination
    assert "libc::sigwait(&self.set" in termination
    assert "sigaction" not in termination
    assert "stop_and_exit(&signal_app, &signal_shell)" in main
    assert "stop_and_exit(&app, &shell)" in main
    assert stop_and_exit.index("shell.stopping.swap") < stop_and_exit.index("stop_child(shell)")
    assert stop_and_exit.index("stop_child(shell)") < stop_and_exit.index("app.exit(0)")
    assert stop_child.index("lock(&shell.stop_lock)") < stop_child.index("shell.stopped.load")
    assert stop_child.index("shell.stopped.load") < stop_child.index("shell.bootstrap.stop()")


def test_non_macos_launcher_restores_the_bundled_runtime_overlay() -> None:
    command = (LAUNCHER / "src/command.rs").read_text().partition("#[cfg(test)]")[0]
    main = (SRC_TAURI / "src/main.rs").read_text()
    non_macos_command = main.split('#[cfg(not(target_os = "macos"))]\n    let command = {', 1)[1].split(
        "    if shell.stopping.load", 1
    )[0]

    assert '#[cfg(windows)]\npub const RUNTIME_INTERPRETER: &str = "runtime\\\\python.exe";' in command
    assert '#[cfg(not(windows))]\npub const RUNTIME_INTERPRETER: &str = "runtime/bin/python3.12";' in command
    assert "resource_dir(" in non_macos_command
    assert "resolve_bundled_command(" in non_macos_command
    assert "prepare_gui(" not in non_macos_command
    assert "BootstrapConfig" not in non_macos_command


def test_launcher_dependency_tables_add_no_http_or_tls_crate() -> None:
    manifest = tomllib.loads((LAUNCHER / "Cargo.toml").read_text())
    actual = {}
    for section in DEPENDENCY_SECTIONS:
        if section in manifest:
            actual[(section,)] = set(manifest[section])
    for target, table in manifest.get("target", {}).items():
        for section in DEPENDENCY_SECTIONS:
            if section in table:
                actual[("target", target, section)] = set(table[section])
    assert actual == {
        ("dependencies",): {"serde", "serde_json", "url"},
        ("dev-dependencies",): {"tempfile"},
        ("target", "cfg(unix)", "dependencies"): {"libc"},
        ("target", "cfg(windows)", "dependencies"): {"windows-sys"},
    }


def test_native_spawn_exceptions_stay_at_the_two_reviewed_platform_sites() -> None:
    checker = runpy.run_path(str(ROOT / "scripts/ci/check_daemon_request_architecture.py"))
    reviewed = checker["REVIEWED_NATIVE_EXCEPTIONS"]
    actual = {(key[1], count) for key, count in reviewed.items()}
    assert actual == {
        ("clients/native/launcher/src/platform/unix.rs", 2),
        ("clients/native/launcher/src/platform/windows.rs", 1),
    }
    pattern = re.compile(checker["NATIVE_PROCESS_PATTERN"])
    allowed = {key[1] for key in reviewed}
    for source in (LAUNCHER / "src").rglob("*.rs"):
        relative = source.relative_to(ROOT).as_posix()
        if relative in allowed:
            continue
        production = source.read_text().partition("#[cfg(test)]")[0]
        assert not pattern.search(production), relative


TAURI_FLOOR = (2, 11, 1)
TAURI_PINNED_AT_LEAST = (2, 12, 3)


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def tauri_requirement_problems(manifest: dict, lock: dict) -> list[str]:
    problems = []
    tauri = manifest["dependencies"]["tauri"]
    requirement = tauri["version"] if isinstance(tauri, dict) else tauri
    features = tauri.get("features", []) if isinstance(tauri, dict) else []
    if not requirement.startswith("=") or _version(requirement[1:]) < TAURI_PINNED_AT_LEAST:
        problems.append(f"tauri requirement {requirement} is not an exact pin at or above 2.12.3")
    if "devtools" in features:
        problems.append("tauri devtools feature enables devtools in release builds")
    locked = [package["version"] for package in lock["package"] if package["name"] == "tauri"]
    if len(locked) != 1 or _version(locked[0]) < TAURI_FLOOR:
        problems.append(f"locked tauri {locked} is missing or below 2.11.1")
    elif requirement.startswith("=") and locked[0] != requirement[1:]:
        problems.append(f"locked tauri {locked[0]} differs from the pin {requirement}")
    return problems


def devtools_problems(main: str, config: dict) -> list[str]:
    problems = []
    if "devtools" in main:
        problems.append("main.rs opens or enables devtools")
    if "devtools" in json.dumps(config):
        problems.append("tauri.conf.json mentions devtools")
    return problems


def test_tauri_version_floor_and_release_devtools_are_pinned() -> None:
    manifest = _manifest()
    lock = tomllib.loads((SRC_TAURI / "Cargo.lock").read_text())
    config = _platform_config("tauri.conf.json")
    main = (SRC_TAURI / "src/main.rs").read_text()
    assert tauri_requirement_problems(manifest, lock) == []
    assert devtools_problems(main, config) == []


def test_version_and_devtools_checks_reject_bad_inputs() -> None:
    lock = {"package": [{"name": "tauri", "version": "2.12.3"}]}
    good = {"dependencies": {"tauri": {"version": "=2.12.3", "features": []}}}
    assert tauri_requirement_problems(good, lock) == []
    for requirement in ("^2.12.3", "2.12.3", "=2.12.2", "=2.11.0"):
        manifest = {"dependencies": {"tauri": {"version": requirement, "features": []}}}
        assert tauri_requirement_problems(manifest, lock), requirement
    devtools = {"dependencies": {"tauri": {"version": "=2.12.3", "features": ["devtools"]}}}
    assert tauri_requirement_problems(devtools, lock)
    assert tauri_requirement_problems(good, {"package": [{"name": "tauri", "version": "2.11.0"}]})
    assert tauri_requirement_problems(good, {"package": [{"name": "tauri", "version": "2.12.4"}]})
    assert devtools_problems("window.open_devtools();", {})
    assert devtools_problems("", {"app": {"windows": [{"devtools": True}]}})


MOBILE_CAPABILITY_KEYS = frozenset({"identifier", "description", "platforms", "windows", "permissions"})
MOBILE_CAPABILITY = {
    "identifier": "mobile-narrow-bridge",
    "platforms": ["iOS", "android"],
    "windows": ["main"],
    "permissions": [],
}
BRIDGE_MODULE = "mod mobile_entry {"
BRIDGE_ENTRY = "pub fn run() {"


def mobile_config_problems(config: dict) -> list[str]:
    problems = []
    raw = json.dumps(config)
    app = config["app"]
    if app["withGlobalTauri"] is not False:
        problems.append("withGlobalTauri must be false")
    if app["windows"] != []:
        problems.append("windows must be empty")
    for holder in (config, app):
        if "plugins" in holder:
            problems.append("plugin configuration is not allowed")
    csp = app["security"]["csp"]
    if "connect-src 'none'" not in csp:
        problems.append("csp must refuse every connection with connect-src 'none'")
    if "ipc:" in csp:
        problems.append("csp must not allow ipc:")
    for word in ("devtools", "remote"):
        if word in raw:
            problems.append(f"mobile config mentions {word}")
    capabilities = app["security"].get("capabilities", [])
    if len(capabilities) != 1:
        problems.append("exactly one capability must be declared")
        return problems
    capability = capabilities[0]
    if set(capability) != MOBILE_CAPABILITY_KEYS:
        problems.append(f"capability keys must be exactly {sorted(MOBILE_CAPABILITY_KEYS)}")
    for key, value in MOBILE_CAPABILITY.items():
        if capability.get(key) != value:
            problems.append(f"capability {key} must be {value!r}")
    if not isinstance(capability.get("description"), str) or not capability["description"].strip():
        problems.append("capability description must be a non-empty string")
    return problems


def mobile_bridge_problems(lib: str) -> list[str]:
    problems = []
    for token in ("#[cfg(mobile)]", "#[cfg_attr(mobile, tauri::mobile_entry_point)]"):
        if token not in lib:
            problems.append(f"lib.rs must carry {token}")
    for word in ("remote", "devtools"):
        if word in lib:
            problems.append(f"lib.rs mentions {word}")
    before, module_separator, rest = lib.partition(BRIDGE_MODULE)
    if not module_separator:
        problems.append(f"lib.rs must declare `{BRIDGE_MODULE}`")
        return problems
    module, entry_separator, after = rest.partition(BRIDGE_ENTRY)
    if not entry_separator:
        problems.append(f"lib.rs must declare `{BRIDGE_ENTRY}` after the bridge module")
        return problems
    attribute = next((line for line in reversed(before.splitlines()) if line.strip()), "")
    if attribute != "#[cfg(mobile)]":
        problems.append(f"`{BRIDGE_MODULE}` must open directly under #[cfg(mobile)]")
    for token in ("#[tauri::command]", "invoke_handler", "generate_handler!", "tauri::Builder"):
        for place, text in (("before", before), ("after", after)):
            if token in text:
                problems.append(f"{token} must only appear inside the cfg(mobile) module, found {place} it")
    commands = sorted(re.findall(r"async fn (mobile_\w+)\(", module))
    if commands != sorted(MOBILE_COMMANDS):
        problems.append(f"bridge commands must be exactly {sorted(MOBILE_COMMANDS)}, found {commands}")
    if module.count("#[tauri::command]") != len(MOBILE_COMMANDS):
        problems.append("every bridge command must be a #[tauri::command]")
    return problems


def test_mobile_tauri_surface_stays_narrow_and_isolated() -> None:
    for name in MOBILE_CONFIGS:
        assert mobile_config_problems(_platform_config(name)) == [], name
    assert mobile_bridge_problems((SRC_TAURI / "src/lib.rs").read_text()) == []
    desktop = _platform_config("tauri.conf.json")
    assert "capabilities" not in desktop["app"]["security"]


def _widened_mobile_configs(good: dict) -> dict[str, dict]:
    csp = good["app"]["security"]["csp"]
    changes = {
        "withGlobalTauri": lambda c: c["app"].__setitem__("withGlobalTauri", True),
        "a declared window": lambda c: c["app"].__setitem__("windows", [{"label": "main"}]),
        "a devtools window option": lambda c: c["app"].__setitem__(
            "windows", [{"label": "main", "devtools": True}]
        ),
        "a root plugins table": lambda c: c.__setitem__("plugins", {}),
        "an app plugins table": lambda c: c["app"].__setitem__("plugins", {}),
        "connect-src opened": lambda c: c["app"]["security"].__setitem__(
            "csp", csp.replace("connect-src 'none'", "connect-src *")
        ),
        "ipc allowed": lambda c: c["app"]["security"].__setitem__("csp", csp + "; ipc: http://ipc.localhost"),
        "no capability": lambda c: c["app"]["security"].pop("capabilities"),
        "a second capability": lambda c: c["app"]["security"]["capabilities"].append(
            {"identifier": "wide", "permissions": ["core:default"]}
        ),
        "a permission granted": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "permissions", ["core:default"]
        ),
        "remote urls": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "remote", {"urls": ["https://*.example.com"]}
        ),
        "webviews widened": lambda c: c["app"]["security"]["capabilities"][0].__setitem__("webviews", ["*"]),
        "local disabled": lambda c: c["app"]["security"]["capabilities"][0].__setitem__("local", False),
        "all platforms": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "platforms", ["macOS", "linux", "windows", "iOS", "android"]
        ),
        "a desktop platform only": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "platforms", ["macOS"]
        ),
        "every window": lambda c: c["app"]["security"]["capabilities"][0].__setitem__("windows", ["*"]),
        "another identifier": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "identifier", "wide"
        ),
        "no description": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "description", ""
        ),
        "a schema key": lambda c: c["app"]["security"]["capabilities"][0].__setitem__(
            "$schema", "https://schema.tauri.app/config/2"
        ),
    }
    return {label: _mutated(good, change) for label, change in changes.items()}


def _clean_mobile_config() -> dict:
    return {
        "$schema": "https://schema.tauri.app/config/2",
        "identifier": "app.mobe.mobile",
        "app": {
            "withGlobalTauri": False,
            "windows": [],
            "security": {
                "csp": "default-src 'self'; connect-src 'none'",
                "capabilities": [
                    {
                        "identifier": "mobile-narrow-bridge",
                        "description": "Allow the bundled mobile main webview to call only the narrow bridge commands.",
                        "platforms": ["iOS", "android"],
                        "windows": ["main"],
                        "permissions": [],
                    }
                ],
            },
        },
    }


def test_mobile_config_check_rejects_widened_inputs() -> None:
    good = _clean_mobile_config()
    assert mobile_config_problems(good) == []
    variants = _widened_mobile_configs(good)
    assert len(variants) == 19
    for label, changed in variants.items():
        assert changed != good, label
        assert mobile_config_problems(changed), label
    assert mobile_config_problems(good) == []


BRIDGE_ATTRIBUTE = "#[cfg(mobile)]\nmod mobile_entry {"
BRIDGE_INVOKE = "    #[tauri::command]\n    async fn mobile_invoke("
BRIDGE_RUN_MOBILE = "    pub fn run_mobile() {"
BRIDGE_LABEL = '    const WINDOW_LABEL: &str = "main";'
BRIDGE_LEAKS = {
    "cfg(mobile) attribute removed": (BRIDGE_ATTRIBUTE, "mod mobile_entry {"),
    "attribute replaced by cfg(not(mobile))": (
        BRIDGE_ATTRIBUTE,
        "#[cfg(not(mobile))]\nmod mobile_entry {",
    ),
    "mobile entry point attribute removed": (
        "#[cfg_attr(mobile, tauri::mobile_entry_point)]\n",
        "",
    ),
    "desktop invoke handler in run()": (
        BRIDGE_ENTRY,
        BRIDGE_ENTRY + "\n    let _ = tauri::Builder::default().invoke_handler(|_| false);",
    ),
    "a command outside the module": (
        BRIDGE_ENTRY,
        BRIDGE_ENTRY + "\n    #[tauri::command]\n    fn outside() {}",
    ),
    "a builder after the module": (
        "    mobile_entry::run_mobile();\n}",
        "    mobile_entry::run_mobile();\n}\n\nfn later() {\n    let _ = tauri::Builder::default();\n}",
    ),
    "a command dropped": ("    async fn mobile_invoke(", "    async fn renamed_invoke("),
    "an undeclared command": (
        BRIDGE_RUN_MOBILE,
        "    #[tauri::command]\n    async fn mobile_open_url() {}\n\n" + BRIDGE_RUN_MOBILE,
    ),
    "a command without the attribute": (BRIDGE_INVOKE, "    async fn mobile_invoke("),
    "a remote command": (
        BRIDGE_INVOKE,
        "    #[tauri::command]\n    #[tauri::command(remote)]\n    async fn mobile_invoke(",
    ),
    "devtools": (
        BRIDGE_LABEL,
        "    let _ = webview.open_devtools();\n" + BRIDGE_LABEL,
    ),
}


def _leaky_bridge_sources(lib: str) -> dict[str, str]:
    for label, (anchor, _replacement) in BRIDGE_LEAKS.items():
        assert lib.count(anchor) == 1, (label, lib.count(anchor))
    return {
        label: lib.replace(anchor, replacement, 1)
        for label, (anchor, replacement) in BRIDGE_LEAKS.items()
    }


def _clean_bridge_source() -> str:
    commands = "".join(
        f"    #[tauri::command]\n    async fn {name}() {{}}\n" for name in MOBILE_COMMANDS
    )
    handler = "".join(f"                {name},\n" for name in MOBILE_COMMANDS)
    return (
        "#[cfg(mobile)]\n"
        "mod mobile_entry {\n"
        '    const WINDOW_LABEL: &str = "main";\n'
        f"{commands}"
        "    pub fn run_mobile() {\n"
        "        let built = tauri::Builder::default()\n"
        "            .invoke_handler(tauri::generate_handler![\n"
        f"{handler}"
        "            ]);\n"
        "    }\n"
        "}\n\n"
        "#[cfg_attr(mobile, tauri::mobile_entry_point)]\n"
        "pub fn run() {\n"
        "    #[cfg(mobile)]\n"
        "    mobile_entry::run_mobile();\n"
        "}\n"
    )


def test_mobile_bridge_check_rejects_desktop_leaks() -> None:
    lib = _clean_bridge_source()
    assert mobile_bridge_problems(lib) == []
    leaks = _leaky_bridge_sources(lib)
    assert len(leaks) == 11
    for label, changed in leaks.items():
        assert changed != lib, label
        assert mobile_bridge_problems(changed), label
    assert mobile_bridge_problems(lib) == []


def test_first_install_error_explains_the_offline_recovery_path() -> None:
    page = (NATIVE / "src-tauri/ui/index.html").read_text(encoding="utf-8")
    message = next(line for line in page.splitlines() if "RETRY_INSTALL:" in line)
    assert "offline" in message and "DMG" in message
    assert "PyPI" not in message and "download channel" not in message
