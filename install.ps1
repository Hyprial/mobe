# Public Windows amd64 wheel installer. MOBE_DL_BASE is for isolated tests.
# Reads wheel/<track>/SHA256SUMS.v2 first and falls back to SHA256SUMS only on
# HTTP 404 (tracks not yet republished); any other HTTP or transport error fails
# closed without touching SHA256SUMS. If fallback sees a frozen SHA256SUMS whose
# Windows version differs from the other platforms, refuses to install and asks
# the user to try again later.
# Native wheels pin CPython 3.12 (`--python 3.12`).  A `cpython>=3.12` request
# can resolve to a free-threaded 3.14t build, which rejects abi3 wheels; 3.12
# has no free-threaded variant, so the module always gets a GIL interpreter.
# The schema-1 receipt records the verified uv tool root and requires the
# Windows tool-environment interpreter before the atomic receipt write.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$temp = $null
$receiptTemp = $null
$oldUnmanagedInstall = $env:UV_UNMANAGED_INSTALL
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
    $readSums = {
        param([string]$manifestName)
        if (Test-Path -LiteralPath $sumsPath) {
            Remove-Item -LiteralPath $sumsPath -Force
        }
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$url/$manifestName" -OutFile $sumsPath -TimeoutSec 120
            return $true
        } catch {
            if (Test-Path -LiteralPath $sumsPath) {
                Remove-Item -LiteralPath $sumsPath -Force
            }
            $response = $_.Exception.PSObject.Properties['Response']
            $status = $null
            if ($response -and $response.Value) {
                $statusProp = $response.Value.PSObject.Properties['StatusCode']
                if ($statusProp -and $null -ne $statusProp.Value) {
                    $status = [int]$statusProp.Value
                }
            }
            if ($status -eq 404) {
                return $false
            }
            throw "$manifestName download failed for track $track"
        }
    }
    $usedFallback = $false
    if (-not (& $readSums 'SHA256SUMS.v2')) {
        if (-not (& $readSums 'SHA256SUMS')) {
            throw "SHA256SUMS missing for track $track (HTTP 404); ask infra-ops to mirror this track."
        }
        $usedFallback = $true
    }
    if ($usedFallback) {
        $winVersions = @()
        $otherVersions = @()
        foreach ($entry in (Get-Content -LiteralPath $sumsPath)) {
            if ($entry -cmatch '^[0-9a-fA-F]{64}\s+\*?mobe-([0-9][A-Za-z0-9.!+_]*)-(?:py3-none|cp312-abi3)-([A-Za-z0-9_.]+)\.whl\s*$') {
                if ($Matches[2] -ceq 'win_amd64') {
                    $winVersions += $Matches[1]
                } else {
                    $otherVersions += $Matches[1]
                }
            }
        }
        if ($winVersions.Count -gt 0 -and $otherVersions.Count -gt 0) {
            foreach ($otherVersion in $otherVersions) {
                if ($otherVersion -cne $winVersions[0]) {
                    throw "Complete wheel list SHA256SUMS.v2 is missing for track $track (nothing installed); please try again later."
                }
            }
        }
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
    Write-Output "Installing verified $wheel from track $track with uv tool install --force"
    if ($wheel -cmatch '-cp312-abi3-') {
        & uv tool install --force --python 3.12 $wheelPath
    } else {
        & uv tool install --force $wheelPath
    }
    if ($LASTEXITCODE -ne 0) { throw 'uv tool install failed' }
    $version = $wheel -replace '^mobe-', '' -replace '-(?:py3-none|cp312-abi3)-.*$', ''
    $installedList = (& uv tool list) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read installed version with uv tool list' }
    $installed = ''
    if ($installedList -match '(?m)^mobe v(\S+)\s*$') { $installed = $Matches[1] }
    if ($installed -cne $version) {
        throw "Installed version mismatch: selected $version, installed $installed"
    }
    $toolDirOutput = @(& uv tool dir)
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read uv tool dir' }
    if ($toolDirOutput.Count -ne 1) { throw 'uv tool dir must return exactly one absolute path' }
    $toolDir = [string]$toolDirOutput[0]
    if ([string]::IsNullOrEmpty($toolDir) -or $toolDir -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)') {
        throw 'uv tool dir must return exactly one absolute path'
    }
    $toolPython = Join-Path $toolDir 'mobe/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $toolPython -PathType Leaf)) {
        throw "Missing tool interpreter: $toolPython"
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
    Write-Output 'If mobe is not on PATH, use uv tool update-shell, then open a new terminal.'
    Write-Output 'Next: run "mobe init", then "mobe login".'
} catch {
    Write-Error "mobe install: $($_.Exception.Message)" -ErrorAction Continue
    exit 1
} finally {
    $env:UV_UNMANAGED_INSTALL = $oldUnmanagedInstall
    if ($receiptTemp -and (Test-Path -LiteralPath $receiptTemp)) {
        Remove-Item -LiteralPath $receiptTemp -Force
    }
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
