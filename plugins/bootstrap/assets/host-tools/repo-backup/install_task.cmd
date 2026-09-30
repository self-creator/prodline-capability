@echo off
rem ====================================================================
rem  install_task.cmd -- double-click to register the nightly 21:00 backup task
rem
rem  Why you have to run this yourself: this machine's security policy blocks
rem  schtasks.exe inside the agent sandbox (even /query is refused). Running it
rem  in YOUR OWN terminal is not affected, so this one step needs a human.
rem
rem  Uninstall: run again and choose D; or delete the task manually.
rem  NOTE: this file writes NO machine-specific path; %~dp0 is this folder.
rem
rem  *** ASCII ONLY -- DO NOT ADD NON-ASCII TEXT HERE ***
rem  2026-10-01 (measured): non-ASCII comments before the codepage switch get
rem  mis-decoded by cmd.exe and stray fragments are executed as commands.
rem  See run_backup.cmd for the full note. Chinese notes live in README.md.
rem ====================================================================
chcp 65001 >nul 2>&1
setlocal
set "TASKNAME=Prodline_GitBackup"
set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
set "RUNNER=%HERE%\run_backup.cmd"

echo.
echo   ============================================================
echo     Nightly 21:00 backup of the capability repo to a private GitHub repo
echo   ============================================================
echo     Task name : %TASKNAME%
echo     Runner    : %RUNNER%
echo     Schedule  : daily at 21:00
echo.

if not exist "%RUNNER%" (
  echo   [ERROR] not found: %RUNNER%
  echo           run_backup.cmd and push.py must sit next to this file.
  pause
  exit /b 1
)

set /p CHOICE=  Press Enter to INSTALL / type D to UNINSTALL / type R to RUN NOW :
if /i "%CHOICE%"=="D" goto UNINSTALL
if /i "%CHOICE%"=="R" goto RUNTEST

:INSTALL
schtasks /create /tn "%TASKNAME%" /tr "\"%RUNNER%\"" /sc DAILY /st 21:00 /f
if errorlevel 1 (
  echo   [FAILED] could not create the task (if it is a permission error, right-click
  echo            this file and choose "Run as administrator")
  pause
  exit /b 1
)
echo.
echo   [OK] created. Current definition:
schtasks /query /tn "%TASKNAME%" /fo LIST /v | findstr /i "TaskName Next Status Task"
echo.
echo   Note: every night at 21:00 the tool commits and pushes automatically.
echo         Log file: %HERE%\push.log
echo         Health check: run_backup.cmd --health   (rc=0 means healthy)
pause
exit /b 0

:UNINSTALL
schtasks /delete /tn "%TASKNAME%" /f
echo   [DONE] task removed (a "not found" message just means it was never installed).
pause
exit /b 0

:RUNTEST
echo.
echo   --- running once now (same as the 21:00 run) ---
call "%RUNNER%"
echo   --- done; tail of the log ---
powershell -NoProfile -Command "if (Test-Path '%HERE%\push.log') { Get-Content '%HERE%\push.log' -Tail 15 }"
pause
exit /b 0
