"""应用配置：院名、科室、logo、主题色、报告栏目开关、导入方案。

设计意图
--------
这个工具最终要装在不同医院，差异集中在四处：
  1. 医院/科室名称、院徽        -> hospital.*
  2. 界面配色                    -> theme.*
  3. 报告要哪些栏目（可能增删）  -> report.sections.*
  4. 各家 LIS 导出文件列名不同   -> import.profiles.*

所以配置独立成一层，写在 data/config.json，不进数据库。
新增字段不需要迁移：读取时与 DEFAULT 深合并，老配置自动补齐新键。
"""
from __future__ import annotations

import copy
import json
import os

from . import edition, paths

CONFIG_PATH = os.path.join(paths.DATA_DIR, "config.json")

# 基础版砍掉的两条比对链：配置白名单仍保留全量（两版共用一份 config.json，
# 不能让基础版把高级版的开关写没），只在「下发栏目列表」和「判定开关」处收敛。
BASIC_HIDDEN_SECTIONS = ("sec3_lots",)
BASIC_HIDDEN_HIST = ("h_cmp", "h_lot")

# 报告栏目：key -> 中文名。增删栏目的白名单以此为准。
# 这里不写章节号：编号由 report.build_blocks 按实际启用的栏目现算，
# 否则关掉一栏后设置页写着「三、」，报告里却是「二、」，两处对不上。
SECTIONS = {
    "sec1_text": "本月质控工作概况",
    "sec1_table": "总体运行情况（表 1）",
    "sec2_table": "质控品与检测系统",
    "sec3": "分项目精密度分析",
    "sec3_lots": "试剂批间差分析",
    "sec3_summary": "分项目分析小结",
    "sec4_table": "失控事件与处置记录",
    "sec5_trend": "趋势与异常模式分析",
    "charts": "Levey-Jennings 质控图",
    "sec6_problem": "存在问题与风险评估",
    "sec7_capa": "纠正与预防措施（CAPA）",
    "sec8_plan": "下月质控计划",
    "sec9_summary": "总结",
    "annex_note": "数据来源与计算口径",
}

# 栏目归属的章节。同一章节可挂多个栏目（sec3 的表格与小结），
# 只有下面 HEAD 里的栏目会真正占用一个章节号，其余是同章节的附属内容。
SECTION_CHAPTER = {
    "sec1_text": "sec1",
    "sec1_table": "sec1",
    "sec2_table": "sec2",
    "sec3": "sec3",
    "sec3_lots": "sec3",
    "sec3_summary": "sec3",
    "sec4_table": "sec4",
    "charts": "sec4",
    "sec5_trend": "sec5",
    "sec6_problem": "sec6",
    "sec7_capa": "sec7",
    "sec8_plan": "sec8",
    "sec9_summary": "sec9",
    "annex_note": "",
}

# 带章节标题、会占一个序号的栏目
SECTION_HEAD = ("sec1_text", "sec2_table", "sec3", "sec4_table", "sec5_trend",
                "sec6_problem", "sec7_capa", "sec8_plan", "sec9_summary")


def section_list() -> list[dict]:
    """给前端用的栏目表：head 表示占章节号，ch 是所属章节。

    基础版不下发比对栏目，设置页就看不到它，也不会把它写回配置。
    """
    hidden = BASIC_HIDDEN_SECTIONS if edition.is_basic() else ()
    return [{"key": k, "label": v,
             "head": k in SECTION_HEAD,
             "ch": SECTION_CHAPTER.get(k, "")}
            for k, v in SECTIONS.items() if k not in hidden]


# ---------------------------------------------------------------- 历史回顾栏目
# 与月报的 SECTIONS 分开：历史回顾是另一份导出物（跨月回顾 Word / Excel），
# 章节目录也不一样，混在一张表里会让设置页的「报告栏目」出现用不上的条目。
# 顺序即导出顺序，前端按这个顺序排列勾选框。
HIST_SECTIONS = {
    "h_overview": "总体情况（叙述 + 指标卡）",
    "h_summary": "质控总结（概况 / 问题 / 措施 / 计划）",
    "h_reject": "失控项目分析小结",
    "h_cmp": "仪器间比对",
    "h_lot": "试剂批间差总结",
    "h_month": "月度对比",
    "h_items": "分项目明细",
    "h_charts": "质控图与月度趋势",
}


def hist_section_list() -> list[dict]:
    hidden = BASIC_HIDDEN_HIST if edition.is_basic() else ()
    return [{"key": k, "label": v} for k, v in HIST_SECTIONS.items() if k not in hidden]


