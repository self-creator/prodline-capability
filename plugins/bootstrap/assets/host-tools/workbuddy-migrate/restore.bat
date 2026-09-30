@echo off
chcp 65001 >nul
if "%~1"=="" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore.ps1" -Source "<CODE>\workbuddy-migrate\backup\latest" -DryRun
  echo.
  echo DryRun done. To really restore, drag a backup folder onto this file,
  echo or run:  restore.ps1 -Source ^<backup\latest^>
) else (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore.ps1" -Source "%~1"
)
echo.
pause
