"""历史回顾的 Word / Excel 导出。

数据来源就是 history.analyze() 的结果，与界面同一份，不另算一套口径：
  概览 KPI → 月度对比 → 分项目明细 → 逐月明细 → 质控图

Word 用于打印/上报：分项目明细列多，单独给一页横向。
Excel 用于继续算：每个表一个工作表，表头冻结、列宽按内容给、数字保留 2 位。
"""
from __future__ import annotations

import datetime as dt
import os

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import aqs, config, license as lic
from .report import DISCLAIMER, FONT_CN, _disclaimer, _para, _set_cn, _table, cn_num

FONT_XL = "微软雅黑"
HEAD_FILL = "EEEDFE"
GRAY = RGBColor(0x5F, 0x5E, 0x5A)


# ---------------------------------------------------------------- 公用小件
def _f(v, n=2):
    """数值转文本：None 显示破折号，避免 Word 里出现 'None'。"""
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):.{n}f}"
    except (TypeError, ValueError):
        return str(v)


def _pct(v, n=2):
    return "—" if v is None else f"{float(v):.{n}f}%"


def _signed(v, n=1):
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{x:+.{n}f}"


def _span(res: dict) -> str:
    ms = res.get("months") or []
    return f"{ms[0]} ~ {ms[-1]}" if len(ms) > 1 else (ms[0] if ms else "")


def _dept() -> str:
    try:
        return (config.load().get("hospital") or {}).get("dept") or "检验科"
    except Exception:      # noqa: BLE001  配置损坏时不要让导出失败
        return "检验科"


def _kpis(res: dict) -> list[tuple[str, str]]:
    ov = res.get("overview") or {}
    return [
        ("质控点数", str(ov.get("total_points", 0))),
        ("项目数", str(ov.get("n_items", 0))),
        ("仪器数", str(ov.get("n_instruments", 0))),
        ("月份数", str(len(res.get("months") or []))),
        ("在控率", _pct(ov.get("in_control_rate"))),
        ("失控点", str(ov.get("n_reject_points", 0))),
        ("1-2s 警告", str(ov.get("n_warn_events", 0))),
        ("CV 达标率", _pct(ov.get("cv_ok_rate"), 1)),
    ]


ITEM_HEADER = ["项目", "水平", "仪器", "质控品批号", "试剂批号", "n", "均值", "靶值",
               "偏倚%", "CV%", "目标CV", "失控", "判定"]
ITEM_WIDTH = [2.8, 1.1, 2.4, 2.4, 2.4, 1.2, 2.0, 2.0, 1.6, 1.6, 1.6, 1.2, 3.8]


def _item_row(i: dict) -> list:
    return [
        i["item_name"] + (f"\n{i['unit']}" if i.get("unit") else ""),
        i.get("level") or "—",
        i.get("instrument") or "—",
        i.get("lot") or "—",
        i.get("reagent_lot") or "—",
        i.get("n", 0),
        _f(i.get("calc_mean")),
        _f(i.get("target_mean")),
        _signed(i.get("bias_pct")),
        _f(i.get("calc_cv")),
        _f(i.get("target_cv"), 1),
        i.get("n_reject", 0),
        "达标" if i.get("cv_ok") else "超限",
    ]


def _month_rows(res: dict) -> list[list]:
    out = []
    for m in res.get("monthly") or []:
        out.append([m["month"], m.get("n_points", 0), m.get("reject", 0), m.get("warn", 0),
                    _pct(m.get("in_control_rate")), _pct(m.get("cv_ok_rate"), 1)])
    return out


# ---------------------------------------------------------------- Word
def _section(doc, landscape: bool = False):
    sec = doc.add_section(WD_SECTION.NEW_PAGE)
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = Cm(29.7), Cm(21.0)
        sec.left_margin = sec.right_margin = Cm(1.8)
        sec.top_margin = sec.bottom_margin = Cm(1.6)
    else:
        sec.orientation = WD_ORIENT.PORTRAIT
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.6)
        sec.top_margin = Cm(2.4)
        sec.bottom_margin = Cm(2.2)
    return sec


