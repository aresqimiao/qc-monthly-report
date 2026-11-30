"""院名与水印（开源普通版）。

本版本不含授权校验、机器码、试用限制与激活码：全部功能开放。
院名由用户在「设置」页自由填写，报告抬头与导出水印从这里取。
"""
from __future__ import annotations

import os

from .paths import APP_DIR


def _cfg_name() -> str:
    try:
        from . import config
        return str((config.load().get("hospital") or {}).get("name") or "")
    except Exception:
        return ""


def status(refresh: bool = False) -> dict:
    return {
        "mode": "open", "hospital": _cfg_name(), "lic_id": "",
        "issued": "", "expires": "", "machine_locked": "",
        "imports_used": 0, "trial_days_left": 0, "days_left": None,
        "reason": "", "machine_code": "", "clock_ok": True,
        "state_dir": os.path.join(APP_DIR, "data"),
    }


def imports_left() -> int:
    return 999


def can_import(source: str = "") -> tuple[bool, str]:
    return True, ""


def note_import(source: str = "") -> None:
    pass


def deactivate() -> dict:
    return {"ok": True, "removed": [], "failed": [], "mode": "open"}


def activate(code: str) -> dict:
    return {"ok": True, "hospital": _cfg_name(), "expires": "", "days_left": None, "error": ""}


def hospital_name() -> str:
    return _cfg_name()


def is_locked() -> bool:
    return False


def watermark() -> str:
    name = hospital_name()
    return f"检验科室内质控月报工具 · {name}" if name else "检验科室内质控月报工具"
