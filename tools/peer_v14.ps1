[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('prepare','verify','status','run','stop')][string]$Action='status'
)

$ErrorActionPreference = 'Stop'
$peerRepo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if ($peerRepo -ine 'E:\MetuFire\OpenCivil') { throw 'PEER V14 requires the qualified E:\MetuFire\OpenCivil installation.' }
$peerScratch = 'E:\MetuFire\scratch'
$peerWork = Join-Path $peerScratch 'peer-v14'
$peerCache = Join-Path $peerScratch 'pycache'
$peerPython = Join-Path $peerRepo 'venv\Scripts\python.exe'
$peerProfile = Join-Path $peerScratch 'profile'
$peerAppData = Join-Path $peerScratch 'localappdata'
$peerEnv = @{
    TEMP=(Join-Path $peerScratch 'temp'); TMP=(Join-Path $peerScratch 'temp'); TMPDIR=(Join-Path $peerScratch 'temp')
    PIP_CACHE_DIR=(Join-Path $peerScratch 'pip-cache'); PYTHONPYCACHEPREFIX=$peerCache
    USERPROFILE=$peerProfile; APPDATA=$peerAppData; LOCALAPPDATA=$peerAppData
    PYTHONNOUSERSITE='1'; PYTHONDONTWRITEBYTECODE='1'; PYTHONUTF8='1'
    OPENBLAS_NUM_THREADS='1'; OMP_NUM_THREADS='1'; MKL_NUM_THREADS='1'; QT_QPA_PLATFORM='offscreen'
    PATH="$peerRepo\venv\Scripts;$peerRepo\scratch\cpython-3.12.8-amd64"
    MPLCONFIGDIR=(Join-Path $peerWork 'matplotlib'); XDG_CACHE_HOME=(Join-Path $peerWork 'cache')
    NUMBA_CACHE_DIR=(Join-Path $peerWork 'numba')
}
$peerBaseArgs = @('-I','-B','-u','-X',"pycache_prefix=$peerCache",'-m','validation.V14.run')
$peerArgs = $peerBaseArgs + @($Action.ToLowerInvariant())
$peerPrevious = @{}
try {
    foreach ($peerDir in @($peerEnv.TEMP,$peerEnv.PIP_CACHE_DIR,$peerCache,$peerProfile,$peerAppData)) {
        if (!(Test-Path -LiteralPath $peerDir -PathType Container)) { throw "Required PEER runtime directory missing: $peerDir" }
    }
    foreach ($peerDir in @($peerEnv.MPLCONFIGDIR,$peerEnv.XDG_CACHE_HOME,$peerEnv.NUMBA_CACHE_DIR)) {
        [IO.Directory]::CreateDirectory($peerDir) | Out-Null
    }
    foreach ($peerKey in $peerEnv.Keys) {
        $peerPrevious[$peerKey] = [Environment]::GetEnvironmentVariable($peerKey,'Process')
        [Environment]::SetEnvironmentVariable($peerKey,$peerEnv[$peerKey],'Process')
    }
    if ($Action -eq 'run') {
        if (!(Test-Path -LiteralPath (Join-Path $peerRepo 'validation\V14\pins.json') -PathType Leaf)) {
            throw 'Run .\tools\peer_v14.ps1 prepare and verify first.'
        }
        $peerSnapshot = (& $peerPython @peerBaseArgs status | Out-String) | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0) { throw "Could not read V14 status (exit $LASTEXITCODE)." }
        if ($peerSnapshot.status -eq 'completed' -or ($peerSnapshot.controller_alive -and $peerSnapshot.status -in @('running','draining'))) {
            [pscustomobject]@{controller_pid=$peerSnapshot.controller.pid; status=$peerSnapshot.status}
            return
        }
        $peerLogs = Join-Path $peerRepo 'validation\V14\logs'
        [IO.Directory]::CreateDirectory($peerLogs) | Out-Null
        $peerStem = Join-Path $peerLogs ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffff'))
        $peerStart = @{
            FilePath=$peerPython; ArgumentList=$peerArgs; WorkingDirectory=$peerRepo
            WindowStyle='Hidden'; PassThru=$true; RedirectStandardOutput=($peerStem+'.log'); RedirectStandardError=($peerStem+'.err')
        }
        $peerProc = Start-Process @peerStart
        [pscustomobject]@{launcher_pid=$peerProc.Id; stdout=$peerStem+'.log'; stderr=$peerStem+'.err'; status_command='.\tools\peer_v14.ps1 status'}
    } else {
        Push-Location -LiteralPath $peerRepo
        try {
            & $peerPython @peerArgs
            if ($LASTEXITCODE -ne 0) { throw "V14 $Action failed (exit $LASTEXITCODE)." }
        } finally { Pop-Location }
    }
} finally {
    foreach ($peerKey in $peerPrevious.Keys) {
        [Environment]::SetEnvironmentVariable($peerKey,$peerPrevious[$peerKey],'Process')
    }
}
