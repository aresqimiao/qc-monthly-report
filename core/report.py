"""报告装配与 Word 导出。

区块模型：报告 = 有序区块列表，每块带 type
- form     头部信息（科室/月份/编写人），表单渲染
- text     可编辑正文，用户改动后 dirty=1 不再被自动覆盖
- table    数据表格，数据锁定只读
- chart    质控图（图片）
"""
from __future__ import annotations

import json
import os
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from . import advice, aqs, config, edition, license as lic, model, qc, store
from .paths import APP_DIR as BASE, CHART_DIR, EXPORT_DIR

FONT_CN = "微软雅黑"

# 免责声明：界面首页、Word 导出首页、Excel 导出首页共用同一段文字，
# 改一处即可，避免三个地方口径不一致。
DISCLAIMER = (
    "本报告由「检验科室内质控月报工具」依据导入的质控数据自动生成，"
    "统计结果与文字建议仅供室内质量控制管理与持续改进参考，不作为患者检验结果判定或临床诊断的依据；"
    "报告结论、失控原因与纠正措施须经科室质控负责人审核确认后方可归档。"
    "数据准确性以原始 LIS / 中间件记录为准。"
)


def _disclaimer(doc):
    """在文档首页插入浅底细框免责声明，不参与正文编号，导出后固定落在第一页。"""
    t = doc.add_table(rows=1, cols=1)
    t.autofit = False
    cell = t.rows[0].cells[0]
    cell.width = Cm(15.8)
    tcPr = cell._tc.get_or_add_tcPr()
    # 注意 XML 顺序：tcBorders 必须在 shd 之前，否则 Word 打开会报内容有问题
    borders = tcPr.makeelement(qn("w:tcBorders"), {})
    for edge in ("top", "left", "bottom", "right"):
        borders.append(borders.makeelement(qn("w:%s" % edge), {
            qn("w:val"): "single", qn("w:sz"): "4", qn("w:space"): "0",
            qn("w:color"): "E2E0D8"}))
    tcPr.append(borders)
    tcPr.append(tcPr.makeelement(qn("w:shd"), {qn("w:val"): "clear", qn("w:fill"): "FAF9F5"}))

    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_before = Pt(3)
    p0.paragraph_format.space_after = Pt(1)
    p0.paragraph_format.line_spacing = 1.2
    _set_cn(p0.add_run("免责声明"), size=8.5, bold=True, color=(0x8C, 0x8B, 0x84))

    p1 = cell.add_paragraph()
    p1.paragraph_format.space_before = Pt(0)
    p1.paragraph_format.space_after = Pt(3)
    p1.paragraph_format.line_spacing = 1.3
    _set_cn(p1.add_run(DISCLAIMER), size=8, color=(0x8C, 0x8B, 0x84))
    return t


def _setup_matplotlib():
    os.makedirs(CHART_DIR, exist_ok=True)
    for name in ("Microsoft YaHei", "SimHei", "SimSun"):
        try:
            font_manager.findfont(name, fallback_to_default=False)
            plt.rcParams["font.sans-serif"] = [name]
            break
        except Exception:
            continue
    plt.rcParams["axes.unicode_minus"] = False


_setup_matplotlib()


# ---------------------------------------------------------------- 图表
def lj_chart(item: dict, path: str | None = None) -> str:
    """生成 Levey-Jennings 图，返回图片路径。"""
    pts = item["points"]
    if not pts:
        return ""
    mean_v, sd_v = item["target_mean"], item["target_sd"]
    xs = list(range(1, len(pts) + 1))
    ys = [p["value"] for p in pts]

    fig, ax = plt.subplots(figsize=(6.4, 2.65), dpi=170)
    ax.plot(xs, ys, "-", color="#378ADD", linewidth=1.0, zorder=2)
    ax.plot(xs, ys, "o", color="#185FA5", markersize=3.2, zorder=3)

    sd_labels = []
    if mean_v is not None and sd_v:
        for k, c, ls in ((0, "#5F5E5A", "-"), (1, "#97C459", "--"), (2, "#EF9F27", "--"), (3, "#E24B4A", "--")):
            for sign in ((1,) if k == 0 else (1, -1)):
                y = mean_v + sign * k * sd_v
                ax.axhline(y, color=c, linewidth=0.7 if k else 0.9, linestyle=ls, zorder=1)
                if k:
                    # 标签放在坐标区右侧外边，虚线就不会从文字中间穿过
                    t = ax.text(1.008, y, f"{'+' if sign > 0 else '-'}{k}s", fontsize=6.5,
                                color=c, va="center", ha="left", zorder=5, clip_on=False,
                                transform=ax.get_yaxis_transform())
                    sd_labels.append((y, t))

    for i, p in enumerate(pts):
        if p["status"] == "reject":
            ax.plot(i + 1, p["value"], "o", color="#E24B4A", markersize=5.2, zorder=4)
        elif p["status"] == "warn":
            ax.plot(i + 1, p["value"], "o", mfc="none", mec="#EF9F27", markersize=5.2, mew=1.1, zorder=4)

    labels = [p["d"][5:] for p in pts]
    step = max(1, len(labels) // 10)
    ax.set_xticks(xs[::step])
    ax.set_xticklabels(labels[::step], fontsize=6.5, rotation=0)
    ax.set_xlim(0.5, len(pts) + 0.8)   # 标签已移到坐标区外，右侧不再预留空白
    _lv = str(item.get("level") or "")
    _lv_txt = _lv if (not _lv or _lv.startswith("水平")) else f"{_lv}水平"
    ax.set_title(
        f"{item['item_name']}（{_lv_txt}，{item['instrument']}）  "
        f"n={item['n']}  CV={item['calc_cv']:.2f}%" if item["calc_cv"] is not None else item["item_name"],
        fontsize=8.5, pad=6,
    )
    ax.tick_params(axis="y", labelsize=6.5)
    ax.grid(axis="y", color="#D3D1C7", linewidth=0.4, alpha=0.7)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)

    # y 轴范围：以本批实测值为准。靶值/SD 若与实测严重不符（如新批号靶值尚未更新），
    # 不把 ±3s 参考线纳入视图，否则所有点会被压成贴着底部的一条直线，图就失去意义。
    if ys:
        lo, hi = min(ys), max(ys)
        base = hi - lo
        if base <= 0:
            base = abs(hi) * 0.05 or 1.0
        y_lo, y_hi = lo - base * 0.18, hi + base * 0.18
        if mean_v is not None and sd_v:
            s_lo, s_hi = mean_v - 3 * sd_v, mean_v + 3 * sd_v
            if (s_hi - s_lo) <= base * 4:
                y_lo, y_hi = min(y_lo, s_lo), max(y_hi, s_hi)
        ax.set_ylim(y_lo, y_hi)
        ax.yaxis.set_major_locator(MaxNLocator(6))   # 刻度别太密，否则标签会挤到一起
        # 落在视图外的参考线标签直接隐藏，否则会飘在右侧留白里，看着像错位
        for _y, _t in sd_labels:
            if not (y_lo - 1e-9 <= _y <= y_hi + 1e-9):
                _t.set_visible(False)

    fig.tight_layout()

    path = path or os.path.join(CHART_DIR, _chart_file(item))
    fig.savefig(path)
    plt.close(fig)
    return path


_ILLEGAL = re.compile(r'[\\/:*?"<>|\s]+')


def _chart_file(item: dict) -> str:
    """图文件名。项目代码可能是中文名、甚至带 ± > 之类字符，必须清成合法文件名。

    Windows 不允许 <>:"/\\|?*，以前只替换了斜杠，遇到「靶值±4…（>40%）」这种
    项目代码（历史脏数据）savefig 直接抛 OSError，图就整块没了。
    清理后再加一段短哈希，避免两个项目清成同一个名字互相覆盖。
    """
    import hashlib
    raw = f"{item.get('item_code') or ''}_{item.get('level') or ''}_{item.get('instrument') or ''}"
    tail = hashlib.md5(raw.encode("utf-8")).hexdigest()[:6]
    stem = _ILLEGAL.sub("_", raw).strip("_")[:40] or "chart"
    return f"lj_{stem}_{tail}.png"


GROUP_ORDER = {"生化": 0, "免疫": 1}


def _gkey(g: str):
    return qc.group_key(g)


# ---------------------------------------------------------------- L-J 图选点
LEVEL_RANK = {"低": 0, "中": 1, "高": 2, "未标注": 3}


def chart_scope_of(meta: dict) -> str:
    """图表范围：reject（默认，只画发生失控的项目）或 all（当月全部项目）。

    存在报告的 meta 里，重算时沿用生成时的选择。
    """
    return "all" if str((meta or {}).get("chart_scope") or "") == "all" else "reject"


def chart_title(no: int, item: dict) -> str:
    # 水平名本身可能就叫「水平1」，再加「水平」会写成「水平1水平」
    lv = str(item.get("level") or "")
    lv_txt = lv if (not lv or lv.startswith("水平")) else f"{lv}水平"
    return f"图 {no}　{item.get('item_name') or item['item_code']}（{lv_txt}，{item['instrument']}）质控图"


