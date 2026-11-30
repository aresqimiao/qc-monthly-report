"""浏览器壳运行方式（V0.42）。

把「窗口」从 pywebview 换成「本机 HTTP 服务 + 浏览器」：
  - 业务层 api.Api 一行不改，方法自动暴露成 POST /api/<方法名>
  - 界面 ui/*.html 一行不改，common.js 检测到 http:// 协议就改用 fetch
  - 好处：不再依赖 WebView2 / pythonnet / .NET，可随 Python 3.8 打包到 Win7 32 位
"""

from __future__ import annotations
