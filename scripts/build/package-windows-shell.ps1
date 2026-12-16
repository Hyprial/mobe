# Package the native shell as a Windows x86-64 NSIS installer.
#
# Decision record (file header; no inline comments below per repository rule):
# - Owner decision 2026-12-09 (docs/design/five-platform-packaging-workflow-2026-12-09.md, S3):
#   Windows x86-64 produces a per-user NSIS installer (`--bundles nsis`) embedding
#   the locked `x86_64-pc-windows-msvc` python-build-standalone (PBS) runtime from
#   `packaging/clients/runtime-lock.json` via `packaging/clients/tauri.bundle.json`.
# - Follows `package-macos-shell.sh` and `package-linux-shell.sh`'s stage/verify/
#   manifest/collect structure so local manual packaging and CI run the same script:
#   stages: source, host, toolchain, tauri_cli, wheel, stage, verify_staged,
#   build_app, verify_bundle, smoke_close, smoke_kill, collect.
# - Accepts `-Wheel <path>` to reuse the pre-built `win_amd64` wheel produced by
#   the `wheels` job in `.github/workflows/package-clients.yml` without rebuilding it.
# - Runs under `pwsh` with explicit `$LASTEXITCODE` checking on every native command
#   via `Invoke-Native` (PowerShell does not automatically halt on non-zero native exit).
# - `verify_bundle` silently installs the produced NSIS `*-setup.exe` (`/S /D=<dir>`)
#   into an isolated directory under `dist\shell-windows-work\verify-install` and runs
#   `packaging/clients/verify_runtime.py` on the installed runtime without weakening
#   any manifest or SHA-256 assertion (verifying NSIS leaves the runtime byte-identical).
# - `smoke_close` and `smoke_kill` run `packaging/clients/smoke_windows_bundle.py`
#   against the installed NSIS directory (`-SkipSmoke` skips both and reports SKIPPED).
#   Both use explicit isolated `MOBE_HOME`/`HARNESS_STATE_DIR` (not `--app-home`)
#   because Tauri 2's `home_dir()` on Windows resolves Win32 `FOLDERID_Profile`
#   and ignores `USERPROFILE`/`HOME` (run 48323493922 `smoke_kill` root cause).
# - Candidate only: unsigned (Windows code-signing certificate pending S4), no secrets,
#   no publishing. `collect` always runs to preserve evidence / `NOT-BUILT.txt`, silently
#   uninstalls the temporary NSIS verification install, and writes LF-formatted SHA256SUMS.
# - Four-part releases compile the app with X.Y.Z, then give only the NSIS bundler
#   X.Y.Z+N. Tauri's default NSIS template converts it to numeric VIProductVersion.