def _chart_items(items: list[dict], events: list[dict], scope: str) -> list[dict]:
    """挑出要画图的项目分组。

    scope=reject：本月发生失控的「项目 × 水平」各一张，失控多少画多少不截断；
    scope=all：当月所有质控分组（项目 × 水平 × 仪器）全画，按专业组→项目→水平排序，
    这样图和「分项目精密度分析」表的顺序一致，翻起来不会跳。
    """
    if scope == "all":
        # 同一项目同一水平当月换过批号时，items 里会有两条（批号不同），
        # 但图上只能画一条序列，且 block key 不能重复，所以按项目+水平+仪器去重。
        seen: set = set()
        out: list[dict] = []
        for i in sorted(items, key=lambda x: (_gkey(x.get("group_name") or ""), x["item_code"],
                                              LEVEL_RANK.get(x["level"], 9), x["instrument"])):
            k = (i["item_code"], i["level"], i["instrument"])
            if k in seen:
                continue
            seen.add(k)
            out.append(i)
        return out
    want: list[dict] = []
    seen: set = set()
    lv_names = ("低", "中", "高", "未标注")
    for e in events:
        if e["kind"] != "reject":
            continue
        # 跨水平事件（R-4s）的 level 写成「低 / 高」，两个水平各出一张图
        lvs = [x.strip() for x in str(e.get("level") or "").split("/") if x.strip()]
        if not lvs:
            lvs = [""]
        same_item = [i for i in items if i["item_code"] == e["item_code"]]
        # 同项目上了多台仪器时，事件里记了是哪一台，先按仪器收窄
        inst = (e.get("instrument") or "").strip()
        if inst:
            same_item = [i for i in same_item
                         if (i.get("instrument") or "") == inst] or same_item
        for lv in lvs:
            # 先按事件里的水平名精确对：「水平1 / 水平2」和「低 / 中 / 高」都适用。
            # 早先只认「低 / 中 / 高 / 未标注」，双水平数据一律落到第一个水平，
            # 于是两个水平各失控一次却只画出一张图。
            cand = [i for i in same_item if (i.get("level") or "") == lv] if lv else []
            if not cand and lv in lv_names:
                cand = [i for i in same_item if (i.get("level") or "") == lv]
            if not cand:                       # 事件没记水平，或与靶值表的叫法对不上
                cand = same_item
            for c in cand[:1]:
                k = (c["item_code"], c["level"], c["instrument"])
                if k not in seen:
                    seen.add(k)
                    want.append(c)
    return want


def section_of(key: str) -> str:
    """把区块 key 归到配置里的栏目名，供「栏目开关」过滤。

    sec3 按专业组拆成多张表、图表一张一条，都归到同一个开关下。
    """
    if key.startswith("sec3_table_"):
        return "sec3"
    if key.startswith("chart_"):
        return "charts"
    return key


# 章节标题：这里只写名字，编号统一由 _renumber() 按实际保留的区块生成。
# 关掉某一栏之后，后面的章节自动顺延，不会留下「一、二、四、五」这种跳号。
CHAPTER_TITLES = {
    "sec1_text": "本月质控工作概况",
    "sec2_table": "质控品与检测系统使用情况",
    "sec3": "分项目精密度分析",
    "sec4_table": "失控事件与处置记录",
    "sec5_trend": "趋势与异常模式分析",
    "sec6_problem": "存在问题与风险评估",
    "sec7_capa": "纠正与预防措施（CAPA）",
    "sec8_plan": "下月质控工作计划",
    "sec9_summary": "总结",
}

_CN_NUM = "一二三四五六七八九十"


def cn_num(n: int) -> str:
    """1 → 一，10 → 十，11 → 十一，21 → 二十一。报告章节最多十来章，够用。"""
    if n < 1:
        return ""
    if n <= 10:
        return _CN_NUM[n - 1]
    if n < 20:
        return "十" + _CN_NUM[n - 11]
    t, u = divmod(n, 10)
    return _CN_NUM[t - 1] + "十" + (_CN_NUM[u - 1] if u else "")


def _chapter_of(key: str) -> str:
    """区块 -> 所属章节。只有「章节标题」型栏目才占序号，表格/小结/图不占。

    归属表放在 config 里，与设置页共用，避免报告编号和设置页显示的编号各说各话。
    """
    sec = section_of(key)
    if sec not in config.SECTION_HEAD:
        return ""
    return config.SECTION_CHAPTER.get(sec, "")


_TITLE_HEAD_RE = re.compile(r"^(?:[一二三四五六七八九十]+、|表\s*\d+\s*)")


def _renumber(blocks: list[dict], extra_heads: dict | None = None) -> None:
    """按最终保留的区块重排章节号与表号，避免关闭栏目后跳号。

    先剥掉可能已有的旧编号再重排，重复调用不会叠出「表 1  表 1 」。
    """
    extra_heads = extra_heads or {}
    used: dict[str, int] = {}
    n = 0
    n_tbl = 0
    for b in blocks:
        b["title"] = _TITLE_HEAD_RE.sub("", b["title"] or "")
        if b["key"] == "sec1_table":
            n_tbl += 1
            b["title"] = f"表 {n_tbl}  {b['title']}"
        ch = extra_heads.get(b["key"]) or _chapter_of(b["key"])
        if not ch:
            continue
        if ch not in used:
            n += 1
            used[ch] = n
        b["title"] = f"{cn_num(used[ch])}、{b['title']}"


_REF_RE = re.compile(r"\{ref:([A-Za-z0-9_]+)\}")


def _resolve_refs(blocks: list[dict]) -> None:
    """把正文里的 {ref:key} 换成该栏目的最终标题（含动态编号）。

    被引用的栏目若已关闭，调用方不会写这个占位符；万一漏了，退化成「相应章节」，
    不会把 {ref:...} 这种内部标记泄漏到报告里。
    """
    titles = {b["key"]: b["title"] for b in blocks}

    def fix(s: str) -> str:
        return _REF_RE.sub(lambda m: titles.get(m.group(1)) or "相应章节", s)

    for b in blocks:
        if b.get("body"):
            b["body"] = fix(b["body"])
        d = b.get("data")
        if isinstance(d, dict):
            if isinstance(d.get("note"), str):
                d["note"] = fix(d["note"])
            if isinstance(d.get("header"), list):
                d["header"] = [fix(h) if isinstance(h, str) else h for h in d["header"]]


