<#
  WorkBuddy 配置 / 记忆 一键恢复（新电脑用）
  ------------------------------------------------------------
  用法（PowerShell 5.1 可直接运行，或双击 restore.bat）：
    .\restore.ps1 -Source "<U盘>:\WorkBuddy-Backup\latest"
        # 从 U 盘备份恢复到本机 ~/.workbuddy

    .\restore.ps1 -Source "<本工具目录>\backup\latest"
        # 从本地备份恢复

    .\restore.ps1 -Source "..." -DryRun
        # 只列出将要恢复的内容，不真写（推荐先跑一次）

    .\restore.ps1 -Source "..." -Workspace "<软件根>"
        # 指定工作区记忆恢复到哪里

  行为约定：
    - 单文件：若本机已存在同名文件，先另存为 <文件名>.pre-restore.bak，再覆盖。
    - 目录：用 robocopy /E 合并（不 PURGE），不会删掉新电脑上已有的其他内容。
    - 恢复完成后会自动做一轮 MD5 校验，报告恢复结果是否和备份一致。
#>
param(
  [string]$Source    = (Join-Path $PSScriptRoot "backup\latest"),
  [string]$Workspace = $env:PRODLINE_SOFT,      # 未设则跳过"工作区记忆"备份
  [switch]$DryRun    = $false
)

$src = Join-Path $HOME ".workbuddy"

if (-not (Test-Path $Source)) {
  Write-Host "备份源不存在: $Source" -ForegroundColor Red
  Write-Host "请先插上 U 盘，或把备份目录拷到本机，再用 -Source 指过去。" -ForegroundColor Yellow
  Write-Host "常见位置: <U盘>:\WorkBuddy-Backup\latest" -ForegroundColor Yellow
  exit 1
}

$files = @("MEMORY.md","SOUL.md","IDENTITY.md","USER.md","BOOTSTRAP.md","settings.json","mcp.json","mcp-tool-list.json")
$dirs  = @("skills","experts","teams","connectors")

Write-Host "备份源: $Source" -ForegroundColor Cyan
Write-Host "目标:   $src" -ForegroundColor Cyan
if ($DryRun) { Write-Host "(DryRun 模式，不实际写入)" -ForegroundColor Yellow }
Write-Host ""

if (-not $DryRun) {
  if (-not (Test-Path $src)) { New-Item -ItemType Directory -Path $src -Force | Out-Null }
}

foreach ($f in $files) {
  $p = Join-Path $Source $f
  if (Test-Path $p) {
    $dst = Join-Path $src $f
    if ($DryRun) { Write-Host "  [DRY] FILE $f"; continue }
    if (Test-Path $dst) { Copy-Item $dst -Destination ($dst + ".pre-restore.bak") -Force }
    Copy-Item $p -Destination $dst -Force
    Write-Host "  OK   FILE $f" -ForegroundColor Green
  } else {
    Write-Host "  --   FILE $f (备份中没有)"
  }
}

foreach ($d in $dirs) {
  $p = Join-Path $Source $d
  if (Test-Path $p) {
    $dst = Join-Path $src $d
    if ($DryRun) { Write-Host "  [DRY] DIR  $d\"; continue }
    if (-not (Test-Path $dst)) { New-Item -ItemType Directory -Path $dst -Force | Out-Null }
    robocopy $p $dst /E /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
    Write-Host "  OK   DIR  $d\" -ForegroundColor Green
  } else {
    Write-Host "  --   DIR  $d\ (备份中没有)"
  }
}

$wsrc = Join-Path $Source "workspace-memory"
if (Test-Path $wsrc) {
  Get-ChildItem $wsrc -Directory | ForEach-Object {
    $name   = $_.Name
    $target = Join-Path $Workspace ".workbuddy\memory"
    if ($DryRun) { Write-Host "  [DRY] WS   $name -> $target"; return }
    if (-not (Test-Path $target)) { New-Item -ItemType Directory -Path $target -Force | Out-Null }
    robocopy $_.FullName $target /E /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
    Write-Host "  OK   WS   $name -> $target" -ForegroundColor Green
  }
}

if (-not $DryRun) {
  Write-Host ""
  Write-Host "==> 恢复后 MD5 校验" -ForegroundColor Cyan
  $bad = @()
  foreach ($f in $files) {
    $s = Join-Path $Source $f
    $t = Join-Path $src $f
    if ((Test-Path $s) -and (Test-Path $t)) {
      $hs = (Get-FileHash $s -Algorithm MD5).Hash.ToLower()
      $ht = (Get-FileHash $t -Algorithm MD5).Hash.ToLower()
      if ($hs -ne $ht) { $bad += $f }
    }
  }
  if ($bad.Count -eq 0) {
    Write-Host "    校验通过（恢复后的文件与备份一致）" -ForegroundColor Green
  } else {
    Write-Host "    校验失败: $($bad -join ', ')  <- 请重新拷贝 U 盘内容再试" -ForegroundColor Red
  }
}

Write-Host ""
if ($DryRun) {
  Write-Host "DryRun 结束（未写入任何文件）。去掉 -DryRun 即真正恢复。" -ForegroundColor Yellow
} else {
  Write-Host "恢复完成。请完全退出并重启 WorkBuddy，让 MEMORY.md 与 settings.json 重新加载。" -ForegroundColor Green
}
Write-Host "提示：云端同步的是对话/任务/账号画像；本脚本恢复的是本地记忆、权限规则与技能。" -ForegroundColor Yellow