[CmdletBinding()]
param(
    [string]$Out = '',
    [string]$Wheel = '',
    [string]$TauriCliDir = '',
    [string]$SourceSha = '',
    [switch]$SkipSmoke,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$UV_VERSION = '0.11.7'
$CARGO_VERSION = '1.93.1'
$TAURI_CLI_VERSION = '2.12.2'
$PYTHON_VERSION = '3.12'
$env:UV_PYTHON = $PYTHON_VERSION

$ROOT = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$DEFAULT_OUT = Join-Path $ROOT 'dist\shell-windows'
$WORK = Join-Path $ROOT 'dist\shell-windows-work'
$WHEEL_DIR = Join-Path $WORK 'wheel'
$BUNDLE = Join-Path $ROOT 'clients\native\src-tauri\target\release\bundle'
$INSTALL_DIR = Join-Path $WORK 'verify-install'
$WHEEL_GLOB = '*win_amd64*.whl'

$BUILD_PATH = @('source', 'host', 'toolchain', 'tauri_cli', 'wheel', 'stage', 'verify_staged', 'build_app')
$ALL_STAGES = @('source', 'host', 'toolchain', 'tauri_cli', 'wheel', 'stage', 'verify_staged', 'build_app', 'verify_bundle', 'smoke_close', 'smoke_kill', 'collect')

$script:StageStatus = @{}
$script:Failed = $false
$script:Stopped = $false
$script:OwnTauriDir = ''
$script:ResolvedOut = ''
$script:ResolvedWheel = ''
$script:ResolvedTauriDir = ''

function Show-Usage {
    @'
Usage: pwsh -NoProfile -File scripts/build/package-windows-shell.ps1 [options]

Package the native shell as a Windows x86-64 NSIS installer:
host check, pinned toolchain check, tauri-cli install, wheel reuse or build,
runtime staging and verification, cargo tauri build (nsis), silent NSIS
install + runtime verification, hosted runner launch smokes, and collection.
Candidate only: unsigned, no publishing, no upload, no secret.

Options:
  -Out <dir>           output directory for *-setup.exe, checksums and evidence
                       (default: dist\shell-windows under the repository; any
                       other directory must not exist or must be empty)
  -Wheel <file>        reuse a pre-built win_amd64 mobe wheel instead of
                       running scripts/build/build-wheel.sh
  -TauriCliDir <dir>   install tauri-cli into <dir> and reuse an existing
                       install of the exact pinned version
  -SourceSha <40-hex>  refuse unless HEAD is this commit and the tree is clean
  -SkipSmoke           skip the two launch smokes; reported as SKIPPED, never passed
  -Help                show this help
'@
}

function Exit-Refused([string]$Message) {
    [Console]::Error.WriteLine("refused: $Message")
    exit 2
}

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [switch]$Capture
    )
    if ($Capture) {
        $output = & $FilePath @Arguments
        $code = $LASTEXITCODE
        if ($code -ne 0) {
            throw "native command failed (exit $code): $FilePath $($Arguments -join ' ')"
        }
        return ($output -join "`n")
    }
    & $FilePath @Arguments
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        throw "native command failed (exit $code): $FilePath $($Arguments -join ' ')"
    }
}

function Get-StatusOf([string]$Id) {
    if ($script:StageStatus.ContainsKey($Id)) {
        return $script:StageStatus[$Id]
    }
    return 'not-run'
}

function Invoke-Stage {
    param(
        [Parameter(Mandatory = $true)][string]$Id,
        [Parameter(Mandatory = $true)][scriptblock]$Body,
        [string]$Scope = 'stops'
    )
    Write-Output "==> $Id"
    try {
        & $Body
        $script:StageStatus[$Id] = 'success'
    }
    catch {
        $script:StageStatus[$Id] = 'failure'
        $script:Failed = $true
        if ($Scope -eq 'stops') {
            $script:Stopped = $true
        }
        [Console]::Error.WriteLine("stage $Id failed: $($_.Exception.Message)")
    }
}

function Invoke-BuildStage([string]$Id, [scriptblock]$Body) {
    if ($script:Stopped) {
        Write-Output "==> $Id (NOT RUN: an earlier stage failed)"
        $script:StageStatus[$Id] = 'not-run'
        return
    }
    Invoke-Stage -Id $Id -Body $Body -Scope 'stops'
}

function Invoke-SmokeStage([string]$Id, [scriptblock]$Body) {
    if ($SkipSmoke) {
        Write-Output "==> $Id (SKIPPED: -SkipSmoke)"
        $script:StageStatus[$Id] = 'skipped'
        return
    }
    if ($script:Stopped) {
        Write-Output "==> $Id (NOT RUN: an earlier stage failed)"
        $script:StageStatus[$Id] = 'not-run'
        return
    }
    Invoke-Stage -Id $Id -Body $Body -Scope 'independent'
}

function Test-VersionWord([string]$Line, [string]$Tool, [string]$Version) {
    return ($Line -eq "$Tool $Version") -or $Line.StartsWith("$Tool $Version ")
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    $normalized = $Content.Replace("`r`n", "`n")
    [System.IO.File]::WriteAllText($Path, $normalized, $utf8NoBom)
}