def _h1(doc, text: str):
    p = _para(doc, text, size=12, bold=True, first_indent=False,
              space_before=10, space_after=6, line=1.4, keep_next=True)
    return p


def _h1n(doc, text: str, cnt: list):
    """带章号的标题。cnt 是外部计数器（单元素 list）：
    质控总结、质控图都可能没有内容而不输出，用固定写成「二、」「五、」会跳号。"""
    cnt[0] += 1
    return _h1(doc, f"{cn_num(cnt[0])}、{text}")



# ---------------------------------------------------------------- 失控项目小结
def _rej_rows(res: dict, summary: dict) -> list[tuple[str, str, str]]:
    """(标题, 正文, 图路径键) 三元组，docx 与 xlsx 共用同一份取数。"""
    text_map = (summary or {}).get("reject") or {}
    out = []
    for k, it in enumerate(res.get("reject_items") or [], 1):
        lv = f"（{it['level']}）" if it.get("level") else ""
        title = f"{k}. {it['item_name']}{lv}" + (f" · {it['instrument']}" if it.get("instrument") else "")
        out.append((title, text_map.get(it.get("chart_key")) or it.get("text") or "",
                    it.get("chart_key") or ""))
    return out


def _rej_doc(doc, res, summary, charts, CH):
    rows = _rej_rows(res, summary)
    if not rows:
        return
    _h1n(doc, "失控项目分析小结", CH)
    _para(doc, f"所选区间共有 {len(rows)} 个「项目 × 水平 × 仪器」分组出现质控失控，"
               "逐个说明失控点的分布、触发规则与处置方向；未失控的项目不在此列。",
          size=9, first_indent=False, space_after=6, line=1.5, color=GRAY)
    for title, text, key in rows:
        _para(doc, title, size=10.5, bold=True, first_indent=False,
              space_before=8, space_after=2, line=1.4, keep_next=True)
        _para(doc, text, size=10.5, line=1.75, space_after=4)
        path = (charts or {}).get(key)
        if path and os.path.exists(path):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(6)
            p.add_run().add_picture(path, width=Cm(14.0))


def _cmp_doc(doc, res, summary, chart_path, CH):
    cmp = res.get("inst_cmp") or {}
    rows = cmp.get("rows") or []
    if not rows:
        return
    _h1n(doc, "仪器间比对", CH)
    text = ((summary or {}).get("cmp") or "").strip() or \
           ((cmp.get("summary") or {}).get("text") or "")
    _para(doc, text, size=10.5, line=1.75, space_after=6)
    body = []
    for r in rows:
        allow = r.get("allow_pct")
        for s in r["segs"]:
            if s.get("ref"):
                verdict, diff = "参考", "—"
            elif s.get("diff_pct") is None or allow is None:
                verdict, diff = "待定", "—"
            else:
                verdict = "合格" if s.get("ok") else "超限"
                diff = _signed(s["diff_pct"], 2)
            body.append([
                r["item_name"] + (f"\n{r['unit']}" if r.get("unit") else "")
                + (f"\n{r['level']}" if r.get("level") else ""),
                s["instrument"], s.get("n", 0), _f(s.get("mean")),
                _f(s.get("cv")), diff,
                "—" if allow is None else f"±{allow:.2f}%",
                r.get("allow_src") or "—", verdict,
            ])
    _table(doc, ["项目", "仪器", "n", "均值", "CV%", "偏差%", "允许", "依据", "判定"],
           body, widths=[4.2, 2.5, 1.1, 1.9, 1.4, 1.5, 1.6, 3.4, 1.4],
           font=8, inline_unit=True)
    _para(doc, "判定依据按优先级取：① WS/T 403—2024 允许偏倚；② 标准未给偏倚时取允许总误差的 1/4；"
               "③ 两者均未收录时按质控靶值的 2SD 折算。参考仪器为点数最多的一台，其余各台与之比较。",
          size=9, first_indent=False, space_before=4, space_after=4, line=1.5, color=GRAY)
    if chart_path and os.path.exists(chart_path):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(chart_path, width=Cm(14.0))


