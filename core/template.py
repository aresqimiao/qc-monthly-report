"""标准导入模板（Excel）生成。

模板就是本工具能正确识别的「标准长表」：列名取 importer.FIELD_ALIASES 里的
标准叫法，必填列在列名后加 `*`。自动识别走的是包含匹配（"日期" in "日期 *"），
所以星号不会妨碍识别，但人一眼能看出哪些非填不可。

第二个工作表逐字段写清必填/建议/可选与填写格式，避免各家按自己习惯整理数据后
导不进、又说不清差在哪。
"""
from __future__ import annotations

import os

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

REQ, SUG, OPT = "req", "sug", "opt"

LEVEL_LABEL = {REQ: "必填", SUG: "建议填", OPT: "可留空"}
LEVEL_FILL = {REQ: "185FA5", SUG: "FAEEDA", OPT: "F1EFE8"}
LEVEL_FONT = {REQ: "FFFFFF", SUG: "854F0B", OPT: "5F5E5A"}

# (列名, 列宽, 级别, 示例, 说明)
COLUMNS: list[tuple[str, int, str, object, str]] = [
    ("日期 *", 13, REQ, "2026-09-01",
     "质控测定的日期。支持 2026-09-01、2026/9/1、20260901，也可直接用 Excel 日期格式。"),
    ("项目代码", 12, OPT, "CREA",
     "可留空。程序以「项目名称」区分项目，这一列只作参考，不参与分组。\n"
     "各院项目代码自成一套，填了也不会把同一项目拆成多条。"),
    ("项目名称 *", 17, REQ, "肌酐",
     "必填。程序以项目名称区分项目，同一项目在不同月份务必写成同一个名称。\n"
     "名称与 WS/T 403 或 2026 EQA 的标准叫法对不上时，导入页可以建立映射。"),
    ("质控水平 *", 12, REQ, "低",
     "填 低 / 中 / 高（也可写 1 / 2 / 3）。\n"
     "同一项目做了两个水平，必须分成两行填，不要并到一行——水平不同靶值也不同。"),
    ("质控品批号", 14, SUG, "20260601",
     "质控品批号。换批后靶值要按新批号重设，填了批号工具会自动按批号分段。\n"
     "留空时同一项目的所有数据会共用一套靶值。"),
    ("试剂批号", 12, OPT, "R260801",
     "试剂批号，用于报告「质控品与检测系统」表。留空该格显示为空。"),
    ("测定值 *", 11, REQ, 78.6,
     "本次质控的实际测定结果。只填数字，不要带单位、不要写「<」「>」。"),
    ("靶值", 10, SUG, 78.5,
     "实验室设定的靶值。填了就直接用它判读（报告不注明暂定）；\n"
     "留空则由程序按本批数据推算，并在报告里标注为「暂定值」。"),
    ("SD", 9, SUG, 2.05,
     "设定的标准差。要和靶值一起填才生效。只填靶值不填 SD，仍会按本月数据推算 SD。"),
    ("仪器", 13, OPT, "AU5831-1",
     "仪器名称或编号。留空记为「未标注」，报告中仪器列显示未标注。"),
    ("单位", 10, OPT, "μmol/L",
     "项目单位，仅用于报告显示，不影响统计。"),
    ("专业组", 10, OPT, "生化",
     "生化 / 免疫 / 临检等。留空不影响统计，只影响报告里的分组汇总。"),
]

# 三行示例：同一项目两个水平 + 另一个项目，覆盖最常见的情形
SAMPLES: list[list[object]] = [
    ["2026-09-01", "CREA", "肌酐", "低", "20260601", "R260801", 78.6, 78.5, 2.05, "AU5831-1", "μmol/L", "生化"],
    ["2026-09-01", "CREA", "肌酐", "高", "20260601", "R260801", 386.4, 386.0, 8.90, "AU5831-1", "μmol/L", "生化"],
    ["2026-09-01", "GLU", "葡萄糖", "低", "20260601", "R260801", 4.32, 4.35, 0.09, "AU5831-1", "mmol/L", "生化"],
]

