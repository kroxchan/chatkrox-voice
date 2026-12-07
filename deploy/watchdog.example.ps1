# Read-only local health monitor. No repair/start/kill, no tunnel configuration.
# Invoke from a chosen scheduler only after the administrator reviews the ports.
param([int[]]$Ports = @(18787), [string]$LogPath = '')
$ErrorActionPreference = 'Stop'
$notes = @()
foreach ($port in $Ports) {
    if ($port -lt 1 -or $port -gt 65535) { throw 'Invalid port.' }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect('127.0.0.1', $port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(500)) { throw 'Timeout' }
        $client.EndConnect($pending)
    } catch {
        $notes += "local-port:$port unavailable"
    } finally {
        $client.Dispose()
    }
}
if ($notes.Count) {
    $line = "$(Get-Date -Format s) check: $($notes -join ', ')"
    Write-Output $line
    if ($LogPath) { Add-Content -LiteralPath $LogPath -Value $line }
    exit 1
}
Write-Output 'Selected local ports accept TCP; this is not audio/provider verification.'