def _rej_sheet(wb, res, summary):
    rows = _rej_rows(res, summary)
    if not rows:
        return
    ws = wb.create_sheet("失控项目小结")
    body = []
    for k, ((title, text, _key), it) in enumerate(zip(rows, res.get("reject_items") or []), 1):
        body.append([k, it.get("item_name", ""), it.get("level") or "",
                     it.get("instrument") or "", it.get("n", 0), it.get("n_reject", 0),
                     " / ".join(it.get("rules") or []), it.get("days") or "", text])
    _sheet(ws, ["序号", "项目", "水平", "仪器", "质控次数", "失控次数", "触发规则", "失控日期", "分析小结"],
           body, widths=[6, 20, 7, 14, 10, 10, 18, 18, 90])


def _cmp_sheet(wb, res, summary, chart_path=""):
    cmp = res.get("inst_cmp") or {}
    rows = cmp.get("rows") or []
    if not rows:
        return
    ws = wb.create_sheet("仪器间比对")
    body = []
    for r in rows:
        allow = r.get("allow_pct")
        for s in r["segs"]:
            if s.get("ref"):
                verdict, diff = "参考", None
            elif s.get("diff_pct") is None or allow is None:
                verdict, diff = "待定", None
            else:
                verdict = "合格" if s.get("ok") else "超限"
                diff = round(float(s["diff_pct"]), 2)
            body.append([r["item_name"], r.get("level") or "", s["instrument"],
                         s.get("n", 0),
                         round(float(s["mean"]), 2) if s.get("mean") is not None else None,
                         round(float(s["cv"]), 2) if s.get("cv") is not None else None,
                         diff, allow, r.get("allow_src") or "", verdict])
    _sheet(ws, ["项目", "水平", "仪器", "n", "均值", "CV%", "偏差%", "允许偏差%", "判定依据", "判定"],
           body, widths=[20, 7, 14, 7, 11, 9, 9, 12, 24, 8], num_cols=[5, 6, 7])
    if chart_path and os.path.exists(chart_path):
        img = XImage(chart_path)
        ratio = 620 / max(img.width, 1)
        img.width, img.height = int(img.width * ratio), int(img.height * ratio)
        ws.add_image(img, f"L2")


# ---------------------------------------------------------------- 试剂批间差
def _lot_rows(res: dict, summary: dict) -> list[list]:
    """批间差逐段一行，docx 与 xlsx 共用。首段是基准，偏差记「基准」。"""
    text_map = {}
    diff = res.get("lot_diff") or {}
    body = []
    for r in diff.get("rows") or []:
        allow = r.get("allow_pct")
        segs = [s for s in (r.get("segs") or [])]
        first = True
        for s in segs:
            if s.get("diff_pct") == 0:
                verdict, dev = "基准", "基准"
            elif s.get("diff_pct") is None or allow is None:
                verdict, dev = "待定", "—"
            else:
                verdict = "合格" if s.get("ok") else "超限"
                dev = _signed(s["diff_pct"], 2)
            body.append([
                r["item_name"] + (f"\n{r['unit']}" if r.get("unit") else "") if first else "",
                r.get("level") or "",
                (r.get("instrument") or "") if first else "",
                s.get("lot") or "",
                f"{s['start_d'][5:]}~{s['end_d'][5:]}" if s.get("start_d") else "-",
                s.get("n", 0), _f(s.get("mean")), _f(s.get("cv")), dev,
                "—" if allow is None else f"±{allow:.2f}%",
                r.get("allow_src") or "—", verdict,
            ])
            first = False
    return body