THIN = Side(style="thin", color="D8D7D0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _head_cell(ws, col: int, name: str, level: str, note: str):
    c = ws.cell(row=1, column=col, value=name)
    c.font = Font(bold=True, size=10.5, color=LEVEL_FONT[level])
    c.fill = PatternFill("solid", fgColor=LEVEL_FILL[level])
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = BORDER
    cm = Comment(f"【{LEVEL_LABEL[level]}】\n{note}", "质控月报工具")
    cm.width, cm.height = 320, 150
    c.comment = cm


def _data_sheet(wb: Workbook):
    ws = wb.active
    ws.title = "质控数据"
    for i, (name, width, level, _, note) in enumerate(COLUMNS, 1):
        _head_cell(ws, i, name, level, note.replace("\n", " "))
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 30

    for r, row in enumerate(SAMPLES, 2):
        for i, v in enumerate(row, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.font = Font(size=10.5, color="8C8B84", italic=True)
            c.border = BORDER
            c.alignment = Alignment(horizontal="center" if i in (1, 4) else "left",
                                    vertical="center")
            if i == 1:
                c.number_format = "yyyy-mm-dd"

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}1000"

    # 水平只放 低/中/高 三个候选，减少写成「低值」「L1」这类不规范写法
    dv = DataValidation(type="list", formula1='"低,中,高"', allow_blank=True,
                        showErrorMessage=False)
    ws.add_data_validation(dv)
    dv.add(f"D2:D5000")
    return ws


def _help_sheet(wb: Workbook):
    ws = wb.create_sheet("填写说明")
    ws.column_dimensions["A"].width = 15
    ws.column_dimensions["B"].width = 10
    ws.column_dimensions["C"].width = 56
    ws.column_dimensions["D"].width = 14

    ws["A1"] = "质控数据标准模板 · 填写说明"
    ws["A1"].font = Font(bold=True, size=14, color="1F1F1D")
    ws.merge_cells("A1:D1")
    ws.row_dimensions[1].height = 26

    intro = [
        "对应「导入数据 → 方式一」，按下面的列把数据填进「质控数据」工作表，另存为 .xlsx（或 .xls）后直接导入即可。",
        "带 * 的列是必填；不带 * 的可以留空，留空只影响报告的部分内容，不会导致导入失败。",
        "工作表里的 3 行灰色斜体是示例，填自己的数据时请替换或删除，不要与新数据混在一起。",
        "第二个工作表「失控处置记录」可选：填了就会自动回填到报告的「失控事件与处置记录」表，"
        "不填也不影响导入，可在报告编辑页手工填写或从常用表述里挑。",
    ]
    for i, t in enumerate(intro, 2):
        ws.cell(row=i, column=1, value=t).font = Font(size=10.5, color="5F5E5A")
        ws.merge_cells(start_row=i, start_column=1, end_row=i, end_column=4)

    r0 = 6
    headers = ["字段", "是否必填", "说明 / 格式", "示例"]
    for i, h in enumerate(headers, 1):
        c = ws.cell(row=r0, column=i, value=h)
        c.font = Font(bold=True, size=10.5, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="185FA5")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDER
    ws.row_dimensions[r0].height = 22

    for j, (name, _w, level, sample, note) in enumerate(COLUMNS, 1):
        row = r0 + j
        vals = [name, LEVEL_LABEL[level], note, sample]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=row, column=i, value=v)
            c.font = Font(size=10.5, color="1F1F1D")
            c.border = BORDER
            c.alignment = Alignment(vertical="top", wrap_text=(i == 3))
        ws.cell(row=row, column=2).font = Font(
            size=10, bold=(level == REQ),
            color={REQ: "A32D2D", SUG: "854F0B", OPT: "5F5E5A"}[level])
        ws.cell(row=row, column=2).alignment = Alignment(horizontal="center", vertical="top")
        ws.cell(row=row, column=3).alignment = Alignment(vertical="top", wrap_text=True)
        ws.row_dimensions[row].height = 46 if "\n" in note else 34

    r = r0 + len(COLUMNS) + 2
    tips = [
        ("导入之后会发生什么", True),
        ("· 每行一条质控结果。程序按「仪器 + 项目 + 水平 + 质控品批号」分组，"
         "再按靶值算 SDI、画 Levey-Jennings 图。", False),
        ("· 靶值与 SD 都填了：直接按设定值判读，报告标注为实验室设定值。", False),
        ("· 靶值或 SD 缺一个：按本月数据推算，报告里会注明是暂定值。", False),
        ("· 质控品批号换了：程序自动按批号分段，旧批号的靶值不会被新批号覆盖。", False),
        ("· 文件里的批号会自动登记到数据集的「批号」表，以后同批号不用再录。", False),
        ("", False),
        ("常见错误", True),
        ("· 把「测定值」写成 78.6μmol/L：带单位会解析不出数字，该行会被跳过。", False),
        ("· 一个项目两个水平并成一行、两列数值：只能导入其中一列，另一个水平请另起一行。", False),
        ("· 日期列是文本且写成 2026年9月1日：识别不了，请改成 2026-09-01。", False),
        ("· 项目名称这个月写「肌酐」、下个月写「Cr」：历史回顾会当成两个项目，趋势断掉。"
         "名称固定不下来时，在导入页把它们映射到同一个标准项目。", False),
    ]
    for text, bold in tips:
        c = ws.cell(row=r, column=1, value=text)
        c.font = Font(size=10.5, bold=bold, color="1F1F1D" if bold else "5F5E5A")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)
        c.alignment = Alignment(vertical="top", wrap_text=True)
        ws.row_dimensions[r].height = 20 if bold else 18
        r += 1

    ws.sheet_view.showGridLines = False
    return ws