# ---------------------------------------------------------------- 区块构建
def build_blocks(analysis: dict, meta: dict, enabled: dict | None = None,
                 actions: dict | None = None) -> list[dict]:
    ov = analysis["overview"]
    items, events = analysis["items"], analysis["events"]
    changes = advice.batch_changes(items)
    blocks: list[dict] = []
    extra_heads: dict = {}     # 运行中临时提升为章节标题的区块（见 sec3 小结）

    def on(key: str) -> bool:
        # 基础版把「试剂批间差分析」整节关掉：配置里可能还留着 True（两版共用
        # 一份 config.json），但档位优先级更高，不能靠用户配置把它打开。
        if edition.is_basic() and key in config.BASIC_HIDDEN_SECTIONS:
            return False
        return True if enabled is None else bool(enabled.get(key, True))

    blocks.append({"key": "info", "type": "form", "title": "报告信息", "body": "", "data": {}})

    # 一、概况
    blocks.append({
        "key": "sec1_text", "type": "text", "title": CHAPTER_TITLES["sec1_text"],
        "body": advice.overview_text(ov, items), "data": {},
    })
    by_group = {}
    for i in items:
        g = by_group.setdefault(i["group_name"] or "未分组", {"n": 0, "items": set(), "rej": 0, "warn": 0, "cvok": 0, "all": 0, "insts": set()})
        g["n"] += i["n"]
        g["items"].add(i["item_code"])
        g["rej"] += i["n_reject"]
        g["warn"] += i["n_warn"]
        g["all"] += 1
        g["cvok"] += 1 if i["cv_ok"] else 0
        g["insts"].add(i["instrument"])
    rows = []
    for gname in sorted(by_group, key=_gkey):
        g = by_group[gname]
        rows.append([
            gname, len(g["items"]), len(g["insts"]), g["n"],
            f"{(1 - g['rej'] / g['n']) * 100:.2f}%" if g["n"] else "-",
            g["rej"], g["warn"],
            f"{g['cvok'] / g['all'] * 100:.1f}%" if g["all"] else "-",
        ])
    blocks.append({
        "key": "sec1_table", "type": "table", "title": "本月质控总体运行情况",
        "body": "", "data": {
            "header": ["专业组", "项目数", "仪器数", "质控次数", "在控率", "失控点数", "警告次数", "CV 达标率"],
            "rows": rows,
        },
    })

    # 二、质控品与检测系统
    lots = {}
    for i in items:
        k = (i["item_code"], i["item_name"], i["level"], i["lot"] or "未登记", i["instrument"])
        slot = lots.setdefault(k, {"n": 0, "rg": set()})
        slot["n"] += i["n"]
        slot["rg"].update(i.get("reagent_lots") or [])
    mrows = [[k[0], k[1], k[2], k[3], "/".join(sorted(v["rg"])) or "未登记", k[4], v["n"]]
             for k, v in sorted(lots.items())]
    blocks.append({
        "key": "sec2_table", "type": "table", "title": CHAPTER_TITLES["sec2_table"],
        "body": "本月各检测系统所用质控品与试剂批号情况如下表。质控品与试剂的批号、有效期与靶值来源应可追溯，"
                + edition.text("更换批号首日需做批间比对并重新确认靶值。",
                               "更换批号首日需重新确认靶值。"),
        "data": {"header": ["项目代码", "项目名称", "水平", "质控品批号", "试剂批号", "检测仪器", "质控次数"],
                 "rows": mrows},
    })

    # 三、分项目精密度分析（单位跟在项目名后同一行，压缩列数）
    hdr = ["项目", "水平", "n", "均值", "靶值", "偏倚%", "计算SD", "设定SD", "CV%", "目标CV", "判定"]
    for gname in sorted({i["group_name"] or "未分组" for i in items}, key=_gkey):
        sub = [i for i in items if (i["group_name"] or "未分组") == gname]
        rows = []
        g_reject = False
        for i in sub:
            verdict = "达标" if i["cv_ok"] else "超限"
            if i["n_reject"]:
                verdict += "*"          # * = 本月有被判失控的质控点，明细见第四部分
                g_reject = True
            label = i["item_name"] + (f"\n{i['unit']}" if i["unit"] else "")
            rows.append([
                label, i["level"], i["n"],
                f"{i['calc_mean']:.2f}" if i["calc_mean"] is not None else "-",
                f"{i['target_mean']:.2f}" if i["target_mean"] is not None else "-",
                f"{i['bias_pct']:+.1f}" if i["bias_pct"] is not None else "-",
                f"{i['calc_sd']:.3f}" if i["calc_sd"] is not None else "-",
                f"{i['target_sd']:.3f}" if i["target_sd"] is not None else "-",
                f"{i['calc_cv']:.2f}" if i["calc_cv"] is not None else "-",
                f"{i['target_cv']}",
                verdict,
            ])
        note = ""
        if g_reject:
            note = ("* 判定列标注 * 者，本月存在被判失控的质控点，"
                    "精密度判定仍以 CV% 与目标 CV 的比较为准。")
            # 失控明细那一栏被关掉时不再指向它，否则会指向一个不存在的小节
            if on("sec4_table"):
                note = ("* 判定列标注 * 者，本月存在被判失控的质控点，"
                        "精密度判定仍以 CV% 与目标 CV 的比较为准；"
                        "失控明细见「{ref:sec4_table}」。")
        blocks.append({
            "key": f"sec3_table_{gname}", "type": "table",
            "title": f"{CHAPTER_TITLES['sec3']} —— {gname}组",
            "body": "", "data": {"header": hdr, "rows": rows, "inline_unit": True,
                                 "note": note},
        })

    # 三之一、试剂批间差（当月有项目用过两个以上试剂批号才出这一栏）
    diff = qc.lot_diff_rows(items)
    if on("sec3_lots") and diff["rows"]:
        # 多台仪器同时开展时，同一「项目 × 水平」会有多行，必须标出仪器，否则两行均值不同却看不出差别来自哪台
        multi_inst = len({r.get("instrument") or "" for r in diff["rows"]}) > 1
        drows, dnote_bad = [], []
        for r in diff["rows"]:
            allow_txt = f"{r['allow_pct']:.2f}%" if r["allow_pct"] is not None else "—"
            for k, s in enumerate(r["segs"]):
                drown = [
                    r["item_name"] + (f"\n{r['unit']}" if r["unit"] else "") if k == 0 else "",
                    r["level"],
                ]
                if multi_inst:
                    drown.append(r.get("instrument") or "" if k == 0 else "")
                drown += [
                    s["lot"],
                    f"{s['start_d'][5:]}~{s['end_d'][5:]}" if s["start_d"] else "-",
                    s["n"],
                    f"{s['mean']:.2f}" if s["mean"] is not None else "-",
                    f"{s['sd']:.3f}" if s["sd"] is not None else "-",
                    f"{s['cv']:.2f}" if s["cv"] is not None else "-",
                    f"{s['diff_pct']:+.2f}" if s["diff_pct"] is not None else "基准",
                    ("基准" if k == 0 else ("可接受" if s["ok"] else
                                          ("超限" if s["ok"] is False else "待定"))) +
                    (f"（±{allow_txt}）" if k == 0 else ""),
                ]
                drows.append(drown)
            if r["ok"] is False:
                dnote_bad.append(r)

        dnote = ("判定标准按优先级取：① WS/T 403—2024 的允许偏倚；② 标准未给偏倚时按允许总误差的 1/4；"
                 "③ 两份文件均未收录时按质控靶值的 2SD 折算。以当月第一个批次为基准比对。")
        n_all = len(diff["rows"])
        if dnote_bad:
            dnote_bad.sort(key=lambda x: -(x["worst_pct"] or 0))
            bits = [f"{r['item_name']}{r['level']}"
                    + (f"（{r['instrument']}）" if multi_inst else "")
                    + f" 偏差 {r['worst_pct']:.2f}%、允许 ±{r['allow_pct']:.2f}%"
                    for r in dnote_bad[:6]]
            dnote += (f"本月 {n_all} 组批间比对中 {len(dnote_bad)} 组超限："
                      + "；".join(bits) + ("等" if len(dnote_bad) > 6 else "")
                      + "。提示换批后均值发生偏移，应重新确认靶值并核查试剂与校准。")
        else:
            worst = max(diff["rows"], key=lambda x: x["worst_pct"] or 0)
            dnote += (f"本月 {n_all} 组批间比对全部在允许范围内，"
                      f"最大偏差 {worst['worst_pct']:.2f}%"
                      f"（{worst['item_name']}{worst['level']}"
                      + (f"·{worst['instrument']}" if multi_inst else "")
                      + f"，允许 ±{worst['allow_pct']:.2f}%，依据 {worst['allow_src']}）。")
        blocks.append({
            "key": "sec3_lots", "type": "table", "title": "试剂批间差分析",
            "body": "本月下列项目更换过试剂批号。靶值与 SD 为整月一套、不随批次改变，"
                    "换批后的均值偏移需按批号分段比对才能看出来，结果如下表。"
                    + ("多台仪器同时开展，同一项目同名水平按仪器分别列出。" if multi_inst else ""),
            "data": {
                "header": (["项目", "水平", "仪器"] if multi_inst else ["项目", "水平"])
                          + ["试剂批号", "日期区间", "n",
                             "均值", "SD", "CV%", "批间偏差%", "判定"],
                "rows": drows, "inline_unit": True, "note": dnote,
                # 版心 15.6cm：项目名与判定列要够宽，其余压到刚够读
                "widths": ([3.40, 0.70, 1.35, 1.20, 1.50, 0.52, 1.35, 1.20, 1.00, 1.10, 1.80]
                           if multi_inst else
                           [3.70, 0.80, 1.30, 1.75, 0.60, 1.55, 1.40, 1.20, 1.10, 1.80]),
            },
        })

    # 分项目分析小结：表格化，一行一个「项目 × 水平」，最后一列给结论短语
    def _brief(i: dict) -> str:
        bits = []
        b = i.get("bias_pct")
        if b is not None:
            if abs(b) >= 5:
                bits.append("明显系统偏差")
            elif abs(b) >= 2:
                bits.append("轻微系统偏差")
        if i.get("calc_cv") is not None and not i.get("cv_ok"):
            bits.append("精密度需改善")
        if i.get("n_reject"):
            bits.append(f"失控 {i['n_reject']} 次")
        if (i.get("n") or 0) < 10:
            bits.append("次数偏少")
        if not bits:
            bits.append("在控，精密度达标")
        return "、".join(bits)

    srows = []
    for gname in sorted({i["group_name"] or "未分组" for i in items}, key=_gkey):
        for i in items:
            if (i["group_name"] or "未分组") != gname:
                continue
            sep = " ± "
            mean_sd = (f"{i['calc_mean']:.2f}{sep}{i['calc_sd']:.3f}"
                       if i["calc_mean"] is not None and i["calc_sd"] is not None else "-")
            tgt_sd = (f"{i['target_mean']:.2f}{sep}{i['target_sd']:.3f}"
                      if i["target_mean"] is not None and i["target_sd"] is not None else "-")
            cv_txt = (f"{i['calc_cv']:.2f}（{i['target_cv']}）"
                      if i["calc_cv"] is not None else "-")
            srows.append([
                gname, i["item_name"] + (f"\n{i['unit']}" if i["unit"] else ""), i["level"], i["n"],
                mean_sd, tgt_sd,
                f"{i['bias_pct']:+.1f}" if i["bias_pct"] is not None else "-",
                cv_txt, _brief(i),
            ])
    blocks.append({
        "key": "sec3_summary", "type": "table",
        "title": "分项目分析小结" if on("sec3") else "分项目精密度分析小结",
        "body": ("本月各项目质控结果与评价见下表；「计算均值/计算 SD」为当月实测值，"
                 "「靶值/SD」为设定值，判定与 L-J 图控制限只用设定 SD。"
                 if on("sec3") else
                 "本月各项目质控结果与评价见下表；判定与 L-J 图控制限只用设定 SD。"),
        "data": {
            "header": ["专业组", "项目", "水平", "n", "均值 ± SD", "靶值 ± SD",
                       "偏倚%", "CV%（目标）", "评价"],
            "rows": srows or [["—", "本月无有效质控数据", "", "", "", "", "", "", ""]],
            "inline_unit": True,
            # 9 列没有默认预设，按列内容分配（合计约 15.5cm）
            "widths": [2.55, 3.05, 0.80, 0.60, 1.95, 1.95, 0.95, 1.65, 2.00],
            "note": "评价列的判断依据：偏倚 <±2% 视为一致；±2%~±5% 为轻微系统偏差；>±5% 为明显系统偏差；"
                    "CV% 超过目标值为精密度需改善；n<10 时统计量仅供参考。",
        },
    })
    if not on("sec3"):
        # 三的精密度表被关掉时，小结顶上整章，避免出现一个没有编号的孤立标题
        extra_heads["sec3_summary"] = "sec3"

    # 四、失控事件（表格只列失控点，便于逐条填写原因与措施；1-2s 警告另作汇总）
    acts = actions or {}
    erows, emeta = [], []
    for e in events:
        if e["kind"] != "reject":
            continue
        # R-4s 是跨水平规则，没有「单点测定值」。把两个水平各自的实测值都写出来，
        # 用户要的是纯数字；Δz 这种符号留给表注解释，不占数据列。
        if e.get("values"):
            vtxt = " / ".join(f"{v:.2f}" for v in e["values"].values() if v is not None)
        else:
            vtxt = f"{e['value']:.2f}" if e["value"] is not None else ""
        a = acts.get((e["d"], e["item_code"])) or {}
        erows.append([
            e["d"], e["item_name"], e["level"], "失控", e["rule"],
            e.get("err") or ("随机误差" if e["rule"] in ("1-3s", "R-4s") else "系统误差"),
            vtxt, a.get("cause", ""), a.get("action", ""), a.get("verify", ""),
        ])
        # ts/instrument 是给「删掉一条失控记录 → 同一步 L-J 图里删掉那个点」用的，
        # 光有日期分不清同一天同一项目的多次测定。
        emeta.append({
            "d": e["d"], "ts": e.get("ts") or "", "item_code": e["item_code"],
            "item_name": e["item_name"], "level": e["level"],
            "instrument": e.get("instrument") or "",
            "levels": [x.strip() for x in str(e["level"]).split("/") if x.strip()],
        })
    if not erows:      # 无失控时留一行空白，便于手工补充
        erows.append([""] * 10)
        emeta.append({"d": "", "ts": "", "item_code": "", "level": "", "levels": []})

    n_rej, n_warn = ov.get("n_reject_events", 0), ov.get("n_warn_events", 0)
    n_pt = ov.get("n_reject_points", 0)
    n_cross = ov.get("n_cross_events", 0)
    warn_txt = ""
    if n_warn:
        cnt: dict = {}
        for e in events:
            if e["kind"] == "warn":
                k = f"{e['item_name']}（{e['level']}）"
                cnt[k] = cnt.get(k, 0) + 1
        brief = "；".join(f"{k} {v} 次" for k, v in sorted(cnt.items(), key=lambda x: -x[1])[:12])
        more = f" 等 {len(cnt)} 个项目" if len(cnt) > 12 else ""
        warn_txt = (f"另触发 1-2s 警告 {n_warn} 次，分布于 {len(cnt)} 个项目（水平）："
                    f"{brief}{more}。警告提示随机误差偏大或存在系统偏移趋势，"
                    f"依据 Westgard 规则不判定失控，已加强观察并结合当月 CV 变化评估。")
    if n_cross:
        cross_txt = ("表中「测定值」为同一批次各水平实测值（以「/」分隔）；"
                     "跨水平规则依据同批两个水平的关系判定，不针对单一测定值。")
        warn_txt = (warn_txt + " " + cross_txt).strip()
    blocks.append({
        "key": "sec4_table", "type": "table", "title": CHAPTER_TITLES["sec4_table"],
        "body": (f"本月共 {n_pt} 个质控点被判失控"
                 + (f"（其中 {n_cross} 起为同批跨水平判定）" if n_cross else "")
                 + f"，另有 1-2s 警告 {n_warn} 次。"
                 f"下表逐条列出失控事件，原因分析、纠正措施与验证结果需由质控人员按实际处置情况填写。"),
        "data": {
            "header": ["日期", "项目", "水平", "判定", "违反规则", "误差类型", "测定值", "原因分析", "纠正措施", "验证结果"],
            "rows": erows,
            "rows_meta": emeta,
            "editable": [7, 8, 9],          # 三列可编辑，其余锁定
            "phrase_cat": ["cause", "action", "verify"],
            "save_actions": True,
            "note": warn_txt,
        },
    })
    blocks.append({
        "key": "sec5_trend", "type": "text", "title": CHAPTER_TITLES["sec5_trend"],
        "body": _trend_text(items, events), "data": {},
    })

    # L-J 图：紧跟失控事件章节，作为证据
    scope = chart_scope_of(meta)
    charts = _chart_items(items, events, scope) if on("charts") else []
    chart_blocks = []
    no = 0
    for i in charts:
        try:
            p = lj_chart(i)
        except Exception:      # noqa: BLE001 单张图画不出来不该拖垮整份报告
            p = ""
        if not p:
            continue
        no += 1
        chart_blocks.append({
            "key": f"chart_{i['item_code']}_{i['level']}_{i['instrument']}", "type": "chart",
            "title": chart_title(no, i), "body": "",
            "data": {"path": p, "item_code": i["item_code"], "item_name": i["item_name"],
                     "level": i["level"], "instrument": i["instrument"],
                     "scope": scope},        # 删失控记录时据此判断这张图该不该留
        })
    # 插到「四、失控事件」表之后、「五、趋势」之前
    pos = next((k + 1 for k, b in enumerate(blocks) if b["key"] == "sec4_table"), len(blocks))
    blocks[pos:pos] = chart_blocks

    blocks.append({"key": "sec6_problem", "type": "text",
                   "title": CHAPTER_TITLES["sec6_problem"],
                   "body": advice.problem_lines(items, events, ov, changes), "data": {}})
    blocks.append({
        "key": "sec7_capa", "type": "table_custom",
        "title": CHAPTER_TITLES["sec7_capa"],
        "body": "下表按本月质控实际情况自动预填，其中责任人与完成时限需按科室分工确认后修改；"
                "确无对应问题的行可删除。",
        "data": {
            "header": ["存在问题", "纠正措施", "责任人", "完成时限", "验证方式"],
            "rows": advice.capa_rows(items, events, ov, changes),
        },
    })
    blocks.append({"key": "sec8_plan", "type": "text", "title": CHAPTER_TITLES["sec8_plan"],
                   "body": advice.plan_lines(items, ov, changes, events), "data": {}})
    blocks.append({"key": "sec9_summary", "type": "text", "title": CHAPTER_TITLES["sec9_summary"],
                   "body": advice.summary_text(ov, items, events), "data": {}})

    # 附：口径说明（评审时最容易被问到的部分）
    n_lab = sum(1 for i in items if i["target_src"] == "lab")
    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month:
        tgt_note = (f"{n_lab} 个质控分组采用实验室累积靶值与 SD；{n_month} 个分组因数据未提供设定值，"
                    f"按本月数据推算暂定靶值，需在后续月份继续累积确认。")
    else:
        tgt_note = f"全部 {n_lab} 个质控分组均采用实验室累积靶值与 SD，无推算的暂定靶值。"
    note = [
        f"1. 数据来源：{meta.get('source') or '质控数据文件'}，共 {ov['total_points']} 条质控记录，"
        f"时间范围 {meta.get('period') or '-'}。",
        f"2. 靶值来源：{tgt_note}",
        f"3. 判定规则：{ov.get('rule_note') or 'Westgard 多规则'}；"
        "跨水平规则（R-4s、2-2s、4-1s 等）在同一批次的不同水平之间成立，"
        "规则的开关、阈值与严重度可在「设置 → 质控规则」中调整。",
        "4. 失控判定统一使用设定 SD；文中「计算 SD」为当月实测标准差，仅用于精密度分析，不参与失控判定。",
        f"5. 目标 CV 口径：{aqs.basis_note()}；已手工设定 SD 的行按其折算 CV 判定，"
        "标准依据可在「设置 → 默认 CV 依据」中切换。",
    ]
    blocks.append({"key": "annex_note", "type": "text", "title": "附：数据来源与计算口径",
                   "body": "\n".join(note), "data": {}})

    # 栏目开关：先过滤、再统一编号。顺序反了（先编号后过滤）就会出现
    # 「一、二、四、五」这种跳号——关掉哪一栏，后面的章节要跟着顺延。
    if enabled is not None:
        blocks = [b for b in blocks if bool(enabled.get(section_of(b["key"]), True))]
    _renumber(blocks, extra_heads)
    _resolve_refs(blocks)
    # 基础版：把自动生成文字里散落的比对字样统一换成中性说法（含表注、CAPA、
    # 风险与计划）。高级版原样返回，一个字都不动。
    return edition.neutralize(blocks)


