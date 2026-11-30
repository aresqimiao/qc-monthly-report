"""数据接入层。

支持三种入口：
1. Excel/CSV 长表（主路径，通用）——自动识别列名，识别不到可手工映射
2. Excel 宽表（日期 × 项目矩阵）——按列名当项目名展开
3. 内置演示数据集——用于无真实数据时验证链路与报告效果
"""
from __future__ import annotations

import datetime as dt
import io
import os

import numpy as np
import pandas as pd

FIELD_ALIASES = {
    "d": ["日期", "检测日期", "测试日期", "date", "d", "datetime", "时间", "检测时间"],
    "item_code": ["项目代码", "项目编码", "项目代号", "项目ID", "项目编号", "code", "item_code", "itemcode", "简称", "缩写"],
    "item_name": ["项目名称", "项目名称简称", "项目", "检验项目", "试验", "test", "item", "itemname", "name", "assay"],
    "level": ["质控水平", "质控级别", "质控品水平", "水平", "浓度", "浓度水平", "level", "lv"],
    "lot": ["质控品批号", "质控批号", "qc批号", "质控物批号", "批号", "lot", "lotno", "lot_no"],
    "reagent_lot": ["试剂批号", "试剂批", "试剂lot", "reagent_lot", "reagentlot", "reagent", "试剂号"],
    "value": ["质控结果", "测定值", "结果值", "结果", "检测值", "value", "result", "v", "数值", "测定结果"],
    "instrument": ["仪器名称", "仪器", "机型", "设备", "instrument", "analyzer", "analyser", "分析仪"],
    "unit": ["单位名称", "单位", "unit", "units"],
    "group_name": ["分组名称", "专业组", "组别", "分组", "group", "专业"],
    # 设定靶值 / 设定 SD：文件里带了就直接用，不必每月按本月数据推算
    "target_mean": ["靶值", "设定靶值", "设定均值", "中心值", "均值", "target", "target_mean", "mean"],
    "target_sd": ["sd", "s.d.", "标准差", "设定sd", "target_sd", "std", "sd值"],
}

# 反向词：避免「试剂批号」被当成「质控品批号」，反之亦然。
# 中文 LIS 导出常把两种批号并列成两列，只靠包含匹配必然串台。
FIELD_EXCLUDE = {
    "lot": ["试剂", "reagent"],
    "reagent_lot": ["质控", "qc"],
}

REQ = ("d", "value")


def _norm(s) -> str:
    return str(s).strip().replace(" ", "").replace("_", "").lower()


def _blocked(field: str, col: str) -> bool:
    nc = _norm(col)
    return any(_norm(w) in nc for w in FIELD_EXCLUDE.get(field, ()))


def detect_columns(df: pd.DataFrame) -> dict:
    """返回 {字段: 列名}。先精确、后包含匹配，并排除批次号串台。

    同一列不允许被两个字段同时认领（项目代码/项目名称例外，只有一列时两者同值），
    否则「批号」这类泛化列会被质控品批号与试剂批号同时抢走。
    """
    cols = list(df.columns)
    normed = {_norm(c): c for c in cols}
    found: dict[str, str] = {}
    used: dict[str, str] = {}          # 列名 -> 已被哪个字段占用

    def take(field: str, col: str) -> bool:
        owner = used.get(col)
        if owner and not ({owner, field} <= {"item_code", "item_name"}):
            return False
        used[col] = field
        found[field] = col
        return True

    for field, alts in FIELD_ALIASES.items():
        for a in alts:
            col = normed.get(_norm(a))
            if col is not None and not _blocked(field, col) and take(field, col):
                break
        if field in found:
            continue
        for c in cols:
            if _blocked(field, c) or c in used:
                continue
            nc = _norm(c)
            for a in alts:
                na = _norm(a)
                if len(na) >= 2 and (na in nc or nc in na):
                    take(field, c)
                    break
            if field in found:
                break
    return found


