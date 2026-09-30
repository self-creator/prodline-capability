@echo off
rem ====================================================================
rem  run_backup.cmd —— 由 Windows 计划任务调用（勿手工改名/移动）
rem  作用：动态定位一个可用的 python，再跑 push.py
rem  为什么不在任务里直接写死 python 路径：托管运行时的路径带版本号
rem  （%USERPROFILE%\.workbuddy\binaries\python\versions\<版本>\python.exe），
rem  运行时升级后路径就变了。本脚本按「托管 venv → 各托管版本 → PATH」顺序探测，
rem  任一可用即可。
rem  ⚠ **本文件不写死任何本机路径**：脚本自己的目录（%~dp0）就是工具目录。
rem ====================================================================
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
set "PY="
set "WB=%USERPROFILE%\.workbuddy\binaries\python"

if exist "%WB%\envs\default\Scripts\python.exe" set "PY=%WB%\envs\default\Scripts\python.exe"

rem 托管版本按目录名倒序探测（新版本在前；不写死版本号）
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
  >>"%HERE%\push.log" echo [%DATE% %TIME%] [ERROR] run_backup.cmd 找不到可用的 python
  exit /b 9
)

"%PY%" "%HERE%\push.py" %*
exit /b %ERRORLEVEL%
