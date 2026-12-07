param([switch]$DownloadTools, [ValidateSet('livekit','ws','both')][string]$Mode = 'livekit')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Run uv sync --python 3.12 in backend first.' }
if ($DownloadTools) {
    if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') { throw 'This download helper supports Windows x64 only.' }
    $tools = Join-Path $root 'tools'
    New-Item -ItemType Directory -Path $tools -Force | Out-Null
    $items = @(
        @{ Repo = 'livekit/livekit'; Tag = 'v1.13.11'; Zip = 'livekit_1.13.11_windows_amd64.zip'; Checksums = 'checksums.txt'; Exe = 'livekit-server.exe' },
        @{ Repo = 'caddyserver/caddy'; Tag = 'v2.11.9'; Zip = 'caddy_2.11.9_windows_amd64.zip'; Checksums = 'caddy_2.11.9_checksums.txt'; Exe = 'caddy.exe' }
    )
    foreach ($item in $items) {
        if ($Mode -eq 'ws' -and $item.Exe -eq 'livekit-server.exe') { continue }
        $destination = Join-Path $tools $item.Exe
        if (Test-Path $destination) { continue }
        $temporary = Join-Path ([System.IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
        New-Item -ItemType Directory -Path $temporary | Out-Null
        try {
            $base = 'https://github.com/' + $item.Repo + '/releases/download/' + $item.Tag + '/'
            $archive = Join-Path $temporary $item.Zip
            $checksums = Join-Path $temporary $item.Checksums
            Invoke-WebRequest -Uri ($base + $item.Zip) -OutFile $archive -UseBasicParsing
            Invoke-WebRequest -Uri ($base + $item.Checksums) -OutFile $checksums -UseBasicParsing
            $escaped = [regex]::Escape($item.Zip)
            $line = Get-Content $checksums | Where-Object { $_ -match ('^[a-fA-F0-9]{64}\s+\*?' + $escaped + '$') } | Select-Object -First 1
            if (-not $line) { throw 'Official checksum entry not found.' }
            $expected = ($line -split '\s+')[0]
            if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne $expected) { throw 'Download SHA256 does not match official release.' }
            Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $temporary 'unpacked')
            $binary = Get-ChildItem (Join-Path $temporary 'unpacked') -Recurse -Filter $item.Exe | Select-Object -First 1
            if (-not $binary) { throw 'Expected executable missing from archive.' }
            Copy-Item $binary.FullName $destination
        } finally {
            Remove-Item -LiteralPath $temporary -Recurse -Force
        }
    }
}
& $python (Join-Path $root 'src\download_model.py')
if ($LASTEXITCODE -ne 0) { throw 'Whisper model download failed.' }
$config = Join-Path $root 'windows.private.json'
if (-not (Test-Path $config)) {
    & $python (Join-Path $root 'src\windows_server.py') --init --mode $Mode
    if ($LASTEXITCODE -ne 0) { throw 'Config initialization failed.' }
}
