# Run without arguments to open the live progress window from any PowerShell prompt.
[CmdletBinding()]
param([switch]$Display)

$ErrorActionPreference = 'Stop'
$title = 'OpenCivil V4 - Live Progress'

if (-not $Display) {
    # Bring an existing monitor forward when possible.
    try {
        if ((New-Object -ComObject WScript.Shell).AppActivate($title)) { return }
    } catch { Write-Verbose 'Could not activate an existing window; opening a new one.' }

    $shell = Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe'
    Start-Process -FilePath $shell -WindowStyle Normal -WorkingDirectory (Split-Path -Parent $PSScriptRoot) -ArgumentList @(
        '-NoLogo', '-NoProfile', '-File', ('"{0}"' -f $PSCommandPath), '-Display'
    )
    return
}

$Host.UI.RawUI.WindowTitle = $title
$launcher = Join-Path $PSScriptRoot 'peer_v3.ps1'
Write-Host "$title | Reading campaign status..." -ForegroundColor Cyan

while ($true) {
    try {
        $state = (& $launcher v4 status | Out-String) | ConvertFrom-Json
        Clear-Host
        Write-Host $title -ForegroundColor Cyan
        Write-Host ('{0}  |  updated {1} local' -f $state.generation, (Get-Date -Format 'HH:mm:ss'))
        Write-Host ''
        if ($state.controller_alive) {
            Write-Host "Controller: running (PID $($state.controller.pid))" -ForegroundColor Green
            foreach ($row in $state.active_specimens.PSObject.Properties) {
                Write-Host ('Specimen #{0}  |  attempt {1}  |  phase: {2}' -f $row.Name, $row.Value.attempt, $row.Value.phase)
            }
        } else {
            Write-Host "Controller: no live process  |  last saved status: $($state.status)" -ForegroundColor Yellow
        }
        $counts = foreach ($row in $state.counts.PSObject.Properties) {
            if ($row.Name -eq 'running' -and -not $state.controller_alive) { "$($row.Value) last marked running" }
            else { "$($row.Value) $($row.Name)" }
        }
        Write-Host ($counts -join '  |  ')
        Write-Host "Trial files: $($state.trial_files)  |  Result files: $($state.result_files)"
    } catch {
        Write-Host "Could not read status: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    Write-Host 'Next check in 20 seconds. Closing this window only closes the monitor.' -ForegroundColor Gray
    Start-Sleep -Seconds 20
}