function Assert-SourceSha {
    if ([string]::IsNullOrEmpty($SourceSha)) {
        return
    }
    if ($SourceSha -notmatch '^[0-9a-f]{40}$') {
        Exit-Refused "invalid source sha: $SourceSha"
    }
    $head = (Invoke-Native -FilePath 'git' -Arguments @('-C', $ROOT, 'rev-parse', 'HEAD') -Capture).Trim()
    if ($head -ne $SourceSha) {
        Exit-Refused "HEAD $head is not the requested source $SourceSha"
    }
    $porcelain = (Invoke-Native -FilePath 'git' -Arguments @('-C', $ROOT, 'status', '--porcelain') -Capture).Trim()
    if (-not [string]::IsNullOrEmpty($porcelain)) {
        Invoke-Native -FilePath 'git' -Arguments @('-C', $ROOT, 'status', '--short')
        Exit-Refused 'the tree is not clean; -SourceSha needs a clean tree'
    }
}

function Assert-WheelArg {
    if ([string]::IsNullOrEmpty($Wheel)) {
        return
    }
    if (-not (Test-Path -LiteralPath $Wheel -PathType Leaf)) {
        Exit-Refused "-Wheel file does not exist: $Wheel"
    }
    $script:ResolvedWheel = (Resolve-Path -LiteralPath $Wheel).Path
    $leaf = Split-Path -Leaf $script:ResolvedWheel
    if ($leaf -notlike 'mobe-*win_amd64*.whl') {
        Exit-Refused "-Wheel must be a win_amd64 mobe wheel: $script:ResolvedWheel"
    }
}

function Stage-Source {
    $head = (Invoke-Native -FilePath 'git' -Arguments @('-C', $ROOT, 'rev-parse', 'HEAD') -Capture).Trim()
    $porcelain = (Invoke-Native -FilePath 'git' -Arguments @('-C', $ROOT, 'status', '--porcelain') -Capture).Trim()
    $dirty = if ([string]::IsNullOrEmpty($porcelain)) { 'no' } else { 'yes' }
    Write-Utf8NoBom -Path (Join-Path $WORK 'source-info.txt') -Content "commit=$head`ndirty=$dirty`n"
    Write-Output "commit $head, tree dirty: $dirty"
    if ($dirty -eq 'yes' -and [string]::IsNullOrEmpty($SourceSha)) {
        Write-Output 'warning: the tree is dirty; this build is not reproducible from the commit alone'
    }
}

function Stage-Host {
    if (-not $IsWindows) {
        throw 'this script packages Windows x86-64 only'
    }
    $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    if ($arch -ne 'X64') {
        throw "expected X64 Windows host, got $arch"
    }
    Write-Output "host Windows/$arch ($([System.Environment]::OSVersion.VersionString))"
}

function Stage-Toolchain {
    foreach ($tool in @('git', 'uv', 'cargo')) {
        $cmd = Get-Command $tool -ErrorAction SilentlyContinue
        if ($null -eq $cmd) {
            throw "missing $tool"
        }
        Write-Output $cmd.Source
    }
    $uvOut = (Invoke-Native -FilePath 'uv' -Arguments @('--version') -Capture).Trim()
    if (-not (Test-VersionWord $uvOut 'uv' $UV_VERSION)) {
        throw "unexpected uv: $uvOut (pinned $UV_VERSION)"
    }
    $cargoOut = (Invoke-Native -FilePath 'cargo' -Arguments @('--version') -Capture).Trim()
    if (-not (Test-VersionWord $cargoOut 'cargo' $CARGO_VERSION)) {
        throw "unexpected cargo: $cargoOut (pinned $CARGO_VERSION)"
    }
    $pyCode = 'import sys, sysconfig; print("%s %s gil-disabled=%s" % (sys.executable, ".".join(str(p) for p in sys.version_info[:3]), sysconfig.get_config_var("Py_GIL_DISABLED") or 0))'
    $pythonOut = (Invoke-Native -FilePath 'uv' -Arguments @('run', '--no-project', '--python', $PYTHON_VERSION, 'python', '-c', $pyCode) -Capture).Trim()
    Write-Output "python (UV_PYTHON=$env:UV_PYTHON) $pythonOut"
    if ($pythonOut -notlike "* $PYTHON_VERSION.* gil-disabled=0") {
        throw "uv selects an unsupported interpreter: $pythonOut (pinned $PYTHON_VERSION, with the GIL)"
    }
    $wheelSource = if ([string]::IsNullOrEmpty($script:ResolvedWheel)) { 'local-build' } else { $script:ResolvedWheel }
    $toolInfo = @(
        "uv=$uvOut"
        "python=$pythonOut"
        "cargo=$cargoOut"
        "tauri-cli=pinned $TAURI_CLI_VERSION"
        "wheel-source=$wheelSource"
    ) -join "`n"
    Write-Utf8NoBom -Path (Join-Path $WORK 'tool-versions.txt') -Content ($toolInfo + "`n")
}

