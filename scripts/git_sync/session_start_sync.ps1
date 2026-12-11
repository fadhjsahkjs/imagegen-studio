[CmdletBinding()]
param(
    [switch]$ClaudeHook,
    [string]$RepoDir = ""
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$studioRepo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$targetRepo = $studioRepo
if ($RepoDir) {
    $targetRepo = (Resolve-Path -LiteralPath $RepoDir).Path
}
$studioPython = Join-Path $studioRepo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $studioPython -PathType Leaf)) {
    $studioPython = (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1).Source
}
if (-not $studioPython) {
    if ($ClaudeHook) {
        '{"systemMessage":"Git git_error: Python 3.11+ is required to run the sync hook."}'
    } else {
        '{"status":"git_error","message":"Python 3.11+ is required to run the sync hook."}'
    }
    exit 0
}

$studioSyncScript = Join-Path $studioRepo 'src\imagegen_studio\git_sync.py'
$studioArgs = @('-X', 'utf8', $studioSyncScript, $targetRepo,
    '--fetch-timeout', '4', '--total-timeout', '8')
if ($ClaudeHook) {
    $studioArgs += '--claude-hook'
}
# Claude runs the hook asynchronously. Python bounds the fetch and sync checks.
& $studioPython @studioArgs
exit $LASTEXITCODE