def _trend_text(items, events):
    lines = []
    for i in items:
        if i["n"] < 8:
            continue
        if i["n_reject"]:
            continue
        zs = [p["z"] for p in i["points"] if p["z"] is not None]
        if not zs:
            continue
        same_side = sum(1 for z in zs if z > 0)
        ratio = max(same_side, len(zs) - same_side) / len(zs)
        if ratio >= 0.8 and len(zs) >= 10:
            side = "高于" if same_side > len(zs) / 2 else "低于"
            lines.append(f"{i['item_name']}（{i['level']}水平）本月 {len(zs)} 个质控点中有 {max(same_side, len(zs)-same_side)} 点"
                         f"{side}靶值，呈同侧聚集分布，虽未触发失控规则，提示存在小幅系统偏差，建议关注试剂批次与校准状态。")
        elif i["sd_ratio"] and i["sd_ratio"] < 0.5:
            lines.append(f"{i['item_name']}（{i['level']}水平）当月计算 SD 明显小于设定 SD，控制限偏宽，"
                         f"可在累积足够数据后收窄 SD 以提高预警灵敏度。")
    if not lines:
        lines.append("本月各项目质控点整体呈随机分布，未见明显趋势性偏移、周期性波动或聚集现象，检测系统处于稳定受控状态。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 报告持久化
def create_report(dsid: int, meta: dict, analysis: dict) -> int:
    # 栏目由配置决定，便于各院按自己的月报格式增删章节；图的数量由失控项目数决定
    rc = config.load()["report"]
    blocks = build_blocks(analysis, meta, enabled=rc.get("sections"),
                          actions=store.actions_by_item(dsid))
    with model.conn() as c:
        cur = c.execute(
            "INSERT INTO report(dataset_id,title,month,lab_name,dept,campus,author,reviewer,"
            "report_date,rules_json,meta_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dsid, meta.get("title"), meta.get("month"), meta.get("lab_name"), meta.get("dept"),
             meta.get("campus"), meta.get("author"), meta.get("reviewer"), meta.get("report_date"),
             json.dumps(analysis.get("rules") or {}, ensure_ascii=False),
             json.dumps(meta, ensure_ascii=False), _now(), _now()),
        )
        rid = cur.lastrowid
        for i, b in enumerate(blocks):
            c.execute(
                "INSERT INTO report_block(report_id,ord,key,type,title,body,data_json,dirty) VALUES(?,?,?,?,?,?,?,0)",
                (rid, i, b["key"], b["type"], b["title"], b["body"], json.dumps(b["data"], ensure_ascii=False)),
            )
    return rid


