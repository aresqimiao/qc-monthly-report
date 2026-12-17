"""工作簿统一读取：.xlsx / .xls / 伪装成 .xls 的网页表 / SpreadsheetML 2003。

医院 LIS 与第三方质控系统（QUALAB 等）导出的「Excel」并不都是真 Excel：
  · 一部分是 Excel 97-2003 的 BIFF 二进制（.xls），pandas 需要 xlrd 引擎，
    而 xlrd 2.x 已不再支持 .xlsx，两个格式不能共用一个引擎；
  · 一部分其实是一段 HTML `<table>`，只是文件名写成 .xls（点开能用 Excel 打开，
    本质是网页表，还可能带合并单元格、GBK 编码）；
  · 少数是 Office 2003 的 XML 表格（SpreadsheetML）。

所以这里不按扩展名判断，改为**读文件头**决定走哪条路：
    50 4B 03 04 → xlsx（zip 容器）
    D0 CF 11 E0 → xls（OLE 复合文档）
    < 开头且带 <table / urn:schemas-microsoft-com:office:spreadsheet → 网页表 / XML 表

解析只用标准库（html.parser、xml.etree），不引入 lxml：一键替换式的升级包只换
主程序文件，编译型扩展留在 _internal 里，新引一个就得让用户多拷目录，容易漏。
xlrd 是纯 Python，随主程序的字节码一起走，不影响「只覆盖 exe」。

对外只暴露两个名字：`open_book()` 返回一个与 `pd.ExcelFile` 同形（有
`sheet_names` 与 `parse(name, header=...)`）的对象，`sniff()` 供排障打印。
HTML/XML/文本网格走 `_GridBook`，内部把表格还原成「行 × 列」的字符串矩阵，
并按 pandas 的规则切表头，这样上层 importer 的两条解析路径（标准长表、
报告式导出表）都不用另写一套。
"""
from __future__ import annotations

import io
import os
import re
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd

XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
SML_NS = "urn:schemas-microsoft-com:office:spreadsheet"


# ------------------------------------------------------------------ 格式判定
def sniff(data: bytes) -> str:
    """按文件头返回 xlsx / xls / html / sml / ""。"""
    head = bytes(data[:8192])
    if head[:4] == ZIP_MAGIC:
        return "xlsx"
    if head[:8] == XLS_MAGIC:
        return "xls"
    low = head.lower()
    if SML_NS.encode() in low:
        return "sml"
    probe = head.lstrip(b"\xef\xbb\xbf\xff\xfe\xfe\xff \t\r\n")
    if probe[:1] == b"<":
        if b"<?xml" in low and b"<table" not in low:
            return "sml"
        return "html"
    return ""