function Stage-TauriCli {
    $tauriBin = Join-Path $script:ResolvedTauriDir 'bin\cargo-tauri.exe'
    $installed = ''
    if (Test-Path -LiteralPath $tauriBin -PathType Leaf) {
        try {
            $installed = (Invoke-Native -FilePath $tauriBin -Arguments @('--version') -Capture).Trim()
        }
        catch {
            $installed = ''
        }
    }
    if (Test-VersionWord $installed 'tauri-cli' $TAURI_CLI_VERSION) {
        Write-Output "reusing tauri-cli $TAURI_CLI_VERSION in $script:ResolvedTauriDir"
    }
    else {
        Invoke-Native -FilePath 'cargo' -Arguments @('install', 'tauri-cli', '--version', $TAURI_CLI_VERSION, '--locked', '--root', $script:ResolvedTauriDir)
    }
    $installed = (Invoke-Native -FilePath $tauriBin -Arguments @('--version') -Capture).Trim()
    if (-not (Test-VersionWord $installed 'tauri-cli' $TAURI_CLI_VERSION)) {
        throw "unexpected tauri-cli: $installed"
    }
    Write-Output $installed
}

function Stage-Wheel {
    if (Test-Path -LiteralPath $WHEEL_DIR) {
        Remove-Item -LiteralPath $WHEEL_DIR -Recurse -Force
    }
    New-Item -ItemType Directory -Path $WHEEL_DIR -Force | Out-Null
    if (-not [string]::IsNullOrEmpty($script:ResolvedWheel)) {
        Copy-Item -LiteralPath $script:ResolvedWheel -Destination $WHEEL_DIR -Force
        Write-Output "reusing pre-built wheel $(Split-Path -Leaf $script:ResolvedWheel)"
    }
    else {
        Push-Location $ROOT
        try {
            Invoke-Native -FilePath 'bash' -Arguments @('scripts/build/build-wheel.sh', $WHEEL_DIR)
        }
        finally {
            Pop-Location
        }
    }
    $wheels = @(Get-ChildItem -LiteralPath $WHEEL_DIR -Filter $WHEEL_GLOB -File)
    if ($wheels.Count -ne 1) {
        throw "expected 1 wheel matching $WHEEL_GLOB in $WHEEL_DIR, found $($wheels.Count)"
    }
}

function Stage-Stage {
    $wheels = @(Get-ChildItem -LiteralPath $WHEEL_DIR -Filter $WHEEL_GLOB -File)
    if ($wheels.Count -ne 1) {
        throw "expected 1 wheel matching $WHEEL_GLOB in $WHEEL_DIR, found $($wheels.Count)"
    }
    $cacheRoot = if ([string]::IsNullOrEmpty($env:CI_CACHE_ROOT)) { $WORK } else { $env:CI_CACHE_ROOT }
    $pbsCache = Join-Path $cacheRoot 'pbs-cache'
    Push-Location $ROOT
    try {
        Invoke-Native -FilePath 'uv' -Arguments @(
            'run', '--no-project', '--python', $PYTHON_VERSION, 'python',
            'packaging/clients/stage_runtime.py',
            '--target', 'x86_64-pc-windows-msvc',
            '--wheel', $wheels[0].FullName,
            '--cache-dir', $pbsCache
        )
    }
    finally {
        Pop-Location
    }
}

