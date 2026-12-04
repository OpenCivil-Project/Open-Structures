[CmdletBinding()]
param([Parameter(Position=0)][ValidateSet('run','status')][string]$Action='status')

$ErrorActionPreference='Stop'
$repo=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if ($repo -ine 'E:\MetuFire\OpenCivil') { throw 'The qualified PEER runtime requires E:\MetuFire\OpenCivil' }
$peerScratch='E:\MetuFire\scratch'
$env:TEMP=Join-Path $peerScratch 'temp'; $env:TMP=$env:TEMP; $env:TMPDIR=$env:TEMP
$env:PIP_CACHE_DIR=Join-Path $peerScratch 'pip-cache'; $env:PYTHONPYCACHEPREFIX=Join-Path $peerScratch 'pycache'
$env:PYTHONNOUSERSITE='1'; $env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONUTF8='1'
$env:OPENBLAS_NUM_THREADS='1'; $env:OMP_NUM_THREADS='1'; $env:MKL_NUM_THREADS='1'; $env:QT_QPA_PLATFORM='offscreen'
$env:PATH="$repo\venv\Scripts;$repo\scratch\cpython-3.12.8-amd64"
$exe=Join-Path $repo 'venv\Scripts\python.exe'
$argv=@('-I','-B','-u','-X',"pycache_prefix=$env:PYTHONPYCACHEPREFIX",'-m','validation.V5.recovery',$Action.ToLowerInvariant())

if ($Action -eq 'run') {
    $runDir=Join-Path $repo 'validation\V5\v5_recovery'
    $env:MPLCONFIGDIR=Join-Path $peerScratch 'peer-v5-matplotlib'
    $env:XDG_CACHE_HOME=Join-Path $peerScratch 'peer-v5-cache'
    $env:NUMBA_CACHE_DIR=Join-Path $peerScratch 'peer-v5-numba'
    $logDir=Join-Path $runDir 'logs'
    [IO.Directory]::CreateDirectory($logDir) | Out-Null
    $stem=Join-Path $logDir ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffff'))
    $process=Start-Process -FilePath $exe -ArgumentList $argv -WorkingDirectory $repo -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput ($stem+'.log') -RedirectStandardError ($stem+'.err')
    [pscustomobject]@{launcher_pid=$process.Id; stderr=$stem+'.err'; status_command='.\tools\peer_v5.ps1 status'}
} else {
    Push-Location -LiteralPath $repo
    try { & $exe @argv; if ($LASTEXITCODE -ne 0) { throw "V5 status failed (exit $LASTEXITCODE)" } } finally { Pop-Location }
}
