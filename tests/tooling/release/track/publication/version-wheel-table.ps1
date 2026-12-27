$ErrorActionPreference = 'Stop'
$path = Join-Path $PSScriptRoot '../../../../../scripts/verify/test-wheel-on-windows.ps1'
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $path).Path, [ref]$null, [ref]$errors)
if ($errors.Count) { throw ($errors -join "`n") }
$function = $tree.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-VersionWheelTable' }, $true)
if (-not $function) { throw 'Missing version wheel validator' }
. ([scriptblock]::Create($function.Extent.Text))
$platforms = @('macosx_13_0_arm64', 'macosx_13_0_x86_64', 'manylinux_2_17_x86_64.manylinux2014_x86_64', 'manylinux_2_17_aarch64.manylinux2014_aarch64', 'win_amd64')
$rows = @($platforms | ForEach-Object { ('a' * 64) + "  mobe-0.5.7-cp312-abi3-$_.whl" })
if (-not (Test-VersionWheelTable 'v0.5.7' $rows)) { throw 'Rejected a complete table' }
if (Test-VersionWheelTable 'v0.5.7' @($rows[4])) { throw 'Accepted a single Windows wheel' }
foreach ($bad in @($rows[0], $rows[4].Replace('0.5.7', '0.5.6'), $rows[4].Replace('cp312-abi3', 'py3-none'), (('a' * 64) + '  client.dmg'), 'bad  mobe-0.5.7-cp312-abi3-win_amd64.whl')) {
  if (Test-VersionWheelTable 'v0.5.7' ($rows[0..3] + $bad)) { throw "Invalid row accepted: $bad" }
}
Write-Output 'Passed complete table and six rejected table cases'
