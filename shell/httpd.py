"""本地 HTTP 服务：把 api.Api 的方法暴露成 /api/<name>，并托管 ui/ 静态页面。

设计约束（为什么要自己写，而不用 Flask）：

1. 只用标准库 —— Win7 32 位那条路要用 Python 3.8 打包，Flask 3.x 要求 3.9+，
   而标准库 http.server 从 3.8 到 3.13 行为一致，打包也不会有隐藏 import。
2. 只监听 127.0.0.1 —— 检验科机器要求纯单机、不能有网络，服务不对外暴露端口。
3. 文件上传走「原始字节流 + 文件名放查询串」—— 不是 multipart。浏览器 fetch
   直接把 File 当 body 发，服务端边读边写盘，几百 MB 的导出文件也不会把内存撑爆。
4. 生命周期跟浏览器绑定 —— 关掉窗口触发 beforeunload → /api/bye，8 秒内没有新
   请求就退出进程；另有闲置兜底，不会留下僵尸进程占着数据库。
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import edition as ed
from core import license as lic
from core.paths import APP_DIR, DATA_DIR, UI_DIR, ensure_dirs

# 上传落脚点：导入的质控表、院徽都先到这里，再由 api 层照常处理
UPLOAD_DIR = os.path.join(DATA_DIR, "_upload")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}


def _log(msg: str) -> None:
    """服务端日志进 data/error.log，和桌面版共用同一个排障文件。"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _join_safe(root: str, rel: str) -> str:
    """把 URL 路径拼到 root 下，越界（../）一律返回空串。"""
    rel = urllib.parse.unquote(rel or "/").replace("\\", "/").lstrip("/")
    if not rel:
        return ""
    p = os.path.normpath(os.path.join(root, rel))
    root = os.path.normpath(root)
    if p == root or p.startswith(root + os.sep):
        return p
    return ""


def _upload_dir() -> str:
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    return UPLOAD_DIR


def clean_uploads(days: int = 7) -> int:
    """清掉过期的上传副本。导入完成后原件已在 exports/data 里，这些只是中转。"""
    d = _upload_dir()
    cut = time.time() - days * 86400
    n = 0
    for f in os.listdir(d):
        p = os.path.join(d, f)
        try:
            if os.path.isfile(p) and os.path.getmtime(p) < cut:
                os.remove(p)
                n += 1
        except OSError:
            continue
    return n


def first_page() -> str:
    """首屏由授权状态决定：过期或码不对就停在激活页，跟桌面版一致。

    普通版是开源线、不校验授权，永远直接进主界面；只有高级版会被激活页拦住。
    """
    try:
        if ed.is_basic():
            return "index.html"
        st = lic.status()
        if st.get("mode") in ("expired", "invalid"):
            return "activate.html"
    except Exception:
        pass
    return "index.html"


# 页面里插一个记号，前端据此知道「自己跑在浏览器壳里」。
# 为什么不按 location.protocol 判断：桌面版把本地文件交给 pywebview，
# pywebview 默认用内置 http server 托管，协议同样是 http:，两种运行方式分不开。
# 桌面版读的是磁盘上的原文件，不经过这里，所以永远没有这个记号。
_SHELL_MARK = b"<script>window.__QC_SHELL__=1;</script>"


def _mark_shell(data: bytes) -> bytes:
    """把记号插进 <head> 里；结构异常时依次退到 </head>、<body>、文件开头。"""
    low = data.lower()
    for tag in (b"<head>", b"<head ", b"<body>", b"<body "):
        i = low.find(tag)
        if i >= 0:
            j = low.find(b">", i)
            if j >= 0:
                return data[:j + 1] + _SHELL_MARK + data[j + 1:]
    i = low.find(b"</head>")
    if i >= 0:
        return data[:i] + _SHELL_MARK + data[i:]
    return _SHELL_MARK + data


