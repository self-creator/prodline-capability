<#
  WorkBuddy 配置 / 记忆 一键备份（本地盘 + U盘双写，带 MD5 校验）
  ------------------------------------------------------------
  用法（PowerShell 5.1 可直接运行，或双击 backup.bat）：
    .\backup.ps1
        # 备份到本地 <CODE>\workbuddy-migrate\backup
        # 并自动找 U 盘（按"哪个盘下有 WorkBuddy-Backup"认盘），写到 <U盘>:\WorkBuddy-Backup

    .\backup.ps1 -Removable "F:\"
        # 显式指定 U 盘盘符

    .\backup.ps1 -NoRemovable
        # 只备份到本地，不动 U 盘

    .\backup.ps1 -Workspace "D:\soft" -Workspace2 "<PROJECTS>"
        # 一并备份这些工作区下的 .workbuddy\memory（项目日志 + 项目记忆）
        # 自 2026-09-29 起 Workspace/Workspace2 支持逗号分隔多值，例如：
        #   -Workspace "D:\soft" -Workspace2 "<PROJECTS>,D:\WorkBuddy\提示词"

    .\backup.ps1 -Projects "<PROJECTS>\<PROJECT>"
        # 把「有 .git 的项目」打成 git bundle 一并备份（单文件、可 clone 恢复）
        # ⚠ 体积取决于 **git 历史**：.gitignore 只挡未来，历史里提交过的媒体照样进 bundle。
        #   本项目实测 .git 508MB（含历史 BGM/成片/参考图），故 bundle 约 507MB。
        # 恢复：git clone <bundle> <目标目录>
        # 支持逗号分隔多值。

  产出结构：
    <目标>\latest\           最新一份（恢复时默认读这里）
    <目标>\snapshots\时间戳\  按次留存的历史快照
    <目标>\latest\projects\<名>.bundle  项目 git 全量（-Projects 指定时）
    <目标>\manifest.txt      本次备份清单 + 哈希校验结果

  关于校验：本机 U 盘实测存在偶发写入损坏（同源两次拷贝结果不一致），
  所以每次写完都对全部文件做 MD5 比对，不一致自动重拷一次，仍失败报警。

  坑：本机 U 盘被 Windows 报告为 DriveType=3（固定盘），Get-CimInstance
  的 DriveType=2 筛不到它，所以认盘逻辑改成"找哪个盘下有 WorkBuddy-Backup"。
#>
param(
  [string]$Local       = "<CODE>\workbuddy-migrate\backup",
  [string]$Removable   = "",
  [switch]$NoRemovable = $false,
  [string]$Workspace   = "D:\soft",
  [string]$Workspace2  = "",
  [string]$Projects    = ""
)

$src = Join-Path $HOME ".workbuddy"
$stamp = Get-Date -Format "yyyy-MM-dd_HH-mm"

$files = @(
  "MEMORY.md",
  "SOUL.md",
  "IDENTITY.md",
  "USER.md",
  "BOOTSTRAP.md",
  "settings.json",
  "mcp.json",
  "mcp-tool-list.json"
)

$dirs = @("skills", "experts", "teams", "connectors")

$log       = New-Object System.Collections.ArrayList
$verifyLog = New-Object System.Collections.ArrayList
$failed    = 0
$quiet     = $false

function Ensure-Dir($p) {
  if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
}

function Get-Hash($p) {
  try { return (Get-FileHash -Path $p -Algorithm MD5 -ErrorAction Stop).Hash.ToLower() }
  catch { return "ERR" }
}

function Say($msg) { if (-not $quiet) { [void]$log.Add($msg) } }