def recalc_blocks(rid: int, dsid: int, analysis: dict, meta: dict) -> dict:
    """按当前规则集重算报告。

    用户改过的栏目（dirty=1）保留正文不动，其余整体刷新；
    这样「改了规则想重算」和「已经手写过原因分析」两件事不会互相打架。
    """
    rc = config.load()["report"]
    new_blocks = build_blocks(analysis, meta, enabled=rc.get("sections"),
                              actions=store.actions_by_item(dsid))
    keys = {b["key"] for b in new_blocks}
    updated = kept = hidden = 0
    with model.conn() as c:
        old = {r["key"]: dict(r) for r in
               c.execute("SELECT * FROM report_block WHERE report_id=?", (rid,))}
        for i, b in enumerate(new_blocks):
            o = old.get(b["key"])
            if not o:
                c.execute(
                    "INSERT INTO report_block(report_id,ord,key,type,title,body,data_json,dirty)"
                    " VALUES(?,?,?,?,?,?,?,0)",
                    (rid, i, b["key"], b["type"], b["title"], b["body"],
                     json.dumps(b["data"], ensure_ascii=False)))
                updated += 1
            elif o.get("dirty"):
                # 正文保留用户改过的，但序号与标题必须跟着新的章节排列走，
                # 否则关掉一栏重算后，手写过的章节还挂着旧编号，照样跳号。
                if o.get("type") != b["type"]:
                    # 栏目形态变了（如小结由文字改表格）：数据必须换成新的，
                    # 用户写过的文字降级为表格上方的说明，不能留在 data_json 里当表格数据。
                    c.execute(
                        "UPDATE report_block SET ord=?,title=?,type=?,body=?,data_json=?,"
                        "hidden=0 WHERE id=?",
                        (i, b["title"], b["type"], o.get("body") or b["body"],
                         json.dumps(b["data"], ensure_ascii=False), o["id"]))
                else:
                    c.execute("UPDATE report_block SET ord=?, title=?, type=?, hidden=0 WHERE id=?",
                              (i, b["title"], b["type"], o["id"]))
                kept += 1
            else:
                c.execute(
                    "UPDATE report_block SET ord=?,title=?,type=?,body=?,data_json=?,hidden=0"
                    " WHERE id=?",
                    (i, b["title"], b["type"], b["body"],
                     json.dumps(b["data"], ensure_ascii=False), o["id"]))
                updated += 1
        for k, o in old.items():
            if k in keys:
                continue
            if o.get("dirty"):
                # 栏目被关掉：手写过的正文不删，只标记隐藏，重新开启并重算即可恢复，
                # 也不会占着编号把后面的章节顶出空号。
                if not o.get("hidden"):
                    c.execute("UPDATE report_block SET hidden=1 WHERE id=?", (o["id"],))
                    hidden += 1
            elif not o.get("hidden"):
                c.execute("DELETE FROM report_block WHERE id=?", (o["id"],))
        # 外来区块（比对记录等，key 以 cmp_ 开头）不参与重算：正文由比对记录自己维护，
        # 只把序号排到标准栏目之后，免得重算后插到章节中间或与别的块撞号。
        extra = sorted([k for k in old if k.startswith("cmp_")],
                       key=lambda k: (old[k].get("ord") or 0))
        base = len(new_blocks)
        for j, k in enumerate(extra):
            if old[k].get("hidden"):
                continue
            c.execute("UPDATE report_block SET ord=?, hidden=0 WHERE id=?", (base + j, old[k]["id"]))
        c.execute("UPDATE report SET rules_json=?,updated_at=? WHERE id=?",
                  (json.dumps(analysis.get("rules") or {}, ensure_ascii=False), _now(), rid))
    return {"updated": updated, "kept": kept, "hidden": hidden}


def get_report(rid: int) -> dict | None:
    with model.conn() as c:
        r = c.execute("SELECT * FROM report WHERE id=?", (rid,)).fetchone()
        if not r:
            return None
        rep = dict(r)
        bs = c.execute("SELECT * FROM report_block WHERE report_id=? AND COALESCE(hidden,0)=0"
                       " ORDER BY ord", (rid,)).fetchall()
        rep["blocks"] = []
        for b in bs:
            d = dict(b)
            try:
                d["data"] = json.loads(d["data_json"] or "{}")
            except Exception:
                d["data"] = {}
            rep["blocks"].append(d)
        _relabel(rep["blocks"])
        if edition.is_basic():
            # 老报告可能是高级版生成的：打开时把批间差整节拿掉，其余正文、
            # 表头、表注里的比对字样换成中性说法。只改内存，不写回数据库，
            # 同一份报告用高级版打开还能看到原样。
            rep["blocks"] = [b for b in rep["blocks"]
                             if b.get("key") not in config.BASIC_HIDDEN_SECTIONS]
            for b in rep["blocks"]:
                for k in ("title", "body"):
                    if isinstance(b.get(k), str):
                        b[k] = edition.clean_text(b[k])
                if isinstance(b.get("data"), dict):
                    b["data"] = edition.neutralize(b["data"])
            _relabel(rep["blocks"])
        return rep


def _relabel(blocks: list[dict]) -> None:
    """按库里现存区块重排章节号，让 V0.22.1 之前生成的报告打开也是连续编号。

    只改内存里的标题，不写数据库：用户打开旧报告看到的编号与新建一致，
    真要落库仍是「重算」那一刻的事。

    正文/表注里的旧引用一并跟着改，否则会出现「见四、失控事件」而实际是第三部分。
    """
    if not blocks:
        return
    old = {b["key"]: b["title"] for b in blocks}
    extra: dict = {}
    # 与 build_blocks 同一规则：精密度表被关掉时，小结顶上整章
    if not any(k.startswith("sec3_table_") for k in old) and "sec3_summary" in old:
        extra["sec3_summary"] = "sec3"
    _renumber(blocks, extra)

    # 引用按「标题主干」匹配：正文里可能写着「见四、失控事件…」而现在是第三部分，
    # 也可能因为上一轮显示层改号、存回的却是新号，所以不能只比整串旧标题。
    stems = []
    for b in blocks:
        t = b["title"] or ""
        m = re.match(r"^([一二三四五六七八九十]+)、(.*)$", t)
        if m and m.group(2).strip():
            stems.append((m.group(2), t))
    if not stems:
        _resolve_refs(blocks)
        return

    def fix(s: str) -> str:
        for stem, new in stems:
            s = re.sub(r"[一二三四五六七八九十]+、\s*" + re.escape(stem), new, s)
        return s

    for b in blocks:
        if isinstance(b.get("body"), str) and b["body"]:
            b["body"] = fix(b["body"])
        d = b.get("data")
        if isinstance(d, dict) and isinstance(d.get("note"), str) and d["note"]:
            d["note"] = fix(d["note"])
        elif isinstance(d, dict) and isinstance(d.get("header"), list):
            d["header"] = [fix(h) if isinstance(h, str) else h for h in d["header"]]
    _resolve_refs(blocks)