def _lot_doc(doc, res, summary, chart_path, CH):
    diff = res.get("lot_diff") or {}
    if not (diff.get("rows") or []):
        return
    _h1n(doc, "试剂批间差总结", CH)
    text = ((summary or {}).get("lot") or "").strip() or \
           ((diff.get("summary") or {}).get("text") or "")
    _para(doc, text, size=10.5, line=1.75, space_after=6)
    body = [r[:10] + [r[11]] for r in _lot_rows(res, summary)]     # 依据列进表注，版面放得下
    _table(doc, ["项目", "水平", "仪器", "试剂批号", "日期区间", "n", "均值", "CV%",
                 "批间偏差%", "允许", "判定"],
           body, widths=[2.8, 0.8, 2.2, 1.95, 1.95, 0.7, 1.5, 1.3, 1.45, 0.95, 1.0],
           font=8, inline_unit=True)
    srcs = sorted({r.get("allow_src") for r in (diff.get("rows") or []) if r.get("allow_src")})
    _para(doc, "以每组首个批号为基准，其余批次与之比较；可接受偏差按优先级取："
               "① WS/T 403—2024 允许偏倚；② 标准未给偏倚时取允许总误差的 1/4；"
               "③ 两者均未收录时按质控靶值的 2SD 折算。"
               + (f"本次涉及依据：{'、'.join(srcs)}。" if srcs else ""),
          size=9, first_indent=False, space_before=4, space_after=4, line=1.5, color=GRAY)
    if chart_path and os.path.exists(chart_path):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(chart_path, width=Cm(14.0))