def _pid_alive(pid: int) -> bool:
    """浏览器主进程还在不在。pid 为 0 或查询失败时按「不确定」处理 → 返回 False。"""
    if not pid:
        return False
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        # Win7 起 PROCESS_QUERY_LIMITED_INFORMATION 可用；老系统退回 0x400
        h = 0
        for access in (0x1000, 0x400):
            h = k32.OpenProcess(access, False, int(pid))
            if h:
                break
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


class QCServer(ThreadingHTTPServer):
    """带实例状态的服务：记录最后一次活动时间，供看门狗判断要不要退出。"""

    daemon_threads = True
    # Windows 上 SO_REUSEADDR 会让两个进程同时绑定同一端口，
    # 单实例检测会失效，所以显式关掉。
    allow_reuse_address = False
    # 标准库默认只有 5。浏览器跳页时同时开好几条连接、再叠加页内的并发接口，
    # 超出 5 条的那部分会被内核挂起排队，Windows 上表现为 0.5–1 秒的「莫名一顿」。
    # 实测 16 条并发时最慢一个要等 528 ms，32 条时 1035 ms；调到 128 后消失。
    request_queue_size = 128

    def __init__(self, addr, handler, api, keep_alive=False, browser_pid=0):
        ThreadingHTTPServer.__init__(self, addr, handler)
        self.api = api
        self.keep_alive = keep_alive
        self.last_seen = time.time()
        self.closing_at = 0.0
        self.stop_flag = threading.Event()
        self.requests = 0
        self.serve_thread = None
        # 正在处理的请求数：生成月报可能跑几十秒，这期间绝不能退
        self.active = 0
        self._active_lock = threading.Lock()
        # 浏览器主进程 pid：bye 到期时用它区分「真关窗」和「页面跳转」
        self.browser_pid = int(browser_pid or 0)
        # 该 pid 曾确认存活。启动瞬间 pid 可能尚未就绪，不能凭一次查询失败判关窗。
        self.pid_seen_alive = False

    def touch(self) -> None:
        self.last_seen = time.time()
        self.requests += 1
        # 关键：任何一次请求都说明页面还活着，撤销「疑似关闭」标记。
        # 否则页面之间跳转时 beforeunload 发的 bye 会一直挂着，
        # 之后只要页面静默超过宽限期，服务就自己退了（V0.42 的 bug）。
        if self.closing_at:
            self.closing_at = 0.0

    def set_closing(self) -> None:
        if not self.closing_at:
            self.closing_at = time.time()

    def enter(self) -> None:
        with self._active_lock:
            self.active += 1

    def leave(self) -> None:
        with self._active_lock:
            if self.active > 0:
                self.active -= 1


