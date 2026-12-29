# Public Windows amd64 wheel installer. MOBE_DL_BASE is for isolated tests.
# Before replacing the installed tool, checks uv's actual mobe tool folder
# (from `uv tool dir`, never a hardcoded `tools\mobe` name) for both running
# processes referencing that folder (via ExecutablePath or CommandLine) and
# exclusive-open tests on every .exe, .dll, and .pyd below it (read+write for
# writable files, read only for ReadOnly files so unused read-only files do not
# count as in use). If anything is in use, runs `mobe daemon stop --json` once
# with a timeout and retests (waits below); if still in use or mobe fails
# (including an already-damaged install), exits 1 before touching any installed
# file, distinguishes whether the daemon was stopped, and distinguishes matched
# processes (name and PID only, plus a stop command) from file-only locks such
# as uv hard links held by another program. In-use
# stop notices and the standalone stop command are written via
# [Console]::Error.WriteLine so Windows PowerShell 5.1 Write-Error does not
# hard-wrap long lines or break copy-paste; all other errors keep Write-Error.
# The printed stop command names exactly the reported processes, each as
# "PID:start time ticks" taken from the same Win32_Process row, so a process
# that exited, or a PID reused by another process, is left alone. It holds no
# path, name or pattern. A process started after the listing is not included;
# running the installer again reports it.
# Stop wait: 135 seconds is TEARDOWN_BUDGETED_SECONDS (105) from
# src/mobe/kernel/impl/contracts/daemon/daemon_teardown.py, which is how long
# `mobe daemon stop` itself may wait, plus 30 seconds for CLI start and the
# shutdown request. That command returns when teardown is done, which can be
# before the process exits, so the folder is then retested for up to 20 seconds:
# DAEMON_EXIT_BACKSTOP_SECONDS (15) from the same file plus 5.
# Native wheels pin CPython 3.12 (`--python 3.12`).  A `cpython>=3.12` request
# can resolve to a free-threaded 3.14t build, which rejects abi3 wheels; 3.12
# has no free-threaded variant, so the module always gets a GIL interpreter.
# The schema-1 receipt records the verified uv tool root and requires the
# Windows tool-environment interpreter before the atomic receipt write.
# Post-install version verification queries the installed tool interpreter
# directly via importlib.metadata instead of `uv tool list`, so leftover
# `.mobe-upgrade-*` folders in UV_TOOL_DIR (#2413) do not abort receipt
# creation; the installer does not delete those folders.
# `uv tool install --force` removes the tool in use before it downloads the new
# packages, so a broken download would leave no mobe (#2863). The packages are
# first installed into a private folder, which fills uv's cache, and the tool is
# then replaced from that cache with `--offline`. The folder is inside the cache,
# so uv can link the files, and its name is short because of the path length
# limit. Without a cache, by environment or uv.toml, `uv cache dir` names a new
# folder each time; the tool is then installed directly. When the offline step
# fails, the tool may already be removed, so it is installed once more with the
# network. The private folder is recorded for removal only after this run made it.
# The packages are downloaded before the check for running programs: the daemon is
# not stopped for a download that fails, and nothing can start during it.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$temp = $null
$receiptTemp = $null
$alreadyReported = $false
$oldUnmanagedInstall = $env:UV_UNMANAGED_INSTALL
$oldToolDirs = @($env:UV_TOOL_DIR, $env:UV_TOOL_BIN_DIR)
$fetchStage = $null
try {
    $track = $env:MOBE_TRACK
    if ($null -eq $track) { $track = 'stable' }
    if ($track -cnotmatch '^(stable|nightly|internal)$') {
        throw "Invalid MOBE_TRACK: $track (use stable, nightly or internal)"
    }
    $base = $env:MOBE_DL_BASE
    if ($null -eq $base) { $base = 'https://dl.hyprial.com' }
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
    if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or $arch -ne 'AMD64') {
        throw "Unsupported platform: Windows amd64 required (architecture: $arch)"
    }
    # Windows PowerShell uses .NET defaults that can otherwise select old TLS.
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('mobe-install-' + [Guid]::NewGuid())
    New-Item -ItemType Directory -Path $temp | Out-Null
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        $uvDir = $env:UV_INSTALL_DIR
        if (-not $uvDir) { $uvDir = Join-Path $HOME '.local/bin' }
        Write-Output "Installing uv from https://astral.sh/uv/install.ps1 into $uvDir (no shell profile changes)"
        $uvScript = Join-Path $temp 'uv-install.ps1'
        try {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://astral.sh/uv/install.ps1' -OutFile $uvScript -TimeoutSec 120
            $env:UV_UNMANAGED_INSTALL = $uvDir
            & ([ScriptBlock]::Create([IO.File]::ReadAllText($uvScript)))
            $env:PATH = "$uvDir;$env:PATH"
        } catch {
            throw 'uv bootstrap failed; see https://docs.astral.sh/uv/'
        }
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw 'uv bootstrap finished but uv is unavailable; see https://docs.astral.sh/uv/'
        }
    }
    $url = $base.TrimEnd('/') + '/wheel/' + $track
    $sumsPath = Join-Path $temp 'SHA256SUMS'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$url/SHA256SUMS" -OutFile $sumsPath -TimeoutSec 120
    } catch {
        $response = $_.Exception.PSObject.Properties['Response']
        if ($response -and $response.Value -and [int]$response.Value.StatusCode -eq 404) {
            throw "SHA256SUMS missing for track $track (HTTP 404); ask infra-ops to mirror this track."
        }
        throw "SHA256SUMS download failed for track $track"
    }
    $candidates = @(
        foreach ($line in (Get-Content -LiteralPath $sumsPath)) {
            if ($line -cmatch '^([0-9a-fA-F]{64})\s+\*?(mobe-[0-9][A-Za-z0-9.!+_]*-(?:py3-none|cp312-abi3)-win_amd64\.whl)\s*$') {
                [PSCustomObject]@{ Hash = $Matches[1]; Name = $Matches[2] }
            }
        }
    )
    if ($candidates.Count -ne 1) {
        throw "Expected exactly one wheel for Windows amd64 in track $track; found $($candidates.Count)"
    }
    $wheel = $candidates[0].Name
    $wheelPath = Join-Path $temp $wheel
    $encodedWheel = [Uri]::EscapeDataString($wheel)
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$url/$encodedWheel" -OutFile $wheelPath -TimeoutSec 300
    } catch {
        throw "Wheel download failed: $wheel"
    }
    $actual = (Get-FileHash -LiteralPath $wheelPath -Algorithm SHA256).Hash
    if ($actual -ne $candidates[0].Hash) {
        throw "SHA-256 mismatch: $wheel (nothing installed)"
    }
    $getToolDir = {
        $dirOutput = @(& uv tool dir)
        if ($LASTEXITCODE -ne 0) { throw 'Cannot read uv tool dir' }
        if ($dirOutput.Count -ne 1) { throw 'uv tool dir must return exactly one absolute path' }
        $dirValue = [string]$dirOutput[0]
        if ([string]::IsNullOrEmpty($dirValue) -or $dirValue -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)') {
            throw 'uv tool dir must return exactly one absolute path'
        }
        return $dirValue
    }
    $formatDirRegex = {
        param([string]$dir)
        $fullDir = ([IO.Path]::GetFullPath($dir)).TrimEnd('\', '/')
        return (($fullDir -split '[\\/]') | ForEach-Object { [Regex]::Escape($_) }) -join '[\\/]'
    }
    $inspectMobeInUse = {
        param([string]$dir)
        if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
            return [PSCustomObject]@{ InUse = $false; Processes = @(); FileLocked = $false }
        }
        $fullDir = ([IO.Path]::GetFullPath($dir)).TrimEnd('\', '/')
        $dirPrefix = $fullDir + '\'
        $dirRegex = & $formatDirRegex $dir
        $cmdPattern = "$dirRegex(?:[\\/]|$)"
        $processes = @()
        try {
            $processes = @(
                Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
                    if ($_.ProcessId -eq $PID) { return $false }
                    $exe = $_.ExecutablePath
                    if ($exe -and ($exe -replace '/', '\').StartsWith($dirPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                        return $true
                    }
                    $cmdLine = $_.CommandLine
                    if ($_.Name -in 'python.exe', 'pythonw.exe', 'mobe.exe' -and $cmdLine -and $cmdLine -imatch $cmdPattern) {
                        return $true
                    }
                    return $false
                } | ForEach-Object {
                    $created = $_.CreationDate
                    $ticks = if ($null -ne $created) { $created.Ticks } else { $null }
                    [PSCustomObject]@{
                        Name = [string]$_.Name
                        ProcessId = [int]$_.ProcessId
                        Identity = '{0}:{1}' -f $_.ProcessId, $ticks
                    }
                }
            )
        } catch {
            $processes = @()
        }
        if ($processes.Count -gt 0) {
            return [PSCustomObject]@{ InUse = $true; Processes = @($processes); FileLocked = $false }
        }
        try {
            $files = @(
                Get-ChildItem -LiteralPath $dir -Recurse -File -Force |
                    Where-Object { $_.Extension -in '.exe', '.dll', '.pyd' }
            )
        } catch [System.UnauthorizedAccessException], [System.IO.IOException] {
            return [PSCustomObject]@{ InUse = $true; Processes = @(); FileLocked = $true }
        }
        foreach ($file in $files) {
            $stream = $null
            try {
                $access = if ($file.Attributes -band [IO.FileAttributes]::ReadOnly) {
                    [IO.FileAccess]::Read
                } else {
                    [IO.FileAccess]::ReadWrite
                }
                $stream = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, $access, [IO.FileShare]::None)
            } catch [System.IO.FileNotFoundException], [System.IO.DirectoryNotFoundException] {
                continue
            } catch [System.IO.IOException], [System.UnauthorizedAccessException] {
                return [PSCustomObject]@{ InUse = $true; Processes = @(); FileLocked = $true }
            } finally {
                if ($null -ne $stream) {
                    $stream.Dispose()
                }
            }
        }
        return [PSCustomObject]@{ InUse = $false; Processes = @(); FileLocked = $false }
    }
    $formatStopCommand = {
        param($processes)
        $targets = (@($processes) | ForEach-Object { "'$($_.Identity)'" }) -join ','
        return 'Get-CimInstance Win32_Process | Where-Object { @(' + $targets + ') -contains (''{0}:{1}'' -f $_.ProcessId, $_.CreationDate.Ticks) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }'
    }
    $daemonStopWaitSeconds = 135
    $daemonExitWaitSeconds = 20
    $stopMobeDaemon = {
        param([string]$dir)
        $mobeCmd = Join-Path $dir 'Scripts\mobe.exe'
        if (-not (Test-Path -LiteralPath $mobeCmd -PathType Leaf)) {
            $found = Get-Command mobe -ErrorAction SilentlyContinue
            if (-not $found) {
                return $false
            }
            $mobeCmd = $found.Source
        }
        $proc = $null
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            if ($mobeCmd -match '\.(?:cmd|bat)$') {
                $psi.FileName = 'cmd.exe'
                $psi.Arguments = '/c ""' + $mobeCmd + '" daemon stop --json"'
            } else {
                $psi.FileName = $mobeCmd
                $psi.Arguments = 'daemon stop --json'
            }
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $proc = [System.Diagnostics.Process]::Start($psi)
            if ($null -eq $proc) {
                return $false
            }
            $outTask = $proc.StandardOutput.ReadToEndAsync()
            $errTask = $proc.StandardError.ReadToEndAsync()
            if (-not $proc.WaitForExit($daemonStopWaitSeconds * 1000)) {
                try { $proc.Kill() } catch {}
                return $false
            }
            try { $null = $outTask.Wait(2000); $null = $errTask.Wait(2000) } catch {}
            return ($proc.ExitCode -eq 0)
        } catch {
            return $false
        } finally {
            if ($null -ne $proc) {
                $proc.Dispose()
            }
        }
    }
    $pythonArgs = @()
    if ($wheel -cmatch '-cp312-abi3-') { $pythonArgs = @('--python', '3.12') }
    $uvCache = [string](& uv cache dir)
    $uvCacheAgain = [string](& uv cache dir)
    if ($LASTEXITCODE -eq 0 -and $uvCache -and $uvCache -ceq $uvCacheAgain) {
        Write-Output 'Downloading the packages first; an installed mobe is not touched until they are complete'
        New-Item -ItemType Directory -Force -Path $uvCache | Out-Null
        $newStage = Join-Path $uvCache ('mi-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
        New-Item -ItemType Directory -Path $newStage | Out-Null
        $fetchStage = $newStage
        $oldPath = $env:PATH
        try {
            $env:UV_TOOL_DIR = Join-Path $fetchStage 'tools'
            $env:UV_TOOL_BIN_DIR = Join-Path $fetchStage 'bin'
            $env:PATH = "$env:UV_TOOL_BIN_DIR;$env:PATH"
            & uv tool install --force @pythonArgs $wheelPath
            $fetched = $LASTEXITCODE -eq 0
        } finally {
            $env:PATH = $oldPath
            $env:UV_TOOL_DIR = $oldToolDirs[0]
            $env:UV_TOOL_BIN_DIR = $oldToolDirs[1]
        }
        if (-not $fetched) {
            throw 'uv tool install failed while downloading the packages; the installed mobe was not changed. Run the installer again when the network works.'
        }
    }
    $daemonStopped = $false
    $stopSucceeded = $false
    $existingToolDir = & $getToolDir
    $existingMobeDir = Join-Path $existingToolDir 'mobe'
    $inUseState = & $inspectMobeInUse $existingMobeDir
    if ($inUseState.InUse) {
        Write-Output "mobe is in use; trying to stop the mobe daemon. This can take up to $daemonStopWaitSeconds seconds."
        if (& $stopMobeDaemon $existingMobeDir) {
            $stopSucceeded = $true
            $retestUntil = [DateTime]::UtcNow.AddSeconds($daemonExitWaitSeconds)
            do {
                $inUseState = & $inspectMobeInUse $existingMobeDir
                if (-not $inUseState.InUse) {
                    $daemonStopped = $true
                    break
                }
                Start-Sleep -Milliseconds 250
            } while ([DateTime]::UtcNow -lt $retestUntil)
        }
        if (-not $daemonStopped) {
            $inUseState = & $inspectMobeInUse $existingMobeDir
        }
        if (-not $daemonStopped -and $inUseState.InUse) {
            $lead = if ($stopSucceeded) {
                'Installed files were not changed, but the mobe daemon was stopped.'
            } elseif ($inUseState.Processes.Count -gt 0) {
                'mobe is still running; nothing was changed.'
            } else {
                'A file in the mobe tool folder is in use; nothing was changed.'
            }
            $resume = if ($stopSucceeded) {
                ' or run "mobe daemon start" to resume.'
            } else {
                '.'
            }
            [Console]::Error.WriteLine("mobe install: $lead")
            if ($inUseState.Processes.Count -gt 0) {
                $procList = (@($inUseState.Processes) | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ', '
                $stopCmd = & $formatStopCommand $inUseState.Processes
                [Console]::Error.WriteLine("Still running: $procList. Close agents and the mobe window, run:")
                [Console]::Error.WriteLine($stopCmd)
                [Console]::Error.WriteLine("Then run the installer again$resume")
            } else {
                [Console]::Error.WriteLine("Another program may be using the same file. Restart the computer, do not start mobe first, and run the installer again$resume")
            }
            $alreadyReported = $true
            throw 'mobe is still in use'
        }
    }
    Write-Output "Installing verified $wheel from track $track with uv tool install --force"
    $installed = $false
    if ($fetchStage) {
        & uv tool install --force @pythonArgs --offline $wheelPath
        $installed = $LASTEXITCODE -eq 0
        if (-not $installed) { Write-Output 'Installing from the downloaded packages failed; trying again with the network' }
    }
    if (-not $installed) {
        & uv tool install --force @pythonArgs $wheelPath
        $installed = $LASTEXITCODE -eq 0
    }
    if (-not $installed) { throw 'uv tool install failed. The old mobe may no longer be there; run the installer again when the network works.' }
    $version = $wheel -replace '^mobe-', '' -replace '-(?:py3-none|cp312-abi3)-.*$', ''
    $toolDir = & $getToolDir
    $toolPython = Join-Path $toolDir 'mobe/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $toolPython -PathType Leaf)) {
        throw "Missing tool interpreter: $toolPython"
    }
    $installedLines = @(& $toolPython -I -B -c 'import importlib.metadata; print(importlib.metadata.version(''mobe''))')
    if ($LASTEXITCODE -ne 0 -or $installedLines.Count -ne 1) {
        throw "Cannot read installed version from tool interpreter: $toolPython"
    }
    $installed = ([string]$installedLines[0]).Trim()
    if ([string]::IsNullOrEmpty($installed)) {
        throw "Cannot read installed version from tool interpreter: $toolPython"
    }
    if ($installed -cne $version) {
        throw "Installed version mismatch: selected $version, installed $installed"
    }
    $config = $env:XDG_CONFIG_HOME
    if (-not $config) { $config = Join-Path $HOME '.config' }
    $receiptDir = Join-Path $config 'mobe'
    New-Item -ItemType Directory -Force -Path $receiptDir | Out-Null
    $receipt = @{ schema = 1; install = @{
        track = $track; method = 'wheel'; installed_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        selected_version = $version; installed_version = $installed; wheel_version = $installed
        wheel_asset_name = $wheel; wheel_sha256 = $actual.ToLowerInvariant()
        wheel_sha256_index = $candidates[0].Hash.ToLowerInvariant(); wheel_sha256_match = 'true'
        digest_verification = 'pass'; degraded = 'false'; tool_dir = $toolDir
    } } | ConvertTo-Json -Depth 3 -Compress
    $receiptPath = Join-Path $receiptDir 'install.json'
    $receiptTemp = Join-Path $receiptDir ('.install-' + [Guid]::NewGuid())
    [IO.File]::WriteAllText($receiptTemp, $receipt, (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $receiptTemp -Destination $receiptPath -Force
    Write-Output "Installed mobe $installed"
    Write-Output "Receipt: $receiptPath"
    Write-Output "Platform: Windows/$arch"
    if ($daemonStopped) {
        Write-Output 'The running mobe daemon was stopped before updating. Start it again with: mobe daemon start'
    }
    Write-Output 'If mobe is not on PATH, use uv tool update-shell, then open a new terminal.'
    $mobeHome = $env:MOBE_HOME
    if (-not $mobeHome) { $mobeHome = Join-Path $HOME '.mobe' }
    if (-not (Test-Path -LiteralPath $mobeHome -PathType Container)) {
        Write-Output 'Next: run "mobe init", then "mobe login".'
    }
} catch {
    if (-not $alreadyReported) {
        Write-Error "mobe install: $($_.Exception.Message)" -ErrorAction Continue
    }
    exit 1
} finally {
    $env:UV_UNMANAGED_INSTALL = $oldUnmanagedInstall
    if ($fetchStage -and (Test-Path -LiteralPath $fetchStage)) {
        Remove-Item -LiteralPath $fetchStage -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($receiptTemp -and (Test-Path -LiteralPath $receiptTemp)) {
        Remove-Item -LiteralPath $receiptTemp -Force
    }
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
