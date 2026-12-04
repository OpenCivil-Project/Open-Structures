[CmdletBinding()]
param(
    [Parameter(Mandatory,Position=0)][ValidateSet('blind','v4')][string]$Mode,
    [Parameter(Mandatory,Position=1)][ValidateSet('prepare','verify','status','run','plan','smoke','compare')][string]$Action,
    [int[]]$Ids=@(), [string]$ScratchDirectory, [switch]$AssumedBond
)
$ErrorActionPreference='Stop'
$Mode=$Mode.ToLowerInvariant()
$repo=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if ($repo -ine 'E:\MetuFire\OpenCivil') {throw "This pinned installation requires E:\MetuFire\OpenCivil"}
$runtimeScratch='E:\MetuFire\scratch'
$env:TEMP=Join-Path $runtimeScratch 'temp'; $env:TMP=$env:TEMP; $env:TMPDIR=$env:TEMP
$env:PIP_CACHE_DIR=Join-Path $runtimeScratch 'pip-cache'; $env:PYTHONPYCACHEPREFIX=Join-Path $runtimeScratch 'pycache'
$env:USERPROFILE=Join-Path $runtimeScratch 'profile'; $env:HOME=$env:USERPROFILE
$env:HOMEDRIVE='E:'; $env:HOMEPATH='\MetuFire\scratch\profile'
$env:APPDATA=Join-Path $runtimeScratch 'localappdata'; $env:LOCALAPPDATA=$env:APPDATA
$env:PYTHONNOUSERSITE='1'; $env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONUTF8='1'
$env:PATH="$repo\venv\Scripts;$repo\scratch\cpython-3.12.8-amd64"
$env:OPENBLAS_NUM_THREADS='1'; $env:OMP_NUM_THREADS='1'; $env:MKL_NUM_THREADS='1'; $env:QT_QPA_PLATFORM='offscreen'
$env:MPLCONFIGDIR=Join-Path $repo 'scratch\peer-runtime\matplotlib'; $env:XDG_CACHE_HOME=Join-Path $repo 'scratch\peer-runtime\cache'
$env:NUMBA_CACHE_DIR=Join-Path $repo 'scratch\peer-runtime\numba'
foreach ($dir in @($env:TEMP,$env:PIP_CACHE_DIR,$env:PYTHONPYCACHEPREFIX,$env:USERPROFILE,$env:APPDATA)) {
    if (!(Test-Path -LiteralPath $dir -PathType Container)) { throw "Required E: runtime directory is missing: $dir" }
}
if ($AssumedBond -and ($Mode -ne 'v4' -or $Action -notin @('run','plan'))) { throw 'AssumedBond belongs to a separately labeled calibration branch' }
if ($Ids.Count -and $Action -notin @('plan','smoke')) {throw 'IDs are only used by scratch verification'}
$exe=Join-Path $repo 'venv\Scripts\python.exe'
$arguments=@('-I','-B','-u','-X',"pycache_prefix=$env:PYTHONPYCACHEPREFIX",'-m','validation.peerV3.pipeline_cli',$Mode,$Action)
if ($ScratchDirectory) {$arguments+=@('--scratch',[IO.Path]::GetFullPath($ScratchDirectory))}
if ($Ids.Count) {$arguments+='--ids'; foreach ($id in $Ids){$arguments+=[string]$id}}
if ($AssumedBond) {$arguments+='--assumed-bond'}
if ($Action -eq 'run') {
    if ($ScratchDirectory) {throw 'Launch uses only the sealed generation'}
    $folder=if($Mode -eq 'v4'){Join-Path $repo 'validation\V4\v4_20261129'}else{Join-Path $repo 'validation\V3_blind\blind_20261129'}
    if (!(Test-Path -LiteralPath (Join-Path $folder 'pins.json') -PathType Leaf)) {throw "Prepare and verify $Mode first"}
    $logDir=Join-Path $repo "scratch\peer-runtime\$Mode"
    [IO.Directory]::CreateDirectory($logDir) | Out-Null
    $stem=Join-Path $logDir ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffff'))
    $p=Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $repo -WindowStyle Hidden -PassThru -RedirectStandardOutput ($stem+'.log') -RedirectStandardError ($stem+'.err')
    [pscustomobject]@{mode=$Mode;launcher_pid=$p.Id;stdout=$stem+'.log';stderr=$stem+'.err';status_command=".\tools\peer_v3.ps1 $Mode status"}
} else {
    Push-Location -LiteralPath $repo
    try { & $exe @arguments; if ($LASTEXITCODE -ne 0) {throw "$Mode $Action failed (exit $LASTEXITCODE)"} } finally {Pop-Location}
}
