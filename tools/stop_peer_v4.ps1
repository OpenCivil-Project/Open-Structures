# Leave the current attempt's worker running so it can save its outcome.
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$launcher = Join-Path $PSScriptRoot 'peer_v3.ps1'
$snapshot = (& $launcher v4 status | Out-String) | ConvertFrom-Json
if (-not $snapshot.controller_alive) {
    Write-Output 'No live V4 controller was reported. If you just launched V4, let it initialize and check status again.'
    return
}

$controllerId = [int]$snapshot.controller.pid
$controller = Get-Process -Id $controllerId -ErrorAction SilentlyContinue
if ($null -eq $controller) {
    Write-Output 'The V4 controller already exited.'
    return
}

try {
    # Use one process handle for the identity check and the stop. A stale PID alone is insufficient.
    $null = $controller.Handle
    $started = ([DateTimeOffset]$controller.StartTime).ToUnixTimeMilliseconds() / 1000.0
    $command = Get-CimInstance Win32_Process -Filter "ProcessId = $controllerId"
    if ([Math]::Abs($started - [double]$snapshot.controller.created) -ge 0.02 -or
        $command.CommandLine -notmatch '(?:^|\s)-m\s+validation\.peerV3\.pipeline_cli\s+v4\s+run(?:\s|$)') {
        throw 'The recorded process no longer matches the V4 controller. Nothing was stopped; check status again.'
    }
    if ($PSCmdlet.ShouldProcess("V4 controller PID $controllerId", 'Stop scheduling new attempts')) {
        if (-not $controller.HasExited) { $controller.Kill() }
        if (-not $controller.WaitForExit(10000)) { throw 'Controller exit was not confirmed. Check V4 status.' }
        Write-Output 'V4 controller stopped. A worker already solving can finish and save its result.'
    }
}
finally {
    $controller.Dispose()
}