def decode_text(data: bytes) -> str:
    """网页表/XML 表的文本解码。医院环境以 GBK 为主，UTF-8 次之。"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            try:
                return data.decode(enc)
            except Exception:      # noqa: BLE001
                continue
    # 网页表里写在 <meta charset> 上的声明可信度不高，直接按候选编码试
    for enc in ("utf-8-sig", "gb18030", "utf-8"):
        try:
            text = data.decode(enc)
        except Exception:      # noqa: BLE001
            continue
        if "<" in text:
            return text
    return data.decode("utf-8", "ignore")


# ------------------------------------------------------------------ 网格构造
class _GridBook:
    """把「若干张表的字符串矩阵」包装成 pd.ExcelFile 的样子。"""

    def __init__(self, sheets: list) -> None:
        # 去掉完全空白的表，避免 read_table 选中一张空壳
        self._sheets = [(n, g) for n, g in sheets if any(any(c for c in r) for r in g)]

    @property
    def sheet_names(self) -> list:
        return [n for n, _ in self._sheets]

    def parse(self, sheet_name=None, header=0, **kw):      # noqa: ARG002
        grid = None
        for n, g in self._sheets:
            if n == sheet_name:
                grid = g
                break
        if grid is None:
            if not self._sheets:
                return pd.DataFrame()
            grid = self._sheets[0][1]
        return _grid_frame(grid, header)


def _grid_frame(grid, header):
    if not grid:
        return pd.DataFrame()
    width = max(len(r) for r in grid)
    rows = [list(r) + [""] * (width - len(r)) for r in grid]
    if header is None:
        return pd.DataFrame(rows)
    h = int(header)
    if h >= len(rows):
        return pd.DataFrame()
    names, seen = [], {}
    for i, v in enumerate(rows[h]):
        name = str(v).strip() if v is not None else ""
        if not name:
            name = "Unnamed: %d" % i
        if name in seen:
            seen[name] += 1
            name = "%s.%d" % (name, seen[name])
        else:
            seen[name] = 0
        names.append(name)
    df = pd.DataFrame(rows[h + 1:], columns=names)
    return _coerce(df)


def _coerce(df: pd.DataFrame) -> pd.DataFrame:
    """网页表/文本表取出来的都是字符串，把「八成以上能转成数字」的列转成数值。

    `_to_long_wide` 判宽表用 is_numeric_dtype，不转就一个项目列都认不出来；
    转不动的列（批号 20260601 这类要看语义，照转也无害）保持文本时更安全。
    """
    for c in df.columns:
        s = df[c]
        # pandas 3.x 的文本列 dtype 是 str 而不是 object，按「非数值/非时间」判断更稳
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        try:
            txt = s.astype(str).str.strip()
        except Exception:      # noqa: BLE001
            continue
        keep = txt[(txt != "") & (~txt.str.lower().isin(("nan", "none")))]
        if len(keep) < 2:
            continue
        num = pd.to_numeric(keep.str.replace(",", ""), errors="coerce")
        if float(num.notna().mean()) >= 0.8:
            df[c] = pd.to_numeric(txt.str.replace(",", ""), errors="coerce")
    return df


def _clean(text) -> str:
    """单元格文本：保留连续空格（报告抬头靠两个空格分段），只把换行制表符压成空格。"""
    if text is None:
        return ""
    s = str(text).replace("\xa0", " ")
    s = re.sub(r"[\r\n\t]+", " ", s)
    return s.strip()


def _span(val, default: int, ceil: int) -> int:
    try:
        n = int(str(val).strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(n, ceil))


# ------------------------------------------------------------------ 网页表
class _TableHitter(HTMLParser):
    """收集 HTML 中的全部表格，按 rowspan/colspan 展开成等宽矩阵。

    HTMLParser 是流式的，所以这里只记「当前表格 + 当前行 + 当前单元格」三层状态，
    遇到表格嵌套时忽略内层（报告表里套排版小表的情况极少，且内层不会是数据本体）。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list = []          # [(caption_or_empty, grid)]
        self._depth = 0                 # >1 表示处在嵌套表里，丢弃
        self._grid: list = []
        self._rows: list = []           # 原始行：[(text, colspan, rowspan)]
        self._cells: list = []
        self._buf: list = []
        self._in_cell = False
        self._cell_attr = (1, 1)
        self._caption: list = []
        self._in_caption = False

    # -- 开始标签
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._grid, self._rows, self._cells = [], [], []
                self._caption, self._in_caption = [], False
            return
        if self._depth != 1:
            return
        if tag == "caption":
            self._in_caption = True
            return
        if tag == "tr":
            self._flush_row()
            return
        if tag in ("td", "th"):
            self._flush_cell()
            d = dict((k.lower(), v) for k, v in attrs)
            self._cell_attr = (_span(d.get("colspan"), 1, 200),
                               _span(d.get("rowspan"), 1, 500))
            self._buf, self._in_cell = [], True
            return
        if tag == "br" and self._in_cell:
            self._buf.append(" ")

    # -- 结束标签
    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "table":
            if self._depth == 1:
                self._flush_cell()
                self._flush_row()
                if self._rows or self._grid:
                    self._commit()
            self._depth = max(0, self._depth - 1)
            return
        if self._depth != 1:
            return
        if tag == "caption":
            self._in_caption = False
        elif tag in ("td", "th"):
            self._flush_cell()
        elif tag == "tr":
            self._flush_row()

    def handle_data(self, data):
        if self._depth != 1 or not data:
            return
        if self._in_caption:
            self._caption.append(data)
        elif self._in_cell:
            self._buf.append(data)

    # -- 组装
    def _flush_cell(self):
        if not self._in_cell:
            return
        text = _clean("".join(self._buf))
        self._cells.append((text, self._cell_attr[0], self._cell_attr[1]))
        self._buf, self._in_cell = [], False

    def _flush_row(self):
        if self._cells:
            self._rows.append(self._cells)
            self._cells = []

    def _commit(self):
        pending: dict = {}
        grid = []
        for cells in self._rows:
            row: dict = {}
            col = 0
            for text, colspan, rowspan in cells:
                while col in pending and pending[col][1] > 0:
                    row[col] = pending[col][0]
                    pending[col][1] -= 1
                    col += 1
                for k in range(colspan):
                    row[col + k] = text
                    if rowspan > 1:
                        pending[col + k] = [text, rowspan - 1]
                col += colspan
            for c in sorted(pending):
                if c >= col and pending[c][1] > 0:
                    row[c] = pending[c][0]
                    pending[c][1] -= 1
            if not row:
                continue
            grid.append([row.get(i, "") for i in range(max(row) + 1)])
        if len(grid) >= 2:
            name = _clean("".join(self._caption)) or "表%d" % (len(self.tables) + 1)
            self.tables.append((name, grid))


def html_tables(html: str) -> list:
    p = _TableHitter()
    try:
        p.feed(html)
        p.close()
    except Exception:      # noqa: BLE001  残缺 HTML 尽量保留已解析到的表
        pass
    return p.tables


