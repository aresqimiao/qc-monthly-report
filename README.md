# 检验科室内质控月报工具（开源版）

面向医院检验科的室内质控数据回顾工具。导入室内质控数据后，可生成月度总结报告、历史回顾，并导出 Excel 与 Word 文件。

本版本为**开源普通版**：采用 MIT 许可证，不含授权校验、机器码绑定、试用期限与导入次数限制。医院名称在「设置」页自由填写，用于报告抬头与导出水印。

> **用途定位**：供医院回顾本科室室内质控数据，不参与患者报告放行，不输出诊断结论。

## 运行环境

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows 10 1709 或更高版本 / Windows 11 |
| Python | 3.11 或更高版本（推荐 3.13，与开发环境一致） |
| 运行时 | Microsoft Edge WebView2 Runtime（缺失时从微软官网下载安装） |

## 首次运行

1. 双击 `安装依赖.bat`，脚本创建 `.venv` 并按 `requirements.txt` 安装依赖。
2. 双击 `运行.bat` 启动程序。

程序首次启动会自行创建 `data\`、`exports\`、`backup\` 目录，无需预先建立。

如已自行安装 Python，也可手动执行：

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

## 目录结构

| 路径 | 用途 |
|---|---|
| `main.py` | 桌面版入口（pywebview） |
| `qc_web.py` | 浏览器壳版入口（本机 HTTP 服务 + 浏览器窗口） |
| `api.py` | 业务接口层 |
| `core\` | 数据分析、报告生成、存储与配置 |
| `ui\` | 前端页面与样式 |
| `shell\` | 浏览器壳的 HTTP 服务与浏览器查找 |
| `docs\` | 图文使用说明（PDF） |
| `使用说明.md` | 完整功能与口径说明 |
| `test_api.py` / `test_ui.py` | 自检脚本 |
| `assets\app.ico` | 打包图标 |

## 自检

```bat
.venv\Scripts\python.exe test_api.py
.venv\Scripts\python.exe test_ui.py
.venv\Scripts\python.exe main.py --selftest
```

## 打包（可选）

桌面版使用 `QCReportTool.spec`：

```bat
.venv\Scripts\pyinstaller.exe QCReportTool.spec
```

打包前确认 `assets\app.ico` 与 `version_info.txt` 存在。浏览器壳版 `QCWeb.spec` 另需随包浏览器组件，该组件不随源码分发。

## 数据说明

程序在本机处理数据，不上传。`data\`、`exports\`、`backup\` 已列入 `.gitignore`，不会进入版本库。

## 许可证

MIT，见 `LICENSE`。署名与第三方组件声明见 `NOTICE` 与 `CONTRIBUTORS.md`。
