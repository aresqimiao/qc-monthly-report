"""界面与业务之间的唯一接口层。

这个类的方法会被 pywebview 暴露成 window.pywebview.api.xxx()，
前端直接调用 Python，没有 HTTP、没有端口、没有 multipart 上传。

约定
----
- 所有方法返回 dict，且一定包含 ok 字段，前端据此判断成败
- 不抛异常给前端：统一由 guard 捕获成 {ok:False, error:"..."}
- 只做「收参数 → 调 core → 转格式」，业务判断一律留在 core/
"""
from __future__ import annotations

import base64
import functools
import json
import os
import threading
import time
import traceback

from core import (advice, aqs, config, edition, hist_export, history, importer, license as lic,
                  model, qc, report as rp, rules as rl, store)
from core.paths import CHART_DIR, DATA_DIR, EXPORT_DIR, ensure_dirs

ensure_dirs()
model.init_db()

FILTER_TABLE = ("质控数据文件 (*.xlsx;*.xls;*.csv;*.txt)", "所有文件 (*.*)")
FILTER_IMG = ("图片 (*.png;*.jpg;*.jpeg;*.bmp)", "所有文件 (*.*)")


def guard(fn):
    """把任何异常翻译成前端可读的失败结果，避免整个界面静默卡死。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return wrapper


def _int(v, default=0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 单飞
# 同一个接口、同一份参数，如果上一次还在算，就不再算第二遍。
# 场景：用户手快连点两下「导出」、或者按钮刚禁用的那几十毫秒里又点了一次。
# 以前两次会各自跑一遍 pandas + matplotlib，在单进程里互相拖，看起来就是卡住。
_FLIGHT: dict = {}
_FLIGHT_LOCK = threading.Lock()


def single_flight(fn):
    """同名同参的并发调用合并成一次，后到的等前一个算完，直接拿同一份结果。"""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            key = (fn.__name__, repr(args), repr(sorted(kwargs.items())))
        except Exception:      # 参数不可 repr 时退化成不合并，绝不因此报错
            return fn(self, *args, **kwargs)
        with _FLIGHT_LOCK:
            slot = _FLIGHT.get(key)
            leader = slot is None
            if leader:
                slot = _FLIGHT[key] = {"ev": threading.Event(), "val": None, "exc": None}
        if not leader:
            slot["ev"].wait()
            if slot["exc"] is not None:
                raise slot["exc"]
            return slot["val"]
        try:
            val = fn(self, *args, **kwargs)
            slot["val"] = val
            return val
        except BaseException as e:      # noqa: BLE001  先记下，再原样抛给调用方
            slot["exc"] = e
            raise
        finally:
            with _FLIGHT_LOCK:
                _FLIGHT.pop(key, None)
            slot["ev"].set()

    return wrapper


# ---------------------------------------------------------------- 数据版本
# 一堆只读查询（项目字典、仪器清单、批号主档……）结果只跟库内容有关。
# 用「库文件 + WAL 文件的修改时间与大小」当版本号：任何一次写库都会改到它，
# 于是不用在每个写接口里手工失效缓存，也不会读到旧值。
def _db_sig() -> tuple:
    out = []
    for p in (model.DB_PATH, model.DB_PATH + "-wal"):
        try:
            st = os.stat(p)
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((0, 0))
    # 目标 CV 口径（WS/T / EQA / 自建）变了也要重算，它不在库里
    out.append(aqs.gen())
    return tuple(out)


_MEMO: dict = {}
_MEMO_LOCK = threading.Lock()


def _memo(key: str, fn):
    """按当前数据版本缓存只读结果。返回的是同一份对象，调用方只能读不能改。"""
    sig = _db_sig()
    with _MEMO_LOCK:
        hit = _MEMO.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    val = fn()
    with _MEMO_LOCK:
        _MEMO[key] = (sig, val)
    return val


def memo_clear() -> None:
    with _MEMO_LOCK:
        _MEMO.clear()


def _json_digest(obj) -> str:
    """把任意可 JSON 化的结构折成一个短指纹，用来判断「这次和上次是不是同一件事」。"""
    try:
        raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:            # noqa: BLE001  指纹算不出来就当每次都变，不影响正确性
        return ""
    return "%d:%d" % (len(raw), hash(raw))


def _rows_digest(rows) -> str:
    """质控行的指纹：日期、仪器、项目、水平、批号、结果值全进去。"""
    h = 0
    for r in rows:
        h = hash((h, r.get("d"), r.get("ts"), r.get("instrument"), r.get("item_code"),
                  r.get("level"), r.get("lot"), r.get("value"), r.get("reagent_lot")))
    return "%d:%d" % (len(rows), h)


def _custom_flag(src, cur_cv, cv_spec, kind=None) -> bool:
    """当前设定算不算「自建」：本人手工存过（src=manual）且与规范不一致。

    一致就不算——点了【规范】再存，依据仍该写标准名；导入的累积值（src=lab/lot）
    也不算，那是历史攒下来的，不是这次改的。
    自建项目（kind=custom）一律算自建：登记它的意义就是「本标准不适用」。
    """
    if kind == "custom":
        return True
    if src != "manual" or cur_cv is None:
        return False
    if not cv_spec:
        return True
    return abs(cur_cv - float(cv_spec)) > max(0.1, float(cv_spec) * 0.02)


def _with_spec(t: dict) -> dict:
    """给靶值行补上分析质量规范：目标 CV、依据、以及 SD 型指标的绝对允许值。

    界面靠这几个字段做"输入靶值 → 自动算 SD"，所以一次算好随列表带过去，
    避免每敲一个数字就来一次跨进程调用。

    另外判断一次「当前设的 SD 是不是手工改过、且与规范不一致」：
    是就标 is_custom，界面据此把依据写成「自建」。判定时（core/qc.py）也是
    src=manual 才用自定的 CV，两边判据一致，不会出现"依据写 WS/T、判定用别的值"。
    导入的实验室累积值（src=lab）不算自建——那是历史攒下来的，不是这次改的。
    """
    s = aqs.spec(t.get("item_code") or "", t.get("item_name") or "", t.get("mean"))
    out = dict(t)
    cv_spec = s["cv"]
    out["spec_cv"] = cv_spec
    out["spec_sd"] = s["sd"]
    out["spec_src"] = s["src"]
    out["spec_note"] = s["basis"]
    out["spec_kind"] = s["kind"]
    out["spec_name"] = s["name"]
    out["spec_abs"] = aqs.WST403_SD.get(s["name"]) if s["kind"] == "sd" else None

    cur_cv = None
    try:
        m, sd = float(t.get("mean") or 0), float(t.get("sd") or 0)
        if m > 0 and sd > 0:
            cur_cv = round(sd / m * 100, 3)
    except (TypeError, ValueError):
        cur_cv = None
    out["cur_cv"] = cur_cv
    out["is_custom"] = _custom_flag(t.get("src"), cur_cv, cv_spec, s["kind"])
    return out


def _qc_lots_with_spec() -> list:
    """质控品批号主档 + 项目明细，明细里补上规范 CV，供界面显示「依据」与自动 SD。

    数据集页、批号页每次刷新都要这一坨（几十 KB），内容只跟库有关，
    所以按数据版本缓存；返回的是同一份对象，调用方只能往响应里塞，不要就地改。
    """
    return _memo("qc_lots_spec", _qc_lots_with_spec_raw)


def _qc_lots_with_spec_raw() -> list:
    out = []
    for h in store.qc_lot_list():
        for it in h.get("items", []):
            s = aqs.spec(it.get("item_code") or "", it.get("item_name") or "", it.get("mean"))
            it["spec_cv"] = s["cv"]
            it["spec_src"] = s["src"]
            it["spec_note"] = s["basis"]
            it["spec_name"] = s["name"]
            it["spec_kind"] = s["kind"]
            # 明细行也要判一次「自建」——不然点【存】刷新后，依据又跳回 WS/T
            cur_cv = None
            try:
                m, sd = float(it.get("mean") or 0), float(it.get("sd") or 0)
                if m > 0 and sd > 0:
                    cur_cv = round(sd / m * 100, 3)
            except (TypeError, ValueError):
                cur_cv = None
            it["cur_cv"] = cur_cv
            it["is_custom"] = _custom_flag(it.get("src"), cur_cv, s["cv"], s["kind"])
        out.append(h)
    return out


def _img_src(path: str) -> str:
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()
    except Exception:
        return ""


def _writable(path: str) -> bool:
    try:
        if not os.path.exists(path):
            return True
        with open(path, "a+b"):
            pass
        return True
    except OSError:
        return False


def _free_path(directory: str, fn: str) -> str:
    """文件被 Word/Excel 开着时换个名字，别让导出直接报权限错误。

    用户导完一份又想再导一次，上份往往还开着 —— 这是最常见的失败场景。
    """
    out = os.path.join(directory, fn)
    if _writable(out):
        return out
    stem, ext = os.path.splitext(fn)
    for i in range(2, 30):
        alt = os.path.join(directory, f"{stem}({i}){ext}")
        if _writable(alt):
            return alt
    import datetime as _d
    return os.path.join(directory, f"{stem}_{_d.datetime.now():%H%M%S}{ext}")


class Api:
    def __init__(self) -> None:
        self._window = None          # main.py 启动后回填，用于弹原生对话框
        self._df = None             # (path, mtime, DataFrame) 解析缓存
        self._hist = None           # (签名, 分析结果, 图任务字典) 历史回顾缓存
        self._recalc = {}           # rid → (指纹, 上次重算结果)，数据没变就不重算
        self._prog = {}             # 导入阶段进度，供前端浮层显示「正在做什么」
        self._last_dir = config.load()["import"].get("last_dir") or ""

    def _prog_set(self, stage: str, **kw) -> None:
        """记录导入进行到哪一步。前端每 350ms 取一次，只读不阻塞。"""
        self._prog = {"stage": stage, "ts": time.time(), **kw}

    def _prog_done(self) -> None:
        self._prog = {}

    @guard
    def import_progress(self) -> dict:
        """前端轮询用：当前导入阶段。没有导入在跑时返回空。"""
        return {"ok": True, **(self._prog or {})}


    # ------------------------------------------------------------ 启动
    @guard
    @single_flight
    def bootstrap(self) -> dict:
        cfg = config.load()
        logo = config.logo_path()
        return {
            "ok": True,
            "version": cfg["version"],
            "config": cfg,
            "logo_src": _img_src(logo),
            "sections": config.section_list(),
            "hist_sections": config.hist_section_list(),
            "features": edition.features(),
            "today": self._today(),
            "current": self._current(),
            "license": lic.status(),        # 抬头用它显示授权状态与剩余天数
            "disclaimer": rp.DISCLAIMER,   # 与 Word / Excel 导出首页共用同一段文字
        }

    def _current(self) -> dict:
        """当前数据集 / 当前报告。导航上的「当前数据」「当前月报」靠它跳转。

        库里存的是 id，每次读都校验一次：数据集可能被删、月份可能被归档，
        失效就返回空，让前端提示「还没有」而不是跳到一个空页面。
        """
        dsid = _int(store.get_setting("current_dsid", "0"))
        rid = _int(store.get_setting("current_rid", "0"))
        ds = store.get_dataset(dsid) if dsid else None
        rep = None
        if rid:
            _r = rp.get_report(rid)
            rep = {"rid": rid, "title": _r.get("title"), "month": _r.get("month"),
                   "updated_at": _r.get("updated_at")} if _r else None
        if not ds:
            dsid = 0
        if not rep:
            rid = 0
        return {
            "dsid": dsid,
            "ds_name": (ds or {}).get("name") or "",
            "period": f"{(ds or {}).get('period_start') or ''} ~ {(ds or {}).get('period_end') or ''}".strip(" ~"),
            "rid": rid,
            "rep_title": (rep or {}).get("title") or "",
            "rep_month": (rep or {}).get("month") or "",
        }

    @guard
    def set_current(self, dsid=None, rid=None) -> dict:
        if dsid not in (None, ""):
            store.set_setting("current_dsid", _int(dsid))
        if rid not in (None, ""):
            store.set_setting("current_rid", _int(rid))
        return {"ok": True, "current": self._current()}

    def _touch_ds(self, dsid) -> None:
        """导入或打开数据集时把它设为「当前数据」。"""
        if dsid:
            store.set_setting("current_dsid", _int(dsid))

    def _today(self) -> str:
        import datetime as d
        return d.date.today().strftime("%Y-%m-%d")

    # ------------------------------------------------------------ 工作台
    @guard
    @single_flight
    def workbench(self) -> dict:
        return {
            "ok": True,
            "datasets": store.list_datasets(),
            "reports": rp.list_reports(),
            "counts": {
                "datasets": len(store.list_datasets()),
                "reports": len(rp.list_reports()),
            },
        }

    # ------------------------------------------------------------ 文件对话框
    def _dialog(self, kind: str, filters, save: bool = False,
                filename: str = "", multiple: bool = False):
        import webview
        if self._window is None:
            raise RuntimeError("窗口尚未就绪")
        args = dict(allow_multiple=multiple, file_types=filters)
        if self._last_dir and os.path.isdir(self._last_dir):
            args["directory"] = self._last_dir
        if save:
            args["save_filename"] = filename
            res = self._window.create_file_dialog(webview.SAVE_DIALOG, **args)
        else:
            res = self._window.create_file_dialog(webview.OPEN_DIALOG, **args)
        if not res:
            return "" if not multiple else []
        if multiple:
            paths = list(res) if isinstance(res, (list, tuple)) else [res]
            paths = [p for p in paths if p]
            if paths:
                self._last_dir = os.path.dirname(paths[0])
                cfg = config.load()
                cfg["import"]["last_dir"] = self._last_dir
                config.save(cfg)
            return paths
        path = res[0] if isinstance(res, (list, tuple)) else res
        if path:
            self._last_dir = os.path.dirname(path)
            cfg = config.load()
            cfg["import"]["last_dir"] = self._last_dir
            config.save(cfg)
        return path or ""

    @guard
    def pick_file(self, kind: str = "table") -> dict:
        path = self._dialog(kind, FILTER_TABLE)
        return {"ok": bool(path), "path": path, "cancelled": not path}

    @guard
    def pick_files(self, kind: str = "table") -> dict:
        """一次选多个文件：多段日期、多台仪器的质控数据通常是几份导出。

        pywebview 各版本对多选返回值的包装不一致，这里统一成 list[str]。
        """
        paths = self._dialog(kind, FILTER_TABLE, multiple=True) or []
        return {"ok": bool(paths), "paths": paths, "n": len(paths), "cancelled": not paths}

    @guard
    def pick_logo(self) -> dict:
        path = self._dialog("logo", FILTER_IMG)
        if not path:
            return {"ok": False, "cancelled": True, "path": ""}
        name = config.set_logo(path)
        return {"ok": True, "path": path, "name": name,
                "src": _img_src(os.path.join(DATA_DIR, name))}

    @guard
    def submit_upload(self, kind: str, path: str) -> dict:
        """浏览器壳专用：接上「文件已上传到本机」之后的处理。

        浏览器拿不到本机路径，前端用 input[type=file] 把内容传到 data/_upload，
        再把落盘路径交回这里 —— 后续与原生对话框完全一致，业务层不用改。
        桌面版有原生对话框，不会走到这个方法，两种壳可以共用同一份 api.py。
        """
        p = os.path.abspath(path or "")
        root = os.path.abspath(os.path.join(DATA_DIR, "_upload"))
        if not p.startswith(root + os.sep) or not os.path.isfile(p):
            return {"ok": False, "error": "上传文件不存在或路径不合法"}
        if kind == "logo":
            name = config.set_logo(p)
            return {"ok": True, "path": p, "name": name,
                    "src": _img_src(os.path.join(DATA_DIR, name))}
        return {"ok": True, "path": p}

    # ------------------------------------------------------------ 导入
    @guard
    def export_template(self) -> dict:
        """把标准 Excel 模板写到导出目录，交由前端弹出「打开 / 所在文件夹」。

        不走系统保存对话框：pywebview 各版本的 save 参数名不一致，
        写到固定目录再让用户自己另存，成功率更高。
        """
        from core import template as tpl
        fn = tpl.default_name()
        out = _free_path(EXPORT_DIR, fn)
        tpl.build(out)
        return {"ok": True, "path": out, "name": os.path.basename(out),
                "size": round(os.path.getsize(out) / 1024, 1)}

    def _load_df(self, path: str):
        import pandas as pd  # noqa: F401  确保打包时被识别
        mtime = os.path.getmtime(path)
        if self._df and self._df[0] == path and self._df[1] == mtime:
            return self._df[2]
        with open(path, "rb") as f:
            raw = f.read()
        df = importer.read_table(raw, os.path.basename(path))
        if df is None or df.empty:
            raise ValueError("文件为空或格式不支持")
        self._df = (path, mtime, df)
        return df

    @guard
    def probe_file(self, path: str) -> dict:
        """解析文件并返回列清单、预览与自动识别的列映射。"""
        if not path or not os.path.exists(path):
            return {"ok": False, "error": "文件不存在"}
        df = self._load_df(path)
        mapping = importer.detect_columns(df)
        pv = importer.preview(df, 8)
        cfg = config.load()
        tgt = {v for v in mapping.values() if v}
        hit = len(tgt)
        return {
            "ok": True,
            "path": path,
            "file": os.path.basename(path),
            "rows": int(len(df)),
            "columns": [str(c) for c in df.columns],
            "preview": pv,
            "mapping": mapping,
            "matched": hit,
            "profiles": list((cfg["import"].get("profiles") or {}).keys()),
        }

    @guard
    def import_table(self, path: str, name: str = "", mapping: dict | None = None,
                     save_profile: bool = False, profile_name: str = "") -> dict:
        # 试用版只放行 2 次真实导入，演示数据走 import_demo 不计次
        allow, why = lic.can_import(path)
        if not allow:
            return {"ok": False, "error": why, "need_license": True}
        df = self._load_df(path)
        alias = (config.load()["import"].get("item_alias") or {})
        rows, used, warns = importer.to_long(df, mapping or {}, alias)
        if not rows:
            return {"ok": False, "error": "未解析到有效数据行：" + "；".join(warns), "warns": warns}
        ds_name = (name or "").strip() or os.path.basename(path).rsplit(".", 1)[0]
        # 报告式导出表的抬头（实验室、方法学、批号效期、失控规则、签署人）不属于
        # 任何一条测定值，摘成一行存进数据集备注，避免导入后查不到原始信息
        meta = (getattr(df, "attrs", None) or {}).get("meta") or {}
        note = "；".join(x for x in (importer.meta_text(meta), "；".join(warns)) if x)
        dsid = store.save_dataset(ds_name, rows, source=os.path.basename(path),
                                  note=note, file=path)
        # 同一个文件里如果带了「失控处置记录」表，顺手一起导入，省得再选一次文件
        n_act = 0
        try:
            arows, _asheet = self._read_action_rows(path, strict=True)
            if arows:
                n_act = store.save_actions(dsid, arows)
        except Exception:      # noqa: BLE001  处置记录是可选的，读不出来不该拖垮导入
            n_act = 0
        if save_profile and profile_name.strip():
            cfg = config.load()
            cfg["import"]["profiles"][profile_name.strip()] = dict(mapping or {})
            config.save(cfg)
        n_rg = len({r.get("reagent_lot") for r in rows if r.get("reagent_lot")})
        self._touch_ds(dsid)
        lic.note_import(path)
        return {"ok": True, "dsid": dsid, "rows": len(rows), "warns": warns,
                "lots": len({r.get("lot") for r in rows if r.get("lot")}), "reagent_lots": n_rg,
                "actions": n_act}

    @guard
    def probe_files(self, paths) -> dict:
        """多文件预检：逐个解析列、自动识别映射、统计行数与项目数。

        每个文件单独识别列映射——各院导出格式不统一，一个文件用「测定值」，
        另一个用「结果」，靠一份映射硬套必然错位。前端按文件逐份确认后再一起导入。
        """
        paths = [p for p in (paths or []) if p and os.path.exists(p)]
        if not paths:
            return {"ok": False, "error": "没有选中任何文件"}
        cfg = config.load()
        alias = cfg["import"].get("item_alias") or {}
        out, warns = [], []
        for p in paths:
            try:
                df = self._load_df(p)
                mapping = importer.detect_columns(df)
                need = [k for k in ("d", "value") if not mapping.get(k)]
                if not mapping.get("item_name") and not mapping.get("item_code"):
                    need.append("item_name")
                rows, _used, w = importer.to_long(df, mapping, alias)
                months = sorted({r["d"][:7] for r in rows if r.get("d")})
                insts = sorted({(r.get("instrument") or "").strip() for r in rows
                                if (r.get("instrument") or "").strip()})
                out.append({
                    "path": p, "file": os.path.basename(p),
                    "rows": len(rows), "raw_rows": int(len(df)),
                    "columns": [str(c) for c in df.columns],
                    "preview": importer.preview(df, 8),
                    "mapping": mapping, "missing": need,
                    "months": months, "groups": sorted({r.get("group_name") for r in rows if r.get("group_name")}),
                    "instruments": insts,
                    "items": len({r["item_code"] for r in rows}),
                    "warns": w, "ok": bool(rows) and not need,
                })
            except Exception as e:      # noqa: BLE001 单个文件读不了不影响其他文件
                out.append({"path": p, "file": os.path.basename(p), "rows": 0,
                            "raw_rows": 0, "columns": [], "mapping": {}, "missing": ["d", "value"],
                            "months": [], "groups": [], "instruments": [], "items": 0,
                            "warns": [], "ok": False, "error": f"{type(e).__name__}: {e}"})
        all_months = sorted({m for f in out for m in f["months"]})
        all_insts = sorted({i for f in out for i in f["instruments"]})
        if len(all_months) > 1:
            warns.append(f"这些文件跨 {len(all_months)} 个月份（{all_months[0]} ~ {all_months[-1]}）")
        if len(all_insts) > 1:
            warns.append(f"涉及 {len(all_insts)} 台仪器（{'、'.join(all_insts)}）")
        return {"ok": True, "files": out, "n": len(out),
                "rows": sum(f["rows"] for f in out),
                "months": all_months, "instruments": all_insts,
                "warns": warns,
                "profiles": list((cfg["import"].get("profiles") or {}).keys())}

    @guard
    def import_tables(self, paths, name: str = "", mappings: dict | None = None,
                      mode: str = "merge") -> dict:
        """多文件导入。mode=merge 合并成一个数据集；mode=each 每个文件各建一个。

        合并是默认：多段日期、多台仪器的数据放在一起，才有「跨仪器对比」和
        「跨月趋势」可看；分成多个数据集反而要在历史回顾里逐个选中。
        """
        paths = [p for p in (paths or []) if p and os.path.exists(p)]
        if not paths:
            return {"ok": False, "error": "没有选中任何文件"}
        allow, why = lic.can_import(paths[0])
        if not allow:
            return {"ok": False, "error": why, "need_license": True}
        cfg = config.load()
        alias = cfg["import"].get("item_alias") or {}
        maps = dict(mappings or {})
        parts, notes, warns, bad = [], [], [], []
        metas: dict = {}
        for i, p in enumerate(paths):
            # 打点：前端浮层据此显示「正在读取第 i/n 份 xxx」，而不是只报秒数
            self._prog_set("读取文件", file=os.path.basename(p), idx=i + 1, total=len(paths),
                           parsed=sum(len(rs) for _f, rs in parts))
            try:
                df = self._load_df(p)
                metas[os.path.basename(p)] = (getattr(df, "attrs", None) or {}).get("meta") or {}
                mp = maps.get(p) or {}
                if not mp:
                    mp = importer.detect_columns(df)
                # 读表和转长表各占一段，分开打点前端才看得到「解析中」
                self._prog_set("解析数据", file=os.path.basename(p), idx=i + 1, total=len(paths),
                               raw=int(len(df)), parsed=sum(len(rs) for _f, rs in parts))
                rows, _used, w = importer.to_long(df, mp, alias)
            except Exception as e:      # noqa: BLE001
                bad.append({"file": os.path.basename(p), "error": f"{type(e).__name__}: {e}"})
                continue
            if not rows:
                bad.append({"file": os.path.basename(p),
                            "error": "；".join(w) or "没有解析到有效数据行"})
                continue
            parts.append((os.path.basename(p), rows))
            warns.extend([x for x in w if x])
            notes.extend(w)
            self._prog_set("解析完成", file=os.path.basename(p), idx=i + 1, total=len(paths),
                           rows=len(rows), parsed=sum(len(rs) for _f, rs in parts))
        if not parts:
            self._prog_done()
            return {"ok": False, "error": "所有文件都没有解析出数据：" +
                                          "；".join(x["error"] for x in bad[:3]),
                    "bad": bad}
        all_rows = [r for _fn, rs in parts for r in rs]
        self._prog_set("写入数据库", rows=len(all_rows), files=len(parts))

        if (mode or "merge") == "each":
            made = []
            for i, (fn, rs) in enumerate(parts):
                nm = (name or "").strip()
                ds_name = (nm + f" · {fn.rsplit('.', 1)[0]}") if nm else fn.rsplit(".", 1)[0]
                dsid = store.save_dataset(ds_name, rs, source=fn,
                                          note="；".join(x for x in (
                                              importer.meta_text(metas.get(fn)),
                                              "；".join(warns)) if x),
                                          file=paths[i] if i < len(paths) else "")
                made.append({"dsid": dsid, "name": ds_name, "file": fn, "rows": len(rs)})
            self._touch_ds(made[-1]["dsid"])
            lic.note_import(paths[0])
            self._prog_done()
            return {"ok": True, "mode": "each", "datasets": made,
                    "rows": sum(m["rows"] for m in made), "warns": warns, "bad": bad,
                    "dsid": made[-1]["dsid"]}
        # 合并：名称留空时用「首文件 + 等 N 份」
        ds_name = (name or "").strip()
        if not ds_name:
            first = parts[0][0].rsplit(".", 1)[0]
            ds_name = first if len(parts) == 1 else f"{first} 等 {len(parts)} 份"
        months = sorted({(r.get("d") or "")[:7] for r in all_rows if r.get("d")})
        # 多份文件的抬头各摘一段，去重后合并；不同项目的方法学/批号都保留在备注里
        heads = []
        for fn, _rs in parts:
            t = importer.meta_text(metas.get(fn))
            if t and t not in heads:
                heads.append(t)
        head_note = "；".join(heads)[:240]
        note = "；".join(x for x in (head_note, "；".join(dict.fromkeys([y for y in warns if y])))
                        if x)
        dsid = store.save_dataset(ds_name, all_rows, source=parts[0][0], note=note,
                                  file=paths[0], parts=parts)
        n_act = 0
        try:
            arows, _sh = self._read_action_rows(paths[0], strict=True)
            if arows:
                n_act = store.save_actions(dsid, arows)
        except Exception:      # noqa: BLE001
            n_act = 0
        self._prog_set("整理汇总", rows=len(all_rows))
        self._touch_ds(dsid)
        lic.note_import(paths[0])
        self._prog_done()
        return {"ok": True, "mode": "merge", "dsid": dsid, "name": ds_name,
                "rows": len(all_rows), "files": len(parts),
                "months": months,
                "instruments": sorted({(r.get("instrument") or "").strip()
                                       for r in all_rows if (r.get("instrument") or "").strip()}),
                "items": len({r["item_code"] for r in all_rows}),
                "lots": len({r.get("lot") for r in all_rows if r.get("lot")}),
                "reagent_lots": len({r.get("reagent_lot") for r in all_rows if r.get("reagent_lot")}),
                "warns": warns, "bad": bad, "actions": n_act,
                "parts": [{"file": fn, "rows": len(rs)} for fn, rs in parts]}

    @guard
    def save_profile(self, name: str, mapping: dict | None = None) -> dict:
        """把一套列映射存成方案，供同源文件下次直接套用。"""
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "方案名不能为空"}
        cfg = config.load()
        cfg["import"].setdefault("profiles", {})[name] = dict(mapping or {})
        config.save(cfg)
        return {"ok": True, "name": name,
                "profiles": list((cfg["import"].get("profiles") or {}).keys())}

    @guard
    def apply_profile(self, profile_name: str) -> dict:
        cfg = config.load()
        p = (cfg["import"].get("profiles") or {}).get(profile_name)
        if not p:
            return {"ok": False, "error": "没有这个方案"}
        return {"ok": True, "mapping": p}

    @guard
    def item_match(self, path: str = "", paths=None) -> dict:
        """导入前体检：每个项目名能不能对上 WS/T 403 或 2026 EQA 的标准项目。

        kind=default 表示两份表都没收录，靶值 CV 只能按 TEa 20% 兜底，
        这时应当让用户手工映射到最接近的标准项目，或者登记成本院自建项目。
        kind=custom 表示已登记为自建，按自建口径走，不再提示未匹配。

        多文件导入时把 paths 一起传进来，按合并后的项目清单体检——
        只体检当前文件会漏掉「另一个文件里才有的项目」。
        """
        lst = [p for p in (paths or []) if p and os.path.exists(p)]
        if not lst:
            if not path or not os.path.exists(path):
                return {"ok": False, "error": "文件不存在"}
            lst = [path]
        alias = config.load()["import"].get("item_alias") or {}
        rows, warns = [], []
        for p in lst:
            df = self._load_df(p)
            rs, _used, w = importer.to_long(df, {}, alias)
            rows.extend(rs)
            warns.extend(w)
        stat: dict = {}
        for r in rows:
            # 名称栏显示文件里的原叫法，映射键才稳；判定仍走 aqs.spec(code, name)，
            # 代码已是归一后的名字，原名对不上时会自动回落到代码。
            slot = stat.setdefault(r["item_code"], {
                "name": r.get("orig_name") or r["item_name"], "n": 0,
                "levels": set(), "unit": r["unit"]})
            slot["n"] += 1
            slot["levels"].add(r["level"])
        items = []
        for k, v in sorted(stat.items(), key=lambda kv: (-kv[1]["n"], str(kv[0]))):
            # 体检栏要显示「映射后」的目标项目：to_long 已把 alias 写进 item_code，
            # 这里第二个参数就不能再传文件里的原名，否则原名能对上标准时会
            # 抢在映射目标前面，下拉选了别的项目、CV 却仍旧不变。
            s = aqs.spec(k, "")
            items.append({
                "code": k, "name": v["name"], "n": v["n"],
                "n_levels": len(v["levels"]), "unit": v["unit"],
                "std": s["name"], "kind": s["kind"], "cv": s["cv"], "basis": s["basis"],
                "matched": s["kind"] != "default",
                "custom": s["kind"] == "custom",
            })
        return {"ok": True, "rows": len(rows), "warns": warns, "items": items,
                "n_items": len(items),
                "n_matched": sum(1 for i in items if i["matched"]),
                "n_alias": len(alias),
                "custom_items": aqs.custom_names()}

    @guard
    def std_items(self) -> dict:
        """标准项目清单，给映射下拉用。自建项目排在最前，标 custom=1。"""
        return {"ok": True, "items": aqs.std_options(), "coverage": aqs.coverage()}

    @guard
    def save_item_alias(self, orig: str, target: str = "") -> dict:
        """把本院叫法映射到标准项目名；target 为空即删除这条映射。

        目标若是「靶值±…」这类判定口径文本，直接拒绝——那不是一个项目，
        选中后项目代码会被写成一串带 ± > 的文字，L-J 图连文件都存不下来。
        """
        orig = str(orig or "").strip()
        target = str(target or "").strip()
        if not orig:
            return {"ok": False, "error": "缺少原始项目名"}
        if target and aqs.is_bad_label(target):
            return {"ok": False,
                    "error": "「" + target + "」是允许偏差的判定口径，不是项目名，不能作为对应标准项目。"
                             "这份标准里没有这个项目时，请选「＋ 新增自定义项目」。"}
        cfg = config.load()
        ali = dict(cfg["import"].get("item_alias") or {})
        if target:
            ali[orig] = target
        else:
            ali.pop(orig, None)
        cfg["import"]["item_alias"] = ali
        config.save(cfg)
        return {"ok": True, "n": len(ali), "alias": ali}

    @guard
    def custom_items(self) -> dict:
        """本院自建项目清单（标准未收录、自己定靶值的项目）。"""
        cu = (config.load().get("import") or {}).get("custom_items") or {}
        return {"ok": True, "items": [{"name": k, **(v or {})} for k, v in cu.items()]}

    @guard
    def save_custom_item(self, name: str, cv=None, alias_from: str = "") -> dict:
        """登记一个自建项目：依据从此写「自建」，不再套用标准 CV。

        alias_from 给了就把「文件里的叫法」指到这个名字上，导入时自动归并。
        """
        name = str(name or "").strip()
        if not name:
            return {"ok": False, "error": "项目名称不能为空"}
        if aqs.is_bad_label(name):
            return {"ok": False, "error": "这个名称看起来是判定口径文本，不是项目名"}
        val = None
        if cv not in (None, ""):
            try:
                val = float(cv)
            except (TypeError, ValueError):
                return {"ok": False, "error": "目标 CV 不是有效数字"}
            if val <= 0:
                return {"ok": False, "error": "目标 CV 必须大于 0"}
        cfg = config.load()
        cu = dict(cfg["import"].get("custom_items") or {})
        cu[name] = {"cv": val}
        cfg["import"]["custom_items"] = cu
        ali = dict(cfg["import"].get("item_alias") or {})
        src = str(alias_from or "").strip()
        if src:
            if src == name:
                # 同名不需要映射；顺手清掉这个名称上可能残留的旧（脏）映射
                ali.pop(src, None)
            else:
                ali[src] = name
        cfg["import"]["item_alias"] = ali
        config.save(cfg)
        return {"ok": True, "name": name, "cv": val}

    @guard
    def delete_custom_item(self, name: str) -> dict:
        """取消自建登记（数据不动，只是依据改回走标准/默认口径）。"""
        name = str(name or "").strip()
        cfg = config.load()
        cu = dict(cfg["import"].get("custom_items") or {})
        cu.pop(name, None)
        cfg["import"]["custom_items"] = cu
        ali = dict(cfg["import"].get("item_alias") or {})
        for k, v in list(ali.items()):
            if v == name:
                ali.pop(k, None)
        cfg["import"]["item_alias"] = ali
        config.save(cfg)
        return {"ok": True}

    @guard
    def import_demo(self, month: str = "2026-09", name: str = "", months=None) -> dict:
        """载入演示数据。months 可以是月数（3）或月份列表，默认 1 个月。

        演示数据默认 2 台生化 + 1 台免疫、连 3 个月，覆盖「多仪器」与「跨月」两个场景，
        方便先把历史回顾、仪器筛选这些功能跑通再换成真实数据。
        """
        allow, why = lic.can_import("demo")
        if not allow:
            return {"ok": False, "error": why, "need_license": True}
        rows = importer.make_demo(month or "2026-09", months=months)
        ms = sorted({(r.get("d") or "")[:7] for r in rows if r.get("d")})
        insts = sorted({r.get("instrument") for r in rows if r.get("instrument")})
        auto_name = (f"演示数据集 {ms[0]}" + (f" ~ {ms[-1]}" if len(ms) > 1 else "")
                     if ms else "演示数据集")
        dsid = store.save_dataset(name or auto_name, rows, source="demo",
                                  note=(f"内置演示数据（{len(ms)} 个月、{len(insts)} 台仪器："
                                        f"{'、'.join(insts)}），用于验证报告与历史回顾链路，非真实质控结果"))
        self._touch_ds(dsid)
        return {"ok": True, "dsid": dsid, "rows": len(rows), "months": ms,
                "instruments": insts, "name": name or auto_name}

    # ------------------------------------------------------------ 数据集
    @guard
    @single_flight
    def dataset(self, dsid) -> dict:
        dsid = _int(dsid)
        ds = store.get_dataset(dsid)
        if not ds:
            return {"ok": False, "error": "数据集不存在"}
        self._touch_ds(dsid)      # 打开哪个数据集，它就是「当前数据」
        rows = store.load_rows(dsid)
        by_group: dict = {}
        for r in rows:
            g = r["group_name"] or "未分组"
            slot = by_group.setdefault(g, {"n": 0, "items": set()})
            slot["n"] += 1
            slot["items"].add(r["item_code"])
        summary = [{"group": k, "items": len(v["items"]), "n": v["n"]}
                   for k, v in sorted(by_group.items(), key=lambda x: qc.group_key(x[0]))]
        spans = store.lot_spans(dsid)
        rg_spans = store.reagent_lot_spans(dsid)
        rg_idx = _memo("rg_idx", store.reagent_lot_index)
        qc_heads = _memo("qc_heads", store.qc_lot_heads)
        targets = []
        for t in store.list_targets(dsid):
            o = _with_spec(t)
            sp = spans.get((t.get("instrument") or "", t.get("item_code") or "",
                            t.get("level") or "", t.get("lot") or ""))
            o["lot_start"] = (sp or {}).get("s", "")
            o["lot_end"] = (sp or {}).get("e", "")
            o["lot_n"] = (sp or {}).get("n", 0)
            head = qc_heads.get((t.get("instrument") or "", t.get("level") or "",
                                 t.get("lot") or "")) or {}
            o["qc_expire"] = head.get("expire_d") or ""
            o["qc_lot_name"] = head.get("name") or ""
            # 这一行可选的试剂批号（同仪器同项目），界面直接做成可点选的下拉
            o["rg_lots"] = rg_idx.get(t.get("item_code") or "", [])
            # 这一段本月**实际用过**的批号（换批当月会有多个），靶值仍是一套
            o["rg_used"] = rg_spans.get((t.get("instrument") or "", t.get("item_code") or "",
                                        t.get("level") or "", t.get("lot") or "")) or []
            targets.append(o)
        custom = (config.load().get("import") or {}).get("custom_items") or {}
        return {
            "ok": True,
            "ds": ds,
            "targets": targets,
            "months": store.months_of(dsid),
            "summary": summary,
            "lots": store.lots_used_in(dsid),
            "qc_lots": _qc_lots_with_spec(),
            "reagent_lots": _memo("reagent_lots", lambda: store.list_lots(kind="reagent")),
            "catalog": _memo("catalog", store.item_catalog),
            "instruments": _memo("instruments", store.instrument_list),
            "ds_instruments": store.dataset_instruments(dsid),
            "ds_groups": store.dataset_groups(dsid),
            "target_scope": store.get_target_scope(dsid),
            "imports": store.import_logs(dsid, 20),
            "archived": sorted(store.archived_months()),
            "custom_items": sorted(custom.keys()),
            # 靶值表说明区要显示当前生效的 CV 依据，避免设置切了、页面还写旧口径
            "cv_basis": config.load().get("cv_basis") or "wst",
            "cv_note": aqs.basis_note(),
        }

    @guard
    def set_target_scope(self, dsid, scope: str = "instrument") -> dict:
        """切换靶值口径：各仪器各一套，或所有仪器共用一套。

        只改口径标记，不动已有数值——切到「共用」时前端把同组多行合并显示，
        保存时再整组回写；切回「各仪器」时原有各行照旧，没有被覆盖过。
        """
        dsid = _int(dsid)
        v = store.set_target_scope(dsid, scope)
        self._touch_ds(dsid)
        return {"ok": True, "target_scope": v}

    @guard
    def update_target(self, tid, mean, sd, cv=None, reagent_lot=None) -> dict:
        """保存靶值。cv 给了就按 cv 反算 SD，按 SD 改也认——界面三格联动，谁改的听谁的。

        reagent_lot 一并提交时同时改这一段结果的试剂批号（批间差要按批号分段才看得见）。
        """
        try:
            m = float(mean)
        except (TypeError, ValueError):
            return {"ok": False, "error": "靶值不是有效数字"}
        if m <= 0:
            return {"ok": False, "error": "靶值必须大于 0"}
        c = None
        if cv not in (None, ""):
            try:
                c = float(cv)
            except (TypeError, ValueError):
                return {"ok": False, "error": "CV% 不是有效数字"}
            if c <= 0:
                return {"ok": False, "error": "CV% 必须大于 0"}
        try:
            s = float(sd)
        except (TypeError, ValueError):
            s = round(m * c / 100.0, 6) if c else 0
        if s <= 0:
            return {"ok": False, "error": "SD 必须大于 0，请填 SD 或 CV%"}
        rg = None if reagent_lot is None else str(reagent_lot).strip()
        cv_out, n = store.update_target(_int(tid), m, s, rg)
        if not n:
            return {"ok": False, "error": "该行已不存在，请刷新页面"}
        return {"ok": True, "cv": round(s / m * 100, 2), "sd": s, "reagent_lot": rg}

    @guard
    def update_target_lot(self, tid, lot=None, expire_d=None) -> dict:
        """在靶值栏就地改质控批号 / 效期。改批号时这一段结果一起改，图上不会对不上。"""
        return {"ok": True, **store.update_target_lot(_int(tid), lot, expire_d)}

    @guard
    def lot_compare(self, dsid, item_code, level="", instrument="") -> dict:
        """按试剂批号分段统计（高级版的批间差诊断入口）。"""
        if edition.is_basic():
            return {"ok": False, "error": "当前版本不包含该功能"}
        return store.lot_compare(_int(dsid), item_code or "", level or "", instrument or "")

    @guard
    def set_target_lots(self, tid, lots=None) -> dict:
        """靶值栏里选试剂批号（可多选）。单批号整段覆盖，多批号按日期区间分段。"""
        try:
            return store.set_target_lots(_int(tid), lots or [])
        except Exception as e:          # noqa: BLE001 单行失败也要回话，不要抛到界面白屏
            return {"ok": False, "error": str(e)}

    @guard
    def update_targets(self, rows) -> dict:
        """批量保存靶值——一次点【全部保存】，把当前筛选出的行一起落库。

        逐行存会把 20 行变成 20 次跨进程调用，慢到用户以为卡死；这里一次进。
        单行出错不影响其他行，最后汇总失败条数。

        row 里若带 ids（数组），表示这是「多台仪器共用一套靶值」合并出来的一行，
        同一个值要写到这几台仪器各自的 qc_target 行上。
        """
        saved = failed = 0
        errs = []
        n_rows_written = 0
        for r in (rows or []):
            try:
                m = float(r.get("mean"))
                if m <= 0:
                    raise ValueError("靶值必须大于 0")
                c = None
                if r.get("cv") not in (None, ""):
                    c = float(r.get("cv"))
                    if c <= 0:
                        raise ValueError("CV% 必须大于 0")
                try:
                    s = float(r.get("sd"))
                except (TypeError, ValueError):
                    s = round(m * c / 100.0, 6) if c else 0
                if s <= 0:
                    raise ValueError("SD 必须大于 0")
                rg = r.get("reagent_lot")
                rg = None if rg is None else str(rg).strip()
                ids = r.get("ids")
                if not isinstance(ids, (list, tuple)) or not ids:
                    ids = [r.get("id")]
                hit = 0
                for one in ids:
                    _cv, n = store.update_target(_int(one), m, s, rg)
                    hit += n
                if not hit:
                    raise ValueError("该行已不存在")
                n_rows_written += hit
                saved += 1
            except Exception as e:      # noqa: BLE001 单行失败继续存其它行
                failed += 1
                errs.append({"id": r.get("id"), "error": str(e)})
        return {"ok": True, "saved": saved, "failed": failed,
                "rows_written": n_rows_written, "errors": errs[:5]}

    @guard
    def aqs_spec(self, item_code="", item_name="", mean=None) -> dict:
        """给界面查一项的分析质量规范：目标 CV、依据、以及按靶值折算的 SD。"""
        m = None
        try:
            if mean not in (None, ""):
                m = float(mean)
        except (TypeError, ValueError):
            m = None
        s = aqs.spec(item_code or "", item_name or "", m)
        return {"ok": True, **s}

    @guard
    def cv_preview(self) -> dict:
        """设置页预览：几个代表项目在三档口径下的目标 CV，切换前先看清楚影响。

        显式传 basis_mode，只是算给人看，不改全局设置。
        """
        keys = ("钾", "高密度脂蛋白胆固醇", "肌钙蛋白-I", "磷酸根离子", "PCT")
        rows = []
        for key in keys:
            vals = {}
            for b in aqs.CV_BASIS:
                s = aqs.spec(key, "", None, basis_mode=b)
                vals[b] = {"cv": s["cv"], "src": s["src"]}
            rows.append({"name": key, "vals": vals})
        return {"ok": True, "rows": rows, "options": config.cv_basis_list(),
                "note": aqs.basis_note(),
                "notes": {b: aqs.basis_note(b) for b in aqs.CV_BASIS}}

    @guard
    def delete_dataset(self, dsid) -> dict:
        dsid = _int(dsid)
        locked = sorted(set(store.months_of(dsid)) & store.archived_months())
        if locked:
            return {"ok": False,
                    "error": f"{('、'.join(locked))} 已归档，请先在「历史回顾」里取消归档再删除"}
        with model.conn() as c:
            c.execute("DELETE FROM qc_result WHERE dataset_id=?", (dsid,))
            c.execute("DELETE FROM qc_target WHERE dataset_id=?", (dsid,))
            c.execute("DELETE FROM qc_action WHERE dataset_id=?", (dsid,))
            c.execute("DELETE FROM dataset WHERE id=?", (dsid,))
        if _int(store.get_setting("current_dsid", "0")) == dsid:
            store.set_setting("current_dsid", 0)
            store.set_setting("current_rid", 0)
        return {"ok": True}

    @guard
    def delete_datasets(self, ids=None) -> dict:
        """批量删除数据集：逐个走单条删除，被归档锁住的跳过并带回原因。

        不放在一个事务里统一回滚——用户勾十条，其中一条归档了，
        另外九条该删还是要删，把不能删的那条讲清楚就行。
        """
        ids = [_int(x) for x in (ids or []) if _int(x) > 0]
        done, skipped = [], []
        for dsid in ids:
            r = self.delete_dataset(dsid)
            if isinstance(r, dict) and r.get("ok"):
                done.append(dsid)
            else:
                skipped.append({"id": dsid,
                                "error": (r or {}).get("error") if isinstance(r, dict) else "删除失败"})
        return {"ok": True, "deleted": len(done), "ids": done, "skipped": skipped}

    # ------------------------------------------------------------ 批号登记
    @guard
    @single_flight
    def catalog(self) -> dict:
        """项目字典 + 仪器清单，供登记表单下拉/模糊搜索。"""
        return {"ok": True, "items": store.item_catalog(),
                "instruments": store.instrument_list(), "kinds": store.LOT_KINDS}

    @guard
    @single_flight
    def lots(self, kind: str = "") -> dict:
        return {"ok": True, "items": store.list_lots(kind or None),
                "kinds": store.LOT_KINDS}

    # ------------------------------------------------------------ 质控品批号（主档 + 项目明细）
    @guard
    @single_flight
    def qc_lots(self) -> dict:
        return {"ok": True, "items": _qc_lots_with_spec()}

    @guard
    def save_qc_lot(self, d: dict) -> dict:
        lid = store.save_qc_lot(d or {})
        return {"ok": True, "id": lid}

    @guard
    def save_qc_lot_item(self, lot_id, d: dict) -> dict:
        iid = store.save_qc_lot_item(lot_id, d or {})
        return {"ok": True, "id": iid}

    @guard
    def delete_qc_lot(self, lid) -> dict:
        store.delete_qc_lot(_int(lid))
        return {"ok": True}

    @guard
    def delete_qc_lot_item(self, iid) -> dict:
        store.delete_qc_lot_item(_int(iid))
        return {"ok": True}

    @guard
    def save_lot(self, d: dict) -> dict:
        lid = store.save_lot(d or {})
        return {"ok": True, "id": lid}

    @guard
    def delete_lot(self, lid) -> dict:
        store.delete_lot(_int(lid))
        return {"ok": True}

    @guard
    def import_logs(self, dsid=0, limit: int = 100) -> dict:
        return {"ok": True, "items": store.import_logs(_int(dsid) or None, _int(limit) or 100)}

    # ------------------------------------------------------------ 历史回顾
    @guard
    @single_flight
    def history_index(self) -> dict:
        r = history.index()
        return {"ok": True, **r}

    def _hist_ctx(self, months, items, group, instruments):
        """拿到（或重算）历史回顾结果，顺带返回图任务字典。

        页面滚动看图时每张图都要回一次调用，若每次重新 analyze 就白算一遍，
        所以按「月份+项目+分组+仪器」做签名缓存，选择变了才重算。
        instruments 支持多选：两台同型号仪器常常要一起看，也可能只看其中一台。
        """
        months = [m for m in (months or []) if m]
        items = [i for i in (items or []) if i]
        insts = [x for x in (instruments or []) if x]
        sig = (tuple(sorted(months)), tuple(sorted(items)), group or "", tuple(sorted(insts)))
        if self._hist and self._hist[0] == sig:
            return self._hist[1], self._hist[2]
        res = edition.neutralize(history.analyze(months, items or None, group or None, insts or None))
        if not res.get("ok"):
            return res, {}
        plan = history.chart_plan(res, items)
        tasks = {p["key"]: p for p in plan}
        # 失控项目小结与仪器比对用的图不在画廊里，但取图仍走同一入口，
        # 键前缀 rj / cmp 与画廊的 lj / tr 区分开。
        for p in history.reject_plan(res):
            tasks.setdefault(p["key"], p)
        if edition.is_pro():
            if (res.get("inst_cmp") or {}).get("rows"):
                tasks["cmp"] = {"key": "cmp", "kind": "cmp", "title": "仪器间比对"}
            if (res.get("lot_diff") or {}).get("rows"):
                tasks["lot"] = {"key": "lot", "kind": "lot", "title": "试剂批间差"}
        self._hist = (sig, res, tasks)
        return res, tasks

    @guard
    @single_flight
    def history_analyze(self, months, items=None, group: str = "",
                        instruments=None, with_charts: bool = False,
                        instrument: str = "") -> dict:
        insts = list(instruments or [])
        if instrument and instrument not in insts:
            insts.append(instrument)          # 兼容旧调用（单选参数）
        res, tasks = self._hist_ctx(months, items, group, insts)
        if not res.get("ok"):
            return res
        charts = []
        if with_charts:
            for p in history.chart_plan(res, items):
                path = history.render_chart(res, p)
                if path:
                    charts.append({**p, "src": _img_src(path)})
        gallery = [t for k, t in tasks.items() if k.startswith(("lj", "tr"))]
        return {**res, "chart_plan": gallery, "charts": charts,
                "has_cmp_chart": "cmp" in tasks,
                "has_lot_chart": "lot" in tasks,
                # 设置页「历史回顾栏目」的开关：页面卡片与导出章节都按它走
                "sections": config.hist_sections_enabled(),
                "cv_note": aqs.basis_note(),
                "summary": advice.history_summary(res)}

    @guard
    @single_flight
    def history_chart(self, key: str, months, items=None, group: str = "",
                      instruments=None, instrument: str = "") -> dict:
        """单张取图：界面按视口逐张拉，避免一次几十张把桥堵死。"""
        insts = list(instruments or [])
        if instrument and instrument not in insts:
            insts.append(instrument)
        res, tasks = self._hist_ctx(months, items, group, insts)
        if not res.get("ok"):
            return res
        task = tasks.get(key or "")
        if not task:
            return {"ok": False, "error": "图表任务不存在，请重新统计"}
        path = history.render_chart(res, task)
        if not path:
            return {"ok": False, "error": "该项目数据不足，无法出图", "empty": True}
        return {"ok": True, "key": key, "src": _img_src(path)}

    @guard
    @single_flight
    def history_export(self, fmt: str, months, items=None, group: str = "",
                       instruments=None, with_charts: bool = True,
                       summary: dict | None = None, instrument: str = "") -> dict:
        insts = list(instruments or [])
        if instrument and instrument not in insts:
            insts.append(instrument)
        res, tasks = self._hist_ctx(months, items, group, insts)
        if not res.get("ok"):
            return res
        plan = history.chart_plan(res, items)
        charts = []
        for p in plan:
            path = history.render_chart(res, p)
            if path:
                charts.append({**p, "path": path})
        # 小结逐项目配图 + 比对图 + 批间差图，与画廊的图分开传，导出时各就各位。
        # 基础版的 hist_sections_enabled() 已把 h_cmp / h_lot 强制关掉，这里再
        # 挡一道：连图都不生成，导出文件里不会残留任何比对内容。
        extra = {"reject_charts": {}, "cmp_chart": "", "lot_chart": "",
                 "sections": config.hist_sections_enabled()}
        if with_charts:
            for p in history.reject_plan(res):
                path = history.render_chart(res, p)
                if path:
                    extra["reject_charts"][p["key"]] = path
            if edition.is_pro():
                if (res.get("inst_cmp") or {}).get("rows"):
                    extra["cmp_chart"] = history.cmp_chart(res["inst_cmp"])
                if (res.get("lot_diff") or {}).get("rows"):
                    extra["lot_chart"] = history.lot_chart(res["lot_diff"])
        ms = res.get("months") or []
        span = f"{ms[0]}至{ms[-1]}" if len(ms) > 1 else (ms[0] if ms else "")
        dept = (config.load().get("hospital") or {}).get("dept") or "检验科"
        summary = edition.neutralize(summary or {})
        if (fmt or "").lower() in ("xlsx", "excel"):
            fn = f"{dept}_质控回顾_{span}.xlsx"
            out = _free_path(EXPORT_DIR, fn)
            hist_export.export_xlsx(res, out, charts if with_charts else [], summary, extra)
        else:
            fn = f"{dept}_质控回顾_{span}.docx"
            out = _free_path(EXPORT_DIR, fn)
            hist_export.export_docx(res, out, charts if with_charts else [], summary, extra)
        n_extra = (len(extra["reject_charts"]) + (1 if extra["cmp_chart"] else 0)
                   + (1 if extra["lot_chart"] else 0))
        return {"ok": True, "path": out, "name": os.path.basename(out),
                "size": round(os.path.getsize(out) / 1024, 1),
                "n_charts": (len(charts) if with_charts else 0) + n_extra}

    @guard
    def archive_month(self, month: str, note: str = "") -> dict:
        return history.archive(month, note)

    @guard
    def unarchive_month(self, month: str) -> dict:
        store.unarchive_month(month)
        return {"ok": True}

    # ------------------------------------------------------------ 报告
    @guard
    @single_flight
    def report_form(self, dsid) -> dict:
        dsid = _int(dsid)
        ds = store.get_dataset(dsid)
        if not ds:
            return {"ok": False, "error": "数据集不存在"}
        cfg = config.load()
        self._touch_ds(dsid)
        return {
            "ok": True,
            "ds": ds,
            "months": store.months_of(dsid),
            "groups": self._ds_structure(dsid),
            "instruments": store.dataset_instruments(dsid),
            "today": self._today(),
            "defaults": {
                "title": cfg["report"]["title"],
                "dept": cfg["hospital"]["dept"],
                "lab_name": (cfg["hospital"].get("name") or ""),
                "campus": cfg["hospital"]["campus"],
            },
        }

    def _ds_structure(self, dsid: int) -> list[dict]:
        """数据集里的「专业组 → 项目」结构，供生成报告前勾选。

        报「水平数」而不是「水平名」，是因为有的项目只做单水平，
        前端不需要关心具体是哪几个水平，只要知道有几个。
        项目下再挂一层仪器清单：多台仪器做同一项目时，报告可以只纳入其中一台。
        """
        rows = store.load_rows(dsid)
        gmap: dict = {}
        for r in rows:
            g = r["group_name"] or "未分组"
            slot = gmap.setdefault(g, {})
            k = (r["item_code"], r["item_name"] or r["item_code"])
            it = slot.setdefault(k, {"n": 0, "levels": set(), "insts": set(), "by_inst": {}})
            it["n"] += 1
            if (r["level"] or "").strip():
                it["levels"].add(r["level"].strip())
            inst = (r.get("instrument") or "").strip()
            if inst:
                it["insts"].add(inst)
                it["by_inst"][inst] = it["by_inst"].get(inst, 0) + 1
        out = []
        for g in sorted(gmap, key=qc.group_key):
            its = gmap[g]
            out.append({
                "name": g,
                "n": sum(v["n"] for v in its.values()),
                "items": [
                    {"code": code, "name": name, "n": v["n"], "n_levels": len(v["levels"]),
                     "instruments": sorted(v["insts"]), "by_inst": v["by_inst"]}
                    for (code, name), v in sorted(its.items())
                ],
            })
        return out

    @guard
    def create_report(self, dsid, meta: dict) -> dict:
        dsid = _int(dsid)
        ds = store.get_dataset(dsid)
        if not ds:
            return {"ok": False, "error": "数据集不存在"}
        meta = dict(meta or {})
        month = meta.get("month") or ""
        groups = [g for g in (meta.get("groups") or []) if g]
        pick_items = [i for i in (meta.get("items") or []) if i]
        instruments = [i for i in (meta.get("instruments") or []) if i]
        rows = store.load_rows(dsid, month)
        if not rows:
            return {"ok": False, "error": "该月份没有质控数据"}
        if instruments:
            rows = [r for r in rows if (r.get("instrument") or "") in instruments]
        if groups:
            rows = [r for r in rows if (r["group_name"] or "未分组") in groups]
        if pick_items:
            rows = [r for r in rows if r["item_code"] in pick_items]
        if not rows:
            return {"ok": False, "error": "所选仪器、专业组与项目在该月份没有质控数据，请重新勾选"}
        meta.update({
            "month": month,
            "title": meta.get("title") or config.load()["report"]["title"],
            "source": ds.get("source") or "",
            "instruments": instruments,
            "period": f"{ds.get('period_start') or ''} ~ {ds.get('period_end') or ''}",
            "report_date": meta.get("report_date") or self._today(),
        })
        analysis = qc.build_analysis(rows, store.targets_for(dsid))
        rid = rp.create_report(dsid, meta, analysis)
        store.set_setting("current_dsid", dsid)
        store.set_setting("current_rid", rid)
        return {"ok": True, "rid": rid, "points": analysis["overview"]["total_points"],
                "n_items": analysis["overview"]["n_items"],
                "groups": analysis["overview"]["groups"]}

    @guard
    @single_flight
    def get_report(self, rid) -> dict:
        rid = _int(rid)
        rep = rp.get_report(rid)
        if not rep:
            return {"ok": False, "error": "报告不存在"}
        for b in rep["blocks"]:
            if b["type"] == "chart":
                src = _img_src((b.get("data") or {}).get("path", ""))
                b["data"] = {"src": src}
        return {
            "ok": True,
            "rep": rep,
            # 走统一出口：基础版把内置表述里的比对字样换成中性说法
            "phrases": {k: self._phrases_out(k)
                        for k in ("cause", "action", "verify", "problem", "plan")},
        }

    @guard
    def save_block(self, bid, body=None, data=None) -> dict:
        """存一个栏目。失控事件表删了行的话，顺手把图上对应的点删掉并重画；
        某个项目当月已经不再有失控点，那张图整块撤掉。"""
        bid = _int(bid)
        old = rp.get_block(bid) if data is not None else None
        rp.update_block(bid, body=body, data=data)
        out = {"ok": True, "at": self._now_hm()}
        if old and old["key"] == "sec4_table":
            try:
                old_meta = (json.loads(old.get("data_json") or "{}") or {}).get("rows_meta") or []
            except (TypeError, ValueError):
                old_meta = []
            res = rp.redraw_charts_after_drop(
                old["report_id"], old_meta, (data or {}).get("rows_meta") or [])
            if res["charts"]:
                out["charts"] = [{"bid": c["bid"], "src": _img_src(c["path"]),
                                  "title": c.get("title") or ""} for c in res["charts"]]
                out["n_charts"] = len(res["charts"])
            if res["deleted"]:
                out["deleted_charts"] = res["deleted"]
                out["n_deleted"] = len(res["deleted"])
        return out

    def _now_hm(self) -> str:
        import datetime as d
        return d.datetime.now().strftime("%H:%M:%S")

    @guard
    @single_flight
    def export_docx(self, rid) -> dict:
        rid = _int(rid)
        rep = rp.get_report(rid)
        if not rep:
            return {"ok": False, "error": "报告不存在"}
        ds = store.get_dataset(rep["dataset_id"]) or {}
        rep["source_note"] = (ds.get("note") or ds.get("source") or "")[:60]
        fn = f"{(rep.get('dept') or '检验科')}_{rep.get('month') or ''}_室内质控月度总结报告.docx"
        out = _free_path(EXPORT_DIR, fn)
        rp.export_docx(rep, out)
        return {"ok": True, "path": out, "name": os.path.basename(out),
                "size": round(os.path.getsize(out) / 1024, 1)}

    @guard
    @single_flight
    def export_xlsx(self, rid) -> dict:
        """月报导出 Excel：与 Word 同一份报告内容，一表一工作表，便于继续算。"""
        rid = _int(rid)
        rep = rp.get_report(rid)
        if not rep:
            return {"ok": False, "error": "报告不存在"}
        ds = store.get_dataset(rep["dataset_id"]) or {}
        rep["source_note"] = (ds.get("note") or ds.get("source") or "")[:60]
        fn = f"{(rep.get('dept') or '检验科')}_{rep.get('month') or ''}_室内质控月度总结.xlsx"
        out = _free_path(EXPORT_DIR, fn)
        rp.export_xlsx(rep, out)
        return {"ok": True, "path": out, "name": os.path.basename(out),
                "size": round(os.path.getsize(out) / 1024, 1)}

    @guard
    def open_path(self, path: str, reveal: bool = False) -> dict:
        """打开文件或所在文件夹。只允许导出目录与数据目录，避免被当作任意命令执行。"""
        target = os.path.abspath(path or "")
        allow = [os.path.abspath(EXPORT_DIR), os.path.abspath(DATA_DIR)]
        if not any(target.startswith(a) for a in allow):
            return {"ok": False, "error": "只允许打开本工具的导出目录"}
        if not os.path.exists(target):
            return {"ok": False, "error": "文件不存在，可能已被移动"}
        if reveal:
            os.startfile(os.path.dirname(target))  # noqa: S606
        else:
            os.startfile(target)  # noqa: S606
        return {"ok": True}

    @guard
    def delete_report(self, rid) -> dict:
        rid = _int(rid)
        with model.conn() as c:
            c.execute("DELETE FROM report_block WHERE report_id=?", (rid,))
            c.execute("DELETE FROM report WHERE id=?", (rid,))
        if _int(store.get_setting("current_rid", "0")) == rid:
            store.set_setting("current_rid", 0)
        return {"ok": True}

    @guard
    def delete_reports(self, ids=None) -> dict:
        """批量删除报告，含报告里的手写正文，不可恢复。"""
        ids = [_int(x) for x in (ids or []) if _int(x) > 0]
        done, skipped = [], []
        for rid in ids:
            r = self.delete_report(rid)
            if isinstance(r, dict) and r.get("ok"):
                done.append(rid)
            else:
                skipped.append({"id": rid,
                                "error": (r or {}).get("error") if isinstance(r, dict) else "删除失败"})
        return {"ok": True, "deleted": len(done), "ids": done, "skipped": skipped}

    # ------------------------------------------------------------ 常用语
    def _phrases_out(self, category: str) -> list[dict]:
        """基础版：比对类分类不返回；其余条目的比对字样换成中性说法，仍带
        功能字样的（用户自定义句子）过滤掉，界面上一条都不漏。"""
        items = store.phrases(category)
        if not edition.is_basic():
            return items
        if category in config.BASIC_HIDDEN_HIST:
            return []
        out = []
        for it in items:
            d = dict(it)
            d["text"] = edition.clean_text(d.get("text") or "")
            if not edition.bad_words(d["text"]):
                out.append(d)
        return out

    @guard
    def phrases(self, category: str = "cause") -> dict:
        return {"ok": True, "items": self._phrases_out(category)}

    @guard
    def phrase_save(self, pid=0, category: str = "cause", text: str = "") -> dict:
        """新增或修改一条常用表述。pid=0 表示新增。"""
        text = edition.clean_text((text or "").strip())
        if not text:
            return {"ok": False, "error": "内容不能为空"}
        if len(text) > 300:
            return {"ok": False, "error": "单条表述请控制在 300 字以内"}
        pid = _int(pid)
        if pid:
            if not store.update_phrase(pid, text, category):
                return {"ok": False, "error": "修改失败：同类表述里已经有相同内容"}
            return {"ok": True, "id": pid, "items": self._phrases_out(category)}
        nid = store.add_phrase(category or "cause", text)
        return {"ok": True, "id": nid, "items": self._phrases_out(category or "cause")}

    @guard
    def phrase_delete(self, pid, category: str = "cause") -> dict:
        store.delete_phrase(_int(pid))
        return {"ok": True, "items": self._phrases_out(category or "cause")}

    @guard
    def add_phrase(self, category: str, text: str) -> dict:
        text = edition.clean_text((text or "").strip())
        if not text:
            return {"ok": False, "error": "内容为空"}
        pid = store.add_phrase(category or "cause", text)
        return {"ok": True, "id": pid}

    @guard
    def use_phrase(self, pid) -> dict:
        store.touch_phrase(_int(pid))
        return {"ok": True}

    # ------------------------------------------------------------ 失控处置记录
    @guard
    def save_actions(self, dsid, rows) -> dict:
        """失控表的处置内容整表保存，供下次生成报告时回填。"""
        n = store.save_actions(_int(dsid), rows or [])
        return {"ok": True, "n": n, "at": self._now_hm()}

    @guard
    @single_flight
    def load_actions(self, dsid) -> dict:
        items = store.load_actions(_int(dsid))
        return {"ok": True, "items": [
            {"d": k[0], "item_code": k[1], "level": k[2], **v} for k, v in items.items()
        ]}

    @guard
    def import_actions(self, dsid, path: str = "") -> dict:
        """从 Excel/CSV 导入处置记录。

        列名按包含匹配，容忍「原因」「原因分析」「纠正措施」「处理措施」这些叫法；
        项目列可以写代码也可以写名称，两边都试一遍。
        """
        dsid = _int(dsid)
        if not path:
            path = self._dialog("actions", FILTER_TABLE)
            if not path:
                return {"ok": False, "cancelled": True, "error": "未选择文件"}
        rows, sheet = self._read_action_rows(path)
        if rows is None:
            return {"ok": False, "error": "这个文件里没有识别到处置记录表。"
                                          "需要包含「项目」以及「原因分析 / 纠正措施 / 验证结果」中的至少一列。"}
        n = store.save_actions(dsid, rows)
        return {"ok": True, "n": n, "file": os.path.basename(path),
                "sheet": sheet, "rows": len(rows)}

    def _read_action_rows(self, path: str, strict: bool = False):
        """从工作簿里找出处置记录所在的表并转成行。

        优先找名字含「处置」「失控」的表；找不到就挑第一个带「原因/纠正/验证」列的表。
        纯 CSV 只有一张表，直接读。
        """
        ext = os.path.splitext(path)[1].lower()
        df, sheet = None, ""
        if ext in (".csv", ".txt"):
            try:
                df = self._load_df(path)
            except Exception:      # noqa: BLE001
                return None, ""
        else:
            import pandas as pd
            try:
                book = pd.read_excel(path, sheet_name=None)
            except Exception:      # noqa: BLE001
                return None, ""
            for name, d0 in book.items():
                if "处置" in name or "失控" in name:
                    df, sheet = d0, name
                    break
            if df is None:
                for name, d0 in book.items():
                    cols = " ".join(str(c) for c in d0.columns)
                    if "原因" in cols or "纠正" in cols or "验证" in cols:
                        df, sheet = d0, name
                        break
        if df is None or getattr(df, "empty", True):
            return None, ""
        cols = [str(c) for c in df.columns]

        def pick(names):
            for want in names:
                for c in cols:
                    if want in c:
                        return c
            return ""

        c_d = pick(["日期", "检测日期", "date"])
        c_item = pick(["项目代码", "项目名称", "项目", "item"])
        c_lv = pick(["水平", "level"])
        c_cause = pick(["原因分析", "原因", "cause"])
        c_act = pick(["纠正措施", "处理措施", "措施", "action"])
        c_ver = pick(["验证结果", "验证", "verify"])
        if not c_item or not (c_cause or c_act or c_ver):
            return None, ""
        # 自动顺带导入时判严一点：主数据表里偶尔也有「备注原因」这类列，
        # 不能因为撞上一个「原因」就把质控数据当处置记录吞了。
        if strict and not (c_act or c_ver):
            return None, ""
        cat = {x["name"]: x["code"] for x in store.item_catalog()}
        code_set = {x["code"] for x in store.item_catalog()}

        out = []
        for _, r in df.iterrows():
            raw_item = str(r.get(c_item) or "").strip()
            if not raw_item:
                continue
            code = raw_item if raw_item in code_set else (cat.get(raw_item) or raw_item)
            d = str(r.get(c_d) or "").strip() if c_d else ""
            d = d[:10].replace("/", "-")
            out.append({
                "d": d, "item_code": code, "item_name": raw_item,
                "level": str(r.get(c_lv) or "").strip() if c_lv else "",
                "cause": str(r.get(c_cause) or "").strip() if c_cause else "",
                "action": str(r.get(c_act) or "").strip() if c_act else "",
                "verify": str(r.get(c_ver) or "").strip() if c_ver else "",
            })
        return out, sheet or "第一张表"

    # ------------------------------------------------------------ 质控规则
    SCOPE_LABEL = {
        "point": "单点判定",
        "same_level": "仅同水平",
        "run": "仅批内跨水平",
        "any": "同水平+跨水平",
        "range": "同批极差",
    }

    @guard
    def get_ruleset(self) -> dict:
        rs = rl.load()
        return {
            "ok": True,
            "ruleset": rs,
            "registry": [{
                "code": s["code"], "title": s["title"], "err": s["err"], "type": s["type"],
                "scope": s["scope"], "severity": s["severity"], "param": s["param"],
                "desc": s["desc"],
            } for s in rl.SPEC],
            "presets": rl.PRESETS,
            "scopes": [{"v": k, "label": v} for k, v in self.SCOPE_LABEL.items()],
            "note": rl.summary_text(rs),
        }

    @guard
    def save_ruleset(self, cfg: dict) -> dict:
        cfg = dict(cfg or {})
        if cfg.get("from_codes"):
            rs = rl.ruleset_for_codes(list(cfg["from_codes"]), cfg.get("name") or "Sigma 推荐组合")
        elif cfg.get("from_preset"):
            rs = rl.apply_preset(cfg["from_preset"], cfg.get("name"))
        else:
            rs = cfg
        rs = rl.save(rs)
        return {"ok": True, "ruleset": rs, "note": rl.summary_text(rs)}

    @guard
    @single_flight
    def sigma_scan(self, dsid=None, month: str = "") -> dict:
        """按 TEa / CV / bias 计算每个项目的 σ 值并给出规则建议。"""
        dsid = _int(dsid) or _int(store.get_setting("current_dsid", "0"))
        if not dsid:
            dss = store.list_datasets()
            dsid = dss[0]["id"] if dss else 0
        ds = store.get_dataset(dsid)
        if not ds:
            return {"ok": False, "error": "还没有可用的数据集，请先导入质控数据"}
        rows = store.load_rows(dsid, month or "")
        if not rows:
            return {"ok": False, "error": "该月份没有质控数据"}
        analysis = qc.build_analysis(rows, store.targets_for(dsid))
        out = []
        for it in analysis["items"]:
            tea = qc.tea_of(it["item_code"], it["item_name"])
            cv = it["calc_cv"]
            bias = abs(it["bias_pct"]) if it["bias_pct"] is not None else 0.0
            sigma = None
            if cv and cv > 0 and it["n"] >= 10:
                sigma = round((tea - bias) / cv, 2)
            rec = rl.recommend_by_sigma(sigma)
            out.append({
                "item_code": it["item_code"], "item_name": it["item_name"],
                "instrument": it["instrument"], "level": it["level"],
                "n": it["n"], "cv": cv, "bias": bias if it["bias_pct"] is not None else None,
                "tea": tea, "sigma": sigma,
                "target_src": it["target_src"],
                "level_txt": rec["level"], "codes": rec["codes"], "qc_n": rec["n"],
                "note": rec["note"], "preset": rec["preset"],
            })
        out.sort(key=lambda x: (x["sigma"] is None, x["sigma"] if x["sigma"] is not None else 9))
        bands = {"lt4": 0, "b4": 0, "b5": 0, "b6": 0, "na": 0}
        for x in out:
            s = x["sigma"]
            if s is None:
                bands["na"] += 1
            elif s < 4:
                bands["lt4"] += 1
            elif s < 5:
                bands["b4"] += 1
            elif s < 6:
                bands["b5"] += 1
            else:
                bands["b6"] += 1
        return {"ok": True, "items": out, "bands": bands,
                "rule_name": analysis["overview"].get("rule_name"),
                "month": month}

    @guard
    @single_flight
    def recalc_report(self, rid) -> dict:
        """按当前规则集重算历史报告；用户改过的栏目保留正文。"""
        rid = _int(rid)
        rep = rp.get_report(rid)
        if not rep:
            return {"ok": False, "error": "报告不存在"}
        dsid = _int(rep.get("dataset_id"))
        ds = store.get_dataset(dsid) or {}
        try:
            meta = json.loads(rep.get("meta_json") or "{}")
        except Exception:
            meta = {}
        meta.update({
            "title": rep.get("title"), "month": rep.get("month"),
            "lab_name": rep.get("lab_name"), "dept": rep.get("dept"),
            "campus": rep.get("campus"), "author": rep.get("author"),
            "reviewer": rep.get("reviewer"), "report_date": rep.get("report_date"),
            "source": ds.get("source") or "",
            "period": f"{ds.get('period_start') or ''} ~ {ds.get('period_end') or ''}",
        })
        rows = store.load_rows(dsid, rep.get("month") or "")
        groups = [g for g in (meta.get("groups") or []) if g]
        items = [i for i in (meta.get("items") or []) if i]
        if groups:
            rows = [r for r in rows if (r["group_name"] or "未分组") in groups]
        if items:
            rows = [r for r in rows if r["item_code"] in items]
        if not rows:
            return {"ok": False, "error": "该月份已没有对应的质控数据，无法重算"}
        # 数据、规则、栏目开关全都和上次一样时，重算结果必然一模一样。
        # 用户手快连点、或者只是想看看当前判定，都不该再白等这几秒。
        tg = store.targets_for(dsid)
        sig = (rep.get("month") or "",
               _rows_digest(rows),
               _json_digest(tg),
               _json_digest(rl.load()),
               _json_digest(meta),
               _json_digest(config.load()["report"].get("sections")),
               _json_digest(store.actions_by_item(dsid)))
        hit = self._recalc.get(rid)
        if hit and hit[0] == sig:
            return dict(hit[1], reuse=True)
        analysis = qc.build_analysis(rows, tg)
        res = rp.recalc_blocks(rid, dsid, analysis, meta)
        ov = analysis["overview"]
        out = {"ok": True, **res,
               "rule_name": ov.get("rule_name"),
               "points": ov["total_points"],
               "rejects": ov["n_reject_events"],
               "rate": ov.get("in_control_rate")}
        self._recalc[rid] = (sig, out)
        if len(self._recalc) > 40:      # 一个库里的报告不会太多，超出就整体清一次
            self._recalc.clear()
        return out

    # ------------------------------------------------------------ 设置
    @guard
    def get_settings(self) -> dict:
        cfg = config.load()
        return {
            "ok": True,
            "config": cfg,
            "logo_src": _img_src(config.logo_path()),
            "sections": config.section_list(),
            "hist_sections": config.hist_section_list(),
            "features": edition.features(),
            "cv_basis": cfg.get("cv_basis") or "wst",
            "cv_options": config.cv_basis_list(),
            "cv_note": aqs.basis_note(),
            "data_dir": DATA_DIR,
            "export_dir": EXPORT_DIR,
        }

    @guard
    def save_settings(self, cfg: dict) -> dict:
        merged = config.save(cfg or {})
        return {"ok": True, "config": merged,
                "logo_src": _img_src(config.logo_path())}

    @guard
    def clear_logo(self) -> dict:
        config.clear_logo()
        return {"ok": True}

    @guard
    def reveal_folder(self, which: str = "export") -> dict:
        d = EXPORT_DIR if which == "export" else DATA_DIR
        os.makedirs(d, exist_ok=True)
        os.startfile(d)  # noqa: S606
        return {"ok": True, "path": d}

    @guard
    def about(self) -> dict:
        import platform
        import sys
        return {
            "ok": True,
            "version": config.load()["version"],
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "data_dir": DATA_DIR,
            "export_dir": EXPORT_DIR,
        }

    # ------------------------------------------------------------ 授权与激活
    @guard
    def license_info(self) -> dict:
        st = lic.status(refresh=True)
        st.update(ok=True, imports_left=lic.imports_left(),
                  watermark=lic.watermark(), trial_total=lic.TRIAL_DAYS,
                  import_limit=lic.TRIAL_IMPORTS,
                  version=config.load()["version"])
        return st

    @guard
    def activate_license(self, code: str) -> dict:
        """粘贴激活码激活。成功后要把配置缓存刷掉，院名才会立刻变成授权里的。"""
        r = lic.activate(code or "")
        if r.get("ok"):
            config.load(force=True)
            self._expand()
        return r

    @guard
    def deactivate_license(self) -> dict:
        """注销本机授权：摘掉授权码，回到未激活/试用状态。

        数据一行不动。试用进度也不重置 —— 否则注销一次就能续 30 天。
        """
        r = lic.deactivate()
        config.load(force=True)     # 院名会跟着变更，配置缓存必须刷
        return r

    def _expand(self) -> None:
        """激活后把窗口撑回主界面尺寸，否则还停在那个小激活框里。"""
        w = getattr(self, "_window", None)
        size = getattr(self, "_main_size", None)
        if not w or not size:
            return
        try:
            w.resize(int(size[0]), int(size[1]))
        except Exception:
            pass

    @guard
    def machine_code(self) -> dict:
        """给需要锁机的客户：让他在激活页把这串报给你。"""
        return {"ok": True, "code": lic.machine_code()}