# ------------------------------------------------------------------ XML 表（Office 2003）
def sml_tables(xml: str) -> list:
    from xml.etree import ElementTree as ET

    try:
        root = ET.fromstring(xml)
    except Exception:      # noqa: BLE001
        # 声明了非 UTF-8 编码时 ET 会拒绝解析，去掉声明再试
        root = None
        try:
            root = ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", xml, count=1))
        except Exception:      # noqa: BLE001
            return []
    if root is None:
        return []

    def name(el) -> str:
        return el.tag.rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""

    def attr(el, key: str) -> str:
        for k, v in el.attrib.items():
            if k.rsplit("}", 1)[-1].lower() == key.lower():
                return v
        return ""

    out = []
    for si, ws in enumerate(el for el in root.iter() if name(el) == "worksheet"):
        sheet = attr(ws, "Name") or "Sheet%d" % (si + 1)
        rows = []
        pending: dict = {}
        for tr in (el for el in ws.iter() if name(el) == "row"):
            row: dict = {}
            col = 0
            idx = attr(tr, "Index")
            if idx.isdigit() and int(idx) - 1 > col:
                col = int(idx) - 1
            for cell in (el for el in tr if name(el) == "cell"):
                while col in pending and pending[col][1] > 0:
                    row[col] = pending[col][0]
                    pending[col][1] -= 1
                    col += 1
                cidx = attr(cell, "Index")
                if cidx.isdigit() and int(cidx) - 1 > col:
                    col = int(cidx) - 1
                text = _clean("".join(cell.itertext()))
                across = int(attr(cell, "MergeAcross") or 0)
                down = int(attr(cell, "MergeDown") or 0)
                for k in range(across + 1):
                    row[col + k] = text
                    if down:
                        pending[col + k] = [text, down]
                col += across + 1
            if not row:
                continue
            rows.append([row.get(i, "") for i in range(max(row) + 1)])
        if len(rows) >= 2:
            out.append((sheet, rows))
    return out


# ------------------------------------------------------------------ 分隔文本（伪装成 .xls 的情况）
def text_grid(data: bytes):
    text = decode_text(data)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    head = lines[0]
    best = None
    for sep in ("\t", ",", ";", "|"):
        n = head.count(sep)
        if n and (best is None or n > best[1]):
            best = (sep, n)
    if not best:
        return None
    try:
        df = pd.read_csv(io.StringIO("\n".join(lines)), sep=best[0], header=None,
                         dtype=str, engine="python", skip_blank_lines=True)
    except Exception:      # noqa: BLE001
        return None
    return [[_clean(v) for v in r] for r in df.fillna("").values.tolist()]


# ------------------------------------------------------------------ 入口
def open_book(src):
    """返回 (book, kind)。book 具备 sheet_names 与 parse(name, header=0)。"""
    if hasattr(src, "read"):
        data = src.read()
    elif isinstance(src, (bytes, bytearray)):
        data = bytes(src)
    else:
        with open(str(src), "rb") as f:
            data = f.read()
    if not data:
        raise ValueError("文件为空")

    kind = sniff(data)
    buf = io.BytesIO(data)
    if kind == "xlsx":
        try:
            return pd.ExcelFile(buf), kind
        except Exception as e:      # noqa: BLE001  改名的 zip / 损坏工作簿
            raise ValueError("Excel 工作簿读取失败（文件可能已损坏或加密）：%s" % e)
    if kind == "xls":
        try:
            return pd.ExcelFile(buf, engine="xlrd"), kind
        except Exception as e:      # noqa: BLE001
            raise ValueError("Excel 97-2003 工作簿读取失败（文件可能已损坏或加密）：%s" % e)
    if kind == "sml":
        book = _GridBook(sml_tables(decode_text(data)))
        if book.sheet_names:
            return book, kind
    if kind == "html":
        book = _GridBook(html_tables(decode_text(data)))
        if book.sheet_names:
            return book, kind

    # 文件头认不出来：依次按 Excel → 网页表 → 分隔文本 试一遍
    try:
        return pd.ExcelFile(io.BytesIO(data)), "auto"
    except Exception:      # noqa: BLE001
        pass
    book = _GridBook(html_tables(decode_text(data)))
    if book.sheet_names:
        return book, "html"
    grid = text_grid(data)
    if grid:
        stem = Path(str(getattr(src, "name", "") or "数据")).stem or "数据"
        return _GridBook([(stem, grid)]), "text"
    raise ValueError("无法识别的文件格式：不是 Excel 工作簿，也不是可解析的网页表或文本表")


def kind_label(kind: str) -> str:
    return {"xlsx": "Excel 工作簿（.xlsx/.xlsm）",
            "xls": "Excel 97-2003（.xls）",
            "html": "网页格式的 Excel（.xls 实为 HTML 表）",
            "sml": "XML 表格（SpreadsheetML 2003）",
            "text": "分隔文本（制表符/逗号）",
            "auto": "Excel 工作簿"}.get(kind, kind or "未知")


__all__ = ["open_book", "sniff", "decode_text", "kind_label", "html_tables", "sml_tables"]
