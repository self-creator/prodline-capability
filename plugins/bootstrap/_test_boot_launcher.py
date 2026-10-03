# -*- coding: utf-8 -*-
"""引导器（`boot_launcher_replica.py`）的**通用化**回归测试。

── 为什么需要它（这是"换机/换剧"真正的断点之一）────────────────────────
引导器原本把**项目根**与**默认启动参数**（队列名 / 剧本相对路径 / 画风）写死在
文件里。两重后果：
  ① 能力仓库（本应是**通用产品**）里带着某部剧的项目路径与业务参数 ——
     既是内容耦合，也是一条实实在在的**外泄面**（每次推送都会把它送到远端）。
  ② 换剧/换机时它必然失效，而它恰好是**产线生命线的唯一入口**：
     引导器起不来 = WebUI 与队列都起不来，且计划任务的 stderr 常常没人看。

现在项目根与默认参数都外置：
    项目根  = 环境变量 `PRODLINE_PROJECT` → 同目录 `project.txt` → **报错**
    默认参数 = `<项目根>/产线/_project_data/boot.json` → **缺就报错**

── 本测试怎么跑 ─────────────────────────────────────────────────
**以真实调用方式跑**（子进程 `python <引导器> <args>`），在一个临时"部署"里放：
    · 引导器本体（从本仓库 `cp` 过去）
    · `project.txt`（或由环境变量提供）
    · 一个**假的** `产线/_restart_service.py` —— 它把收到的 `sys.argv[1:]` 落盘，
      于是"引导器到底给下游传了什么参数"变成可核对的事实。
    · `产线/_project_data/boot.json`

这样一个进程都不用碰生产：既不启动服务，也不读真实项目。

⚠ 本文件**自己也不得出现内容串**（剧名/角色名/真实队列名/真实剧本名）。
   判据里用的全是合成值（`demo-*.json` / `剧本示例.md` / `示例风格`）。

用法：python _test_boot_launcher.py
退出码：0 = 通过 ｜ 1 = 失败
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSET = ROOT / "plugins" / "infra-ops" / "boot_launcher_replica.py"

OK = 0
BAD = 0
FAILS: list[str] = []


def ck(label: str, cond: bool, detail: str = "") -> None:
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ✓ {label}")
    else:
        BAD += 1
        FAILS.append(label)
        print(f"  ✗ {label}" + (f"　{detail}" if detail else ""))


# 假的 `_restart_service.py`：把收到的参数落盘，并提供引导器会调用的 `log_keeper`。
FAKE_SERVICE = '''# -*- coding: utf-8 -*-
import json, sys
from pathlib import Path
_OUT = Path(__file__).with_name("_got_argv.json")
_LOG = Path(__file__).with_name("_keeper.log")


def log_keeper(msg):
    try:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\\n")
    except OSError:
        pass


def main():
    _OUT.write_text(json.dumps(sys.argv[1:], ensure_ascii=False), encoding="utf-8")
    return 0
'''

# 默认参数的**合成**值（不是真实队列/剧本名）。
DEMO = [["--queue", "demo-queue.json"],
        ["--script", "demo-script.md"],
        ["--style-hint", "示例风格"]]


def build_deploy(base: Path, *, with_project_txt: bool = True,
                 project_ok: bool = True, boot_json=DEMO) -> Path:
    """搭一个临时"部署"：返回引导器路径。"""
    dep = base / "h3-service-boot"
    dep.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ASSET, dep / "boot.py")
    proj = base / "fake-project"
    (proj / "产线" / "_project_data").mkdir(parents=True, exist_ok=True)
    (proj / "产线" / "_restart_service.py").write_text(FAKE_SERVICE, encoding="utf-8")
    if boot_json is not None:
        (proj / "产线" / "_project_data" / "boot.json").write_text(
            json.dumps({"defaults": boot_json}, ensure_ascii=False), encoding="utf-8")
    if with_project_txt:
        target = proj if project_ok else (base / "no-such-dir")
        (dep / "project.txt").write_text(str(target) + "\n", encoding="utf-8")
    return dep / "boot.py"


def run_boot(launcher: Path, args: list[str], env_extra: dict | None = None,
             proj_dir: Path | None = None):
    """以**真实方式**跑引导器（子进程），返回 `(rc, got_argv 或 None, stderr)`。"""
    env = dict(os.environ)
    env.pop("PRODLINE_PROJECT", None)          # 隔离：不让宿主环境干扰
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([sys.executable, str(launcher)] + args,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=120)
    base = proj_dir or (launcher.parent.parent / "fake-project")
    got_file = base / "产线" / "_got_argv.json"
    got = None
    if got_file.exists():
        try:
            got = json.loads(got_file.read_text(encoding="utf-8"))
        except ValueError:
            got = None
    return p.returncode, got, (p.stderr or "")


def has_pair(argv: list[str], flag: str, value: str) -> bool:
    return any(argv[i] == flag and i + 1 < len(argv) and argv[i + 1] == value
               for i in range(len(argv)))


def main() -> int:
    if not ASSET.exists():
        print(f"✗ 缺被测文件：{ASSET}")
        return 1

    with tempfile.TemporaryDirectory(prefix="boottest_") as td:
        t = Path(td)

        # ---- 1) 基线：无参数 ⇒ 三条默认参数全部补上 ----
        print("\n[1] 基线：引导器只传默认参数")
        d1 = t / "c1"
        d1.mkdir()
        lc = build_deploy(d1)
        rc, got, err = run_boot(lc, [])
        ck("跑得起来（rc=0）", rc == 0, f"rc={rc} {err[:200]}")
        ck("下游收到的参数 = 三条默认值（通用件仍能还原原行为）",
           got is not None and all(has_pair(got, f, v) for f, v in DEMO),
           str(got))

        # ---- 2) `--ensure`（计划任务的真实调用方式）⇒ 默认值**不能被丢掉** ----
        print("\n[2] `--ensure`：计划任务每次都这么调")
        rc, got, err = run_boot(lc, ["--ensure"])
        ck("rc=0", rc == 0, f"rc={rc}")
        ck("`--ensure` 被原样透传，且三条默认值**都**在（曾经的洞：整表判断会整表丢掉）",
           got is not None and "--ensure" in got
           and all(has_pair(got, f, v) for f, v in DEMO), str(got))

        # ---- 3) 部分覆盖：只传 `--queue` ⇒ 其余默认值**仍要补** ----
        print("\n[3] 部分覆盖：`--queue other.json`")
        rc, got, err = run_boot(lc, ["--queue", "other.json"])
        ck("rc=0", rc == 0, f"rc={rc}")
        ck("调用方给的 `--queue` 生效（没被默认值顶回去）",
           got is not None and has_pair(got, "--queue", "other.json"), str(got))
        ck("★ 但 `--script` 与 `--style-hint` **仍然补上**"
           "（部分覆盖 = 静默丢默认值，是本文件头注释里点名的那个洞）",
           got is not None and has_pair(got, "--script", DEMO[1][1])
           and has_pair(got, "--style-hint", DEMO[2][1]), str(got))
        ck("默认的 `--queue` **没有**同时出现（不重复打架）",
           got is not None and not has_pair(got, "--queue", DEMO[0][1]), str(got))

        # ---- 4) `--no-queue` / `--status` ⇒ 有意不起队列 ----
        for flag in ("--no-queue", "--status"):
            rc, got, err = run_boot(lc, [flag])
            ck(f"`{flag}` ⇒ **不补** `--queue`（那是「这次别起队列」的意思）",
               rc == 0 and got is not None and not has_pair(got, "--queue", DEMO[0][1]),
               str(got))
            ck(f"`{flag}` ⇒ 其余默认值仍然补上（只是不起队列，不是丢掉全部默认值）",
               got is not None and has_pair(got, "--script", DEMO[1][1]), str(got))

        # ---- 5) 项目根解析：环境变量优先于 project.txt ----
        print("\n[5] 项目根解析优先级")
        elsewhere = t / "elsewhere"
        (elsewhere / "产线" / "_project_data").mkdir(parents=True)
        (elsewhere / "产线" / "_restart_service.py").write_text(FAKE_SERVICE, encoding="utf-8")
        (elsewhere / "产线" / "_project_data" / "boot.json").write_text(
            json.dumps({"defaults": [["--style-hint", "env-wins"]]}, ensure_ascii=False),
            encoding="utf-8")
        d5 = t / "c5"
        d5.mkdir()
        lc5 = build_deploy(d5)
        rc, got, err = run_boot(lc5, [], env_extra={"PRODLINE_PROJECT": str(elsewhere)},
                                proj_dir=elsewhere)
        ck("环境变量 `PRODLINE_PROJECT` **优先于**同目录 `project.txt`",
           rc == 0 and got is not None and has_pair(got, "--style-hint", "env-wins"),
           f"rc={rc} {got}")

        # ---- 6) fail-closed 三连：给不出项目根 / 指错地方 / 缺默认参数 ----
        print("\n[6] fail-closed：配置不完整时必须**吵着不启动**，不许静默降级")
        d6 = t / "c6"
        d6.mkdir()
        lc6 = build_deploy(d6, with_project_txt=False)     # 既无 project.txt 也无环境变量
        rc, got, err = run_boot(lc6, [])
        ck("无 `project.txt` 且无环境变量 ⇒ **非 0 退出**",
           rc != 0, f"rc={rc}")
        ck("⇒ 而且**没有启动下游服务**（`got` 必须为空：不是先起了再说）",
           got is None, str(got))
        ck("⇒ 报错里说清了解法（写 project.txt 或设环境变量），不是一句「失败」",
           "project.txt" in err or "PRODLINE_PROJECT" in err, err[:160])
        ck("⇒ 失败也**落了文件**（计划任务下 stderr 常常没人看）",
           (lc6.parent / "_boot_error.log").exists())

        d7 = t / "c7"
        d7.mkdir()
        lc7 = build_deploy(d7, project_ok=False)           # project.txt 指向不存在的目录
        rc, got, err = run_boot(lc7, [])
        ck("`project.txt` 指向**不存在**的目录 ⇒ 非 0 退出且不启动下游（不猜路径）",
           rc != 0 and got is None, f"rc={rc}")

        d8 = t / "c8"
        d8.mkdir()
        lc8 = build_deploy(d8, boot_json=None)             # 缺 boot.json
        rc, got, err = run_boot(lc8, [])
        ck("缺 `boot.json` ⇒ 非 0 退出（**不静默用空默认值** ——"
           " 丢 `--script` 会让「静帧声明」失去剧本真值源，退化成伪声明）",
           rc != 0 and got is None, f"rc={rc} {err[:120]}")

        for bad, why in (
            ([], "空数组"),
            ([["--queue"]], "元素只有一项（形不成 参数名/值 对）"),
            ([["--queue", ""]], "值是空串"),
            ([["--queue", 7]], "值不是字符串"),
        ):
            d9 = t / f"c9_{abs(hash(why)) % 9999}"
            d9.mkdir()
            lc9 = build_deploy(d9, boot_json=bad)
            rc, got, err = run_boot(lc9, [])
            ck(f"`boot.json` 的 `defaults` {why} ⇒ 非 0 退出",
               rc != 0 and got is None, f"rc={rc}")

        # ---- 7) 反向自检：本仓库这份资产**自己**不含项目内容 ----
        #     ⭐ 这是本轮的**目的**本身：能力仓库不该带剧的项目路径与业务参数。
        #     ⚠ 用 **AST 扫字符串常量**，不扫原文 —— 注释/文档字符串里的**举例**
        #       不是真实引用（用正则扫原文会把示例当引用，两向都会错）。
        print("\n[7] 反向自检：资产本身必须是通用件")
        src = ASSET.read_text(encoding="utf-8")
        tree = ast.parse(src)
        # ⚠ **先摘掉文档字符串**：文档里写"形如 {"defaults": [...队列名…]}" 是在
        #   说明格式，不是真实引用。不排除它就会把文档举例当成内容耦合（假红）。
        docs = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                body = getattr(node, "body", [])
                if (body and isinstance(body[0], ast.Expr)
                        and isinstance(body[0].value, ast.Constant)
                        and isinstance(body[0].value.value, str)):
                    docs.add(id(body[0].value))
        lits = [n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and id(n) not in docs]
        # 允许的字符串常量：文件名/环境变量名/参数名，不含任何项目业务值。
        _SUSPECT = (".json", "编剧", "卡通", "剧本", "参考音", "成片", "配音")
        # ⚠ 白名单（2026-10-03 修假红）：`comfyui_keepalive.json` 是 **launcher 自身的
        #   配置文件名**（服务保活配置，与任何剧无关），只是**恰好以 `.json` 结尾**
        #   就被 `_SUSPECT` 命中 ⇒ 全量回归里唯一一条假红。它不是项目业务值。
        #   白名单必须**逐条写出全名**，不能放宽成"任何 json 都放过"（那等于取消本判据）。
        _ALLOW_JSON = ("boot.json", "comfyui_keepalive.json")
        dirty = [s for s in lits
                 if any(k in s for k in _SUSPECT) and s not in _ALLOW_JSON]
        ck("资产里的**字符串常量**不含项目业务值"
           "（队列/剧本/画风/素材路径 —— 用 AST 扫常量，扫的是真引用不是注释举例）",
           not dirty, f"命中 {dirty[:4]}")
        ck("资产里的字符串常量**没有**本机盘符式路径（`D:` 开头 / 含 `project`）",
           not [s for s in lits
                if re.search(r"^[A-Za-z]:[\\/]", s) or "\\project" in s or "/project" in s],
           "路径必须由 project.txt / 环境变量给出")
        ck("⭐ 默认参数的唯一来源是**项目侧** `boot.json`（资产只负责找到并读）",
           "boot.json" in src and "_project_data" in src)
        ck("⭐ 项目根只能由 `project.txt` 或环境变量给出（外部输入是显式的）",
           "project.txt" in src and "PRODLINE_PROJECT" in src)

    print(f"\n通过 {OK} ／ 失败 {BAD}")
    if FAILS:
        print("失败项：")
        for x in FAILS:
            print("  · " + x)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