function Stage-VerifyStaged {
    $tempParent = Join-Path ([System.IO.Path]::GetTempPath()) ("hsv-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tempParent -Force | Out-Null
    Push-Location $ROOT
    try {
        Invoke-Native -FilePath 'uv' -Arguments @(
            'run', '--no-project', '--python', $PYTHON_VERSION, 'python',
            'packaging/clients/verify_runtime.py',
            '--runtime', 'clients/native/src-tauri/runtime',
            '--root-parent', $tempParent,
            '--evidence', (Join-Path $script:ResolvedOut 'verify-staged.json')
        )
    }
    finally {
        Pop-Location
        Remove-Item -LiteralPath $tempParent -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Stage-BuildApp {
    $versionJson = & uv run --no-project --python $PYTHON_VERSION python `
        (Join-Path $ROOT 'scripts/build/client_packaging_manifest.py') desktop-version-config windows (Join-Path $ROOT 'VERSION')
    if ($LASTEXITCODE -ne 0) { throw 'invalid Windows desktop release version' }
    $versionConfig = Join-Path $WORK 'bundle-version.json'
    $installerVersion = (ConvertFrom-Json -InputObject $versionJson).version
    $nativeVersion = $installerVersion.Split('+')[0]
    Write-Utf8NoBom -Path $versionConfig -Content (ConvertTo-Json -InputObject @{ version = $nativeVersion } -Compress)
    $tauriConfig = '..\..\..\packaging\clients\tauri.bundle.json'
    $nsisBundle = Join-Path $BUNDLE 'nsis'
    if (Test-Path -LiteralPath $nsisBundle) {
        Remove-Item -LiteralPath $nsisBundle -Recurse -Force
    }
    $env:CI = 'true'
    Push-Location (Join-Path $ROOT 'clients\native\src-tauri')
    try {
        if ($installerVersion -ne $nativeVersion) {
            Invoke-Native -FilePath 'cargo' -Arguments @(
                'tauri', 'build', '--no-bundle', '--config', $tauriConfig, '--config', $versionConfig, '--', '--locked'
            )
            Write-Utf8NoBom -Path $versionConfig -Content $versionJson
            Invoke-Native -FilePath 'cargo' -Arguments @(
                'tauri', 'bundle', '--bundles', 'nsis', '--config', $tauriConfig, '--config', $versionConfig
            )
        }
        else {
            Invoke-Native -FilePath 'cargo' -Arguments @(
                'tauri', 'build', '--bundles', 'nsis', '--config', $tauriConfig, '--config', $versionConfig, '--', '--locked'
            )
        }
    }
    finally {
        Pop-Location
    }
}

function Get-SingleFile([string]$Dir, [string]$Pattern) {
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) {
        throw "directory not found: $Dir"
    }
    $items = @(Get-ChildItem -LiteralPath $Dir -Filter $Pattern -File)
    if ($items.Count -ne 1) {
        throw "expected 1 file matching $Pattern in $Dir, found $($items.Count)"
    }
    return $items[0]
}

function Invoke-SilentUninstall {
    $uninstaller = Join-Path $INSTALL_DIR 'uninstall.exe'
    if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
        $proc = Start-Process -FilePath $uninstaller -ArgumentList @('/S') -Wait -PassThru
        if ($proc.ExitCode -ne 0) {
            [Console]::Error.WriteLine("warning: NSIS uninstaller exited $($proc.ExitCode)")
        }
        Start-Sleep -Seconds 2
    }
    if (Test-Path -LiteralPath $INSTALL_DIR) {
        Remove-Item -LiteralPath $INSTALL_DIR -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-InstallForVerification([System.IO.FileInfo]$Installer) {
    $proc = Start-Process -FilePath $Installer.FullName -ArgumentList "/S /D=$INSTALL_DIR" -WindowStyle Hidden -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        throw "NSIS silent install failed (exit $($proc.ExitCode)): $($Installer.FullName)"
    }
}

function Stage-VerifyBundle {
    $installer = Get-SingleFile (Join-Path $BUNDLE 'nsis') '*-setup.exe'
    Invoke-SilentUninstall
    New-Item -ItemType Directory -Path $INSTALL_DIR -Force | Out-Null
    Invoke-InstallForVerification $installer
    $desktopExe = Join-Path $INSTALL_DIR 'mobe-desktop.exe'
    if (-not (Test-Path -LiteralPath $desktopExe -PathType Leaf)) {
        throw "missing installed binary: $desktopExe"
    }
    $installedRuntime = Join-Path $INSTALL_DIR 'runtime'
    $runtimeManifest = Join-Path $installedRuntime 'runtime-manifest.json'
    if (-not (Test-Path -LiteralPath $runtimeManifest -PathType Leaf)) {
        throw "missing installed runtime-manifest.json: $runtimeManifest"
    }

    $probe = 'Lib\site-packages\mobe\_gui\assets\previous-gui.js'
    $previous = Join-Path $INSTALL_DIR 'mobe-previous-1'
    Write-Utf8NoBom (Join-Path $installedRuntime $probe) 'previous'
    Invoke-InstallForVerification $installer
    if ((Test-Path -LiteralPath (Join-Path $installedRuntime $probe)) -or
        (Test-Path -LiteralPath (Join-Path $previous 'python.exe')) -or
        -not (Test-Path -LiteralPath (Join-Path $previous $probe) -PathType Leaf)) {
        throw 'Overlay install failed to isolate the previous runtime or preserve untracked files'
    }

    $tempParent = Join-Path ([System.IO.Path]::GetTempPath()) ("hsv-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tempParent -Force | Out-Null
    Push-Location $ROOT
    try {
        Invoke-Native -FilePath 'uv' -Arguments @(
            'run', '--no-project', '--python', $PYTHON_VERSION, 'python',
            'packaging/clients/verify_runtime.py',
            '--runtime', $installedRuntime,
            '--root-parent', $tempParent,
            '--evidence', (Join-Path $script:ResolvedOut 'verify-nsis-runtime.json')
        )
    }
    finally {
        Pop-Location
        Remove-Item -LiteralPath $tempParent -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Stage-SmokeClose {
    $tempParent = Join-Path ([System.IO.Path]::GetTempPath()) ("hsm-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tempParent -Force | Out-Null
    Push-Location $ROOT
    try {
        Invoke-Native -FilePath 'uv' -Arguments @(
            'run', '--no-project', '--python', $PYTHON_VERSION, 'python',
            'packaging/clients/smoke_windows_bundle.py',
            '--install-dir', $INSTALL_DIR,
            '--root-parent', $tempParent,
            '--stop', 'close',
            '--second-start',
            '--evidence', (Join-Path $script:ResolvedOut 'smoke-close.json')
        )
    }
    finally {
        Pop-Location
        Remove-Item -LiteralPath $tempParent -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Stage-SmokeKill {
    $tempParent = Join-Path ([System.IO.Path]::GetTempPath()) ("hsm-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tempParent -Force | Out-Null
    Push-Location $ROOT
    try {
        Invoke-Native -FilePath 'uv' -Arguments @(
            'run', '--no-project', '--python', $PYTHON_VERSION, 'python',
            'packaging/clients/smoke_windows_bundle.py',
            '--install-dir', $INSTALL_DIR,
            '--root-parent', $tempParent,
            '--stop', 'kill',
            '--evidence', (Join-Path $script:ResolvedOut 'smoke-kill.json')
        )
    }
    finally {
        Pop-Location
        Remove-Item -LiteralPath $tempParent -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Write-NotBuilt {
    $blocker = ''
    foreach ($id in $BUILD_PATH) {
        $outcome = Get-StatusOf $id
        if ([string]::IsNullOrEmpty($blocker) -and $outcome -ne 'success') {
            $blocker = "$id ($outcome)"
        }
    }
    $lines = @("no Windows NSIS installer was built; the first stage that did not succeed: $blocker")
    foreach ($id in $BUILD_PATH) {
        $lines += "$id=$(Get-StatusOf $id)"
    }
    Write-Utf8NoBom -Path (Join-Path $script:ResolvedOut 'NOT-BUILT.txt') -Content (($lines -join "`n") + "`n")
}

function Write-BuildInfo {
    $commit = 'unknown'
    $dirty = 'unknown'
    $sourceFile = Join-Path $WORK 'source-info.txt'
    if (Test-Path -LiteralPath $sourceFile -PathType Leaf) {
        foreach ($line in Get-Content -LiteralPath $sourceFile) {
            if ($line.StartsWith('commit=')) { $commit = $line.Substring(7) }
            if ($line.StartsWith('dirty=')) { $dirty = $line.Substring(6) }
        }
    }
    $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    $lines = @(
        "commit: $commit"
        "tree dirty: $dirty"
        "requested source sha: $(if ([string]::IsNullOrEmpty($SourceSha)) { 'none' } else { $SourceSha })"
        "host: Windows/$arch"
        'tool versions:'
    )
    $toolFile = Join-Path $WORK 'tool-versions.txt'
    if (Test-Path -LiteralPath $toolFile -PathType Leaf) {
        foreach ($line in Get-Content -LiteralPath $toolFile) {
            $lines += "  $line"
        }
    }
    else {
        $lines += '  not checked (the toolchain stage did not run)'
    }
    $lines += 'signing: none (Windows x86-64 candidate build; unsigned)'
    $lines += 'distributable: no (a candidate for internal testing)'
    Write-Utf8NoBom -Path (Join-Path $script:ResolvedOut 'BUILD-INFO.txt') -Content (($lines -join "`n") + "`n")
}

function Stage-Collect {
    New-Item -ItemType Directory -Path $script:ResolvedOut -Force | Out-Null
    $buildStatus = Get-StatusOf 'build_app'
    $nsisDir = Join-Path $BUNDLE 'nsis'
    $installers = @()
    if (Test-Path -LiteralPath $nsisDir -PathType Container) {
        $installers = @(Get-ChildItem -LiteralPath $nsisDir -Filter '*-setup.exe' -File)
        foreach ($item in $installers) {
            Copy-Item -LiteralPath $item.FullName -Destination $script:ResolvedOut -Force
        }
    }
    if ($buildStatus -eq 'success' -and $installers.Count -ne 1) {
        throw "build succeeded but expected 1 *-setup.exe installer, found $($installers.Count)"
    }
    $stagedManifest = Join-Path $ROOT 'clients\native\src-tauri\runtime\runtime-manifest.json'
    if ((Get-StatusOf 'stage') -eq 'success' -and (Test-Path -LiteralPath $stagedManifest -PathType Leaf)) {
        Copy-Item -LiteralPath $stagedManifest -Destination $script:ResolvedOut -Force
    }
    if ($buildStatus -ne 'success') {
        Write-NotBuilt
    }
    Write-BuildInfo

    $checksumPath = Join-Path $script:ResolvedOut 'SHA256SUMS'
    $checksumLines = @()
    $toHash = @()
    $toHash += @(Get-ChildItem -LiteralPath $script:ResolvedOut -Filter '*-setup.exe' -File | Sort-Object Name)
    $manifestOut = Join-Path $script:ResolvedOut 'runtime-manifest.json'
    if (Test-Path -LiteralPath $manifestOut -PathType Leaf) {
        $toHash += (Get-Item -LiteralPath $manifestOut)
    }
    foreach ($file in $toHash) {
        $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $checksumLines += "$hash  $($file.Name)"
    }
    if ($checksumLines.Count -gt 0) {
        Write-Utf8NoBom -Path $checksumPath -Content (($checksumLines -join "`n") + "`n")
        Write-Output ($checksumLines -join "`n")
    }
    Invoke-SilentUninstall
    Get-ChildItem -LiteralPath $script:ResolvedOut | Format-Table Name, Length -AutoSize | Out-String | Write-Output
}

function Format-Summary {
    $lines = @('', '==> summary')
    $sourceFile = Join-Path $WORK 'source-info.txt'
    if (Test-Path -LiteralPath $sourceFile -PathType Leaf) {
        $commit = ''
        $dirty = ''
        foreach ($line in Get-Content -LiteralPath $sourceFile) {
            if ($line.StartsWith('commit=')) { $commit = $line.Substring(7) }
            if ($line.StartsWith('dirty=')) { $dirty = $line.Substring(6) }
        }
        $lines += "commit $commit, tree dirty: $dirty"
    }
    foreach ($id in $ALL_STAGES) {
        $raw = Get-StatusOf $id
        $label = switch ($raw) {
            'success' { 'PASSED' }
            'failure' { 'FAILED' }
            'skipped' { 'SKIPPED (not a pass)' }
            default { 'NOT RUN' }
        }
        $lines += ('  {0,-15} {1}' -f $id, $label)
    }
    $lines += if (-not $script:Failed) { 'result: every required stage passed' } else { 'result: FAILED' }
    return ($lines -join "`n")
}

if ($Help) {
    Show-Usage
    exit 0
}

Assert-SourceSha
Assert-WheelArg

if ([string]::IsNullOrEmpty($Out)) {
    $script:ResolvedOut = $DEFAULT_OUT
    if (Test-Path -LiteralPath $script:ResolvedOut) {
        Remove-Item -LiteralPath $script:ResolvedOut -Recurse -Force
    }
}
else {
    $script:ResolvedOut = [System.IO.Path]::GetFullPath($Out)
    if (Test-Path -LiteralPath $script:ResolvedOut -PathType Container) {
        $existing = @(Get-ChildItem -LiteralPath $script:ResolvedOut -Force)
        if ($existing.Count -gt 0) {
            Exit-Refused "-Out $script:ResolvedOut is not empty; give an empty or new directory"
        }
    }
}

try {
    if ([string]::IsNullOrEmpty($TauriCliDir)) {
        $script:OwnTauriDir = Join-Path ([System.IO.Path]::GetTempPath()) ("tauri-cli-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
        New-Item -ItemType Directory -Path $script:OwnTauriDir -Force | Out-Null
        $script:ResolvedTauriDir = $script:OwnTauriDir
    }
    else {
        $script:ResolvedTauriDir = [System.IO.Path]::GetFullPath($TauriCliDir)
    }
    New-Item -ItemType Directory -Path $WORK -Force | Out-Null
    Remove-Item -LiteralPath (Join-Path $WORK 'source-info.txt') -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $WORK 'tool-versions.txt') -Force -ErrorAction SilentlyContinue

    Invoke-BuildStage 'source' { Stage-Source }
    if (-not $script:Stopped) {
        New-Item -ItemType Directory -Path $script:ResolvedOut -Force | Out-Null
    }
    Invoke-BuildStage 'host' { Stage-Host }
    Invoke-BuildStage 'toolchain' { Stage-Toolchain }
    Invoke-BuildStage 'tauri_cli' { Stage-TauriCli }
    $env:PATH = (Join-Path $script:ResolvedTauriDir 'bin') + [System.IO.Path]::PathSeparator + $env:PATH
    Invoke-BuildStage 'wheel' { Stage-Wheel }
    Invoke-BuildStage 'stage' { Stage-Stage }
    Invoke-BuildStage 'verify_staged' { Stage-VerifyStaged }
    Invoke-BuildStage 'build_app' { Stage-BuildApp }
    Invoke-BuildStage 'verify_bundle' { Stage-VerifyBundle }
    Invoke-SmokeStage 'smoke_close' { Stage-SmokeClose }
    Invoke-SmokeStage 'smoke_kill' { Stage-SmokeKill }

    Invoke-Stage -Id 'collect' -Body { Stage-Collect } -Scope 'independent'

    $summary = Format-Summary
    Write-Output $summary
    if (Test-Path -LiteralPath $script:ResolvedOut -PathType Container) {
        $buildInfoPath = Join-Path $script:ResolvedOut 'BUILD-INFO.txt'
        if (Test-Path -LiteralPath $buildInfoPath -PathType Leaf) {
            $existingInfo = [System.IO.File]::ReadAllText($buildInfoPath)
            Write-Utf8NoBom -Path $buildInfoPath -Content ($existingInfo + $summary + "`n")
        }
    }
    if ($script:Failed) {
        exit 1
    }
}
finally {
    if (-not [string]::IsNullOrEmpty($script:OwnTauriDir) -and (Test-Path -LiteralPath $script:OwnTauriDir)) {
        Remove-Item -LiteralPath $script:OwnTauriDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