def _to_date(x):
    if x is None:
        return None
    if isinstance(x, (dt.datetime, dt.date)):
        return pd.Timestamp(x).strftime("%Y-%m-%d")
    s = str(x).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d"):
        try:
            return dt.datetime.strptime(s[:10] if fmt != "%Y%m%d" else s[:8], fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    try:
        return pd.to_datetime(s, errors="coerce").strftime("%Y-%m-%d")
    except Exception:
        return None


def _num(x):
    if x is None:
        return None
    try:
        v = float(str(x).strip().replace(",", ""))
        return None if pd.isna(v) else v
    except Exception:
        return None


def normalize_level(x) -> str:
    s = str(x).strip()
    if not s or s.lower() in ("nan", "none"):
        return "未标注"
    low = s.lower()
    m = {"1": "低", "2": "中", "3": "高", "l1": "低", "l2": "中", "l3": "高"}
    if low in m:
        return m[low]
    for k, v in (("低", "低"), ("中", "中"), ("高", "高"), ("low", "低"), ("mid", "中"), ("normal", "中"), ("high", "高")):
        if k in low:
            return v
    return s


def read_table(path_or_bytes, filename: str = "") -> pd.DataFrame | None:
    name = (filename or str(path_or_bytes)).lower()
    if name.endswith(".csv") or name.endswith(".txt"):
        for enc in ("utf-8-sig", "gbk", "utf-8"):
            try:
                if isinstance(path_or_bytes, (bytes, bytearray)):
                    return pd.read_csv(io.BytesIO(path_or_bytes), encoding=enc)
                return pd.read_csv(path_or_bytes, encoding=enc)
            except Exception:
                continue
        return None
    src = io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else path_or_bytes
    xl = pd.ExcelFile(src)
    frames = []
    for sn in xl.sheet_names:
        df = xl.parse(sn)
        if df.empty:
            continue
        df["__sheet__"] = sn
        frames.append(df)
    if not frames:
        return None
    # 取列数最多、行数最多的一个 sheet 作为主表
    frames.sort(key=lambda d: (d.shape[1], d.shape[0]), reverse=True)
    return frames[0]


def to_long(df: pd.DataFrame, mapping: dict | None = None,
            alias: dict | None = None) -> tuple[list[dict], dict, list[str]]:
    """标准长表转换。返回 (rows, mapping_used, warnings)。

    alias 是「原始项目名 → 规范项目名」的映射表（界面里维护），用来把各院叫法
    归一：比如「β-HCG」「人绒毛膜促性腺激素」都指到同一个标准项目。
    以「项目名称」区分项目，文件里的项目代码只作参考，不参与分组——
    各院代码自成一套，拿来当主键反而会把同一项目拆成多条。
    """
    warns = []
    m = dict(mapping or {})
    ali = dict(alias or {})
    auto = detect_columns(df)
    for f in FIELD_ALIASES:
        if f not in m and f in auto:
            m[f] = auto[f]

    if "d" not in m:
        raise ValueError("未能识别日期列，请手工指定")
    if "value" not in m:
        return _to_long_wide(df, m, warns, ali)

    rows = []
    skipped = 0
    for _, r in df.iterrows():
        d = _to_date(r.get(m["d"]))
        v = _num(r.get(m["value"]))
        if d is None or v is None:
            continue
        code = str(r.get(m.get("item_code", "")) or "").strip() if m.get("item_code") else ""
        name = str(r.get(m.get("item_name", "")) or "").strip() if m.get("item_name") else ""
        # 项目名称优先，缺失才退回代码；两者都没有的行没法归属，直接跳过并计数
        key = name or code
        if not key:
            skipped += 1
            continue
        key = ali.get(key) or ali.get(code) or key
        # 设定靶值/SD 随行带入，_build_targets 优先用它（src=lab）
        tm = _num(r.get(m["target_mean"])) if m.get("target_mean") else None
        tsd = _num(r.get(m["target_sd"])) if m.get("target_sd") else None
        rows.append({
            "d": d,
            "ts": d + " 00:00:00",
            "instrument": str(r.get(m.get("instrument", "")) or "未标注").strip() if m.get("instrument") else "未标注",
            "group_name": str(r.get(m.get("group_name", "")) or "").strip() if m.get("group_name") else "",
            "item_code": key,
            "item_name": name or key,
            "unit": str(r.get(m.get("unit", "")) or "").strip() if m.get("unit") else "",
            "level": normalize_level(r.get(m["level"])) if m.get("level") else "未标注",
            "lot": str(r.get(m.get("lot", "")) or "").strip() if m.get("lot") else "",
            "reagent_lot": str(r.get(m.get("reagent_lot", "")) or "").strip() if m.get("reagent_lot") else "",
            "value": v,
            "_target_mean": tm if (tm and tm > 0) else None,
            "_target_sd": tsd if (tsd and tsd > 0) else None,
        })
    if not rows:
        warns.append("没有解析到有效数据行，请检查列映射是否正确")
    if skipped:
        warns.append(f"有 {skipped} 行既没有项目名称也没有项目代码，已跳过")
    if not m.get("item_name") and not m.get("item_code"):
        warns.append("未识别到项目列")
    return rows, m, warns


def _to_long_wide(df: pd.DataFrame, m: dict, warns: list[str],
                  alias: dict | None = None) -> tuple[list[dict], dict, list[str]]:
    """宽表：一列日期 + 多列项目。列名当项目名，水平取列名后缀或默认。"""
    ali = dict(alias or {})
    dcol = m["d"]
    skip = {dcol, m.get("instrument"), m.get("group_name"), m.get("unit"),
            m.get("target_mean"), m.get("target_sd"), "__sheet__"}
    value_cols = [c for c in df.columns if c not in skip and pd.api.types.is_numeric_dtype(df[c])]
    if not value_cols:
        raise ValueError("未能识别检测值列，请手工指定")

    inst = str(df[m["instrument"]].dropna().iloc[0]).strip() if m.get("instrument") and not df[m["instrument"]].dropna().empty else "未标注"
    group = str(df[m["group_name"]].dropna().iloc[0]).strip() if m.get("group_name") and not df[m["group_name"]].dropna().empty else ""
    unit = str(df[m["unit"]].dropna().iloc[0]).strip() if m.get("unit") and not df[m["unit"]].dropna().empty else ""

    rows = []
    for _, r in df.iterrows():
        d = _to_date(r.get(dcol))
        if d is None:
            continue
        for c in value_cols:
            v = _num(r.get(c))
            if v is None:
                continue
            cname = str(c).strip()
            cname = ali.get(cname, cname)
            rows.append({
                "d": d, "ts": d + " 00:00:00",
                "instrument": inst, "group_name": group,
                "item_code": cname, "item_name": cname,
                "unit": unit, "level": "未标注", "lot": "", "reagent_lot": "", "value": v,
            })
    warns.append(f"按宽表方式解析，识别到 {len(value_cols)} 个项目列；宽表无法区分质控水平，已标记为「未标注」")
    m["value"] = None
    return rows, m, warns


def preview(df: pd.DataFrame, n: int = 8) -> dict:
    head = df.head(n).astype(object).where(lambda x: x.notna(), "")
    return {
        "columns": list(df.columns),
        "rows": head.values.tolist(),
        "shape": list(df.shape),
        "auto": detect_columns(df),
    }


# ---------------------------------------------------------------- 演示数据
DEMO_ITEMS = [
    # (代码, 名称, 单位, 专业组, 低值靶值, 高值靶值, 低值CV, 高值CV)
    ("ALT", "丙氨酸氨基转移酶", "U/L", "生化", 32.0, 148.0, 2.6, 2.4),
    ("AST", "天门冬氨酸氨基转移酶", "U/L", "生化", 28.0, 132.0, 2.8, 2.5),
    ("ALP", "碱性磷酸酶", "U/L", "生化", 72.0, 285.0, 3.2, 3.0),
    ("GGT", "γ-谷氨酰转移酶", "U/L", "生化", 26.0, 145.0, 3.0, 2.8),
    ("TP", "总蛋白", "g/L", "生化", 58.5, 76.2, 1.8, 1.6),
    ("ALB", "白蛋白", "g/L", "生化", 38.2, 51.6, 1.9, 1.7),
    ("TBIL", "总胆红素", "μmol/L", "生化", 12.4, 48.6, 3.4, 3.1),
    ("GLU", "葡萄糖", "mmol/L", "生化", 4.35, 12.60, 1.9, 1.8),
    ("UREA", "尿素", "mmol/L", "生化", 4.82, 14.30, 2.4, 2.2),
    ("CREA", "肌酐", "μmol/L", "生化", 78.5, 386.0, 2.6, 2.3),
    ("UA", "尿酸", "μmol/L", "生化", 268.0, 512.0, 2.5, 2.4),
    ("CHOL", "总胆固醇", "mmol/L", "生化", 3.42, 6.85, 2.2, 2.0),
    ("TG", "甘油三酯", "mmol/L", "生化", 0.92, 3.16, 3.6, 3.4),
    ("HDLC", "高密度脂蛋白胆固醇", "mmol/L", "生化", 1.05, 2.18, 3.1, 2.9),
    ("LDLC", "低密度脂蛋白胆固醇", "mmol/L", "生化", 1.86, 4.32, 2.8, 2.6),
    ("CK", "肌酸激酶", "U/L", "生化", 96.0, 412.0, 3.4, 3.0),
    ("LDH", "乳酸脱氢酶", "U/L", "生化", 142.0, 386.0, 3.0, 2.8),
    ("K", "钾", "mmol/L", "生化", 3.86, 6.12, 1.5, 1.4),
    ("NA", "钠", "mmol/L", "生化", 131.5, 152.8, 0.9, 0.8),
    ("CL", "氯", "mmol/L", "生化", 94.2, 118.6, 1.2, 1.1),
    ("TSH", "促甲状腺激素", "μIU/mL", "免疫", 0.86, 8.42, 3.8, 3.5),
    ("FT3", "游离三碘甲状腺原氨酸", "pmol/L", "免疫", 3.12, 9.86, 3.4, 3.2),
    ("FT4", "游离甲状腺素", "pmol/L", "免疫", 9.65, 26.40, 3.6, 3.3),
    ("TNI", "肌钙蛋白I", "ng/mL", "免疫", 0.28, 8.65, 5.2, 4.8),
    ("AFP", "甲胎蛋白", "ng/mL", "免疫", 8.60, 126.0, 4.2, 3.9),
    ("CEA", "癌胚抗原", "ng/mL", "免疫", 3.85, 68.4, 4.4, 4.0),
    ("PSA", "总前列腺特异抗原", "ng/mL", "免疫", 0.86, 24.6, 4.6, 4.2),
    ("FER", "铁蛋白", "ng/mL", "免疫", 42.5, 386.0, 4.8, 4.4),
    ("HCG", "人绒毛膜促性腺激素", "mIU/mL", "免疫", 12.8, 246.0, 5.0, 4.6),
    ("CA125", "糖类抗原125", "U/mL", "免疫", 14.6, 186.0, 4.5, 4.2),
]

# 预置失控/偏移场景。日期用「月内第几天」，这样换个月份也能复现同样的场景，
# 便于演示历史回顾里的多月对比。
DEMO_SCENARIOS = [
    {"item": "ALT", "level": "高", "d1": 12, "d2": 16, "shift": 2.25, "ramp": False},
    {"item": "GLU", "level": "低", "d1": 22, "d2": 22, "shift": 3.55, "ramp": False},
    {"item": "K", "level": "低", "d1": 8, "d2": 8, "shift": -1.70, "ramp": False},
    {"item": "K", "level": "高", "d1": 8, "d2": 8, "shift": 2.60, "ramp": False},
    {"item": "CREA", "level": "低", "d1": 18, "d2": 30, "shift": 1.45, "ramp": True},
    {"item": "HDLC", "level": "高", "d1": 10, "d2": 15, "shift": 1.60, "ramp": False},
]

# 低浓度水平精密度本就较差，用于让部分项目 CV 落在目标值附近或超出
CV_SCALE = {"TG": 3.0, "TNI": 2.4, "HCG": 2.2, "FER": 1.35}


# 演示用的仪器清单。两台生化同型号（AU5831-1 / -2），靶值刻意差 1.2%，
# 用来演示「同一项目在两台仪器上可以共用一套靶值，也可以各设一套」。
# bias 是相对基线的百分比偏移，sd_scale 是精密度差异（第二台略差一点，接近实际）。
DEMO_INSTRUMENTS = [
    {"name": "AU5831-1", "group": "生化", "bias": 0.000, "sd_scale": 1.00},
    {"name": "AU5831-2", "group": "生化", "bias": 0.012, "sd_scale": 1.08},
    {"name": "DXI800-1", "group": "免疫", "bias": 0.000, "sd_scale": 1.00},
]

# 试剂批号按「第几个月 + 月内第几天」排班：第 1 个月整月用 A，第 2 个月 16 日起换 B，
# 第 3 个月继续用 B。这样演示数据里天然存在「同月两个批号」，批间差栏目能看到东西。
DEMO_REAGENT_SCHEDULE = {
    "生化": ["R260801", "R260915", "R261101"],
    "免疫": ["R260715", "R260820", "R261005"],
}


def _demo_reagent(group: str, month_idx: int, day: int) -> str:
    lots = DEMO_REAGENT_SCHEDULE.get(group) or ["R000000"]
    if month_idx <= 0:
        return lots[0]
    if month_idx == 1:
        return lots[0] if day <= 15 else lots[1]
    return lots[min(1 + (month_idx - 1), len(lots) - 1)]


def make_demo(month="2026-09", seed: int | None = None,
              months=None, instruments=None) -> list[dict]:
    """生成演示质控数据。

    month  : 起始月份（YYYY-MM），兼容旧调用
    months : 连续月份数（int，默认 1）或月份列表；给了它就用它
    instruments : 自定义仪器清单，默认 DEMO_INSTRUMENTS（2 台生化 + 1 台免疫）

    每月每天每台仪器每个项目每个水平各一点，靶值/SD 随行带入（_target_mean/_target_sd），
    落库时按「仪器 × 项目 × 水平 × 批号」各建一行靶值——两台同型号仪器因此各有各的一套，
    这正是「按仪器分开设靶值」的场景。
    """
    base = str(month or "2026-09")
    if isinstance(months, (list, tuple)) and months:
        ms = [str(x) for x in months if str(x).strip()]
    else:
        try:
            n = int(months) if months not in (None, "") else 1
        except (TypeError, ValueError):
            n = 1
        n = max(1, min(n, 24))
        y, mo = int(base[:4]), int(base[5:7])
        ms = []
        for i in range(n):
            yy, mm = y + (mo - 1 + i) // 12, (mo - 1 + i) % 12 + 1
            ms.append(f"{yy:04d}-{mm:02d}")
    insts = instruments or DEMO_INSTRUMENTS

    rows = []
    for mi, mon in enumerate(ms):
        # 每个月用不同随机种子，否则多月演示数据的波动完全一样，趋势图是一条直线
        sd_seed = seed if seed is not None else int(mon.replace("-", "")) * 3 + 7
        np_rng = np.random.default_rng(sd_seed + mi)
        days = pd.date_range(f"{mon}-01", periods=pd.Period(mon).days_in_month, freq="D")
        # 每月轮换一组失控场景，历史回顾逐月看过去才有差异
        scen = DEMO_SCENARIOS[mi::max(len(ms), 1)] if len(ms) > 1 else DEMO_SCENARIOS
        for inst in insts:
            grp = inst.get("group") or ""
            bias = float(inst.get("bias") or 0.0)
            sd_scale = float(inst.get("sd_scale") or 1.0)
            for code, name, unit, igrp, lo, hi, cvl, cvh in DEMO_ITEMS:
                if igrp != grp:
                    continue
                for lv, base_tgt, cv in (("低", lo, cvl), ("高", hi, cvh)):
                    tgt = base_tgt * (1.0 + bias)
                    scale = (CV_SCALE.get(code, 1.0) if lv == "低" else 1.0) * sd_scale
                    sd = tgt * cv * scale / 100.0
                    for d in days:
                        ds = d.strftime("%Y-%m-%d")
                        day = d.day
                        z = float(np_rng.standard_normal() * 0.82)
                        for sc in scen:
                            if code != sc["item"] or lv != sc["level"]:
                                continue
                            if not (sc["d1"] <= day <= sc["d2"]):
                                continue
                            if sc["ramp"]:
                                span = (sc["d2"] - sc["d1"]) or 1
                                z += sc["shift"] * (day - sc["d1"]) / span
                            else:
                                z += sc["shift"]
                            break
                        v = tgt + z * sd
                        rows.append({
                            "d": ds, "ts": ds + (" 07:30:00" if lv == "低" else " 08:10:00"),
                            "instrument": inst["name"],
                            "group_name": grp,
                            "item_code": code, "item_name": name, "unit": unit,
                            "level": lv, "lot": "20260601",
                            "reagent_lot": _demo_reagent(grp, mi, day),
                            "value": round(v, 3),
                            "_target_mean": round(tgt, 6), "_target_sd": round(sd, 6),
                        })
    return rows