def get_block(bid: int) -> dict | None:
    with model.conn() as c:
        r = c.execute("SELECT * FROM report_block WHERE id=?", (bid,)).fetchone()
        return dict(r) if r else None


def _meta_key(m: dict) -> str:
    return "|".join([str(m.get("ts") or ""), str(m.get("d") or ""),
                     str(m.get("item_code") or ""), str(m.get("level") or "")])


def redraw_charts_after_drop(rid: int, old_meta: list, new_meta: list) -> dict:
    """失控事件表里删掉的记录，对应到 L-J 图上就是把那个点去掉再重画。

    比对保存前后的 rows_meta 找出被删的行（按 时间戳+日期+项目+水平 认人，
    光看日期分不清同一天同一项目的多次测定），再按「项目+水平」落到每一张图上。
    返回 {"charts": [{"bid","path","title"}], "deleted": [bid]}，
    界面据此换图、撤图；没删行时两者都为空。
    """
    new_keys = {_meta_key(m) for m in (new_meta or []) if m.get("item_code")}
    dropped = [m for m in (old_meta or [])
               if m.get("item_code") and _meta_key(m) not in new_keys]
    if not dropped:
        return {"charts": [], "deleted": []}
    return redraw_charts(rid, dropped)


def redraw_charts(rid: int, dropped: list[dict]) -> dict:
    """把 dropped 里的质控点从图上剔除，就地覆盖原 PNG。

    「仅失控项目」模式下的图本来就是失控点的证据，若这个项目当月已经一条失控记录
    都不剩了，整张图撤掉（否则会出现一张没有任何红点的「失控图」）；
    「当月全部项目」模式的图与失不失控无关，只删点、不撤图。
    """
    empty = {"charts": [], "deleted": []}
    with model.conn() as c:
        rep = c.execute("SELECT * FROM report WHERE id=?", (rid,)).fetchone()
    if not rep:
        return empty
    dsid, month = rep["dataset_id"], rep["month"]
    rows = store.load_rows(dsid, month)
    if not rows:
        return empty
    analysis = qc.build_analysis(rows, store.targets_for(dsid))
    index = {(i["item_code"], i["level"], i["instrument"]): i for i in analysis["items"]}

    # (项目, 水平) → 被删掉的失控记录（一条记录 = 图上一个点）
    drop_at: dict = {}
    for m in dropped:
        code = m.get("item_code") or ""
        # 老报告的 rows_meta 只有 "低 / 高" 这种合并串，也得拆成两个水平才落得到图上
        lvs = m.get("levels") or [x.strip() for x in str(m.get("level") or "").split("/") if x.strip()]
        for lv in lvs:
            drop_at.setdefault((code, lv), []).append(m)
    if not drop_at:
        return empty

    with model.conn() as c:
        blocks = [dict(r) for r in c.execute(
            "SELECT * FROM report_block WHERE report_id=? AND type='chart' ORDER BY ord", (rid,))]

    out, deleted = [], []
    for b in blocks:
        try:
            data = json.loads(b.get("data_json") or "{}")
        except (TypeError, ValueError):
            data = {}
        item = None
        if data.get("item_code"):
            item = index.get((data["item_code"], data.get("level"), data.get("instrument")))
        if item is None:      # 老报告没写 item_code，退回用 block key 反查
            for k, it in index.items():
                if b["key"] in (f"chart_{k[0]}_{k[1]}", f"chart_{k[0]}_{k[1]}_{k[2]}"):
                    item = it
                    break
        if item is None:
            continue
        ms = drop_at.get((item["item_code"], item["level"]))
        if not ms:
            continue
        # 一条删掉的记录只去掉一个点：有时间戳按时间戳认，老报告没有时间戳就按日期找第一个，
        # 不做「同一天全删」——那会连没被删的测定一起抹掉。
        pts = list(item["points"])
        removed = 0
        for m in ms:
            ts, dd = str(m.get("ts") or ""), str(m.get("d") or "")
            hit = None
            for i, p in enumerate(pts):
                if dd and (p.get("d") or "") != dd:
                    continue
                if ts and (p.get("ts") or "") != ts:
                    continue
                hit = i
                break
            if hit is not None:
                pts.pop(hit)
                removed += 1
        if not removed:
            continue
        scope = data.get("scope") or "reject"
        if not pts or (scope == "reject"
                       and not any(p.get("status") == "reject" for p in pts)):
            # 当月已经一个失控点都不剩，这张「失控图」没有存在意义了
            deleted.append(b["id"])
            continue
        path = data.get("path") or lj_chart(item)
        try:
            lj_chart({**item, "points": pts, "n": len(pts)}, path)
        except Exception:      # noqa: BLE001 图重画失败就保留原图，不影响保存
            continue
        out.append({"bid": b["id"], "path": path, "title": b["title"], "n": len(pts),
                    "removed": removed,
                    "item_code": item["item_code"], "level": item["level"]})

    if deleted:
        with model.conn() as c:
            c.execute("DELETE FROM report_block WHERE id IN (%s)"
                      % ",".join("?" * len(deleted)), deleted)
        # 撤图之后剩下的图要重新编号，否则正文里会跳成「图 1、图 3、图 4」
        for t in renumber_chart_titles(rid):
            for o in out:
                if o["bid"] == t["bid"]:
                    o["title"] = t["title"]
    return {"charts": out, "deleted": deleted}


def renumber_chart_titles(rid: int) -> list[dict]:
    """把所有 L-J 图的标题按实际顺序重排为「图 1、图 2…」，返回 [{bid, title}]。"""
    out = []
    with model.conn() as c:
        blocks = [dict(r) for r in c.execute(
            "SELECT * FROM report_block WHERE report_id=? AND type='chart' ORDER BY ord", (rid,))]
        for n, b in enumerate(blocks, 1):
            try:
                data = json.loads(b.get("data_json") or "{}")
            except (TypeError, ValueError):
                data = {}
            if data.get("item_code") and data.get("level") is not None:
                title = chart_title(n, data)
            else:
                title = re.sub(r"^图\s*\d+", f"图 {n}", b.get("title") or "", count=1)
            if title != b.get("title"):
                c.execute("UPDATE report_block SET title=? WHERE id=?", (title, b["id"]))
            out.append({"bid": b["id"], "title": title})
    return out


def update_block(bid: int, body: str | None = None, data: dict | None = None, mark_dirty: bool = True):
    with model.conn() as c:
        if body is not None:
            c.execute("UPDATE report_block SET body=?, dirty=? WHERE id=?", (body, 1 if mark_dirty else 0, bid))
        if data is not None:
            c.execute("UPDATE report_block SET data_json=? WHERE id=?", (json.dumps(data, ensure_ascii=False), bid))
        c.execute("UPDATE report SET updated_at=? WHERE id=(SELECT report_id FROM report_block WHERE id=?)",
                  (_now(), bid))


def list_reports() -> list[dict]:
    with model.conn() as c:
        rs = c.execute(
            "SELECT r.*, (SELECT name FROM dataset d WHERE d.id=r.dataset_id) ds_name FROM report r ORDER BY r.id DESC"
        ).fetchall()
        return [dict(x) for x in rs]


def _now():
    import datetime as _d
    return _d.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- Word 导出
def _col_widths(n: int) -> list[float]:
    """按版心约 15.6cm 分配列宽。"""
    preset = {
        11: [3.40, 0.85, 0.60, 1.25, 1.25, 1.00, 1.25, 1.25, 0.95, 1.25, 1.45],
        10: [1.75, 1.70, 0.85, 0.75, 1.50, 1.55, 1.10, 2.28, 2.28, 1.90],
        8: [2.00, 1.70, 1.70, 1.90, 1.90, 1.80, 1.80, 2.80],
        7: [1.55, 3.65, 1.30, 2.35, 2.25, 2.40, 1.70],
        6: [2.40, 3.70, 1.90, 2.50, 2.70, 2.20],
        5: [4.40, 4.60, 1.90, 1.90, 2.80],
        4: [3.20, 4.60, 3.20, 4.60],
    }
    if n in preset:
        return preset[n]
    return [15.6 / n] * n


def _set_cn(run, name=FONT_CN, size=10.5, bold=False, color=None):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def _para(doc, text="", size=10.5, bold=False, align=None, first_indent=True,
          space_before=0, space_after=4, line=1.5, name=FONT_CN, color=None, outline=None,
          keep_next=False):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    pf.line_spacing = line
    if keep_next:
        pf.keep_with_next = True
    if first_indent and align is None:
        pf.first_line_indent = Pt(size * 2)
    if outline:
        pPr = p._p.get_or_add_pPr()
        el = pPr.makeelement(qn("w:outlineLvl"), {qn("w:val"): str(outline - 1)})
        pPr.append(el)
    if text:
        r = p.add_run(text)
        _set_cn(r, name=name, size=size, bold=bold, color=color)
    return p


