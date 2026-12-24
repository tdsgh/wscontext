@echo off
rem wscontext launcher for PowerShell and cmd: finds the sh of Git for Windows and hands over to bin/ctx.
setlocal DisableDelayedExpansion
rem cmd looks for git in the current directory first; the repository there must not supply it
set "NoDefaultCurrentDirectoryInExePath=1"
set "G="
for /f "delims=" %%G in ('git --exec-path 2^>nul') do set "G=%%~fG\..\..\.."
if not defined G goto nogit
if not exist "%G%\usr\bin\sh.exe" goto nogit
for %%G in ("%G%") do set "G=%%~fG"
set "PATH=%G%\usr\bin;%PATH%"
set "C=%~dp0ctx"
"%G%\usr\bin\sh.exe" "%C:\=/%" %*
exit /b %ERRORLEVEL%
:nogit
if "%~1"=="--plugin-root" (shift & shift & goto nogit)
if "%~1"=="--plugin-data" (shift & shift & goto nogit)
if "%~1"=="hook" exit /b 0
if "%~1"=="git-hook" exit /b 0
echo wscontext: Git for Windows is not installed or not on PATH (https://git-scm.com/download/win) 1>&2
exit /b 1
