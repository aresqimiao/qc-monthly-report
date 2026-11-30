"""统一路径解析：区分「只读资源目录」与「可写数据目录」。

源码运行时两者相同；PyInstaller 打包成 exe 后：
  - 资源（templates/static）解压在 sys._MEIPASS，只读且退出即弃
  - 数据库、图表、导出文件必须写在 exe 所在目录，否则用户的数据会"消失"
"""
from __future__ import annotations

import os
import sys

FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    # 可写目录：exe 所在目录
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    # 只读资源目录：PyInstaller 临时解压目录
    RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    RES_DIR = APP_DIR

DATA_DIR = os.path.join(APP_DIR, "data")
CHART_DIR = os.path.join(DATA_DIR, "charts")
EXPORT_DIR = os.path.join(APP_DIR, "exports")
DB_PATH = os.path.join(DATA_DIR, "qc.db")

UI_DIR = os.path.join(RES_DIR, "ui")


def ensure_dirs() -> None:
    for d in (DATA_DIR, CHART_DIR, EXPORT_DIR):
        os.makedirs(d, exist_ok=True)
