@echo off
rem ====================================================================
rem  install_task.cmd —— 双击本文件即可注册「每晚 21:00 自动备份」计划任务
rem
rem  为什么不由 AI 代劳：本机安全策略把 schtasks.exe 列入了程序黑名单，
rem  sandbox 内无法调用（连 /query 都被拦）。在**你自己的终端**里运行
rem  不受该限制，所以这一步需要你亲手执行一次。
rem
rem  卸载：再运行一次并选 D；或手工删除任务 %TASKNAME%
rem  ⚠ **本文件不写死任何本机路径**：%~dp0 就是工具自己的目录。
rem ====================================================================
chcp 65001 >nul 2>&1
setlocal
set "TASKNAME=Prodline_GitBackup"
set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
set "RUNNER=%HERE%\run_backup.cmd"

echo.
echo   ============================================================
echo     能力仓库每晚 21:00 自动备份到 GitHub 私有库
echo   ============================================================
echo     任务名 : %TASKNAME%
echo     执行体 : %RUNNER%
echo     计划   : 每天 21:00
echo.

if not exist "%RUNNER%" (
  echo   [错误] 找不到 %RUNNER%
  echo          请确认本目录完整（run_backup.cmd 与 push.py 应与本文件同级）。
  pause
  exit /b 1
)

set /p CHOICE=  按 Enter 安装 / 输入 D 卸载 / 输入 R 立即试跑一次 :
if /i "%CHOICE%"=="D" goto UNINSTALL
if /i "%CHOICE%"=="R" goto RUNTEST

:INSTALL
schtasks /create /tn "%TASKNAME%" /tr "\"%RUNNER%\"" /sc DAILY /st 21:00 /f
if errorlevel 1 (
  echo   [失败] 创建计划任务失败（若提示权限不足，请右键本文件选「以管理员身份运行」）
  pause
  exit /b 1
)
echo.
echo   [成功] 已创建。当前定义如下：
schtasks /query /tn "%TASKNAME%" /fo LIST /v | findstr /i "任务名 TaskName 下次运行 Next 状态 Status 要运行的任务"
echo.
echo   提示：每晚 21:00 会自动提交并推送。日志见
echo         %HERE%\push.log
pause
exit /b 0

:UNINSTALL
schtasks /delete /tn "%TASKNAME%" /f
echo   [完成] 已删除任务（如提示未找到，说明本来就没装）。
pause
exit /b 0

:RUNTEST
echo.
echo   --- 立即试跑一次（等同 21:00 那次）---
call "%RUNNER%"
echo   --- 试跑结束，日志尾部 ---
powershell -NoProfile -Command "if (Test-Path '%HERE%\push.log') { Get-Content '%HERE%\push.log' -Tail 15 }"
pause
exit /b 0
