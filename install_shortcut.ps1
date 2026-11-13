# Creates Desktop and Start Menu shortcuts for MIRA.
# Run:  powershell -ExecutionPolicy Bypass -File install_shortcut.ps1

$ErrorActionPreference = 'Stop'

$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $base 'MIRA.vbs'

if (-not (Test-Path $target)) {
    Write-Host "[X] MIRA.vbs tapilmadi: $target" -ForegroundColor Red
    exit 1
}

# Use an icon if the project ships one; otherwise fall back to the Python icon
# so the shortcut is at least not blank.
$icon = $null
foreach ($candidate in @('Icon\mira.ico', 'Icon\jarvis.ico', 'mira.ico')) {
    $path = Join-Path $base $candidate
    if (Test-Path $path) { $icon = $path; break }
}
if (-not $icon) {
    $py = (Get-Command py.exe -ErrorAction SilentlyContinue)
    if ($py) { $icon = $py.Source }
}

$shell = New-Object -ComObject WScript.Shell

$locations = @(
    [PSCustomObject]@{ Name = 'Desktop';    Path = [Environment]::GetFolderPath('Desktop') }
    [PSCustomObject]@{ Name = 'Start Menu'; Path = Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs' }
)

foreach ($loc in $locations) {
    if (-not (Test-Path $loc.Path)) { continue }
    $linkPath = Join-Path $loc.Path 'MIRA.lnk'
    $link = $shell.CreateShortcut($linkPath)
    $link.TargetPath = 'wscript.exe'
    $link.Arguments = '"' + $target + '"'
    $link.WorkingDirectory = $base      # so relative config/memory paths resolve
    $link.Description = 'MIRA — Desktop AI Assistant'
    $link.WindowStyle = 7               # minimised: the VBS spawns the real process
    if ($icon) { $link.IconLocation = $icon }
    $link.Save()
    Write-Host "[OK] $($loc.Name): $linkPath" -ForegroundColor Green
}

Write-Host ''
Write-Host 'MIRA artiq masaustundeki qisayoldan aciligbilir.' -ForegroundColor Cyan
