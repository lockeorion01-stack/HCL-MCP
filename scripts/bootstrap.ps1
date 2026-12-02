param([switch]$SkipPythonInstall)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$toolsRoot = Join-Path $projectRoot '.tools'
$uvBinary = Join-Path $toolsRoot 'uv\uv.exe'
$uvVersion = '0.13.12'
$uvArchiveHash = '12c4aa5774d2924cbc8b9b7a6b351951f9dfc5d7f11995742ed558434114bd1d'
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required by this bootstrap.' }
if (-not (Test-Path -LiteralPath $uvBinary)) {
    New-Item -ItemType Directory -Path $toolsRoot -Force | Out-Null
    $uvArchive = Join-Path $toolsRoot 'uv.zip'
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $uvArchive
    $actualHash = (Get-FileHash -LiteralPath $uvArchive -Algorithm SHA256).Hash
    if ($actualHash -ne $uvArchiveHash) { throw 'uv archive SHA-256 mismatch.' }
    Expand-Archive -LiteralPath $uvArchive -DestinationPath (Join-Path $toolsRoot 'uv') -Force
}
$env:UV_PYTHON_INSTALL_DIR = Join-Path $toolsRoot 'python'
$env:UV_LINK_MODE = 'copy'
Push-Location $projectRoot
try {
    if (-not $SkipPythonInstall) {
        & $uvBinary python install 3.12 --no-bin
        if ($LASTEXITCODE -ne 0) { throw 'Python runtime installation failed.' }
    }
    & $uvBinary sync --locked --all-extras --python 3.12
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    Write-Output 'Ready. Run: .\.venv\Scripts\python.exe -m hcl_mcp --help'
} finally {
    Pop-Location
}
