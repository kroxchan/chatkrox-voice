# Example watchdog: run every few minutes from Task Scheduler.
# Checks the static host, TLS front, frp client, Cloudflare tunnel and voice backend.
$ErrorActionPreference = 'SilentlyContinue'
$deploy = '{{DEPLOY_DIR}}'
$log = Join-Path $deploy 'watchdog.log'

function Test-Port([int]$port) {
    [bool](netstat -ano | Select-String ":$port\s+.*LISTENING")
}

$notes = @()

if (-not (Test-Port 8089)) {
    $notes += 'static:8089 down'
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c','set VOICE_WEB_PORT=8089&& node {{DEPLOY_DIR}}\static-server.mjs > {{DEPLOY_DIR}}\static.log 2> {{DEPLOY_DIR}}\static.err' -WindowStyle Hidden
}

if (-not (Test-Port 8088)) {
    $notes += 'tls-front:8088 down'
    Start-Process -FilePath 'caddy.exe' -ArgumentList 'run','--config','{{DEPLOY_DIR}}\Caddyfile','--adapter','caddyfile' -WorkingDirectory $deploy -WindowStyle Hidden
}

if (-not (Get-Process -Name 'frpc_sakura' -ErrorAction SilentlyContinue)) {
    $notes += 'frpc down'
    Start-Process -FilePath '{{DEPLOY_DIR}}\frp\frpc_sakura.exe' -ArgumentList '-f','{{FRPC_TOKEN}}:{{TUNNEL_ID}}' -WorkingDirectory (Join-Path $deploy 'frp') -WindowStyle Hidden
}

if (-not (Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" | Where-Object { $_.CommandLine -like '*{{TUNNEL_NAME}}*' })) {
    $notes += 'cloudflared down'
    Start-Process -FilePath 'cloudflared.exe' -ArgumentList '--config','{{DEPLOY_DIR}}\config.yml','--no-autoupdate','--protocol','http2','--edge-ip-version','4','tunnel','run','{{TUNNEL_NAME}}' -WindowStyle Hidden
}

if ($notes.Count) {
    "$(Get-Date -Format s) repaired: $($notes -join ', ')" | Add-Content $log
}