def _table(doc, header, rows, widths=None, font=8.5, header_fill="EEEDFE", inline_unit=False):
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False

    # 收紧单元格内边距，减小行高
    tblPr = t._tbl.tblPr
    mar = tblPr.makeelement(qn("w:tblCellMar"), {})
    for side, w in (("top", 20), ("bottom", 20), ("left", 55), ("right", 55)):
        mar.append(mar.makeelement(qn(f"w:{side}"), {qn("w:w"): str(w), qn("w:type"): "dxa"}))
    tblPr.append(mar)

    hdr = t.rows[0].cells
    for i, h in enumerate(header):
        hdr[i].text = ""
        p = hdr[i].paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(str(h))
        _set_cn(r, size=font, bold=True)
        shd = hdr[i]._tc.get_or_add_tcPr().makeelement(qn("w:shd"), {
            qn("w:val"): "clear", qn("w:color"): "auto", qn("w:fill"): header_fill})
        hdr[i]._tc.get_or_add_tcPr().append(shd)

    # 表头跨页重复
    trPr = t.rows[0]._tr.get_or_add_trPr()
    trPr.append(trPr.makeelement(qn("w:tblHeader"), {qn("w:val"): "true"}))

    for row in rows:
        tr = t.add_row()
        # 禁止单行跨页断开
        tr._tr.get_or_add_trPr().append(tr._tr.get_or_add_trPr().makeelement(qn("w:cantSplit"), {}))
        cells = tr.cells
        blank = all((v is None or str(v).strip() == "") for v in row)
        if blank:
            trPr = tr._tr.get_or_add_trPr()
            h = trPr.makeelement(qn("w:trHeight"), {qn("w:val"): "510", qn("w:hRule"): "atLeast"})
            trPr.append(h)
        for i, v in enumerate(row):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if i else WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.line_spacing = 1.0
            segs = ("" if v is None else str(v)).split("\n")
            # 项目列：单位跟在名称后同一行，用略小的字号，避免每行被撑成两行
            if inline_unit and len(segs) == 2:
                r = p.add_run(segs[0])
                _set_cn(r, size=font)
                if segs[1].strip():
                    r = p.add_run(" " + segs[1].strip())
                    _set_cn(r, size=max(font - 1.3, 6.0), color=(0x5F, 0x5E, 0x5A))
                continue
            for k, seg in enumerate(segs):
                if k:
                    br = p.add_run()
                    br.add_break()
                    _set_cn(br, size=font)
                r = p.add_run(seg)
                _set_cn(r, size=font if k == 0 else max(font - 1.2, 6.0))

    if widths:
        t.autofit = False
        tblPr = t._tbl.tblPr
        tblW = tblPr.find(qn("w:tblW"))
        if tblW is None:
            tblW = tblPr.makeelement(qn("w:tblW"), {})
            tblPr.insert_element_before(
                tblW, "w:jc", "w:tblCellSpacing", "w:tblInd", "w:tblBorders",
                "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
        tblW.set(qn("w:type"), "dxa")
        tblW.set(qn("w:w"), str(int(sum(widths) * 567)))
        grid = t._tbl.find(qn("w:tblGrid"))
        if grid is not None:
            cols = grid.findall(qn("w:gridCol"))
            for gc, w in zip(cols, widths):
                gc.set(qn("w:w"), str(int(w * 567)))
        for i, w in enumerate(widths):
            for row in t.rows:
                row.cells[i].width = Cm(w)
    return t


def export_docx(rep: dict, out_path: str) -> str:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.6)
    sec.top_margin = Cm(2.4)
    sec.bottom_margin = Cm(2.2)

    st = doc.styles["Normal"]
    st.font.name = FONT_CN
    st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT_CN)
    st.font.size = Pt(10.5)

    # 页眉
    hp = sec.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = hp.add_run(f"{rep.get('lab_name') or ''}　{rep.get('dept') or '检验科'}")
    _set_cn(r, size=9, color=(0x5F, 0x5E, 0x5A))

    # 页脚水印：只写医院名（试用期显示 demo），不写授权号，免得干扰阅读
    try:
        fp = sec.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fr = fp.add_run(lic.watermark())
        _set_cn(fr, size=8, color=(0x8C, 0x8B, 0x84))
    except Exception:
        pass

    # 免责声明：放在文档最上方，标题之前，打开第一页即可见
    _disclaimer(doc)
    _para(doc, "", size=5, first_indent=False, space_after=2)

    # 院徽（如已配置）
    _logo = config.logo_path()
    if _logo:
        try:
            doc.add_picture(_logo, width=Cm(2.3))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        except Exception:
            pass

    # 标题（院名长时自动降字号，避免折行后只剩两三个字单独成行）
    _title = rep.get("title") or "检验科室内质控月度总结报告"
    _tsize = 17 if len(_title) <= 26 else (15 if len(_title) <= 32 else 13.5)
    _para(doc, _title, size=_tsize, bold=True,
          align=WD_ALIGN_PARAGRAPH.CENTER, first_indent=False, space_before=6, space_after=4, name="微软雅黑")
    sub = f"报告期间：{rep.get('month') or '-'}　｜　报告日期：{rep.get('report_date') or '-'}"
    _para(doc, sub, size=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, first_indent=False,
          space_after=10, color=(0x5F, 0x5E, 0x5A))

    info = [
        ["报告科室", rep.get("dept") or "", "院区", rep.get("campus") or ""],
        ["报告月份", rep.get("month") or "", "质控负责人", rep.get("author") or ""],
        ["审核人", rep.get("reviewer") or "", "数据来源", rep.get("source_note") or "LIS / 中间件导出"],
    ]
    t = doc.add_table(rows=0, cols=4)
    t.style = "Table Grid"
    t.autofit = False
    for row in info:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.space_before = Pt(0)
            r = p.add_run(v)
            _set_cn(r, size=9, bold=(i % 2 == 0))
    for i, w in enumerate(_col_widths(4)):
        for row in t.rows:
            row.cells[i].width = Cm(w)
    _para(doc, "", size=5, first_indent=False, space_after=2)

    for b in rep["blocks"]:
        typ, title, body, data = b["type"], b["title"], b["body"] or "", b["data"]
        if typ == "form":
            continue
        if title and typ != "chart":
            _para(doc, title, size=12, bold=True, first_indent=False, space_before=9,
                  space_after=4, outline=1, keep_next=True)
        if body:
            for line in body.split("\n"):
                s = line.strip()
                if not s:
                    continue
                if s.startswith("【"):
                    _para(doc, s, size=10.5, bold=True, first_indent=False,
                          space_before=5, space_after=2)
                elif s[:1].isdigit() and ("." in s[:4]):
                    _para(doc, s, size=10.5, first_indent=False, space_after=3)
                else:
                    _para(doc, s, size=10.5)
        if typ in ("table", "table_custom") and data.get("header"):
            rows = data.get("rows") or []
            if rows:
                n = len(data["header"])
                _table(doc, data["header"], rows,
                       widths=data.get("widths") or _col_widths(n),
                       font=7.5 if n >= 10 else (8.0 if n >= 6 else 8.5),
                       inline_unit=bool(data.get("inline_unit")))
                note = (data.get("note") or "").strip()
                if note:
                    # 表注跟随表格：让最后一行与表注同页，避免表注单独掉到下一页页首
                    try:
                        for _c in doc.tables[-1].rows[-1].cells:
                            for _p in _c.paragraphs:
                                _p.paragraph_format.keep_with_next = True
                    except Exception:
                        pass
                    _p = _para(doc, note, size=7.5, first_indent=False, space_before=2,
                               space_after=2, line=1.15, color=(0x5F, 0x5E, 0x5A))
                    _p.paragraph_format.keep_together = True   # 表注不跨页拆开
                _para(doc, "", size=4, first_indent=False, space_after=2)
        if typ == "chart" and data.get("path") and os.path.exists(data["path"]):
            doc.add_picture(data["path"], width=Cm(15.4))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            doc.paragraphs[-1].paragraph_format.space_before = Pt(6)
            doc.paragraphs[-1].paragraph_format.space_after = Pt(2)
            # 题注在图片下方，必须跟图同页，否则会出现"图在上页、题在下页"
            doc.paragraphs[-1].paragraph_format.keep_with_next = True
            if title:
                _para(doc, title, size=9, align=WD_ALIGN_PARAGRAPH.CENTER, first_indent=False,
                      space_before=0, space_after=10, color=(0x5F, 0x5E, 0x5A))

    # 签署
    _para(doc, "", size=10, first_indent=False, space_before=14)
    _para(doc, f"报告人（签字）：{rep.get('author') or '____________'}　　　"
               f"审核人（签字）：{rep.get('reviewer') or '____________'}　　　"
               f"日期：{rep.get('report_date') or '____________'}",
          size=10, first_indent=False, align=WD_ALIGN_PARAGRAPH.RIGHT)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    doc.save(out_path)
    return out_path


# ---------------------------------------------------------------- Excel 导出
# 与 Word 版一一对应：报告信息与正文一个表，每个表格栏目一个表，质控图一个表。
# 单独写而不是把 Word 转过去的原因：Word 的版式（列宽、合并、分页）在 Excel 里
# 都是负担，医院拿去多半是要排序、做透视、贴到别的报表里。
_XL_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_SHEET_BAD_RE = re.compile(r"[\\/*?:\[\]]")


