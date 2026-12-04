@echo off
setlocal
rem Operator-only launcher; this file is not part of the desktop release or Hosting public directory.
rem Set this to the installed CLI, or install it with a workspace-local npm prefix.
if not defined OPENCIVIL_FIREBASE_CLI set "OPENCIVIL_FIREBASE_CLI=%~dp0..\scratch\npm\firebase.cmd"
if not exist "%OPENCIVIL_FIREBASE_CLI%" (
  echo Set OPENCIVIL_FIREBASE_CLI to the CLI executable or install firebase-tools under the workspace scratch npm prefix.
  exit /b 1
)
call "%OPENCIVIL_FIREBASE_CLI%" %*
exit /b %errorlevel%
