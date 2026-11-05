# OpenStructures build commands

## Initial setup 

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
py -3.12 -m venv .venv-build
if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 environment setup failed.' }

$buildPython = '.\.venv-build\Scripts\python.exe'
& $buildPython -m pip install -r .\requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

& $buildPython -m pip install -e . --no-deps --no-build-isolation
if ($LASTEXITCODE -ne 0) { throw 'Project installation failed.' }

& $buildPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }

& $buildPython -c "import numpy, scipy, pandas, numba, obspy; import openseespy.opensees as ops; print('Imports OK; OpenSees', ops.version())"
if ($LASTEXITCODE -ne 0) { throw 'Solver import check failed.' }
```

## Everyday compile 


```powershell
Set-Location 'E:\MetuFire\OpenCivil'
$buildPython = '.\.venv-build\Scripts\python.exe'

& $buildPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }

& $buildPython -m PyInstaller --noconfirm --clean .\OpenStructures.spec
if ($LASTEXITCODE -ne 0) { throw 'App compilation failed.' }

& 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' .\OpenStructures_Setup.iss
if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
```
