# -*- mode: python ; coding: utf-8 -*-
"""浏览器壳版打包配置（V0.44，onedir）。

与桌面版 QCReportTool.spec 的关键差别：
  - 入口是 qc_web.py（本地服务 + 浏览器），不是 main.py（pywebview 建窗）
  - 不收集 webview / clr / pythonnet，excludes 里显式排除，确保真的没打进去
  - onedir：matplotlib + pandas 解出来约 200 MB，onefile 每次启动都要解压一遍，
    Win7 老机器上要等十几秒；onedir 启动只要 1～2 秒
  - 输出目录里带 browser.tar.xz.001/.002 浏览器分卷，程序首次启动自动解压
    （V0.50 起；V0.49 及更早是直接铺一个 browser\\ 目录）

V0.44 起这条线改用 **32 位** 构建（Python 3.8.10 + PyInstaller 5.13.2）：
32 位 exe 在 Win7 SP1(32/64)、Win8.1、Win10、Win11 上都能跑（64 位系统走 WoW64），
一个包覆盖全部客户机；桌面版仍走 64 位 + Python 3.13，不受影响。

本 spec 同时兼容 PyInstaller 5.x 与 6.x：
  - 5.x 的 Analysis 没有 optimize 参数，COLLECT 需要 a.zipfiles
  - 6.x 去掉了 a.zipfiles，Analysis 多出 optimize
两个差异都按版本号自动分支，避免为了换解释器再维护第二份 spec。
"""
from PyInstaller.utils.hooks import collect_submodules
import os

try:
    import PyInstaller
    _PI_MAJOR = int(str(PyInstaller.__version__).split('.')[0])
except Exception:      # 理论上不会发生，兜底按 6.x 处理
    _PI_MAJOR = 6

# 图标由 tools/make_icon.py 生成（深蓝底 + 质控折线）
ICON = os.path.join(SPECPATH, 'assets', 'app.ico')

datas = [('ui', 'ui')]
binaries = []
hiddenimports = [
    'openpyxl', 'openpyxl.cell._writer', 'openpyxl.drawing.image',
    # .xls（Excel 97-2003）走 xlrd；pandas 是运行时按需 import，静态分析看不到
    'xlrd', 'core.bookread',
    'core.template', 'core.advice',
    'shell', 'shell.httpd', 'shell.browser',
    # 首启解压随包浏览器分卷用（qc_web.py 里是函数内 import，这里显式兜一手）
    'tarfile', 'lzma', '_lzma',
]
# pandas 3.x 的 C 扩展没被自带 hook 覆盖，整目录收进来最稳
hiddenimports += collect_submodules('pandas._libs')
# 导出 Excel 要往工作表里插 PNG，openpyxl.drawing.image 依赖 PIL 读图尺寸
hiddenimports += collect_submodules('PIL')

_analysis_kw = dict(
    scripts=['qc_web.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'PyQt5', 'PySide6', 'IPython', 'pytest', 'docxtpl',
        'xlsxwriter', 'notebook',
        # 浏览器壳就是用它们换来的兼容性
        'webview', 'clr', 'clr_loader', 'pythonnet',
    ],
    noarchive=False,
)
if _PI_MAJOR >= 6:
    _analysis_kw['optimize'] = 0      # 5.x 没有这个参数

a = Analysis(**_analysis_kw)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='QCWebTool',
    icon=ICON,
    version=os.path.join(SPECPATH, 'version_info.txt'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX 加壳是杀软误报的头号诱因，宁可大几十兆
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

_collect_args = [exe, a.binaries]
if _PI_MAJOR < 6:
    _collect_args.append(a.zipfiles)   # 6.x 已移除该属性
_collect_args.append(a.datas)

coll = COLLECT(
    *_collect_args,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='QCWebTool',
)