ACTION_COLUMNS: list[tuple[str, int, str, object, str]] = [
    ("日期", 13, REQ, "2026-09-08",
     "失控发生日期，要与「质控数据」表里的日期一致，程序按「日期 + 项目 + 水平」把内容对到失控事件上。"),
    ("项目名称", 17, REQ, "肌酐",
     "与「质控数据」表里的项目名称完全一致。程序按「日期 + 项目名称 + 水平」把内容对到失控事件上。"),
    ("项目代码", 12, OPT, "CREA",
     "可留空，只作人工核对。项目以名称识别，这一列不参与匹配。"),
    ("质控水平", 12, OPT, "低",
     "低 / 中 / 高。R-4s 这类跨水平事件可以不填，程序会按项目匹配。"),
    ("原因分析", 46, REQ, "质控品复溶后未充分混匀，导致测定值偏低",
     "当时排查到的原因。写具体证据（复溶时间、批号、室温等），不要写「操作失误」这类笼统说法。"),
    ("纠正措施", 46, REQ, "重新复溶质控品并连续复测 3 次，结果在控后恢复检测",
     "实际采取的处理动作，包括是否复测、是否重新定标、是否通知工程师。"),
    ("验证结果", 40, REQ, "连续复测 3 次均在控，恢复常规检测",
     "处理后的验证结论与在控情况，要有可核查的结果。"),
]

ACTION_SAMPLES: list[list[object]] = [
    ["2026-09-08", "CREA", "肌酐", "低", "质控品复溶后未充分混匀，导致测定值偏低",
     "重新复溶质控品并连续复测 3 次，结果在控后恢复检测", "连续复测 3 次均在控，恢复常规检测"],
    ["2026-09-12", "ALT", "丙氨酸氨基转移酶", "高", "新批号试剂启用前未确认靶值，试剂活性存在差异",
     "启用旧批号试剂并完成结果确认，偏差在允许范围内后启用新批号", "更换批号后连续 5 天在控，偏倚在允许范围内"],
]


def _action_sheet(wb: Workbook):
    """失控处置记录。单独一张表，是因为它和质控结果不是一一对应的：
    一天可能一个失控都没有，也可能同一项目两个水平同时失控。"""
    ws = wb.create_sheet("失控处置记录", 1)
    for i, (name, width, level, _, note) in enumerate(ACTION_COLUMNS, 1):
        _head_cell(ws, i, name, level, note.replace("\n", " "))
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 30
    for r, row in enumerate(ACTION_SAMPLES, 2):
        for i, v in enumerate(row, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.font = Font(size=10.5, color="8C8B84", italic=True)
            c.border = BORDER
            c.alignment = Alignment(horizontal="center" if i in (1, 2, 3, 4) else "left",
                                    vertical="center", wrap_text=True)
            if i == 1:
                c.number_format = "yyyy-mm-dd"
        ws.row_dimensions[r].height = 34
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(ACTION_COLUMNS))}1000"
    dv = DataValidation(type="list", formula1='"低,中,高"', allow_blank=True, showErrorMessage=False)
    ws.add_data_validation(dv)
    dv.add("D2:D5000")
    return ws


def build(path: str) -> str:
    """生成模板并写到 path，返回该路径。"""
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    wb = Workbook()
    _data_sheet(wb)
    _action_sheet(wb)
    _help_sheet(wb)
    wb.save(path)
    return path


def default_name() -> str:
    return "质控数据标准模板.xlsx"
