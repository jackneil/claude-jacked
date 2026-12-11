# Locate or install Inno Setup 6 (ISCC.exe) on Windows.
param([switch]$NoInstall)
$ErrorActionPreference = 'Stop'

function Find-Iscc {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$existing = Find-Iscc
if ($existing) {
    Write-Output $existing
    exit 0
}
if ($NoInstall) {
    throw "ISCC.exe not found on PATH and -NoInstall was specified."
}

Write-Host "Installing Inno Setup 6..."
if (Get-Command choco -ErrorAction SilentlyContinue) {
    choco install innosetup --yes --no-progress | Out-Null
} elseif (Get-Command winget -ErrorAction SilentlyContinue) {
    winget install --id JRSoftware.InnoSetup --silent --accept-package-agreements --accept-source-agreements | Out-Null
} else {
    throw "Neither choco nor winget is available to install Inno Setup 6."
}

$installed = Find-Iscc
if (-not $installed) {
    throw "ISCC.exe not found after Inno Setup installation."
}
Write-Output $installed
