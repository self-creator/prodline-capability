@echo off
rem ====================================================================
rem  run_backup.cmd -- called by the Windows Scheduled Task (do not move)
rem  Purpose: locate a usable python dynamically, then run push.py
rem
rem  Why not hardcode the python path in the task:
rem    the managed runtime lives under a versioned path
rem    (%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\python.exe)
rem    and changes whenever the runtime is upgraded.
rem    This script probes: managed venv -> managed versions -> PATH.
rem
rem  NOTE: this file writes NO machine-specific path; %~dp0 is this folder.
rem
rem  *** ASCII ONLY -- DO NOT ADD NON-ASCII TEXT HERE ***
rem  2026-10-01 (measured, real defect): this file used to carry UTF-8 Chinese
rem  comments BEFORE the codepage switch. cmd.exe reads a batch file using the
rem  codepage active at the time it reads each line, so those bytes were decoded
rem  as the local ANSI codepage; multi-byte characters collapsed into stray
rem  separators (^& ^| ^>) and the resulting fragments were EXECUTED as commands
rem  ("'...' is not recognized as an internal or external command").
rem  With a scheduled, unattended backup that is unacceptable: a garbled
rem  fragment is an unintended command. Hence: keep this file pure ASCII.
rem  Human-readable Chinese notes belong in README.md, not here.
rem ====================================================================
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
set "PY="
set "WB=%USERPROFILE%\.workbuddy\binaries\python"

if exist "%WB%\envs\default\Scripts\python.exe" set "PY=%WB%\envs\default\Scripts\python.exe"

rem managed versions, newest first (no hardcoded version number)
if not defined PY (
  for /f "delims=" %%D in ('dir /b /ad /o-n "%WB%\versions" 2^>nul') do (
    if not defined PY if exist "%WB%\versions\%%D\python.exe" set "PY=%WB%\versions\%%D\python.exe"
  )
)

if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY set "PY=%%P"
  )
)

if not defined PY (
  >>"%HERE%\push.log" echo [%DATE% %TIME%] [ERROR] run_backup.cmd: no usable python found
  exit /b 9
)

"%PY%" "%HERE%\push.py" %*
exit /b %ERRORLEVEL%
