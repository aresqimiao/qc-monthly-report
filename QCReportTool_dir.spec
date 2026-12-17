# -*- mode: python ; coding: utf-8 -*-
"""文件夹版（onedir）打包配置——公司电脑/被安全软件拦的机器优先用这个。

和单文件版的差别只有最后两段：exe 不内嵌数据（exclude_binaries=True），
资源交给 COLLECT 摊在一个目录里。好处是启动不用把几十兆解压到 %TEMP%，
启动快 2~3 秒，也避开了"自解压到临时目录"这个被 EDR 盯上的行为特征。
"""
from PyInstaller.utils.hooks import collect_all, collect_submodules
import os

ICON = os.path.join(SPECPATH, 'assets', 'app.ico')

datas = [('ui', 'ui')]
binaries = []
hiddenimports = ['clr', 'openpyxl', 'openpyxl.cell._writer', 'openpyxl.drawing.image',
                 'xlrd', 'core.bookread',
                 'core.template', 'core.advice']
tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
hiddenimports += collect_submodules('pandas._libs')
hiddenimports += collect_submodules('PIL')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'PyQt5', 'PySide6', 'IPython', 'pytest', 'docxtpl', 'xlsxwriter', 'notebook'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='QCReportTool',
    icon=ICON,
    version=os.path.join(SPECPATH, 'version_info.txt'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='QCReportTool',
)
