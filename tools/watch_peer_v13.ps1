# Run without arguments to open the separate live V13 PowerShell window.
[CmdletBinding()]
param([switch]$Display)

$ErrorActionPreference = 'Stop'
$title = 'OpenCivil PEER V13 - Live Progress'
$launcher = Join-Path $PSScriptRoot 'peer_v13.ps1'
$repo = Split-Path -Parent $PSScriptRoot

if (-not $Display) {
    try {
        if ((New-Object -ComObject WScript.Shell).AppActivate($title)) { return }
    } catch { Write-Verbose 'Could not activate the existing window.' }
    $shell = Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe'
    $monitor = Start-Process -FilePath $shell -WindowStyle Normal -WorkingDirectory $repo -PassThru -ArgumentList @(
        '-NoLogo', '-NoProfile', '-File', ('"{0}"' -f $PSCommandPath), '-Display'
    )
    [pscustomobject]@{monitor_pid=$monitor.Id; title=$title}
    return
}

$Host.UI.RawUI.WindowTitle = $title
while ($true) {
    try {
        $state = (& $launcher status | Out-String) | ConvertFrom-Json
        Clear-Host
        Write-Host $title -ForegroundColor Cyan
        Write-Host ('{0} local | {1}' -f (Get-Date -Format 'HH:mm:ss'), $state.status)
        if ($state.controller_alive) {
            Write-Host "Controller PID $($state.controller.pid) | Wave $($state.current_wave)" -ForegroundColor Green
        } else {
            Write-Host "Controller inactive | Last wave: $($state.current_wave)" -ForegroundColor Yellow
        }
        foreach ($a in $state.active) {
            $fraction = if ($null -ne $a.progress.last_target) {
                " | targets $($a.progress.last_target.target)/$($a.progress.last_target.of)"
            } else { '' }
            $rung = if ($null -ne $a.progress.rung) { " | rung $($a.progress.rung)" } else { '' }
            Write-Host ("  #{0} attempt {1} | {2}: {3} | {4} | {5}s{6}{7}" -f $a.id, $a.attempt,
                        $a.phase, $a.proposal, $a.worker_state, $a.rung_timeout_seconds, $rung, $fraction)
        }
        foreach ($a in $state.reserved) {
            Write-Host ("  #{0} attempt {1} queued | {2}s" -f $a.id, $a.attempt, $a.rung_timeout_seconds) -ForegroundColor Gray
        }
        if ($state.next_specimens) { Write-Host ('Next IDs: ' + ($state.next_specimens -join ', ')) }
        Write-Host ''
        Write-Host ("Carried Passes: {0} | New V13 Passes: {1} ({2} pure, {3} assumed bond) | Total: {4}" -f
                    $state.carried_passes, $state.new_passes, $state.new_pure_member_passes, $state.new_assumed_bond_passes, $state.total_passes)
        foreach ($p in $state.new_pass_details) {
            $bond = if ($p.assumed_bond) { ' | assumed bond' } else { '' }
            Write-Host ("  #{0} {1} | F {2:P2} / E {3:P2}{4}" -f $p.id, $p.specimen, $p.force_error, $p.energy_error, $bond) -ForegroundColor Green
        }
        Write-Host ("Scored Misses: {0} | No-Score: {1} | Finished: {2}/{3}" -f
                    $state.scored_misses, $state.no_score, $state.finished, $state.open_total)
        Write-Host ''
        Write-Host 'Closest Near-Misses' -ForegroundColor Cyan
        foreach ($p in ($state.closest_near_misses | Select-Object -First 10)) {
            $source = if ($p.origin) { $p.origin } else { 'prior' }
            Write-Host ("  #{0,-3} F {1:P2} / E {2:P2} | {3}" -f $p.id, $p.force_error, $p.energy_error, $source)
        }
        if ($state.error) { Write-Host $state.error -ForegroundColor Yellow }
    } catch {
        Write-Host "Could not read V13 status: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    Write-Host 'Refreshes every 15 seconds. Closing this window leaves the controller running.' -ForegroundColor Gray
    Start-Sleep -Seconds 15
}