def _xl_num(v):
    """表格里的数字大多是字符串（"+1.2"、"±2.00%"、"-"，还有 "12.3（5.0）"）。
    纯数字的转成数值，Excel 里才能排序求和；带符号带单位的原样保留。"""
    if v is None:
        return ""
    if isinstance(v, bool) or isinstance(v, (int, float)):
        return v
    t = str(v).strip()
    if t and _XL_NUM_RE.match(t):
        try:
            return float(t) if "." in t else int(t)
        except ValueError:
            return str(v)
    return str(v)


def _xl_w(s) -> int:
    """列宽估算：中文按 2 个字符算。"""
    t = "" if s is None else str(s)
    return sum(2 if ord(c) > 127 else 1 for c in t)


def _xl_sheet_name(title: str, used: set) -> str:
    """工作表名：去掉章节号与 Excel 不认的字符，重名补序号。"""
    t = _SHEET_BAD_RE.sub("", (title or "表").replace("\n", " ")).strip()
    t = re.sub(r"^[一二三四五六七八九十]+、", "", t).strip()
    t = t.replace("——", "-").replace("  ", " ")[:28] or "表"
    name, k = t, 2
    while name in used:
        name = f"{t[:25]}({k})"
        k += 1
    used.add(name)
    return name


# 工作表用短名：报告里的标题带「表 1」「—— DXI800-1 组」这类定位信息，
# 标签页只 28 字，照搬会被截成看不懂的半截。
_XL_SHORT = {
    "sec1_table": "总体运行情况",
    "sec2_table": "质控品与检测系统",
    "sec3_lots": "试剂批间差",
    "sec3_summary": "分项目小结",
    "sec4_table": "失控事件与处置",
    "sec7_capa": "CAPA",
}


def _xl_table_name(block: dict, used: set) -> str:
    key = block.get("key") or ""
    if key.startswith("sec3_table_"):
        # 专业组名常常就是仪器的全称（DXI800-1 美国贝克曼全自动化学发光分析仪），
        # 标签页只留前 14 字，够区分是哪台，也不会被 Excel 截成半截
        g = key[len("sec3_table_"):][:14]
        return _xl_sheet_name("精密度-" + g, used)
    return _xl_sheet_name(_XL_SHORT.get(key) or (block.get("title") or "表"), used)


def export_xlsx(rep: dict, out_path: str) -> str:
    """月报导出为 Excel。返回文件路径。"""
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    FONT = "微软雅黑"
    HEAD_FILL = "EEEDFE"
    _thin = Side(style="thin", color="D6D5CE")
    BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)
    body_font = Font(name=FONT, size=10)
    wrap_top = Alignment(horizontal="left", vertical="top", wrap_text=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "报告信息"
    for c in range(1, 9):
        ws.column_dimensions[get_column_letter(c)].width = 13

    # 免责声明放在第一行，与 Word 首页那段文字完全一致
    ws.cell(row=1, column=1).value = "免责声明：" + DISCLAIMER
    ws.merge_cells("A1:H1")
    c = ws.cell(row=1, column=1)
    c.font = Font(name=FONT, size=9, color="8C8B84")
    c.alignment = Alignment(wrap_text=True, vertical="center")
    c.fill = PatternFill("solid", fgColor="FAF9F5")
    ws.row_dimensions[1].height = 44

    ws.cell(row=2, column=1).value = rep.get("title") or "检验科室内质控月度总结报告"
    ws.merge_cells("A2:H2")
    c = ws.cell(row=2, column=1)
    c.font = Font(name=FONT, size=15, bold=True)
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 30

    info = [
        ("医院", rep.get("lab_name") or "", "科室", rep.get("dept") or ""),
        ("院区", rep.get("campus") or "", "报告月份", rep.get("month") or ""),
        ("报告日期", rep.get("report_date") or "", "质控负责人", rep.get("author") or ""),
        ("审核人", rep.get("reviewer") or "", "数据来源", rep.get("source_note") or "LIS / 中间件导出"),
    ]
    row = 4
    for l1, v1, l2, v2 in info:
        for col, txt, is_label in ((1, l1, True), (2, v1, False), (5, l2, True), (6, v2, False)):
            cell = ws.cell(row=row, column=col)
            cell.value = txt
            cell.border = BORDER
            if is_label:
                cell.font = Font(name=FONT, size=10, color="5F5E5A")
                cell.fill = PatternFill("solid", fgColor="FAFAF8")
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="left", vertical="center")
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=4)
        ws.merge_cells(start_row=row, start_column=6, end_row=row, end_column=8)
        row += 1

    blocks = [b for b in (rep.get("blocks") or []) if (b.get("type") or "") != "form"]
    used = {"报告信息"}
    charts = []

    for b in blocks:
        typ, title, body = b.get("type"), b.get("title") or "", b.get("body") or ""
        data = b.get("data") or {}

        if typ == "chart":
            if data.get("path") and os.path.exists(data["path"]):
                charts.append(b)
            continue

        if typ == "text":
            # 正文按「标题 + 整段」写，跨列合并后自动换行，读起来还是报告的样子
            row += 1
            cell = ws.cell(row=row, column=1)
            cell.value = title
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            cell.font = Font(name=FONT, size=12, bold=True)
            cell.alignment = Alignment(horizontal="left", vertical="center")
            cell.fill = PatternFill("solid", fgColor=HEAD_FILL)
            ws.row_dimensions[row].height = 22
            if body.strip():
                row += 1
                cell = ws.cell(row=row, column=1)
                cell.value = body.strip()
                ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
                cell.font = body_font
                cell.alignment = wrap_top
                # 合并 8 列约 104 字符宽 ≈ 每行 50 个汉字，按此估行高
                n_lines = sum(max(1, -(-len(ln) // 50)) for ln in body.strip().split("\n"))
                ws.row_dimensions[row].height = min(409, max(16, n_lines * 15 + 4))
            continue

        if typ in ("table", "table_custom") and data.get("header"):
            header = data["header"]
            rows = data.get("rows") or []
            name = _xl_table_name(b, used)
            sh = wb.create_sheet(name)
            ncol = len(header)

            # 标题行：页面里带「三、」这类编号，表内保留（导出的 Excel 也能看出章节顺序）
            sh.cell(row=1, column=1).value = title
            sh.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(ncol, 1))
            c = sh.cell(row=1, column=1)
            c.font = Font(name=FONT, size=12, bold=True)
            c.alignment = Alignment(horizontal="left", vertical="center")
            c.fill = PatternFill("solid", fgColor=HEAD_FILL)
            sh.row_dimensions[1].height = 24

            for i, h in enumerate(header, 1):
                cell = sh.cell(row=2, column=i)
                cell.value = h
                cell.font = Font(name=FONT, size=10, bold=True)
                cell.fill = PatternFill("solid", fgColor="F4F3EE")
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell.border = BORDER
            sh.row_dimensions[2].height = 30

            left_cols = {"项目", "水平", "仪器", "日期", "判定", "违反规则", "误差类型",
                         "原因分析", "纠正措施", "验证结果", "存在问题", "责任人",
                         "完成时限", "验证方式", "试剂批号", "日期区间", "专业组", "说明"}
            for ri, vals in enumerate(rows, 3):
                for ci, v in enumerate(vals, 1):
                    cell = sh.cell(row=ri, column=ci)
                    cell.value = _xl_num(v)
                    cell.font = body_font
                    cell.border = BORDER
                    cell.alignment = Alignment(
                        horizontal="left" if header[ci - 1] in left_cols else "center",
                        vertical="center", wrap_text=True)
                    if isinstance(cell.value, float):
                        cell.number_format = "0.00"
                sh.row_dimensions[ri].height = 26

            # 列宽：取标题与内容的较大者，长文本列给个上限，免得一列占满屏
            for ci, h in enumerate(header, 1):
                vals = [h] + [str(r[ci - 1]) if ci - 1 < len(r) else "" for r in rows[:60]]
                w = max(_xl_w(v) for v in vals) if vals else 8
                sh.column_dimensions[get_column_letter(ci)].width = min(max(w + 3, 7), 42)

            sh.freeze_panes = "A3"
            if rows:
                sh.auto_filter.ref = f"A2:{get_column_letter(ncol)}{2 + len(rows)}"

            note = (data.get("note") or "").strip()
            if note:
                nr = 3 + len(rows) + 1
                cell = sh.cell(row=nr, column=1)
                cell.value = note
                sh.merge_cells(start_row=nr, start_column=1,
                               end_row=nr, end_column=max(ncol, 1))
                cell.font = Font(name=FONT, size=9, color="8C8B84")
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
                sh.row_dimensions[nr].height = min(120, max(18, (-(-len(note) // 60)) * 15))

    if charts:
        sh = wb.create_sheet("质控图")
        sh.column_dimensions["A"].width = 100
        r = 1
        for b in charts:
            path = b["data"]["path"]
            try:
                img = XImage(path)
            except Exception:            # noqa: BLE001 单张图坏了不该让整个导出失败
                continue
            ratio = 620 / max(img.width, 1)
            img.width, img.height = int(img.width * ratio), int(img.height * ratio)
            sh.cell(row=r, column=1).value = b.get("title") or ""
            sh.cell(row=r, column=1).font = Font(name=FONT, size=10, bold=True)
            r += 1
            sh.add_image(img, f"A{r}")
            r += max(1, int(img.height / 15) + 1)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    wb.save(out_path)
    return out_path
