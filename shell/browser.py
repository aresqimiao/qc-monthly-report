"""找浏览器并以「应用窗口」模式打开本机服务。

优先级（都能跑就用前面的）：

1. 程序目录下随包携带的浏览器 —— `browser\\...\\chrome.exe`
   这是给 Win7 客户的正式做法：Chrome 109 是最后一个支持 Win7 的版本，
   便携版不写注册表、不需要管理员权限。
2. 程序目录下 `browser.txt` 里手写的 exe 路径（现场想指定别的浏览器时用）
3. 系统已装的 Chrome（Program Files / Program Files (x86) / LOCALAPPDATA）
4. 系统 Edge（Win10/11 客户机基本都有）
5. 都没有 → 交给系统默认浏览器打开（会带地址栏，但功能不受影响）

用 `--app=` 启动，窗口没有地址栏、标签栏，观感与独立程序基本一致。
"""
from __future__ import annotations

import os
import subprocess
import webbrowser

from core.paths import APP_DIR, DATA_DIR

# 便携版解包后的常见层级，按「越浅越可能」的顺序找
_PORTABLE_DIRS = (
    "",
    "browser",
    "browser/App/Chrome-bin",
    "browser/Application",
    "browser/chrome-win32",
    "browser/chrome-win64",
    "browser/GoogleChromePortable/App/Chrome-bin",
    "runtime/browser",
    "runtime/browser/App/Chrome-bin",
)

_NAMES = ("chrome.exe", "msedge.exe", "360chrome.exe", "360ChromeX.exe", "QQBrowser.exe")


def _system_candidates() -> list:
    """系统已装浏览器的常见位置。环境变量可能不存在，一律兜住。"""
    out = []
    for env, tail in (
        ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
        ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
        ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
        ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
        ("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
        ("LOCALAPPDATA", r"Microsoft\Edge\Application\msedge.exe"),
    ):
        base = os.environ.get(env)
        if base:
            out.append(os.path.join(base, tail))
    return out


def _manual_path() -> str:
    """browser.txt：一行一个 exe 路径，现场可用来指定任意浏览器。"""
    p = os.path.join(APP_DIR, "browser.txt")
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip().strip('"')
                if s and not s.startswith("#") and os.path.isfile(s):
                    return s
    except Exception:
        pass
    return ""


def find_browser() -> str:
    """返回可直接执行的浏览器路径，找不到返回空串。"""
    manual = _manual_path()
    if manual:
        return manual
    for rel in _PORTABLE_DIRS:
        base = os.path.join(APP_DIR, *rel.split("/")) if rel else APP_DIR
        for name in _NAMES:
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    for p in _system_candidates():
        if os.path.isfile(p):
            return p
    return ""


def _profile_dir() -> str:
    """独立 user-data-dir：不碰客户自己的浏览器配置，也避免"已有实例"导致参数失效。"""
    d = os.path.join(DATA_DIR, "_browser")
    os.makedirs(d, exist_ok=True)
    return d


def open_window(url: str, width: int = 1400, height: int = 900) -> dict:
    """打开界面。返回 {mode, exe, pid} 供日志与「关窗检测」使用。"""
    exe = find_browser()
    if not exe:
        webbrowser.open(url)
        return {"mode": "default-browser", "exe": "", "pid": 0}

    args = [
        exe,
        "--app=" + url,
        "--window-size=%d,%d" % (width, height),
        "--user-data-dir=" + _profile_dir(),
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,MediaRouter",
        "--lang=zh-CN",
    ]
    # Chrome 系在 --app 模式下会忽略一部分启动参数，直接起进程更可控
    kwargs = dict(close_fds=True, stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == "nt":
        # DETACHED_PROCESS：启动器退出后浏览器窗口仍留在前台
        kwargs["creationflags"] = 0x00000008
    try:
        p = subprocess.Popen(args, **kwargs)
        # pid 交给服务端：关窗检测用它区分「页面跳转」和「真的关掉浏览器」。
        # proc 一并交出去：wait() 持有的是进程句柄，即使 Windows 复用了 pid，
        # 等待的仍是当初启动的那个进程，比按 pid 轮询可靠（V1.01）。
        return {"mode": "app-window", "exe": exe, "pid": int(getattr(p, "pid", 0) or 0),
                "proc": p}
    except OSError:
        # 便携版偶尔会因为目录权限起不来，退回系统默认浏览器，至少界面能打开
        webbrowser.open(url)
        return {"mode": "default-browser", "exe": exe, "pid": 0}
