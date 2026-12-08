# Start the separate interactive monitor, or use -Display in the current shell.
[CmdletBinding()]
param([switch]$Display)

$ErrorActionPreference = 'Stop'
$title = 'OpenCivil PEER V14 - Live Progress'
$launcher = Join-Path $PSScriptRoot 'peer_v14.ps1'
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
        $s = (& $launcher status | Out-String) | ConvertFrom-Json
        Clear-Host
        Write-Host $title -ForegroundColor Cyan
        Write-Host ('{0} local | {1} | Controller PID {2} | Wave {3}' -f (Get-Date -Format 'HH:mm:ss'), $s.status, $s.controller.pid, $s.current_wave)
        foreach ($a in $s.active) {
            $p = $a.progress
            $targets = if ($null -ne $p.of) { " | targets $($p.target)/$($p.of)" } else { '' }
            $watchdog = switch ($p.watchdog_state) {
                'preload' { 'preload {0:N0}/{1}s without progress' -f $p.seconds_without_advance, $a.stall_seconds }
                'marching' { 'marching {0:N0}/{1}s without progress' -f $p.seconds_without_advance, $a.stall_seconds }
                'finalizing' { 'finalizing (stall timer off)' }
                default { $a.worker_state }
            }
            Write-Host ('  #{0} attempt {1} | PID {2} | rung {3} | {4:N0}s elapsed | {5}{6}' -f
                        $a.id, $a.attempt, $a.worker_pid, $p.rung, $a.elapsed, $watchdog, $targets) -ForegroundColor Green
            Write-Host "    $($a.proposal) | $($p.last_stage)"
        }
        if ($s.next_specimens) { Write-Host ('Next IDs: ' + ($s.next_specimens -join ', ')) }
        Write-Host ''
        Write-Host ('Strict passes: {0} carried + {1} new = {2} | {3} carried improved | {4} passing V14 attempts' -f
                    $s.carried_passes, $s.new_passes, $s.total_passes, $s.improved_carried_passes, $s.all_passing_attempts)
        if ($s.waves) {
            foreach ($w in $s.waves.PSObject.Properties) {
                Write-Host ('  Wave {0}: {1}/{2} finished | {3} new | {4} improved' -f $w.Name, $w.Value.finished,
                            $w.Value.total, $w.Value.new_passes, $w.Value.improved_carried)
            }
        }
        Write-Host ''
        Write-Host 'Closest unresolved scores below 20%' -ForegroundColor Cyan
        foreach ($n in ($s.closest_near_misses | Select-Object -First 10)) {
            Write-Host ('  #{0,-3} F {1:P2} / E {2:P2} | {3}' -f $n.id, $n.force_error, $n.energy_error, $n.origin)
        }
        if ($s.error) { Write-Host $s.error -ForegroundColor Yellow }
    } catch {
        Write-Host "Could not read V14 status: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    Write-Host 'Refreshes every 5 seconds. Closing this monitor leaves V14 running.' -ForegroundColor Gray
    Start-Sleep -Seconds 5
}
