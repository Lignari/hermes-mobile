<#
.SYNOPSIS
    Starts Hermes Mobile Bridge in standalone mode (zero-patch Stock Hermes) or manages per-user Windows autostart.
.DESCRIPTION
    Launches bridge/.venv/Scripts/python.exe tools/desktop_port_server.py --app-config desktop/desktop-app.json.
    Never modifies or restarts Hermes.exe and requires no administrator privileges.
#>
[CmdletBinding()]
param(
    [string]$AppConfig = '',
    [switch]$Background,
    [switch]$RegisterAutostart,
    [switch]$RemoveAutostart,
    [switch]$KeepAlive
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PyExe = Join-Path $ProjectRoot 'bridge\.venv\Scripts\python.exe'
$PyWExe = Join-Path $ProjectRoot 'bridge\.venv\Scripts\pythonw.exe'
$ServerScript = Join-Path $ProjectRoot 'tools\desktop_port_server.py'
if (-not $AppConfig) {
    $AppConfig = Join-Path $ProjectRoot 'desktop\desktop-app.json'
}
if ($AppConfig.StartsWith('\\') -or $AppConfig.StartsWith('//') -or $AppConfig -match '[\x00-\x1f\x7f"`]' -or $AppConfig.EndsWith('\')) {
    throw 'Nieprawidlowa sciezka konfiguracji (niedozwolona sciezka UNC, znaki sterujace, cudzyslow lub koncowy ukosnik).'
}
# R15-48: canonicalize relative -AppConfig against caller PowerShell PWD without resolving symlinks/reparse points.
$AppConfig = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AppConfig)
if ($AppConfig.StartsWith('\\') -or $AppConfig.StartsWith('//') -or $AppConfig -match '[\x00-\x1f\x7f"`]' -or $AppConfig.EndsWith('\')) {
    throw 'Nieprawidlowa rozwiazana sciezka konfiguracji (UNC lub niedozwolone znaki).'
}

function Test-SafeRegularFile([string]$Path) {
    if (-not $Path -or $Path.StartsWith('\\') -or $Path.StartsWith('//')) { return $false }
    if (-not [IO.Path]::IsPathRooted($Path)) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $cur = $Path
    while ($cur) {
        try {
            $item = Get-Item -LiteralPath $cur -Force -ErrorAction Stop
        } catch {
            return $false
        }
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $parent = Split-Path -Parent $cur
        if (-not $parent -or $parent -eq $cur) { break }
        $cur = $parent
    }
    return $true
}

$StartupDir = [Environment]::GetFolderPath('Startup')
$ShortcutPath = Join-Path $StartupDir 'HermesMobileBridge.lnk'

if ($RemoveAutostart) {
    if (Test-Path -LiteralPath $ShortcutPath -PathType Leaf) {
        Remove-Item -LiteralPath $ShortcutPath -Force
        Write-Host "Usunieto skrot autostartu: $ShortcutPath"
    } else {
        Write-Host 'Skrot autostartu nie istnial.'
    }
    exit 0
}

if (-not (Test-SafeRegularFile $PyExe)) {
    throw "Brak lub niebezpieczne srodowisko bridge/.venv ($PyExe). Najpierw uruchom kreator lub setup.ps1."
}
if (-not (Test-SafeRegularFile $ServerScript)) {
    throw "Brak lub niebezpieczny skrypt serwera ($ServerScript)."
}
if (-not (Test-SafeRegularFile $AppConfig)) {
    throw "Brak lub niebezpieczna konfiguracja $AppConfig. Najpierw uruchom kreator lub setup.ps1 init --apply."
}

Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue

$FollowFlag = if ($KeepAlive) { ' --keep-alive' } else { ' --follow-hermes' }

if ($RegisterAutostart) {
    $Launcher = if (Test-SafeRegularFile $PyWExe) { $PyWExe } else { $PyExe }
    $Shell = New-Object -ComObject WScript.Shell
    $Shortcut = $Shell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $Launcher
    $Shortcut.Arguments = "-I -B `"$ServerScript`" --app-config `"$AppConfig`"$FollowFlag"
    $Shortcut.WorkingDirectory = $ProjectRoot
    $Shortcut.Description = 'Hermes Mobile Bridge (Stock Hermes zero-patch · autonomous follow)'
    $Shortcut.Save()
    Write-Host "Zarejestrowano autostart Bridge dla biezacego uzytkownika: $ShortcutPath"
    exit 0
}

if ($Background) {
    $Launcher = if (Test-SafeRegularFile $PyWExe) { $PyWExe } else { $PyExe }
    $QuotedArgs = "-I -B `"$ServerScript`" --app-config `"$AppConfig`"$FollowFlag"
    $Proc = Start-Process -FilePath $Launcher -ArgumentList $QuotedArgs -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru
    Start-Sleep -Milliseconds 1200
    if ($Proc.HasExited -and $Proc.ExitCode -ne 0) {
        Write-Error "Hermes Mobile Bridge zakończył się natychmiast z kodem $($Proc.ExitCode). Sprawdź konfigurację (.\setup.ps1 repair)."
        exit $Proc.ExitCode
    }
    Write-Host 'Uruchomiono Hermes Mobile Bridge w tle.'
    exit 0
}

if ($KeepAlive) {
    & $PyExe -I -B $ServerScript --app-config $AppConfig --keep-alive
} else {
    & $PyExe -I -B $ServerScript --app-config $AppConfig --follow-hermes
}
exit $LASTEXITCODE
