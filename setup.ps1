<#
.SYNOPSIS
    One-command Windows launcher for Hermes Mobile PC installation, diagnostics, and pairing.
.EXAMPLE
    .\setup.ps1 doctor
    .\setup.ps1 init --interactive --generate-tls --apply
    .\setup.ps1 pair
#>
[CmdletBinding()]
param(
    [ValidateSet('doctor', 'init', 'setup', 'pair', 'pair-ui', 'apk-qr', 'wizard', 'repair', 'upgrade', 'status', 'rollback', 'uninstall')]
    [string]$Mode = 'doctor',
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SetupScript = Join-Path $RepoRoot 'tools\hermes_mobile_setup.py'

function Test-SafeRegularFile([string]$Path, [string]$StopRoot = '') {
    if (-not $Path -or $Path.StartsWith('\\') -or $Path.StartsWith('//')) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $cur = $Path
    $stopNorm = if ($StopRoot) { [IO.Path]::GetFullPath($StopRoot).TrimEnd('\') } else { '' }
    while ($cur) {
        try {
            $item = Get-Item -LiteralPath $cur -Force -ErrorAction Stop
        } catch {
            return $false
        }
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $full = [IO.Path]::GetFullPath($cur).TrimEnd('\')
        if ($stopNorm -and ($full -ieq $stopNorm)) { break }
        $parent = Split-Path -Parent $cur
        if (-not $parent -or $parent -eq $cur) { break }
        $cur = $parent
    }
    return $true
}

if (-not (Test-SafeRegularFile $SetupScript $RepoRoot)) {
    throw "Unsafe or missing setup script: $SetupScript"
}

Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue

# Prefer isolated system Python 3.13 (-I -B) for stdlib setup/diagnostics so read-only commands
# never boot project bridge/.venv unless no system Python 3.13 is available.
$Python = $null
$PyFlags = @('-I', '-B')
$cwdFull = [IO.Path]::GetFullPath((Get-Location).Path).TrimEnd('\')
$candidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
    (Join-Path $env:ProgramFiles 'Python313\python.exe')
)
foreach ($cand in $candidates) {
    if (Test-SafeRegularFile $cand) { $Python = $cand; break }
}
if (-not $Python) {
    $cmd = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object {
            $_.Source -and
            ($_.Source -notlike '*\WindowsApps\*') -and
            ([IO.Path]::GetFullPath((Split-Path -Parent $_.Source)).TrimEnd('\') -ine $cwdFull) -and
            (Test-SafeRegularFile $_.Source)
        } |
        Select-Object -First 1
    if ($cmd) { $Python = $cmd.Source }
}
if (-not $Python) {
    $VenvPython = Join-Path $RepoRoot 'bridge\.venv\Scripts\python.exe'
    if (Test-SafeRegularFile $VenvPython $RepoRoot) {
        $Python = $VenvPython
    }
}
if (-not $Python) {
    Write-Error 'Python 3.13 not found. Install Python 3.13 (python.org) or create bridge\.venv first.'
    exit 1
}

if ($Mode -eq 'wizard' -or $Mode -eq 'pair-ui') {
    $WizardScript = Join-Path $RepoRoot 'tools\hermes_mobile_wizard.py'
    if (-not (Test-SafeRegularFile $WizardScript $RepoRoot)) {
        throw "Unsafe or missing wizard script: $WizardScript"
    }
    $WizArgs = if ($Mode -eq 'pair-ui') { @('--pair') } else { @() }
    & $Python @PyFlags $WizardScript @WizArgs @Rest
    exit $LASTEXITCODE
}

& $Python @PyFlags $SetupScript $Mode @Rest
exit $LASTEXITCODE
