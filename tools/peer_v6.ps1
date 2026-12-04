[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('run','status')][string]$Action='status',
    [Parameter(Position=1)][ValidateSet('review','energy','targeted','ang')][string]$Phase='review'
)

$ErrorActionPreference='Stop'
$repo=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if ($repo -ine 'E:\MetuFire\OpenCivil') { throw 'The qualified PEER runtime requires E:\MetuFire\OpenCivil' }
$peerScratch='E:\MetuFire\scratch'
$peerTemp=Join-Path $peerScratch 'temp'
$peerEnv=@{
    TEMP=$peerTemp; TMP=$peerTemp; TMPDIR=$peerTemp
    PIP_CACHE_DIR=(Join-Path $peerScratch 'pip-cache'); PYTHONPYCACHEPREFIX=(Join-Path $peerScratch 'pycache')
    PYTHONNOUSERSITE='1'; PYTHONDONTWRITEBYTECODE='1'; PYTHONUTF8='1'
    OPENBLAS_NUM_THREADS='1'; OMP_NUM_THREADS='1'; MKL_NUM_THREADS='1'; QT_QPA_PLATFORM='offscreen'
    PATH="$repo\venv\Scripts;$repo\scratch\cpython-3.12.8-amd64"
}
if ($Action -eq 'run') {
    $peerEnv.MPLCONFIGDIR=Join-Path $peerScratch 'peer-v6-matplotlib'
    $peerEnv.XDG_CACHE_HOME=Join-Path $peerScratch 'peer-v6-cache'
    $peerEnv.NUMBA_CACHE_DIR=Join-Path $peerScratch 'peer-v6-numba'
}
$exe=Join-Path $repo 'venv\Scripts\python.exe'
$argv=@('-I','-B','-u','-X',"pycache_prefix=$($peerEnv.PYTHONPYCACHEPREFIX)",'-m','validation.V6.review',$Action.ToLowerInvariant(),'--phase',$Phase)

$previous=@{}
try {
    foreach ($name in $peerEnv.Keys) {
        $previous[$name]=[Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $peerEnv[$name], 'Process')
    }
    if ($Action -eq 'run') {
        $logDir=Join-Path $repo "validation\V6\v6_$Phase\logs"
        [IO.Directory]::CreateDirectory($logDir) | Out-Null
        $stem=Join-Path $logDir ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffff'))
        $process=Start-Process -FilePath $exe -ArgumentList $argv -WorkingDirectory $repo -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput ($stem+'.log') -RedirectStandardError ($stem+'.err')
        [pscustomobject]@{launcher_pid=$process.Id; stderr=$stem+'.err'; status_command=".\tools\peer_v6.ps1 status $Phase"}
    } else {
        Push-Location -LiteralPath $repo
        try { & $exe @argv; if ($LASTEXITCODE -ne 0) { throw "V6 status failed (exit $LASTEXITCODE)"} } finally { Pop-Location }
    }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
