param(
    [Parameter(Mandatory=$true)][ValidateSet('download','extract')][string]$Operation,
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Destination
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($Operation -eq 'download') {
    if ($Source -ne 'https://github.com/astral-sh/uv/releases/download/0.13.12/uv-x86_64-pc-windows-msvc.zip') { throw 'Unexpected runtime URL' }
    Invoke-WebRequest -UseBasicParsing -Uri $Source -OutFile $Destination
} else {
    Expand-Archive -LiteralPath $Source -DestinationPath $Destination
}
