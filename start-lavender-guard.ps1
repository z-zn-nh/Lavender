# Launch the core in the foreground so the desktop client's Job Object owns it.
$ErrorActionPreference = 'Stop'

function Assert-LaunchPathLength([string]$name, [string]$path) {
    if ($path.Length -ge 260) {
        throw "$name is too long for Windows PowerShell 5.1 (maximum 259 characters). Use a shorter path: $path"
    }
}

function Get-LaunchPath([string]$name, [string]$default) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ([string]::IsNullOrEmpty($value)) { $value = $default }
    $value = $value.Replace('/', '\')
    if ($value.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) {
        $value = '\\' + $value.Substring(8)
    } elseif ($value.StartsWith('\\?\', [StringComparison]::Ordinal)) {
        $value = $value.Substring(4)
    }
    if ($value.StartsWith('\\.\', [StringComparison]::Ordinal) -or
        $value -notmatch '^(?:[a-z]:\\|\\\\[^\\]+\\[^\\]+(?:\\|$))' -or
        $value -match '["<>|?*\x00-\x1f]' -or $value.Substring(2).Contains(':')) {
        throw "$name must be a valid absolute Windows path: $value"
    }
    Assert-LaunchPathLength $name $value
    return $value
}

try {
    $repo = Get-LaunchPath 'LAVENDER_REPO_ROOT' $PSScriptRoot
    $venv = Get-LaunchPath 'LAVENDER_VENV' ([IO.Path]::Combine($repo, '.venv'))
    $logs = Get-LaunchPath 'LAVENDER_LOG_DIR' ([IO.Path]::Combine($repo, 'logs'))
    $python = [IO.Path]::Combine($venv, 'Scripts\python.exe')
    $date = (Get-Date).ToString('yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture)
    $logFile = [IO.Path]::Combine($logs, "core-$date.log")
    Assert-LaunchPathLength 'LAVENDER_VENV (python.exe)' $python
    Assert-LaunchPathLength 'LAVENDER_LOG_DIR (daily log)' $logFile
    if (-not (Test-Path -LiteralPath $repo -PathType Container)) {
        throw "Lavender repository directory was not found: $repo. Set LAVENDER_REPO_ROOT."
    }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Lavender's venv Python was not found: $python. Run uv sync or set LAVENDER_VENV."
    }

    Push-Location -LiteralPath $repo
    try {
        [IO.Directory]::CreateDirectory($logs) | Out-Null
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $env:PYTHONUTF8 = '1'
        $env:PYTHONIOENCODING = 'utf-8'
        # In Windows PowerShell, redirected native stderr must not abort the pipeline.
        $global:LASTEXITCODE = 1
        & {
            $ErrorActionPreference = 'Continue'
            & $python -u -m lavender.server 2>&1
        } | ForEach-Object { $_.ToString() } | Out-File -LiteralPath $logFile -Append -Encoding utf8
        $coreExitCode = $LASTEXITCODE
    } finally {
        Pop-Location
    }
} catch {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Error.WriteLine("Lavender launcher: $($_.Exception.Message)")
    exit 1
}
exit $coreExitCode
