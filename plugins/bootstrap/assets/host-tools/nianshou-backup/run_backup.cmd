@echo off
rem ====================================================================
rem  run_backup.cmd —— 由 Windows 计划任务调用（勿手工改名/移动）
rem  作用：动态定位一个可用的 python，再跑 push.py
rem  为什么不在任务里直接写死 python 路径：托管运行时的路径带版本号
rem  （...\python\versions\3.13.12\python.exe），运行时升级后路径会失效。
rem  本脚本按「环境 venv → 托管版本 → PATH」顺序探测，任一可用即可。
rem ====================================================================
chcp 65001 >nul 2>&1
setlocal

set "HERE=<CODE>\prodline-backup"
set "PY="

for %%P in (
  "<HOME>\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
  "<HOME>\.workbuddy\binaries\python\versions\3.13.12\python.exe"
) do (
  if not defined PY if exist %%P set "PY=%%~fP"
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
