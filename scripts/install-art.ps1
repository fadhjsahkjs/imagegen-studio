#Requires -Version 5.1
<#
  Bootstrap an existing Windows art installation. Verify the supplied wheel
  hash before invoking pip. The token stays in this process, never in a URL.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$Version,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$Sha256,
    [string]$Python
)
$ErrorActionPreference = 'Stop'
if (-not $env:STUDIO_URL -or -not $env:STUDIO_AGENT_TOKEN) {
    throw 'Set STUDIO_URL and STUDIO_AGENT_TOKEN in this session first.'
}
$origin = [Uri]$env:STUDIO_URL
if ($origin.Scheme -notin @('http','https') -or $origin.UserInfo -or $origin.Query -or $origin.Fragment) {
    throw 'Invalid STUDIO_URL.'
}
$launcher = (Get-Command art.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
if (-not $Python) {
    $scripts = Split-Path -Parent $launcher
    $Python = @((Join-Path $scripts 'python.exe'), (Join-Path (Split-Path -Parent $scripts) 'python.exe')) |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (-not $Python) { $Python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source }
}
$check = @'
import importlib.metadata as md, pathlib, sys
exe = pathlib.Path(sys.argv[1]).resolve()
dist = md.distribution('imagegen-studio')
if not any(p.name.lower() == 'art.exe' and p.locate().resolve() == exe for p in dist.files or []):
    sys.exit('The selected Python does not own this art.exe. Specify -Python with its actual interpreter.')
'@
& $Python -c $check $launcher
if ($LASTEXITCODE -ne 0) { throw 'Could not verify the Python environment.' }
$current = (& $launcher --version --json | ConvertFrom-Json).data.version
if (-not $current) { throw 'Could not check the current version.' }
if ([version]$current -lt [version]$Version) {
    $name = "imagegen_studio-$Version-py3-none-any.whl"
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('art-' + [Guid]::NewGuid().ToString('N'))
    $null = New-Item -ItemType Directory -Path $temp
    $wheel = Join-Path $temp $name
    try {
        $url = $env:STUDIO_URL.TrimEnd('/') + '/api/v1/art/' + $name
        Invoke-WebRequest -UseBasicParsing -Uri $url -MaximumRedirection 0 -TimeoutSec 60 -OutFile $wheel -Headers @{
            Authorization = 'Bearer ' + $env:STUDIO_AGENT_TOKEN
        }
        $algorithm = [Security.Cryptography.SHA256]::Create()
        $stream = [IO.File]::OpenRead($wheel)
        try {
            $actualHash = [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
            $algorithm.Dispose()
        }
        if ($actualHash -ne $Sha256) {
            throw 'SHA-256 mismatch. Nothing installed.'
        }
        & $Python -m pip --disable-pip-version-check --no-input install --no-index --no-deps --upgrade $wheel
        if ($LASTEXITCODE -ne 0) { throw 'Wheel installation failed.' }
    } finally {
        if (Test-Path -LiteralPath $wheel) { Remove-Item -LiteralPath $wheel -Force }
        if (Test-Path -LiteralPath $temp) { [IO.Directory]::Delete($temp) }
    }
}
$actual = (& $launcher --version --json | ConvertFrom-Json).data.version
if (-not $actual -or [version]$actual -lt [version]$Version) { throw 'Version verification failed.' }
Write-Output "art $actual"
& $launcher update --check --json
if ($LASTEXITCODE -ne 0) { throw 'Could not verify the NAS release.' }
