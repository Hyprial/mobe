"""Instrument only a disposable copy of the macOS shell, never the release crate.

The app manifest states no version, so the build passes the one derived from
VERSION, as the release packaging scripts do (#2326).
"""

from pathlib import Path
import os
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]


def instrument(root: Path, copy: Path) -> Path:
    root = root.resolve()
    copy = copy.resolve()
    if copy.is_relative_to(root) or copy.exists():
        raise ValueError("A new build directory outside the repository is required")
    native = copy / "clients/native"
    shutil.copytree(root / "clients/native", native,
                    ignore=shutil.ignore_patterns("target", "gen", "offline-seed", "licenses"))
    (copy / "crates").symlink_to(root / "crates", target_is_directory=True)
    shutil.copyfile(root / "install.sh", copy / "install.sh")
    app = native / "src-tauri"
    manifest = app / "Cargo.toml"
    with manifest.open("a", encoding="utf-8") as output:
        output.write("""
[target.'cfg(target_os = "macos")'.dependencies]
tauri-plugin-wdio-webdriver = "=1.5.1"
""")
    main = app / "src/main.rs"
    text = main.read_text()
    builder = "let built = tauri::Builder::default()"
    window = "WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::App(\"index.html\".into()))"
    if text.count(builder) != 1 or text.count(window) != 1:
        raise ValueError("Native shell entry changed")
    text = text.replace(builder, builder + ".plugin(tauri_plugin_wdio_webdriver::init())")
    main.write_text(text.replace(window, window + """
                .initialization_script(if std::env::var_os("MOBE_VISUAL_PHONE").is_some() {
                    include_str!("phone.js")
                } else { "" })"""))
    fixture = (root / "gui/tests/acceptance/shell/mobile-footer.acceptance.mjs").read_text()
    start = fixture.index("function connectedBridge()")
    end = fixture.index("\n}", start) + 2
    (app / "src/phone.js").write_text("(" + fixture[start:end] + ")();\n")
    return app


def build():
    if sys.platform != "darwin" or os.environ.get("PROBE_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Only run the visual test build on a disposable hosted Mac")
    work = Path(os.environ["RUNNER_TEMP"]).resolve()
    app = instrument(ROOT, work / "instrumented")
    shutil.copytree(ROOT / "packaging/legal/dmg", app / "licenses")
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip()
    if source != os.environ["GITHUB_SHA"]:
        raise ValueError("Wrong source checkout")
    subprocess.run([sys.executable, "-B", ROOT / "packaging/clients/offline_seed/candidate.py",
                    "stage", app / "offline-seed", source], cwd=ROOT, check=True, timeout=3000)
    subprocess.run(["cargo", "metadata", "--format-version", "1"], cwd=app, check=True,
                   stdout=subprocess.DEVNULL, timeout=600)
    version = subprocess.check_output(
        [sys.executable, "-B", ROOT / "scripts/build/client_packaging_manifest.py",
         "desktop-version-config", "macos", ROOT / "VERSION"], text=True, cwd=ROOT).strip()
    subprocess.run(["cargo", "tauri", "build", "--bundles", "app", "--config",
                    ROOT / "packaging/clients/tauri.macos.bundle.json", "--config", version, "--", "--locked"],
                   cwd=app, check=True, timeout=2700)
    bundle = app / "target/release/bundle/macos/mobe.app"
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", bundle], check=True, timeout=120)
    subprocess.run(["git", "diff", "--exit-code", "HEAD", "--", "clients/native", "install.sh"],
                   cwd=ROOT, check=True)


if __name__ == "__main__":
    build()