class Handler(BaseHTTPRequestHandler):
    server_version = "QCWeb/1.0"
    # HTTP/1.1 下每个响应都必须带 Content-Length，本文件所有分支都遵守
    protocol_version = "HTTP/1.1"
    # 浏览器崩溃 / 用户强杀时，残留的长连接不该把线程一直占着
    timeout = 120
    # 头和体是两次 write，默认会走 Nagle 算法等对端 ACK，回环上偶尔多出几十毫秒
    disable_nagle_algorithm = True

    # ------------------------------------------------------------ 基础设施
    def log_message(self, fmt, *args):  # noqa: A003
        return  # 不往 stderr 写，访问日志另有需要再开

    def _local(self) -> bool:
        """只接受本机回环连接，防止局域网内别人访问到这台机器的质控数据。"""
        try:
            host = self.client_address[0]
        except Exception:
            return False
        return host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store",
              extra=None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _not_modified(self, etag: str) -> None:
        """静态资源没变：只回一个 304，浏览器直接用缓存，省掉重新传输与重新解析。"""
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _text(self, code: int, text: str) -> None:
        self._send(code, text.encode("utf-8"), "text/plain; charset=utf-8")

    def _redirect(self, target: str) -> None:
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return b""
        return self.rfile.read(n)

    # ------------------------------------------------------------ 静态页面
    def _static(self, path: str) -> None:
        p = _join_safe(UI_DIR, path)
        if not p or not os.path.isfile(p):
            # 目录式访问 /dataset → /dataset.html
            alt = _join_safe(UI_DIR, path.rstrip("/") + ".html")
            if alt and os.path.isfile(alt):
                p = alt
            else:
                return self._text(404, "页面不存在")
        try:
            st = os.stat(p)
        except OSError as e:
            return self._text(500, "读取失败：%s" % e)
        # 文件名不变、内容随版本变，所以用「修改时间 + 大小」当指纹：
        # 升级后指纹自动变，浏览器不会再拿旧 js/css；没升级就一路 304。
        etag = '"%x-%x"' % (int(st.st_mtime_ns), st.st_size)
        if self.headers.get("If-None-Match") == etag:
            return self._not_modified(etag)
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError as e:
            return self._text(500, "读取失败：%s" % e)
        ext = os.path.splitext(p)[1].lower()
        if ext in (".html", ".htm"):
            data = _mark_shell(data)
        # no-cache = 每次用之前问一句「变了吗」，没变就 304。
        # 不能用 max-age：客户升级后浏览器会继续拿旧界面。
        self._send(200, data, MIME.get(ext, "application/octet-stream"),
                   cache="no-cache", extra={"ETag": etag})

    # ------------------------------------------------------------ 路由
    def do_GET(self):  # noqa: N802
        srv = self.server
        srv.enter()
        try:
            self._get()
        finally:
            srv.leave()

    def _get(self) -> None:
        if not self._local():
            return self._text(403, "只允许本机访问")
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        srv = self.server
        srv.touch()
        if path in ("/", "/index"):
            return self._redirect("/" + first_page())
        if path == "/api/ping":
            return self._json({"ok": True, "port": srv.server_port, "requests": srv.requests})
        if path.startswith("/api/"):
            return self._text(405, "接口请用 POST")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        return self._static(path)

    def do_POST(self):  # noqa: N802
        srv = self.server
        srv.enter()
        try:
            self._post()
        finally:
            srv.leave()

    def _post(self) -> None:
        if not self._local():
            return self._text(403, "只允许本机访问")
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        srv = self.server
        srv.touch()

        if path == "/api/bye":
            self._body()
            srv.set_closing()
            return self._json({"ok": True})

        if path == "/upload":
            return self._upload(url.query)

        if path.startswith("/api/"):
            return self._api(path[5:], url.query)

        return self._text(404, "未知地址")

    # ------------------------------------------------------------ 接口调度
    def _api(self, name: str, query: str) -> None:
        raw = self._body()
        args = []
        kwargs = {}
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                return self._json({"ok": False, "error": "请求内容不是合法 JSON"}, 400)
            if isinstance(payload, dict):
                args = payload.get("args") or []
                kwargs = payload.get("kwargs") or {}
            elif isinstance(payload, list):
                args = payload
        elif query:
            # 方便用浏览器地址栏 / curl 手工排查只读接口
            qs = urllib.parse.parse_qs(query)
            args = qs.get("arg") or []

        api = self.server.api
        fn = getattr(api, name, None)
        if name.startswith("_") or not callable(fn):
            return self._json({"ok": False, "error": "接口不存在：%s" % name}, 404)
        try:
            r = fn(*args, **kwargs)
        except TypeError as e:
            return self._json({"ok": False, "error": "参数不匹配：%s" % e}, 400)
        except Exception as e:  # noqa: BLE001  兜底，api 层已有 guard
            _log("接口 %s 异常：%s" % (name, traceback.format_exc()))
            return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)
        if not isinstance(r, (dict, list)):
            r = {"ok": True, "data": r}
        self._json(r)

    # ------------------------------------------------------------ 文件上传
    def _upload(self, query: str) -> None:
        qs = urllib.parse.parse_qs(query)
        raw_name = (qs.get("name") or ["upload.bin"])[0]
        # 只取文件名部分，挡掉 ..\..\windows\system32 这类路径
        name = os.path.basename(raw_name.replace("\\", "/")) or "upload.bin"
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return self._json({"ok": False, "error": "上传内容为空"}, 400)

        stamp = time.strftime("%Y%m%d_%H%M%S") + "_%03d" % (int(time.time() * 1000) % 1000)
        dst = os.path.join(_upload_dir(), stamp + "_" + name)
        left = n
        try:
            with open(dst, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
        except OSError as e:
            return self._json({"ok": False, "error": "写入失败：%s" % e}, 500)
        if left > 0:
            try:
                os.remove(dst)
            except OSError:
                pass
            return self._json({"ok": False, "error": "上传中断，请重试"}, 400)
        self._json({"ok": True, "path": dst, "name": name,
                    "size": os.path.getsize(dst)})


# 收到 bye 后最多等这么久。浏览器进程还活着时用它兜底，避免异常残留的进程把服务一直挂着
CLOSING_MAX = 180.0


def _watchdog(srv: QCServer, idle_exit: float = 4 * 3600, close_grace: float = 15.0) -> None:
    """看门狗：浏览器真关了就把自己收掉，闲着太久也收掉。

    关窗通知（beforeunload/pagehide → /api/bye）只算快速通道，不是唯一依据。
    旧实现把退出完全挂在这条一次性通知上，实测有两种失效：
      · 随包 Chromium 109 关闭 --app 窗口时通知偶发丢失；
      · 通知到达后，只要再有任何一个请求进来 touch() 就把标记擦掉，
        而浏览器随后退出时不会再发第二次通知 —— 服务永久驻留，占住 data 与 exe。

    现在按三层判定：
      1. 主动探测浏览器进程：曾确认存活、现在查不到 → 窗口已关，直接收服务；
      2. bye 快速通道：宽限期到、浏览器进程已不在 → 收服务；
      3. 拿不到 pid（走了系统默认浏览器）时，才退回闲置超时。

    页面跳转不会误退：跳转期间浏览器进程始终存活，第 1 条不成立；
    新页面的请求也会 touch() 撤销第 2 条的标记。
    """
    if srv.keep_alive:
        return
    while not srv.stop_flag.is_set():
        time.sleep(2)
        if srv.active > 0:
            # 有请求正在处理（月报 Word/Excel 可能跑几十秒），这时候退会打断它
            continue
        now = time.time()
        pid = srv.browser_pid
        # 1) 不依赖通知的进程探测。pid_seen_alive 防止启动瞬间 pid 尚未就绪时误判。
        if pid:
            alive = _pid_alive(pid)
            if alive:
                srv.pid_seen_alive = True
            elif srv.pid_seen_alive:
                _log("浏览器进程已退出（pid=%d），服务退出" % pid)
                srv.shutdown()
                return
        # 2) bye 快速通道。
        if srv.closing_at:
            waited = now - srv.closing_at
            if pid and waited < CLOSING_MAX and _pid_alive(pid):
                srv.closing_at = 0.0
                _log("收到退出通知，但浏览器进程仍在运行（pid=%d），按页面跳转处理，继续服务"
                     % pid)
                continue
            if waited > close_grace:
                _log("浏览器已关闭，服务退出")
                srv.shutdown()
                return
        # 3) 没有浏览器 pid 可用时，才靠闲置超时兜底。
        if not pid and now - srv.last_seen > idle_exit:
            _log("闲置超时，服务退出")
            srv.shutdown()
            return


def start(api, port: int = 0, keep_alive: bool = False, browser_pid: int = 0) -> QCServer:
    """起服务并返回实例。port=0 时由系统分配，启动器再把端口写进 data/.webport。"""
    ensure_dirs()
    clean_uploads()
    srv = QCServer(("127.0.0.1", port), Handler, api,
                   keep_alive=keep_alive, browser_pid=browser_pid)
    srv.serve_thread = threading.Thread(target=srv.serve_forever,
                                        kwargs={"poll_interval": 0.5},
                                        daemon=True, name="qc-http")
    srv.serve_thread.start()
    threading.Thread(target=_watchdog, args=(srv,), daemon=True, name="qc-watchdog").start()
    _log("浏览器壳服务已启动：http://127.0.0.1:%d/" % srv.server_port)
    return srv
