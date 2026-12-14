<#
.SYNOPSIS
Copy this PC's private settings, Google sign-in, history and queue into .\data
so they can be uploaded to the cloud server's data volume.
.DESCRIPTION
The WhatsApp linked session is NOT copied (a Windows browser profile does not
move cleanly to Linux); run `pair` once on the server instead. The selected
group is kept. Stop the Windows scheduled tasks first so nothing is mid-write.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$data = Join-Path $root 'data'
New-Item -ItemType Directory -Force (Join-Path $data 'runtime\whatsapp') | Out-Null
foreach ($name in 'credentials.json', 'token.json', 'google_settings.json',
                  'presentation_history.sqlite3', 'song_library_cache.json') {
    $source = Join-Path $root $name
    if (Test-Path $source) { Copy-Item $source $data -Force; "copied $name" }
}
foreach ($name in 'inbox.sqlite3', 'whatsapp\config.json', 'whatsapp\groups.json') {
    $source = Join-Path $root "runtime\$name"
    if (Test-Path $source) { Copy-Item $source (Join-Path $data "runtime\$name") -Force; "copied runtime\$name" }
}
"Done. Upload the data folder to the server (it is git-ignored; never commit it)."
