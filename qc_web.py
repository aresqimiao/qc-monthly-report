"""检验科室内质控月报工具 —— 浏览器壳版入口（V0.46）。

和桌面版（main.py）的区别只有「窗口」这一层：
  桌面版：pywebview 建窗，界面通过 js_api 直接调 Python
  本文件：起一个只监听 127.0.0.1 的本地服务，再用浏览器以应用窗口打开

业务代码 api.py / core/ 完全共用，界面 ui/ 也完全共用。
这样就不再依赖 WebView2 与 pythonnet，可以随 Python 3.8 打包到 Win7 32 位。

用法：
    qcweb.exe                 正常启动（双击）
    qcweb.exe --no-browser    只起服务，自己开浏览器访问（调试用）
    qcweb.exe --port 8899     指定端口
    qcweb.exe --selftest      无界面自检，结果写 data/selftest.txt
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import traceback
import urllib.request

APP_TITLE = "检验科室内质控月报"

DEFAULT_PORT = 8765
PORT_TRIES = 40

# 随包浏览器以 xz 分卷形式交付（V0.50 起）：Chromium 109 解压后 192 MB，
# 直接放进 zip 要占 100 MB 左右；用 LZMA2 + x86 预处理后只有 66 MB，
# 再切成每卷 45 MB 以下，医院 OA 的单附件上限（常见 50 MB）就能过关。
BROWSER_PAYLOAD = "browser.tar.xz"
_PART_RE = re.compile(r"^browser\.tar\.xz\.(\d{3})$")

# 打包成 --windowed 后没有控制台，stdout 为 None，任何 print 都会抛异常
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")


def log(msg: str) -> None:
    try:
        from core.paths import DATA_DIR
        os.makedirs(DATA_DIR, exist_ok=True)
        import datetime as d
        with open(os.path.join(DATA_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (d.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def msgbox(text: str, title: str = APP_TITLE, style: int = 0x40) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, style)
    except Exception:
        print(text)


def _port_file() -> str:
    from core.paths import DATA_DIR
    return os.path.join(DATA_DIR, ".webport")


def _read_port() -> int:
    try:
        with open(_port_file(), encoding="utf-8") as f:
            return int(f.read().strip())
    except Exception:
        return 0


def _write_port(port: int) -> None:
    try:
        with open(_port_file(), "w", encoding="utf-8") as f:
            f.write(str(port))
    except Exception:
        pass


class _ChainedReader(object):
    """把 browser.tar.xz.001/002… 首尾相接读成一个连续流，供 tarfile 解压。

    分卷是按字节切的，单独任何一卷都不是完整的 xz 流，必须按序连读；
    tarfile 只会顺序读，所以这里只要实现 read(n) 就够了。
    """

    def __init__(self, paths):
        self._paths = list(paths)
        self._i = 0
        self._f = None

    def _next(self) -> bool:
        if self._f is not None:
            self._f.close()
        self._f = None
        if self._i >= len(self._paths):
            return False
        self._f = open(self._paths[self._i], "rb")
        self._i += 1
        return True

    def read(self, size=-1):
        if size is not None and size >= 0:
            buf = []
            need = size
            while need > 0:
                if self._f is None and not self._next():
                    break
                chunk = self._f.read(need)
                if chunk:
                    buf.append(chunk)
                    need -= len(chunk)
                elif not self._next():
                    break
            return b"".join(buf)
        out = []
        while True:
            chunk = self.read(1 << 20)
            if not chunk:
                return b"".join(out)
            out.append(chunk)


def _browser_parts(app_dir: str) -> list:
    """找出交付目录里的浏览器分卷（或单卷），按序号排好返回。"""
    single = os.path.join(app_dir, BROWSER_PAYLOAD)
    if os.path.isfile(single):
        return [single]
    try:
        names = [n for n in os.listdir(app_dir) if _PART_RE.match(n)]
    except OSError:
        return []
    if not names:
        return []
    names.sort()
    nums = [int(_PART_RE.match(n).group(1)) for n in names]
    # 缺卷就整包不用：半套浏览器比没有浏览器更难排查
    if nums != list(range(1, len(nums) + 1)):
        log("浏览器分卷不连续（找到 %s），跳过自动解压" % ", ".join(names))
        return []
    return [os.path.join(app_dir, n) for n in names]


def _extract_browser(parts: list) -> None:
    """把分卷解到 browser\\。先解到 browser.tmp，成功后再改名，避免半截目录被当成可用。"""
    import shutil
    import tarfile
    import time

    from core.paths import APP_DIR
    dest = os.path.join(APP_DIR, "browser")
    tmp = dest + ".tmp"
    if os.path.isdir(tmp):
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    t0 = time.time()
    n = 0
    with tarfile.open(fileobj=_ChainedReader(parts), mode="r|xz") as tar:
        for m in tar:
            name = (m.name or "").replace("\\", "/")
            if name.startswith("./"):
                name = name[2:]
            # 归档里只认 browser/ 前缀，别的一律不落地（防目录穿越）
            if not name.startswith("browser/") or m.isdir():
                continue
            rel = name[len("browser/"):]
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                continue
            target = os.path.join(tmp, *rel.split("/"))
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            src = tar.extractfile(m)
            if src is None:
                continue
            with open(target, "wb") as f:
                shutil.copyfileobj(src, f, 1 << 20)
            n += 1
    if not os.path.isfile(os.path.join(tmp, "chrome.exe")):
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("浏览器分卷解出 %d 个文件，但缺少 chrome.exe" % n)
    if os.path.isdir(dest):
        shutil.rmtree(dest, ignore_errors=True)
    os.replace(tmp, dest)
    log("随包浏览器已解压：%d 个文件，用时 %.1f 秒" % (n, time.time() - t0))


def _close_notice() -> None:
    """解压完把「正在解压」提示框关掉（按标题找窗口，最多等 10 秒）。"""
    try:
        import ctypes
        import time
        u = ctypes.windll.user32
        for _ in range(100):
            hwnd = u.FindWindowW(None, APP_TITLE)
            if hwnd:
                u.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE
                return
            time.sleep(0.1)
    except Exception:
        pass


def _extract_browser_with_notice(parts: list) -> None:
    """解压期间显示提示框：老机器上解 192 MB 要几十秒，没有任何反馈会被当成卡死。"""
    import threading
    box = {}
    done = threading.Event()

    def _work():
        try:
            _extract_browser(parts)
        except Exception:
            box["error"] = traceback.format_exc()
        finally:
            done.set()
            _close_notice()

    th = threading.Thread(target=_work)
    th.daemon = True
    th.start()
    msgbox("首次启动：正在解压随包携带的浏览器（约 200 MB）。\n\n"
           "通常 10～60 秒，完成后本提示会自动关闭。\n"
           "期间请不要重复双击本程序。", APP_TITLE, 0x40)
    th.join()
    if box.get("error"):
        raise RuntimeError(box["error"])


def _ensure_browser(app_dir: str, force: bool = False) -> None:
    """没有可用浏览器时，把随包分卷解压出来（只做一次）。

    先看系统里有没有 Chrome/Edge：有就直接用，绝不白白解压 192 MB。
    force=True（--extract-browser 或环境变量 QC_EXTRACT_BROWSER=1）时忽略系统浏览器。
    """
    # 排障开关：设 QC_EXTRACT_BROWSER=1 时忽略系统浏览器，强制解压随包分卷
    force = force or os.environ.get("QC_EXTRACT_BROWSER", "").strip() not in ("", "0")
    if not force:
        try:
            from shell.browser import find_browser
            if find_browser():
                return
        except Exception:
            pass
    parts = _browser_parts(app_dir)
    if not parts:
        return
    log("未找到可用浏览器，解压随包分卷（%d 卷）：%s"
        % (len(parts), ", ".join(os.path.basename(p) for p in parts)))
    try:
        _extract_browser_with_notice(parts)
    except Exception:
        log("解压随包浏览器失败：\n" + traceback.format_exc())
        msgbox("解压随包携带的浏览器失败，界面可能无法自动打开。\n\n"
               "请确认：\n"
               "  · 程序目录可写（不要放在 C:\\Program Files）\n"
               "  · 磁盘剩余空间不少于 300 MB\n"
               "  · 分卷文件完整（browser.tar.xz.001、.002 …）\n\n"
               "详细信息见 data\\error.log。", APP_TITLE, 0x10)


def _on_browser_exit(proc, srv) -> None:
    """浏览器主进程退出（关窗）即收掉本地服务。

    Popen.wait() 持有进程句柄，等的是当初启动的那个进程；即使 Windows 复用了
    pid，也不会像「按 pid 轮询」那样把别的进程当成浏览器。前端 beacon 只是
    快速通道，这条才是关窗退出的主路径。
    """
    try:
        proc.wait()
    except Exception:
        pass
    try:
        log("浏览器主进程已退出，服务随之停止")
        srv.shutdown()
    except Exception:
        pass


def _ping(port: int) -> bool:
    """判断端口上跑的是不是本工具的实例，避免把别的程序当自己人。"""
    if not port:
        return False
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/api/ping" % port,
                                     headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=2) as r:
            data = json.loads(r.read(400).decode("utf-8"))
        return bool(data.get("ok")) and "port" in data
    except Exception:
        return False


def _free_port(start: int) -> int:
    """从 start 开始找一个真正能绑定的端口。

    不用 allow_reuse_address，所以「能 bind」就等于「没人占」，
    比先探测再绑定稳妥（中间不会被别人抢走）。
    """
    for i in range(PORT_TRIES):
        p = start + i
        if p > 65535:
            break
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("找不到可用端口（已试 %d～%d）" % (start, start + PORT_TRIES))


def screen_size() -> tuple:
    try:
        import ctypes
        u = ctypes.windll.user32
        return u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    except Exception:
        return 1440, 900


def _arg_value(argv, key: str) -> str:
    if key in argv:
        i = argv.index(key)
        if i + 1 < len(argv):
            return argv[i + 1]
    for a in argv:
        if a.startswith(key + "="):
            return a.split("=", 1)[1]
    return ""


def run() -> int:
    from core.paths import ensure_dirs
    ensure_dirs()

    argv = sys.argv[1:]
    want_port = _arg_value(argv, "--port")
    no_browser = "--no-browser" in argv
    # --keep：服务不随浏览器关闭而退出（演示 / 排查接口时用，正常双击不需要）
    keep = "--keep" in argv

    # --extract-browser：只把随包浏览器解压出来然后退出（排障 / 预装用）
    if "--extract-browser" in argv:
        from core.paths import APP_DIR
        _ensure_browser(APP_DIR, force=True)
        return 0

    # ---- 随包浏览器：只有系统里找不到 Chrome/Edge 时才解压分卷（一次性）
    if not no_browser:
        from core.paths import APP_DIR
        _ensure_browser(APP_DIR)

    # ---- 已有实例：直接把浏览器指过去，不再起第二个服务
    old = _read_port()
    if old and old != int(want_port or 0) and _ping(old):
        url = "http://127.0.0.1:%d/" % old
        log("复用已在运行的服务 %s" % url)
        if not no_browser:
            from shell import browser
            sw, sh = screen_size()
            browser.open_window(url, max(1000, min(1500, int(sw * 0.86))),
                                max(660, min(960, int(sh * 0.88))))
        return 0

    # ---- 起服务
    from api import Api
    from shell import httpd

    if want_port:
        port = int(want_port)
    else:
        port = _free_port(DEFAULT_PORT)
    api = Api()
    srv = httpd.start(api, port, keep_alive=keep)
    port = srv.server_port
    _write_port(port)
    url = "http://127.0.0.1:%d/" % port
    log("启动浏览器壳 V%s，服务 %s" % (_version(), url))

    if not no_browser:
        from shell import browser
        sw, sh = screen_size()
        info = browser.open_window(url, max(1000, min(1500, int(sw * 0.86))),
                                   max(660, min(960, int(sh * 0.88))))
        # 浏览器是先起服务、后开窗，所以 pid 只能回填给服务端
        srv.browser_pid = int(info.get("pid") or 0)
        srv.pid_seen_alive = bool(srv.browser_pid)
        log("浏览器：%s %s pid=%s" % (info.get("mode"), info.get("exe") or "(系统默认)",
                                    srv.browser_pid))
        if info.get("mode") == "default-browser":
            log("未找到 Chrome/Edge，已交给系统默认浏览器；建议放置便携版到 browser\\ 目录")
        # V1.01：持有浏览器进程句柄，关窗即收服务，不依赖前端通知是否送达。
        # 走系统默认浏览器时拿不到 proc，此时由 httpd 的进程探测/闲置兜底负责。
        if info.get("proc") is not None and not keep:
            threading.Thread(target=_on_browser_exit, args=(info["proc"], srv),
                             daemon=True, name="qc-browser-wait").start()

    try:
        srv.serve_thread.join()
    except KeyboardInterrupt:
        srv.shutdown()
    log("服务已停止")
    try:
        os.remove(_port_file())
    except OSError:
        pass
    return 0


def _version() -> str:
    try:
        from core import config
        return config.load().get("version") or "?"
    except Exception:
        return "?"


def main() -> None:
    argv = sys.argv[1:]
    if "--selftest" in argv:
        from main import run_selftest
        sys.exit(run_selftest())
    try:
        sys.exit(run())
    except Exception:
        detail = traceback.format_exc()
        log("启动失败：\n" + detail)
        msgbox("启动失败，详细信息已写入 data\\error.log：\n\n" + detail[-900:], APP_TITLE, 0x10)
        sys.exit(1)


if __name__ == "__main__":
    main()