def _lot_sheet(wb, res, summary, chart_path=""):
    diff = res.get("lot_diff") or {}
    if not (diff.get("rows") or []):
        return
    ws = wb.create_sheet("试剂批间差")
    text = ((summary or {}).get("lot") or "").strip() or \
           ((diff.get("summary") or {}).get("text") or "")
    ws["A1"] = "分析小结"
    ws["A1"].font = Font(name=FONT_XL, size=11, bold=True)
    ws["A1"].fill = PatternFill("solid", fgColor=HEAD_FILL)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws["A1"].border = BORDER
    ws["B1"] = text
    ws["B1"].font = Font(name=FONT_XL, size=10.5)
    ws["B1"].alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    ws["B1"].border = BORDER
    ws.merge_cells("B1:L1")
    ws.row_dimensions[1].height = max(46, min(200, (text.count("。") + 1) * 16))

    body = _lot_rows(res, summary)
    r0 = 3
    header = ["项目", "水平", "仪器", "试剂批号", "日期区间", "n", "均值", "CV%",
              "批间偏差%", "允许偏差%", "判定依据", "判定"]
    for c, h in enumerate(header, 1):
        cell = ws.cell(row=r0, column=c)
        cell.value = h
        cell.fill = PatternFill("solid", fgColor=HEAD_FILL)
        cell.font = Font(name=FONT_XL, size=10, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    for i, row in enumerate(body, r0 + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(row=i, column=c)
            cell.value = v
            cell.font = Font(name=FONT_XL, size=10)
            cell.border = BORDER
            cell.alignment = Alignment(
                horizontal="left" if c in (1, 3, 4, 5, 11) else "center",
                vertical="center", wrap_text=True)
    for i, w in enumerate([18, 7, 16, 13, 15, 7, 11, 9, 12, 12, 24, 8], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[r0].height = 30
    if chart_path and os.path.exists(chart_path):
        img = XImage(chart_path)
        ratio = 620 / max(img.width, 1)
        img.width, img.height = int(img.width * ratio), int(img.height * ratio)
        ws.add_image(img, f"N{r0 + 1}")


def export_docx(res: dict, out_path: str, charts: list[dict] | None = None,
                summary: dict | None = None, extra: dict | None = None) -> str:
    charts = charts or []
    summary = summary or {}
    extra = extra or {}
    ov = res.get("overview") or {}
    months = res.get("months") or []
    # 设置页「历史回顾栏目」的开关：没传就全开，老调用方不受影响
    SEC = extra.get("sections") or {}

    def on(k: str) -> bool:
        return bool(SEC.get(k, True))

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

    # 页脚水印：只写医院名（试用期显示 demo）
    try:
        fp = sec.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fr = fp.add_run(lic.watermark())
        _set_cn(fr, size=8, color=(0x8C, 0x8B, 0x84))
    except Exception:
        pass

    # 免责声明：放在文档最上方，标题之前
    _disclaimer(doc)
    _para(doc, "", size=5, first_indent=False, space_after=2)

    # 标题
    _para(doc, f"{_dept()}室内质控回顾分析", size=17, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
          first_indent=False, space_after=2, line=1.35)
    _para(doc, f"回顾区间　{_span(res)}　·　共 {len(months)} 个月份",
          size=10, align=WD_ALIGN_PARAGRAPH.CENTER, first_indent=False,
          space_after=2, line=1.3, color=GRAY)
    _para(doc, f"导出时间　{dt.datetime.now():%Y-%m-%d %H:%M}",
          size=9, align=WD_ALIGN_PARAGRAPH.CENTER, first_indent=False,
          space_after=8, line=1.3, color=GRAY)

    # 章节号按实际输出的章节现算，避免某章没内容时跳号
    CH = [0]
    if on("h_overview"):
        _h1n(doc, "总体情况", CH)
        _para(doc, res.get("narrative") or "", size=10.5, line=1.75, space_after=8)
        _table(doc, [k for k, _ in _kpis(res)], [[v for _, v in _kpis(res)]],
               widths=[15.6 / 8] * 8, font=9)
        _para(doc, f"判定口径：{(res.get('overview') or {}).get('rule_note') or 'Westgard 多规则'}；"
                  f"跨水平规则在同一批次的不同水平之间成立；"
                  f"CV 达标{aqs.basis_note()}。",
              size=9, first_indent=False, space_before=4, space_after=2, line=1.4, color=GRAY)

    # 质控总结：有内容才输出，四段式
    _summary_block = [
        ("（一）概况总结", summary.get("overview")),
        ("（二）常见问题", summary.get("problem")),
        ("（三）修正措施", summary.get("action")),
        ("（四）未来计划", summary.get("plan")),
    ]
    if on("h_summary") and any(t for _, t in _summary_block):
        _h1n(doc, "质控总结", CH)
        for title, text in _summary_block:
            if not text:
                continue
            _para(doc, title, size=10.5, bold=True, first_indent=False,
                  space_before=6, space_after=2, line=1.4, keep_next=True)
            _para(doc, text, size=10.5, line=1.75, space_after=6)

    # 失控项目分析小结（只在区间内真的有人失控时才出）
    if on("h_reject"):
        _rej_doc(doc, res, summary, extra.get("reject_charts") or {}, CH)
    if on("h_cmp"):
        _cmp_doc(doc, res, summary, extra.get("cmp_chart") or "", CH)
    if on("h_lot"):
        _lot_doc(doc, res, summary, extra.get("lot_chart") or "", CH)

    if on("h_month"):
        _h1n(doc, "月度对比", CH)
        _table(doc, ["月份", "质控点", "失控点", "警告", "在控率", "CV 达标率"],
               _month_rows(res), widths=[3.0, 2.4, 2.4, 2.4, 2.7, 2.7], font=9)
    # 分项目明细（列多，单独横向页）
    if on("h_items"):
        _section(doc, landscape=True)
        _h1n(doc, "分项目明细", CH)
        _para(doc, f"按 项目 × 水平 × 仪器 分组，共 {len(res.get('items') or [])} 组。"
                   "均值/CV 为所选月份合并计算，失控次数为各月独立判定后求和。",
              size=9, first_indent=False, space_after=6, line=1.5, color=GRAY)
        rows = [_item_row(i) for i in (res.get("items") or [])]
        if rows:
            _table(doc, ITEM_HEADER, rows, widths=ITEM_WIDTH, font=8, inline_unit=True)
        else:
            _para(doc, "所选条件下没有项目数据。", size=10, first_indent=False)

    # 质控图
    if on("h_charts") and charts:
        _section(doc, landscape=False)
        _h1n(doc, f"质控图与月度趋势（{len(charts)} 张）", CH)
        _para(doc, "按项目分组排列：同一项目的低 / 中 / 高依次给出，先合并质控图、后月度趋势图。",
              size=9, first_indent=False, space_after=2, line=1.5, color=GRAY)
        last_g = None
        for i, ch in enumerate(charts, 1):
            path = ch.get("path") or ""
            if not path or not os.path.exists(path):
                continue
            gk = ch.get("group_code") or ch.get("item_code")
            if gk != last_g:                     # 换项目：加一条项目名分隔标题
                last_g = gk
                _para(doc, f"{ch.get('group') or ''}　{ch.get('item_code') or ''}",
                      size=10.5, bold=True, first_indent=False,
                      space_before=10, space_after=4, line=1.35, keep_next=True)
            _para(doc, f"{i}. {ch.get('title') or ''}", size=9.5, bold=True, first_indent=False,
                  space_before=6, space_after=3, line=1.35, keep_next=True)
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(2)
            p.add_run().add_picture(path, width=Cm(15.2))

    doc.save(out_path)
    return out_path


# ---------------------------------------------------------------- Excel
THIN = Side(style="thin", color="D6D5CE")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _xw(s) -> int:
    """列宽估算：中文按 2 个字符宽度算。"""
    t = "" if s is None else str(s)
    return sum(2 if ord(c) > 127 else 1 for c in t)


def _sheet(ws, header, rows, widths=None, freeze="A2", num_cols=None, font_size=10):
    ws.append(header)
    for r in rows:
        ws.append(list(r))
    head_fill = PatternFill("solid", fgColor=HEAD_FILL)
    for c in range(1, len(header) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = head_fill
        cell.font = Font(name=FONT_XL, size=font_size, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    text_cols = {"月份", "项目", "水平", "仪器", "质控品批号", "试剂批号", "判定"}
    left = {i + 1 for i, h in enumerate(header) if h in text_cols}
    for r in range(2, ws.max_row + 1):
        for c in range(1, len(header) + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = Font(name=FONT_XL, size=font_size)
            cell.border = BORDER
            cell.alignment = Alignment(
                horizontal="left" if c in left else "center", vertical="center", wrap_text=True)
    if num_cols:
        for c in num_cols:
            for r in range(2, ws.max_row + 1):
                ws.cell(row=r, column=c).number_format = "0.00"
    for i in range(1, len(header) + 1):
        w = widths[i - 1] if widths and i <= len(widths) else None
        if not w:
            body = [ws.cell(row=r, column=i).value for r in range(1, ws.max_row + 1)]
            w = min(max([_xw(v) for v in body] + [6]) + 3, 42)
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[1].height = 24
    if freeze:
        ws.freeze_panes = freeze
    ws.auto_filter.ref = f"A1:{get_column_letter(len(header))}{ws.max_row}"


def export_xlsx(res: dict, out_path: str, charts: list[dict] | None = None,
                summary: dict | None = None, extra: dict | None = None) -> str:
    charts = charts or []
    summary = summary or {}
    extra = extra or {}
    ov = res.get("overview") or {}
    months = res.get("months") or []
    SEC = extra.get("sections") or {}

    def on(k: str) -> bool:
        return bool(SEC.get(k, True))

    wb = Workbook()

    # --- 汇总概览
    ws = wb.active
    ws.title = "汇总概览"

    # 免责声明：放在最上方第一行，打开即见
    ws["A1"] = "免责声明：" + DISCLAIMER
    ws.merge_cells("A1:H1")
    ws["A1"].font = Font(name=FONT_XL, size=9, color="8C8B84")
    ws["A1"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
    ws["A1"].fill = PatternFill("solid", fgColor="FAF9F5")
    ws.row_dimensions[1].height = 42

    ws["A2"] = f"{_dept()}室内质控回顾分析"
    ws["A2"].font = Font(name=FONT_XL, size=15, bold=True)
    ws.merge_cells("A2:F2")
    ws["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 30

    ws["A3"] = f"回顾区间：{_span(res)}（{len(months)} 个月份）"
    ws.merge_cells("A3:F3")
    ws["A3"].font = Font(name=FONT_XL, size=10, color="5F5E5A")

    ws["A4"] = f"导出时间：{dt.datetime.now():%Y-%m-%d %H:%M}"
    ws.merge_cells("A4:F4")
    ws["A4"].font = Font(name=FONT_XL, size=10, color="5F5E5A")

    ws["A5"] = res.get("narrative") or ""
    ws.merge_cells("A5:F5")
    ws["A5"].font = Font(name=FONT_XL, size=10.5)
    ws["A5"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[5].height = 62

    kp = _kpis(res)
    for idx, (k, v) in enumerate(kp):
        r = 7 + idx // 4
        c = 1 + (idx % 4) * 2
        hc, vc = ws.cell(row=r, column=c), ws.cell(row=r, column=c + 1)
        hc.value, vc.value = k, (v if isinstance(v, str) else int(v))
        hc.font = Font(name=FONT_XL, size=10, color="5F5E5A")
        vc.font = Font(name=FONT_XL, size=12, bold=True)
        hc.alignment = Alignment(horizontal="center", vertical="center")
        vc.alignment = Alignment(horizontal="center", vertical="center")
        hc.border = BORDER
        vc.border = BORDER
        hc.fill = PatternFill("solid", fgColor="FAFAF8")
        vc.fill = PatternFill("solid", fgColor="FAFAF8")
    for r in (7, 8):
        ws.row_dimensions[r].height = 22
    for c in range(1, 9):
        ws.column_dimensions[get_column_letter(c)].width = 13

    note_r = 10
    ws.cell(row=note_r, column=1).value = (
        f"判定口径：{(res.get('overview') or {}).get('rule_note') or 'Westgard 多规则'}；"
        f"跨水平规则在同批次不同水平之间成立；CV 达标{aqs.basis_note()}；"
        "均值/CV 为所选月份合并计算。")
    ws.merge_cells(start_row=note_r, start_column=1, end_row=note_r, end_column=8)
    ws.cell(row=note_r, column=1).font = Font(name=FONT_XL, size=9, color="8C8B84")
    if res.get("n_dup"):
        ws.cell(row=note_r + 1, column=1).value = (
            f"注：所选月份内有 {res['n_dup']} 条重复记录（同一时间、同一测定值），已自动去重。")
        ws.merge_cells(start_row=note_r + 1, start_column=1, end_row=note_r + 1, end_column=8)
        ws.cell(row=note_r + 1, column=1).font = Font(name=FONT_XL, size=9, color="8C8B84")

    # --- 质控总结
    if on("h_summary") and any(summary.get(k) for k in ("overview", "problem", "action", "plan")):
        ws_s = wb.create_sheet("质控总结")
        ws_s.column_dimensions["A"].width = 14
        ws_s.column_dimensions["B"].width = 90
        r = 1
        for title, key in (("概况总结", "overview"), ("常见问题", "problem"),
                           ("修正措施", "action"), ("未来计划", "plan")):
            text = (summary.get(key) or "").strip()
            if not text:
                continue
            hc = ws_s.cell(row=r, column=1)
            hc.value = title
            hc.font = Font(name=FONT_XL, size=11, bold=True)
            hc.fill = PatternFill("solid", fgColor=HEAD_FILL)
            hc.alignment = Alignment(horizontal="center", vertical="top")
            hc.border = BORDER
            vc = ws_s.cell(row=r, column=2)
            vc.value = text
            vc.font = Font(name=FONT_XL, size=10.5)
            vc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            vc.border = BORDER
            lines = text.count("\n") + 1
            ws_s.row_dimensions[r].height = max(40, min(320, lines * 17))
            r += 1

    # --- 失控项目分析小结
    if on("h_reject"):
        _rej_sheet(wb, res, summary)
    # --- 仪器间比对
    if on("h_cmp"):
        _cmp_sheet(wb, res, summary, extra.get("cmp_chart") or "")
    # --- 试剂批间差
    if on("h_lot"):
        _lot_sheet(wb, res, summary, extra.get("lot_chart") or "")

    # --- 月度对比
    if on("h_month"):
        ws2 = wb.create_sheet("月度对比")
        _sheet(ws2, ["月份", "质控点数", "失控点", "警告", "在控率", "CV 达标率"],
               _month_rows(res), widths=[12, 11, 10, 9, 11, 13])

    # --- 分项目明细（逐月明细是同一份数据的另一种切法，跟着它一起开关）
    items = res.get("items") or []
    if on("h_items"):
        ws3 = wb.create_sheet("分项目明细")
        rows3 = []
        for i in items:
            rows3.append([
                i["item_name"], i.get("level") or "", i.get("instrument") or "",
                i.get("lot") or "", i.get("reagent_lot") or "", i.get("n", 0),
                round(float(i["calc_mean"]), 2) if i.get("calc_mean") is not None else None,
                round(float(i["target_mean"]), 2) if i.get("target_mean") is not None else None,
                round(float(i["bias_pct"]), 2) if i.get("bias_pct") is not None else None,
                round(float(i["calc_cv"]), 2) if i.get("calc_cv") is not None else None,
                i.get("target_cv"),
                i.get("n_reject", 0),
                "达标" if i.get("cv_ok") else "超限",
            ])
        _sheet(ws3, ["项目", "水平", "仪器", "质控品批号", "试剂批号", "n", "均值", "靶值",
                     "偏倚%", "CV%", "目标CV", "失控", "判定"], rows3,
               widths=[16, 7, 14, 13, 13, 7, 10, 10, 9, 9, 9, 7, 8],
               num_cols=[7, 8, 9, 10])

        # --- 逐月明细
        ws4 = wb.create_sheet("逐月明细")
        rows4 = []
        for i in items:
            for m in sorted((i.get("by_month") or {}).keys()):
                s = i["by_month"][m]
                rows4.append([
                    m, i["item_name"], i.get("level") or "", i.get("instrument") or "",
                    i.get("lot") or "", s.get("n", 0),
                    round(float(s["mean"]), 2) if s.get("mean") is not None else None,
                    round(float(s["sd"]), 3) if s.get("sd") is not None else None,
                    round(float(s["cv"]), 2) if s.get("cv") is not None else None,
                    round(float(s["bias"]), 2) if s.get("bias") is not None else None,
                    s.get("reject", 0), s.get("warn", 0),
                ])
        rows4.sort(key=lambda r: (r[0] or "", r[1] or ""))
        _sheet(ws4, ["月份", "项目", "水平", "仪器", "质控品批号", "n", "均值", "SD", "CV%",
                     "偏倚%", "失控", "警告"], rows4,
               widths=[10, 16, 7, 14, 13, 7, 10, 9, 9, 9, 7, 7],
               num_cols=[7, 8, 9, 10])

    # --- 质控图
    if on("h_charts") and charts:
        ws5 = wb.create_sheet("质控图")
        ws5["A1"] = f"共 {len(charts)} 张（合并 L-J 与月度趋势）"
        ws5["A1"].font = Font(name=FONT_XL, size=11, bold=True)
        ws5.column_dimensions["A"].width = 3
        ws5.column_dimensions["B"].width = 130
        row = 3
        last_g = None
        for ch in charts:
            path = ch.get("path") or ""
            if not path or not os.path.exists(path):
                continue
            gk = ch.get("group_code") or ch.get("item_code")
            if gk != last_g:                     # 换项目：插一行分组标题
                last_g = gk
                c0 = ws5.cell(row=row, column=2)
                c0.value = f"■ {ch.get('group') or ''}（{ch.get('item_code') or ''}）"
                c0.font = Font(name=FONT_XL, size=11, bold=True, color="4A3FA8")
                c0.fill = PatternFill("solid", fgColor=HEAD_FILL)
                c0.alignment = Alignment(horizontal="left", vertical="center")
                ws5.row_dimensions[row].height = 20
                row += 2
            ws5.cell(row=row, column=2).value = ch.get("title") or ""
            ws5.cell(row=row, column=2).font = Font(name=FONT_XL, size=10, bold=True)
            try:
                img = XImage(path)
                img.width, img.height = 900, int(900 * img.height / img.width)
                ws5.add_image(img, f"B{row + 1}")
            except Exception:   # noqa: BLE001  图片读不出来就只留标题，不让导出失败
                ws5.cell(row=row + 1, column=2).value = "（图片生成失败）"
            row += 24        # 一张图约占用 24 行的高度

    # 页脚水印：每个工作表都带上，打印出来能看出是哪家医院的
    try:
        for ws in wb.worksheets:
            ws.oddFooter.center.text = lic.watermark()
            ws.oddFooter.center.size = 8
            ws.oddFooter.center.color = "8C8B84"
    except Exception:
        pass

    wb.save(out_path)
    return out_path