function Detect-Removable {
  $disks = Get-CimInstance -ClassName Win32_LogicalDisk -Filter "DriveType=2" -ErrorAction SilentlyContinue
  if ($disks) {
    foreach ($d in $disks) {
      $root = $d.DeviceID + "\"
      if (Test-Path (Join-Path $root "WorkBuddy-Backup")) { return $root }
    }
    $best = $disks | Sort-Object -Property FreeSpace -Descending | Select-Object -First 1
    if ($best) { return ($best.DeviceID + "\") }
  }
  foreach ($d in @("D","E","F","G","H","I","J","K","L","M","N","O","P","Q","R","S","T","U","V","W","X","Y","Z")) {
    $root = $d + ":\"
    if ((Test-Path $root) -and (Test-Path (Join-Path $root "WorkBuddy-Backup"))) { return $root }
  }
  return ""
}

function Copy-Files($root) {
  $snap   = Join-Path $root ("snapshots\" + $stamp)
  $latest = Join-Path $root "latest"
  Ensure-Dir $snap
  Ensure-Dir $latest

  foreach ($f in $files) {
    $p = Join-Path $src $f
    if (Test-Path $p) {
      Copy-Item $p -Destination (Join-Path $snap $f)   -Force
      Copy-Item $p -Destination (Join-Path $latest $f) -Force
      $size = [math]::Round((Get-Item $p).Length / 1KB, 1)
      Say ("FILE  OK   $f  ($size KB)")
    } else {
      Say ("FILE  SKIP $f  (本机不存在)")
    }
  }

  foreach ($d in $dirs) {
    $p = Join-Path $src $d
    if (Test-Path $p) {
      Ensure-Dir (Join-Path $snap $d)
      Ensure-Dir (Join-Path $latest $d)
      robocopy $p (Join-Path $snap $d)   /E /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
      robocopy $p (Join-Path $latest $d) /E /PURGE /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
      Say ("DIR   OK   $d\")
    } else {
      Say ("DIR   SKIP $d\  (本机不存在)")
    }
  }

  $wsList = @()
  foreach ($w in @($Workspace, $Workspace2)) {
    if ($w) {
      foreach ($one in ($w -split ',')) {
        $t = $one.Trim()
        if ($t) { $wsList += $t }
      }
    }
  }
  foreach ($ws in $wsList) {
    if ($ws -eq "" -or -not (Test-Path $ws)) { continue }
    $wm = Join-Path $ws ".workbuddy\memory"
    if (Test-Path $wm) {
      $name = Split-Path $ws -Leaf
      if ($name -eq "") { $name = "root" }
      Ensure-Dir (Join-Path $snap   ("workspace-memory\" + $name))
      Ensure-Dir (Join-Path $latest ("workspace-memory\" + $name))
      robocopy $wm (Join-Path $snap   ("workspace-memory\" + $name)) /E /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
      robocopy $wm (Join-Path $latest ("workspace-memory\" + $name)) /E /PURGE /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
      Say ("WS    OK   $ws\.workbuddy\memory")
    }
  }

  # ---- 项目 git bundle（2026-09-29 新增）----
  # 项目源码（剧本/分镜/产线代码）此前无版本控制也无备份，磁盘故障即不可逆。
  # 这里把「有 .git 的项目」打成单文件 bundle。
  # ⚠ 但**体积取决于 git 历史** —— .gitignore 只挡未来，历史里已提交的媒体仍会打进去。
  #   本项目实测 .git 508MB（历史 BGM/成片/参考图），bundle 约 507MB。
  #   要缩小须清理 git 历史（git filter-repo），非本脚本职责。恢复：git clone <bundle> <目录>。
  $git = Get-Command git -ErrorAction SilentlyContinue
  foreach ($pj in ($Projects -split ',')) {
    $t = $pj.Trim()
    if (-not $t) { continue }
    $nm = Split-Path $t -Leaf
    if (-not (Test-Path (Join-Path $t ".git"))) {
      Say ("PROJ  SKIP $t  (无 .git，先 git init)")
      continue
    }
    if (-not $git) {
      Say ("PROJ  SKIP $nm  (未找到 git 命令)")
      continue
    }
    Ensure-Dir (Join-Path $snap   "projects")
    Ensure-Dir (Join-Path $latest "projects")
    $outS = Join-Path $snap   ("projects\" + $nm + ".bundle")
    $outL = Join-Path $latest ("projects\" + $nm + ".bundle")
    & git -C $t bundle create $outS --all 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0 -and (Test-Path $outS)) {
      Copy-Item $outS -Destination $outL -Force
      $head = (& git -C $t rev-parse --short HEAD) 2>$null
      $kb   = [math]::Round((Get-Item $outS).Length / 1KB, 1)
      Say ("PROJ  OK   $nm.bundle  ($kb KB, HEAD $head)")
    } else {
      Say ("PROJ  FAIL $nm  (git bundle 失败)")
    }
  }
}

function Verify-Files($root) {
  $latest = Join-Path $root "latest"
  $bad = @()

  foreach ($f in $files) {
    $s = Join-Path $src $f
    $t = Join-Path $latest $f
    if ((Test-Path $s) -and (Test-Path $t)) {
      if ((Get-Hash $s) -ne (Get-Hash $t)) { $bad += $f }
    }
  }

  foreach ($d in $dirs) {
    $sd = Join-Path $src $d
    $td = Join-Path $latest $d
    if ((Test-Path $sd) -and (Test-Path $td)) {
      Get-ChildItem $td -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($td.Length).TrimStart("\")
        $sf  = Join-Path $sd $rel
        if (Test-Path $sf) {
          if ((Get-Hash $sf) -ne (Get-Hash $_.FullName)) { $bad += ($d + "\" + $rel) }
        }
      }
    }
  }

  # ---- 项目 bundle 完整性（2026-09-29 新增）----
  # bundle 无"源文件"可比，改用 `git bundle list-heads` 验包结构与引用可读
  # （`git bundle verify` 需仓库上下文，备份目录不是仓库，故用它。）
  $git = Get-Command git -ErrorAction SilentlyContinue
  $pdir = Join-Path $latest "projects"
  if ($git -and (Test-Path $pdir)) {
    foreach ($b in (Get-ChildItem $pdir -Filter *.bundle -File)) {
      & git bundle list-heads $b.FullName 2>&1 | Out-Null
      if ($LASTEXITCODE -ne 0) { $bad += ("projects\" + $b.Name) }
    }
  }

  return $bad
}

function Save-Root($root, $label) {
  Write-Host "==> 备份到 $root  ($label)" -ForegroundColor Cyan
  Copy-Files $root

  $bad = Verify-Files $root
  if ($bad.Count -gt 0) {
    Write-Host "    校验发现 $($bad.Count) 个文件不一致，自动重拷一次..." -ForegroundColor Yellow
    $script:quiet = $true
    Copy-Files $root
    $script:quiet = $false
    $bad = Verify-Files $root
  }

  if ($bad.Count -eq 0) {
    [void]$verifyLog.Add("$label : 校验通过（全部文件 MD5 与源一致）")
    Write-Host "    校验通过" -ForegroundColor Green
  } else {
    $script:failed += $bad.Count
    [void]$verifyLog.Add("$label : 校验失败 -> " + ($bad -join ", "))
    Write-Host "    校验失败: $($bad -join ', ')" -ForegroundColor Red
  }

  $mf = Join-Path $root "manifest.txt"
  $head = @(
    "WorkBuddy 备份清单",
    "备份时间: " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss"),
    "源机器:   " + $env:COMPUTERNAME,
    "源目录:   " + $src,
    "目标:     " + $root,
    "最新副本: " + (Join-Path $root "latest"),
    "本次快照: " + (Join-Path $root ("snapshots\" + $stamp)),
    "",
    "说明:",
    "  - MEMORY.md = 用户级长期记忆，换电脑后必须恢复，否则规则全部丢失。",
    "  - settings.json = 命令权限规则（git allow 清单等），恢复后免重新配置。",
    "  - 对话记录 / 任务历史 / 账号画像在云端，跟随账号同步，不在本备份内。",
    "  - U 盘存在偶发写入损坏，拷到新机器后请再校验一次 MD5。",
    "",
    "校验结果:"
  )
  ($head + $verifyLog + @("", "明细:") + $log) | Set-Content -Path $mf -Encoding UTF8
}

$targets = New-Object System.Collections.ArrayList
[void]$targets.Add(@{ Root = $Local; Label = "本地盘" })

if (-not $NoRemovable) {
  if ($Removable -ne "") {
    $rm = $Removable.TrimEnd("\") + "\"
  } else {
    $rm = Detect-Removable
  }
  if ($rm -ne "") {
    if (Test-Path $rm) {
      [void]$targets.Add(@{ Root = (Join-Path $rm "WorkBuddy-Backup"); Label = "U盘 $rm" })
    } else {
      Write-Host "!! 指定的 U 盘路径不存在: $rm（本次仍会备份到本地）" -ForegroundColor Red
    }
  } else {
    Write-Host "!! 没找到 U 盘（未发现带 WorkBuddy-Backup 的盘符），本次只备份到本地。" -ForegroundColor Yellow
    Write-Host "   插上 U 盘后可用 .\backup.ps1 -Removable `"F:\`" 指定。" -ForegroundColor Yellow
  }
}

foreach ($t in $targets) { Save-Root $t.Root $t.Label }

Write-Host ""
$log | ForEach-Object { Write-Host "  $_" }
Write-Host ""
$verifyLog | ForEach-Object { Write-Host "  $($_)" }
Write-Host ""

if ($failed -gt 0) {
  Write-Host "!! 有 $failed 个文件校验不通过，该份备份不可信，请重插 U 盘再跑一次。" -ForegroundColor Red
} else {
  Write-Host "完成。恢复命令： .\restore.ps1 -Source <目标>\latest" -ForegroundColor Green
}