def hist_sections_enabled() -> dict:
    """历史回顾各模块是否启用。缺失的键按「启用」处理，老配置不会突然少几章。

    基础版对 h_cmp / h_lot 强制关：页面卡片、Word 章节、Excel 工作表都从这里
    取开关，一处关掉三处同时消失。返回全量键（含被关的两项 False），避免前端
    把「缺键」当成默认启用。
    """
    got = (load().get("history") or {}).get("sections") or {}
    out = {k: bool(got.get(k, True)) for k in HIST_SECTIONS}
    if edition.is_basic():
        for k in BASIC_HIDDEN_HIST:
            out[k] = False
    return out


def report_sections_enabled() -> dict:
    """月报栏目开关。基础版强制关掉 sec3_lots（试剂批间差分析）。"""
    out = {k: bool((load().get("report") or {}).get("sections", {}).get(k, True))
           for k in SECTIONS}
    if edition.is_basic():
        for k in BASIC_HIDDEN_SECTIONS:
            out[k] = False
    return out


def cv_basis_list() -> list[dict]:
    """设置页「默认 CV 依据」的三档；文案只在 aqs 里定义一处。"""
    from . import aqs
    return aqs.basis_options()

DEFAULT: dict = {
    "version": "1.00",
    "hospital": {
        "name": "",
        "dept": "检验科",
        "campus": "",
        "logo": "",          # data/ 下的文件名，为空表示无院徽
    },
    "theme": {
        "primary": "#185FA5",
    },
    # 目标 CV 默认从哪份标准取：wst=WS/T 403 优先，eqa=2026 EQA 优先，
    # custom=全部按本院自定。老配置没有这个键时自动补 wst，行为与 V0.39 一致。
    "cv_basis": "wst",
    "report": {
        "title": "检验科室内质控月度总结报告",
        "sections": {k: True for k in SECTIONS},
    },
    # 历史回顾导出（跨月回顾 Word / Excel）要哪些模块，与月报栏目互不影响
    "history": {
        "sections": {k: True for k in HIST_SECTIONS},
    },
    "import": {
        "last_dir": "",      # 上次选文件的目录，供对话框回填
        "profiles": {},      # {方案名: {列名映射}}，为多院复用预留
        "active_profile": "",
        "item_alias": {},    # {本院项目名称: 规范项目名称}，导入时自动套用
        # 本院自建项目：标准（WS/T 403 / 2026 EQA）没有收录、自己定靶值的项目。
        # {项目名称: {"cv": 目标CV或null}}，依据一律写「自建」。
        "custom_items": {},
    },
}

_cache: dict | None = None


def _deep_merge(base: dict, over: dict) -> dict:
    """把 over 合进 base 的副本：只覆盖两者都有的键，新增键保留默认。"""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load(force: bool = False) -> dict:
    global _cache
    if _cache is not None and not force:
        return _cache
    raw = {}
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
    except Exception:
        raw = {}
    cfg = _deep_merge(DEFAULT, raw if isinstance(raw, dict) else {})
    # 版本号跟代码走，老配置里的旧版本号不该覆盖当前程序版本
    cfg["version"] = DEFAULT["version"]
    # 栏目表可能因版本升级新增，按当前白名单补齐遗漏项
    for k in SECTIONS:
        cfg["report"]["sections"].setdefault(k, True)
    for k in HIST_SECTIONS:
        (cfg.setdefault("history", {}).setdefault("sections", {})).setdefault(k, True)
    _sanitize_import(cfg)
    _cache = cfg
    return cfg


def _sanitize_import(cfg: dict) -> None:
    """把导入相关的脏数据挡在使用之前。

    两件历史遗留：
    1. V0.34 及以前的「项目映射」里可能存着「靶值±4（≤40%）或±10%（>40%）」这类
       被 PDF 解析污染的标准条目。它们不是项目名，一旦被选中，项目代码就变成那段
       文字，L-J 图的文件名里带「>」在 Windows 上根本存不下来。
    2. 自建项目清单里的同名脏数据一并清掉。

    只清「指向脏名字」的映射，用户正常的映射一条不动。
    """
    from . import aqs
    imp = cfg.get("import") or {}
    ali = dict(imp.get("item_alias") or {})
    bad = [k for k, v in ali.items() if aqs.is_bad_label(v)]
    for k in bad:
        ali.pop(k, None)
    imp["item_alias"] = ali
    custom = {k: v for k, v in (imp.get("custom_items") or {}).items()
              if str(k).strip() and not aqs.is_bad_label(k)}
    imp["custom_items"] = custom
    cfg["import"] = imp
    # 自建项目要尽早灌进 aqs：判定、报告、界面三处都从这里取口径
    aqs.set_custom(custom)
    # 默认 CV 依据同理：config 是唯一真相，aqs 里的模块级开关每次跟着刷新，
    # 设置页保存后无需重启程序就能立刻改判定（脏值由 set_basis 兜回 wst）。
    cfg["cv_basis"] = aqs.set_basis(cfg.get("cv_basis"))


