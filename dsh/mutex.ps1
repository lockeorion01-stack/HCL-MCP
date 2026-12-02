param([Parameter(Mandatory=$true)][string]$Name)
$ErrorActionPreference = 'Stop'
if ($Name -notmatch '^Local\\HclMcp-[a-f0-9]{32}$') { throw 'Invalid mutex name' }
$mutex = New-Object System.Threading.Mutex($false, $Name)
$acquired = $false
try {
    try { $acquired = $mutex.WaitOne(900000) }
    catch [System.Threading.AbandonedMutexException] { $acquired = $true }
    if (-not $acquired) { throw 'Runtime lock timed out' }
    [Console]::Out.WriteLine('LOCKED')
    [Console]::Out.Flush()
    # Parent death closes this pipe; the OS also releases a killed mutex owner.
    $null = [Console]::In.ReadLine()
} finally {
    if ($acquired) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
