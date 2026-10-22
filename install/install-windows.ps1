# Fusion-Essentials (P3D) installer for Windows. Run install-windows.bat (double-click).
#
# Downloads the latest release from GitHub and installs it into Fusion's add-ins folder as
# Fusion-Essentials-P3D. Running it again updates an existing install (the old copy is kept as
# Fusion-Essentials-P3D.previous). Your settings live elsewhere and are never touched.
# After this, the add-in keeps itself up to date (Settings > Updates).

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = 'P3D-Creations/Fusion-Essentials'
$Name = 'Fusion-Essentials-P3D'
$AssetUrl = "https://github.com/$Repo/releases/latest/download/$Name.zip"
$BranchUrl = "https://github.com/$Repo/archive/refs/heads/main.zip"
$AddIns = Join-Path $env:APPDATA 'Autodesk\Autodesk Fusion 360\API\AddIns'
$Dest = Join-Path $AddIns $Name

function Finish($Message, $Code = 0) {
    Write-Host ''
    Write-Host $Message
    exit $Code
}

Write-Host 'Fusion-Essentials (P3D) installer'

if (Test-Path $Dest) {
    $item = Get-Item $Dest -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or (Test-Path (Join-Path $Dest '.git'))) {
        Finish "$Dest is a developer setup (a link or git checkout). Update it with git instead - nothing was changed." 1
    }
}

$Work = Join-Path ([IO.Path]::GetTempPath()) ("fe-install-" + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $Work | Out-Null
try {
    $Zip = Join-Path $Work 'addin.zip'
    Write-Host 'Downloading the latest release...'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $AssetUrl -OutFile $Zip
    } catch {
        Write-Host 'No published release was found.'
        $answer = Read-Host 'Install the current development version (main branch) instead? [y/N]'
        if ($answer -notmatch '^[yY]') { Finish 'Nothing was installed.' 0 }
        Invoke-WebRequest -UseBasicParsing -Uri $BranchUrl -OutFile $Zip
    }

    $Unpacked = Join-Path $Work 'unpacked'
    Expand-Archive -Path $Zip -DestinationPath $Unpacked -Force

    # The add-in root is the folder holding commands\ beside a .manifest.
    $Root = Get-ChildItem -Path $Unpacked -Recurse -Depth 2 -Filter '*.manifest' |
        Where-Object { Test-Path (Join-Path $_.DirectoryName 'commands') } |
        Select-Object -First 1 | ForEach-Object { $_.DirectoryName }
    if (-not $Root) { Finish 'The download does not contain the add-in.' 1 }

    # Fusion requires the entry .py and .manifest to be named after the add-in's folder.
    $Old = (Get-ChildItem -Path $Root -Filter '*.manifest' | Select-Object -First 1).BaseName
    if ($Old -ne $Name) {
        Rename-Item (Join-Path $Root "$Old.manifest") "$Name.manifest"
        if (Test-Path (Join-Path $Root "$Old.py")) { Rename-Item (Join-Path $Root "$Old.py") "$Name.py" }
    }

    New-Item -ItemType Directory -Path $AddIns -Force | Out-Null
    if (Test-Path $Dest) {
        $Previous = "$Dest.previous"
        if (Test-Path $Previous) { Remove-Item -Recurse -Force $Previous }
        Move-Item $Dest $Previous
        Write-Host "Kept the previous version at: $Previous"
    }
    Move-Item $Root $Dest
    Get-ChildItem -Path $Dest -Recurse -File | Unblock-File

    # The manifest's description object has an empty-string key, which Windows PowerShell 5.1's
    # ConvertFrom-Json refuses, so the version is read with a pattern.
    $Manifest = Get-Content (Join-Path $Dest "$Name.manifest") -Raw
    $Version = [regex]::Match($Manifest, '"version"\s*:\s*"([^"]*)"').Groups[1].Value
    if (-not $Version) { $Version = '(version not read)' }
    Finish @"
Installed Fusion-Essentials $Version to:
  $Dest

Next: start (or restart) Fusion. The add-in runs automatically; if it does not, open
Utilities > Add-Ins > Scripts and Add-Ins, select Fusion-Essentials-P3D, and click Run.
If you also run a development copy of Fusion-Essentials, stop one of them - both cannot run at once.
"@
} finally {
    Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
}
