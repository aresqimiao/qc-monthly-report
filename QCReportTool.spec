# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules
import os

# 图标由 tools/make_icon.py 生成（深蓝底 + 质控折线），改配色重跑那支脚本即可
ICON = os.path.join(SPECPATH, 'assets', 'app.ico')

datas = [('ui', 'ui')]
binaries = []
hiddenimports = ['clr', 'openpyxl', 'openpyxl.cell._writer', 'openpyxl.drawing.image',
                 'xlrd', 'core.bookread',
                 'core.template', 'core.advice']
tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# pandas 3.x 新增 pandas._libs._cyutility 等 C 扩展，PyInstaller 自带 hook 未覆盖，
# 打包后启动会报 No module named 'pandas._libs._cyutility'。整目录收进来最稳。
hiddenimports += collect_submodules('pandas._libs')
# 导出 Excel 时要往工作表里插 PNG（openpyxl.drawing.image 需要 PIL 读图尺寸）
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
    a.binaries,
    a.datas,
    [],
    name='QCReportTool',
    icon=ICON,
    version=os.path.join(SPECPATH, 'version_info.txt'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX 加壳是杀软/EDR 误报的头号诱因（恶意软件也爱用 UPX），
    # 宁可大几十兆也不要每次都被拦下来手动放行。
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