def save(cfg: dict) -> dict:
    """写入配置。只接受已知结构，避免前端塞进无关内容。"""
    global _cache
    from . import aqs
    cur = load()
    _basis_in = cfg.get("cv_basis")
    _basis = _basis_in if _basis_in in aqs.CV_BASIS else cur.get("cv_basis", aqs.BASIS_WST)
    merged = _deep_merge(cur, {
        # 顶层标量走直接覆盖；不在白名单里的值一律保留当前口径，别让脏数据改判定
        "cv_basis": _basis,
        "hospital": {k: v for k, v in (cfg.get("hospital") or {}).items()
                     if k in DEFAULT["hospital"]},
        "theme": {k: v for k, v in (cfg.get("theme") or {}).items()
                  if k in DEFAULT["theme"]},
        "report": {
            "title": (cfg.get("report") or {}).get("title", cur["report"]["title"]),
            "sections": {k: bool(v) for k, v in
                         ((cfg.get("report") or {}).get("sections") or {}).items()
                         if k in SECTIONS},
        },
        "history": {
            "sections": {k: bool(v) for k, v in
                         ((cfg.get("history") or {}).get("sections") or {}).items()
                         if k in HIST_SECTIONS},
        },
        "import": {
            "last_dir": (cfg.get("import") or {}).get("last_dir", cur["import"]["last_dir"]),
            "profiles": {str(k): dict(v) for k, v in
                         ((cfg.get("import") or {}).get("profiles") or cur["import"]["profiles"]).items()},
            "active_profile": (cfg.get("import") or {}).get("active_profile",
                                                             cur["import"]["active_profile"]),
            "item_alias": {str(k).strip(): str(v).strip() for k, v in
                           ((cfg.get("import") or {}).get("item_alias")
                            or cur["import"].get("item_alias") or {}).items()
                           if str(k).strip() and str(v).strip()},
            "custom_items": {
                str(k).strip(): {"cv": (v or {}).get("cv") if isinstance(v, dict) else v}
                for k, v in ((cfg.get("import") or {}).get("custom_items")
                             if (cfg.get("import") or {}).get("custom_items") is not None
                             else cur["import"].get("custom_items") or {}).items()
                if str(k).strip()
            },
        },
    })
    # item_alias / custom_items 是「整份替换」的字典，不能走 _deep_merge——深合并只会
    # 增、不会删，用户取消一条映射后老条目会被合并回来，删了等于没删。
    _in = (cfg.get("import") or {})
    ali_src = _in["item_alias"] if "item_alias" in _in else cur["import"].get("item_alias") or {}
    cu_src = _in["custom_items"] if "custom_items" in _in else cur["import"].get("custom_items") or {}
    merged["import"]["item_alias"] = {str(k).strip(): str(v).strip()
                                      for k, v in (ali_src or {}).items()
                                      if str(k).strip() and str(v).strip()}
    merged["import"]["custom_items"] = {
        str(k).strip(): {"cv": (v or {}).get("cv") if isinstance(v, dict) else v}
        for k, v in (cu_src or {}).items() if str(k).strip()
    }
    if not merged["report"]["title"]:
        merged["report"]["title"] = DEFAULT["report"]["title"]
    # 院名由授权码决定。写盘时要去掉，但**内存缓存必须留着**——否则同一次运行里
    # 保存完设置再去生成报告，cfg["hospital"]["name"] 就没了，直接 KeyError: 'name'。
    merged["hospital"].setdefault("name", "")
    disk = copy.deepcopy(merged)
    disk["hospital"].pop("name", None)
    # V0.32 起不再限制 L-J 图张数（当月有几个失控项目就画几张），旧配置键顺手清掉
    disk["report"].pop("charts_max", None)

    paths.ensure_dirs()
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(disk, f, ensure_ascii=False, indent=2)
    _sanitize_import(merged)     # 顺手把自建项目灌进 aqs，内存里的口径立刻生效
    _cache = merged
    return merged


def logo_path() -> str:
    name = load()["hospital"].get("logo") or ""
    if not name:
        return ""
    p = os.path.join(paths.DATA_DIR, name)
    return p if os.path.exists(p) else ""


def set_logo(src: str) -> str:
    """把用户选的图片复制进 data/，返回文件名，供 Word 与界面共用。"""
    import shutil
    ext = os.path.splitext(src)[1].lower() or ".png"
    if ext not in (".png", ".jpg", ".jpeg", ".bmp", ".gif"):
        raise ValueError("院徽仅支持 PNG / JPG / BMP / GIF")
    paths.ensure_dirs()
    name = "logo" + ext
    dst = os.path.join(paths.DATA_DIR, name)
    shutil.copyfile(src, dst)
    cfg = load()
    cfg["hospital"]["logo"] = name
    save(cfg)
    return name


def clear_logo() -> None:
    cfg = load()
    cfg["hospital"]["logo"] = ""
    save(cfg)


def sections_enabled() -> dict:
    return dict(load()["report"]["sections"])
