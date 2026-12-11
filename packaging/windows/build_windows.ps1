param(
    [ValidateSet('app', 'package', 'verify')]
    [string]$Stage = 'package',
    [string]$Version = '',
    [string]$StageDir = '',
    [string]$OutDir = '',
    [string]$WheelPath = '',
    [string]$CacheDir = '',
    [switch]$RequireSignature,
    [switch]$SkipPreflight,
    [switch]$NoInstallInno
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $Version) {
    $Version = (& python (Join-Path $RepoRoot 'packaging\build_bundle.py') --print-version).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $Version) {
        throw "Could not determine version from packaging\build_bundle.py --print-version"
    }
}
function Resolve-AbsPath {
    param([string]$Value)
    if ([System.IO.Path]::IsPathRooted($Value)) {
        return [System.IO.Path]::GetFullPath($Value)
    }
    return [System.IO.Path]::GetFullPath((Join-Path (Get-Location).ProviderPath $Value))
}

if (-not $OutDir) { $OutDir = Join-Path $RepoRoot 'dist\native' }
$OutDir = Resolve-AbsPath $OutDir
if (-not $StageDir) { $StageDir = Join-Path $OutDir 'win-stage' }
$StageDir = Resolve-AbsPath $StageDir

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

function Invoke-CompileLaunchers {
    param([string]$BinOutDir)
    New-Item -ItemType Directory -Force -Path $BinOutDir | Out-Null
    $src = Join-Path $RepoRoot 'packaging\launchers\win_launcher.c'
    $cliOut = Join-Path $BinOutDir 'jacked.exe'
    $guiOut = Join-Path $BinOutDir 'jackedw.exe'

    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    $vcvars = $null
    if (Test-Path $vswhere) {
        $vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
        if ($vsPath) {
            $candidate = Join-Path $vsPath 'VC\Auxiliary\Build\vcvars64.bat'
            if (Test-Path $candidate) { $vcvars = $candidate }
        }
    }

    if ($vcvars) {
        $cliObj = Join-Path $env:TEMP 'win_launcher_cli.obj'
        $guiObj = Join-Path $env:TEMP 'win_launcher_gui.obj'
        $cmdLine = "call `"$vcvars`" >nul && cl.exe /nologo /O2 /W4 /WX /Fo:`"$cliObj`" /Fe:`"$cliOut`" `"$src`" shell32.lib && cl.exe /nologo /O2 /W4 /WX /DJACKED_GUI /Fo:`"$guiObj`" /Fe:`"$guiOut`" `"$src`" /link /SUBSYSTEM:WINDOWS shell32.lib"
        $p = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList "/c", $cmdLine -Wait -PassThru -NoNewWindow
        Remove-Item -Force -ErrorAction SilentlyContinue $cliObj, $guiObj
        if ($p.ExitCode -ne 0) { throw "MSVC cl.exe compilation failed (exit $($p.ExitCode))" }
    } elseif (Get-Command clang -ErrorAction SilentlyContinue) {
        & clang -O2 -Wall -Wextra -Werror -municode -o $cliOut $src -lshell32
        if ($LASTEXITCODE -ne 0) { throw "clang CLI compile failed" }
        & clang -O2 -Wall -Wextra -Werror -municode -DJACKED_GUI "-Wl,/SUBSYSTEM:WINDOWS" -o $guiOut $src -lshell32
        if ($LASTEXITCODE -ne 0) { throw "clang GUI compile failed" }
    } elseif (Get-Command gcc -ErrorAction SilentlyContinue) {
        & gcc -O2 -Wall -Wextra -Werror -municode -o $cliOut $src -lshell32
        if ($LASTEXITCODE -ne 0) { throw "gcc CLI compile failed" }
        & gcc -O2 -Wall -Wextra -Werror -municode -DJACKED_GUI -mwindows -o $guiOut $src -lshell32
        if ($LASTEXITCODE -ne 0) { throw "gcc GUI compile failed" }
    } else {
        throw "No C compiler (MSVC vcvars64, clang, or gcc) found for Windows launchers."
    }
}

if ($Stage -eq 'app' -or ($Stage -eq 'package' -and -not (Test-Path (Join-Path $StageDir "versions\$Version\jacked-bundle.json")))) {
    if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
    $verDir = Join-Path $StageDir "versions\$Version"
    $binDir = Join-Path $StageDir 'bin'
    $verBinDir = Join-Path $verDir 'bin'

    $buildArgs = @((Join-Path $RepoRoot 'packaging\build_bundle.py'),
                   '--platform', 'windows-x64', '--out', $verDir, '--version', $Version)
    if ($WheelPath) { $buildArgs += @('--wheel', $WheelPath) }
    if ($CacheDir) { $buildArgs += @('--cache-dir', $CacheDir) }
    if ($RequireSignature) { $buildArgs += '--require-signature' }
    if ($SkipPreflight) { $buildArgs += '--skip-preflight' }
    & python @buildArgs
    if ($LASTEXITCODE -ne 0) { throw "build_bundle.py failed (exit $LASTEXITCODE)" }

    Invoke-CompileLaunchers -BinOutDir $binDir
    New-Item -ItemType Directory -Force -Path $verBinDir | Out-Null
    Copy-Item (Join-Path $binDir 'jacked.exe') $verBinDir -Force
    Copy-Item (Join-Path $binDir 'jackedw.exe') $verBinDir -Force

    & (Join-Path $verDir 'runtime\python.exe') (Join-Path $RepoRoot 'packaging\icons.py') --ico (Join-Path $StageDir 'Jacked.ico')
    if ($LASTEXITCODE -ne 0) { throw "icons.py failed" }

    Set-Content -Path (Join-Path $StageDir 'current.txt') -Value $Version -NoNewline -Encoding Ascii
    if ($Stage -eq 'app') {
        Write-Host "Staged Windows app in $StageDir"
        exit 0
    }
}

if ($Stage -eq 'package') {
    $verDir = Join-Path $StageDir "versions\$Version"
    $zipPath = Join-Path $OutDir 'Jacked-windows-x64.zip'
    if (Test-Path $zipPath) { Remove-Item -Force $zipPath }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($verDir, $zipPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)

    $innoScript = Join-Path $PSScriptRoot 'install_inno.ps1'
    $iscc = if ($NoInstallInno) { & $innoScript -NoInstall } else { & $innoScript }
    $iscc = ($iscc | Select-Object -Last 1).Trim()
    & $iscc "/DAppVersion=$Version" "/DSourceDir=$StageDir" "/DOutputDir=$OutDir" (Join-Path $PSScriptRoot 'installer.iss')
    if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed (exit $LASTEXITCODE)" }
    Write-Host "Packaged Windows assets in $OutDir"
}

if ($Stage -eq 'verify') {
    $setupExe = Join-Path $OutDir 'Jacked-Setup.exe'
    $zipFile = Join-Path $OutDir 'Jacked-windows-x64.zip'
    if (-not (Test-Path $setupExe) -or -not (Test-Path $zipFile)) {
        throw "Missing packaged Windows outputs in $OutDir"
    }
    Write-Host "Verified Windows outputs exist: $setupExe, $zipFile"
}
