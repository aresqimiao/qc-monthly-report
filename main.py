"""检验科室内质控月报工具 —— 桌面程序入口。

一个窗口，里面就是整个程序：没有本地服务、没有端口、没有浏览器。
界面（ui/*.html）通过 pywebview 的 js_api 直接调用 api.py 里的 Python 方法。
"""
from __future__ import annotations

import ctypes
import os
import sys
import traceback

APP_TITLE = "检验科室内质控月报"
MUTEX_NAME = "Local\\QCReportTool_V022"

_mutex = None          # 必须持有引用，否则被回收后互斥量就失效了
_LOG = None

# 以 --windowed 打包后没有控制台，stdout/stderr 为 None，
# 任何 print 都会抛异常。这里先兜住，避免界面库内部日志把程序带崩。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")


def _ver() -> str:
    """版本号只在 core/config.py 里维护一处，别的地方都从这里取。"""
    try:
        from core import config
        return config.load().get("version") or config.DEFAULT.get("version", "?")
    except Exception:
        return "?"


def log(msg: str) -> None:
    """没有控制台时，把关键信息落到 data/error.log，便于排障。"""
    global _LOG
    try:
        from core.paths import DATA_DIR
        if not os.path.isdir(DATA_DIR):
            os.makedirs(DATA_DIR, exist_ok=True)
        if _LOG is None:
            _LOG = open(os.path.join(DATA_DIR, "error.log"), "a", encoding="utf-8")
        import datetime as d
        _LOG.write(f"[{d.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
        _LOG.flush()
    except Exception:
        pass


def msgbox(text: str, title: str = APP_TITLE, style: int = 0x40) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, style)
    except Exception:
        print(text)


def single_instance() -> bool:
    """已有实例在运行时返回 False，避免两个窗口同时写同一个数据库。"""
    global _mutex
    try:
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
        return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


# ---------------------------------------------------------------- WebView2 运行时
# pywebview 的 WinForms 后端只有在「.NET Framework >= 4.6.2」且「EdgeUpdate
# 注册表存在版本 >= 86 的运行时」时才使用 Chromium；否则会静默退回
# MSHTML(IE11)。界面用了 CSS 变量、flex 和现代 JS，IE 下会错版甚至白屏，
# 所以启动前的判定必须与 pywebview 对齐，不能简单删掉这道拦截。
_WV2_GUIDS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",  # 正式运行时
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",  # Beta
    "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",  # Dev
    "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",  # Canary
)
_WV2_MIN = (86, 0, 622, 0)


def _ver_tuple(s: str) -> tuple[int, int, int, int]:
    """把 pv 版本号转成可比较的四段元组，非数字按 0 处理。"""
    try:
        parts = [int(x) for x in str(s).split(".")[:4]]
    except (ValueError, AttributeError):
        return (0, 0, 0, 0)
    return tuple(parts + [0] * (4 - len(parts)))  # type: ignore[return-value]


def _dotnet_462() -> bool:
    """pywebview 的 WinForms / WebView2 互操作要求 .NET Framework 4.6.2。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as k:
            release, _ = winreg.QueryValueEx(k, "Release")
        return int(release) >= 394802
    except (OSError, ValueError, TypeError):
        return False


def _registered_pv() -> str:
    """四通道 × HKLM 两个注册表视图 / HKCU 中版本最高的 WebView2 pv 值。"""
    import winreg
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients"),
    )
    best = ""
    for root, prefix in roots:
        for guid in _WV2_GUIDS:
            try:
                with winreg.OpenKey(root, prefix + "\\" + guid) as k:
                    pv, _ = winreg.QueryValueEx(k, "pv")
            except OSError:
                continue
            if (isinstance(pv, str) and pv and pv != "0.0.0.0"
                    and _ver_tuple(pv) > _ver_tuple(best)):
                best = pv
    return best


def _local_runtime_dir() -> str:
    """可直接作为 BrowserExecutableFolder 的运行时目录。

    覆盖两类：随程序附带的固定版本（<exe目录>/WebView2Runtime），以及
    每用户安装、Program Files 下的 Evergreen 版本目录（<版本号>/ 子目录）。
    只有同时把该路径写进 WEBVIEW2_RUNTIME_PATH 才允许放行，否则 pywebview
    仍会因为注册表未命中而退回 IE11。
    """
    from core.paths import APP_DIR
    la = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(APP_DIR, "WebView2Runtime"),
        os.path.join(APP_DIR, "runtime", "WebView2"),
        os.path.join(la, "Microsoft", "EdgeWebView", "Application") if la else "",
        r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
        r"C:\Program Files\Microsoft\EdgeWebView\Application",
    ]
    for base in candidates:
        if not base or not os.path.isdir(base):
            continue
        if os.path.isfile(os.path.join(base, "msedgewebview2.exe")):
            return base
        try:
            subs = [d for d in os.listdir(base)
                    if os.path.isfile(os.path.join(base, d, "msedgewebview2.exe"))]
        except OSError:
            continue
        if subs:
            subs.sort(key=_ver_tuple, reverse=True)
            return os.path.join(base, subs[0])
    return ""


def webview2_status() -> tuple[bool, str, str]:
    """返回 (是否可用, 需注入的运行时目录, 诊断说明)。

    判定口径与 pywebview 的 winforms._is_chromium() 对齐：注册表 + .NET；
    另加一条「本地运行时目录 + 显式注入 WEBVIEW2_RUNTIME_PATH」的兜底。
    """
    dotnet = _dotnet_462()
    pv = _registered_pv()
    if dotnet and pv and _ver_tuple(pv) >= _WV2_MIN:
        return True, "", "已注册 WebView2 " + pv
    path = _local_runtime_dir()
    if dotnet and path:
        return True, path, "本地运行时目录 " + path
    if not dotnet:
        return False, "", ".NET Framework 低于 4.6.2"
    if pv:
        return False, "", "WebView2 版本过低：" + pv
    return False, "", "未安装 WebView2 运行时"


def has_webview2() -> bool:
    """兼容旧调用：只返回是否可用。"""
    return webview2_status()[0]


def screen_size() -> tuple[int, int]:
    try:
        u = ctypes.windll.user32
        return u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    except Exception:
        return 1440, 900


def main() -> None:
    from core.paths import UI_DIR, ensure_dirs, EXPORT_DIR, DATA_DIR
    ensure_dirs()

    ok, runtime_path, detail = webview2_status()
    if not ok:
        log(f"WebView2 不可用：{detail}")
        msgbox(
            "未检测到可用的 Microsoft Edge WebView2 运行时，程序界面无法显示。\n\n"
            "请在程序所在文件夹运行 MicrosoftEdgeWebView2RuntimeInstallerX64.exe，\n"
            "右键选择「以管理员身份运行」，安装完成后重新打开本程序。\n"
            "该安装包为离线完整版，不需要联网；操作步骤见同目录下的\n"
            "「② 缺少WebView2时请看我.txt」。\n\n"
            f"本机检测结果：{detail}",
            APP_TITLE, 0x10)
        return

    import webview
    if runtime_path:
        # 注册表未登记时，显式把本地运行时交给 pywebview，避免它退回 IE11。
        webview.settings["WEBVIEW2_RUNTIME_PATH"] = runtime_path
        log(f"使用本地 WebView2 运行时：{runtime_path}")
    from api import Api
    from core import license as lic
    from core import edition as ed

    # 授权状态决定第一屏：过期/码不对就停在激活窗口，试用与已激活直接进主界面。
    # 普通版是开源线、不校验授权，永远直接进主界面；只有高级版会被激活窗口拦住。
    # 放在建窗口之前，界面文件都不用加载。
    st = lic.status()
    locked = (not ed.is_basic()) and st["mode"] in ("expired", "invalid")
    page = "activate.html" if locked else "index.html"
    index = os.path.join(UI_DIR, page)
    if not os.path.exists(index):
        msgbox("界面文件缺失，无法启动。请重新解压完整的程序包。\n\n缺少：" + index, APP_TITLE, 0x10)
        return

    sw, sh = screen_size()
    main_w = max(1000, min(1400, int(sw * 0.82)))
    main_h = max(660, min(920, int(sh * 0.86)))
    if locked:
        w, h, min_w, min_h = 660, 780, 600, 640
    else:
        w, h, min_w, min_h = main_w, main_h, 960, 620
    log(f"授权状态 {st['mode']}（{st.get('reason') or st.get('hospital')}），首屏 {page}")

    api = Api()
    api._main_size = (main_w, main_h)
    win = webview.create_window(
        APP_TITLE,
        index,
        js_api=api,
        width=w, height=h,
        min_size=(min_w, min_h),
        text_select=True,
        confirm_close=False,
    )
    api._window = win

    # 原生菜单（有就用，没有也不影响主流程）
    menu = None
    try:
        from webview.menu import Menu, MenuAction, MenuSeparator

        def open_export():
            os.startfile(EXPORT_DIR)  # noqa: S606

        def open_data():
            os.startfile(DATA_DIR)  # noqa: S606

        def show_about():
            from core import config
            msgbox(
                f"{APP_TITLE}\n版本 V{config.load()['version']}\n\n"
                f"数据目录：{DATA_DIR}\n导出目录：{EXPORT_DIR}\n\n"
                "本程序完全离线运行，质控数据与生成的文件都保存在本机。",
                "关于", 0x40)

        menu = [
            Menu("文件", [
                MenuAction("打开导出文件夹", open_export),
                MenuAction("打开数据文件夹", open_data),
                MenuSeparator(),
                MenuAction("退出", lambda: win.destroy()),
            ]),
            Menu("帮助", [
                MenuAction("关于", show_about),
            ]),
        ]
    except Exception as e:  # pragma: no cover
        log(f"菜单创建失败（不影响使用）：{e}")

    log(f"启动 V{_ver()}，窗口 {w}x{h}，界面目录 {UI_DIR}")
    webview.start(debug=False, menu=menu) if menu else webview.start(debug=False)
    log("正常退出")


def run_selftest() -> int:
    """无界面自检：验证打包后依赖是否齐全（Excel 解析、作图、Word 导出）。

    用 exe --selftest 触发，结果写入 data/selftest.txt，跑完自动清理测试数据。
    """
    from core.paths import DATA_DIR, EXPORT_DIR, ensure_dirs
    ensure_dirs()
    out = os.path.join(DATA_DIR, "selftest.txt")
    lines: list[str] = []
    ctx: dict = {}

    def step(name, fn):
        try:
            r = fn()
            good = isinstance(r, dict) and r.get("ok")
            extra = ""
            if isinstance(r, dict):
                extra = r.get("error") or ""
                for k in ("rows", "rid", "points", "size", "name"):
                    if r.get(k) not in (None, ""):
                        extra += f" {k}={r[k]}"
            lines.append(f"[{'OK ' if good else 'FAIL'}] {name}{(' ' + extra) if extra else ''}")
            return r if isinstance(r, dict) else {}
        except Exception as e:
            lines.append(f"[EXC ] {name}: {type(e).__name__}: {e}")
            return {}

    from api import Api
    a = Api()

    step("bootstrap", a.bootstrap)

    def check_license():
        """普通版（开源线）只验状态可读且免授权；高级版还要验签拒绝伪造码。"""
        from core import license as lc
        from core import edition as ed
        s = lc.status(refresh=True)
        if ed.is_basic():
            return {"ok": s.get("mode") == "open",
                    "error": "" if s.get("mode") == "open" else "开源版状态异常",
                    "name": f"mode={s.get('mode')}"}
        forged = lc.parse_code("QC1.QUJDREVGRw.RlJFRg")
        return {"ok": s.get("mode") in ("activated", "trial", "expired", "invalid")
                        and forged is None,
                "error": "" if forged is None else "伪造码通过了验签",
                "name": f"mode={s.get('mode')}"}

    step("授权与验签", check_license)

    def check_excel():
        import pandas as pd
        tmp = os.path.join(DATA_DIR, "_selftest.xlsx")
        pd.DataFrame({"日期": ["2026-09-01", "2026-09-02"],
                      "项目": ["ALT", "ALT"], "结果": [40.1, 39.8]}).to_excel(tmp, index=False)
        from core import importer
        with open(tmp, "rb") as f:
            df = importer.read_table(f.read(), "_selftest.xlsx")
        os.remove(tmp)
        assert df is not None and len(df) == 2, "读取行数不符"
        return {"ok": True, "rows": int(len(df))}

    step("Excel 读写", check_excel)

    # 演示数据导入会顺带登记质控批号（批号簿是全局的，不随数据集删除），
    # 先记住现有最大 id，收尾时把本次新建的批号一并清掉
    try:
        from core import model as _m0
        with _m0.conn() as _c0:
            LOT_MAX = _c0.execute("SELECT COALESCE(MAX(id),0) FROM qc_lot").fetchone()[0]
    except Exception:
        LOT_MAX = 0

    d = step("导入演示数据", lambda: a.import_demo("2026-09", "打包自检数据集"))
    dsid = d.get("dsid")
    step("读取数据集", lambda: a.dataset(dsid))
    step("生成报告表单", lambda: a.report_form(dsid))
    cr = step("装配报告", lambda: a.create_report(dsid, {
        "month": "2026-09", "title": "打包自检报告", "dept": "检验科",
        "lab_name": "自检", "report_date": "2026-11-02"}))
    rid = cr.get("rid")

    def check_charts():
        rep = a.get_report(rid)
        blocks = (rep.get("rep") or {}).get("blocks") or []
        charts = [b for b in blocks if b["type"] == "chart"]
        src = (charts[0]["data"] or {}).get("src") if charts else ""
        assert charts, "没有生成图表"
        assert src.startswith("data:image/png;base64,"), "图表未能转 base64"
        return {"ok": True, "size": f"{len(charts)}图/{len(src)//1024}KB"}

    step("质控图渲染", check_charts)

    def check_actions():
        """处置记录与常用表述：新表 qc_action 与 phrase 的读写，打包后最容易漏。"""
        r1 = a.save_actions(dsid, [{
            "d": "2026-09-08", "item_code": "K_S", "item_name": "钾", "level": "低",
            "cause": "自检-原因", "action": "自检-措施", "verify": "自检-验证"}])
        r2 = a.load_actions(dsid)
        p = a.phrase_save(0, "verify", "自检临时表述")
        if p.get("id"):
            a.phrase_delete(p["id"], "verify")
        assert r1.get("ok") and r2.get("ok") and p.get("ok"), "处置记录或表述读写失败"
        assert len(r2.get("items") or []) >= 1, "处置记录没有落库"
        return {"ok": True, "rows": r1.get("n")}

    step("处置记录与表述", check_actions)

    def check_rules():
        """规则集读写 + 批内跨水平判定：配置化判定最容易在打包后丢东西。"""
        from core import rules as rl
        old = rl.load()
        try:
            saved = rl.save(rl.apply_preset("strict"))
            back = rl.load()
            assert back["name"] == saved["name"], "规则集没有落库"
            assert "4-1s" in rl.enabled_codes(back["rules"]), "严格组合未生效"
            pts = [
                dict(level="低", lot="A", d="2026-09-01", ts="2026-09-01 08:00", value=1.0, z=2.6),
                dict(level="高", lot="B", d="2026-09-01", ts="2026-09-01 08:05", value=3.0, z=2.9),
            ]
            hits = [v["code"] for v in rl.evaluate(pts, back["rules"])]
            assert "2-2s" in hits, "批内跨水平 2-2s 未触发"
            return {"ok": True, "rows": len(back["rules"])}
        finally:
            rl.save(old)

    step("质控规则引擎", check_rules)
    step("按规则重算报告", lambda: a.recalc_report(rid))

    ex = step("导出 Word", lambda: a.export_docx(rid))

    def check_month_xlsx():
        """V0.39：月报 Excel 走 openpyxl + PIL 贴图，必须在 exe 里真的跑通。"""
        r = a.export_xlsx(rid)
        if not r.get("ok"):
            return r
        import openpyxl
        wb = openpyxl.load_workbook(r["path"])
        n = len(wb.sheetnames)
        wb.close()
        assert n > 1, "月报 Excel 没拆出工作表"
        return {"ok": True, "path": r["path"], "size": r["size"], "name": f"{n}张表"}

    mx = step("导出 Excel 月报", check_month_xlsx)

    # 批号登记：用不存在的项目代码，避免改到真实数据的靶值
    lt = step("批号登记", lambda: a.save_lot({
        "kind": "qc", "lot": "SELFTEST-LOT", "instrument": "SELFTEST", "item_code": "ZZZ",
        "item_name": "自检项目", "level": "低", "mean": 10.0, "sd": 0.2}))

    step("项目字典", a.catalog)
    tpl = step("导出 Excel 模板", a.export_template)

    def check_template():
        from core import importer
        p = tpl.get("path") or ""
        assert p and os.path.exists(p), "模板文件未生成"
        with open(p, "rb") as f:
            df = importer.read_table(f.read(), os.path.basename(p))
        cols = importer.detect_columns(df)
        assert len(cols) == 12, f"模板只识别出 {len(cols)}/12 个字段"
        rows_out, _m, _w = importer.to_long(df, {})
        assert rows_out, "模板示例行解析不出数据"
        return {"ok": True, "name": os.path.basename(p)}

    step("模板可回读", check_template)

    hi = step("历史索引", a.history_index)
    hs = [m["month"] for m in (hi.get("months") or [])][:3]

    def check_plan_order():
        """图任务必须按项目分块，且块内 低→中→高：原来跨项目按失控数混排，
        同一项目的两个水平会被甩到几十张图之外。"""
        codes = [i["item_code"] for i in (hi.get("items") or [])][:8]
        r = a.history_analyze(hs, codes, "", "", False)
        plan = r.get("chart_plan") or []
        assert plan, "没有图任务"
        blocks = []
        for t in plan:
            if not blocks or blocks[-1] != t["item_code"]:
                assert t["item_code"] not in blocks, f"{t['item_code']} 的图被打散"
                blocks.append(t["item_code"])
        rank = {"低": 1, "中": 2, "高": 3}
        for code in blocks:
            lv = [rank.get(t["level"], 9) for t in plan if t["item_code"] == code]
            assert lv == sorted(lv), f"{code} 水平顺序不是低→中→高：{lv}"
        return {"ok": True, "items": len(blocks), "charts": len(plan)}

    hw = hx = None
    if hs:
        step("历史汇总", lambda: a.history_analyze(hs, ["CREA"], "", "", False))
        step("图任务分组", check_plan_order)
        hw = step("回顾导出 Word", lambda: a.history_export("docx", hs, ["CREA"]))
        hx = step("回顾导出 Excel", lambda: a.history_export("xlsx", hs, ["CREA"]))

        def check_lot():
            """高级版：历史栏目下发 + 批间差条形图（matplotlib 依赖是否随 exe 带走）。
            基础版：确认比对链路彻底关闭，且三份导出文件正文里一个字样都不剩。"""
            from core import edition as _ed
            r = a.history_analyze(hs, with_charts=False)
            secs = r.get("sections") or {}
            assert len(secs) == 8, f"历史栏目只有 {len(secs)} 项"
            if _ed.is_basic():
                assert secs.get("h_cmp") is False and secs.get("h_lot") is False, "比对栏目没强制关"
                assert not (r.get("inst_cmp") or {}).get("rows"), "基础版仍算了仪器比对"
                assert not (r.get("lot_diff") or {}).get("rows"), "基础版仍算了批间差"
                assert not r.get("has_cmp_chart") and not r.get("has_lot_chart"), "基础版仍出比对图"

                from docx import Document as _Doc
                from openpyxl import load_workbook as _loadwb
                texts = []
                for res in (ex, mx, hw, hx):
                    p = (res or {}).get("path") or ""
                    if not p or not os.path.exists(p):
                        continue
                    if p.lower().endswith(".docx"):
                        d = _Doc(p)
                        texts += [x.text for x in d.paragraphs]
                        for t in d.tables:
                            texts += [c.text for row in t.rows for c in row.cells]
                    elif p.lower().endswith(".xlsx"):
                        w = _loadwb(p, read_only=True)
                        for s in w.worksheets:
                            texts.append(s.title)
                            for row in s.iter_rows(values_only=True):
                                texts += [str(v) for v in row if isinstance(v, str)]
                        w.close()
                hits = sorted({w for t in texts for w in _ed.bad_words(t)})
                assert not hits, f"基础版导出仍有比对字样：{hits}"
                bs = a.bootstrap()
                assert len(bs.get("sections") or []) == 13, "月报栏目没裁掉批间差分析"
                assert len(bs.get("hist_sections") or []) == 6, "历史栏目没裁掉两张比对卡片"
                assert (bs.get("features") or {}).get("edition") == "basic", "档位没下发"
                return {"ok": True, "name": "比对链路已关闭·导出零字样"}
            diff = r.get("lot_diff") or {}
            rows = diff.get("rows") or []
            if rows:
                c = a.history_chart("lot", hs)
                assert c.get("ok") and c.get("src"), "批间差图没生成"
                return {"ok": True, "name": f"{len(rows)}组·{round(len(c['src']) / 1024)}KB"}
            # 演示数据没换批时，造一组最小数据把 lot_chart 的出图链路也跑一遍，
            # 免得 matplotlib / 中文字体相关依赖漏打包却查不出来
            from core import history as _h
            fake = {"rows": [{"item_name": "丙氨酸氨基转移酶", "level": "低",
                              "instrument": "AU5831-1", "allow_pct": 5.0,
                              "segs": [{"lot": "R260901", "diff_pct": 0.0},
                                       {"lot": "R261001", "diff_pct": 2.1},
                                       {"lot": "R261101", "diff_pct": 6.2}]}]}
            p = _h.lot_chart(fake, os.path.join(DATA_DIR, "_selftest_lot.png"))
            assert p and os.path.exists(p), "批间差图没生成"
            os.remove(p)
            return {"ok": True, "name": "构造换批数据出图"}

        from core import edition as _ed
        step("档位与栏目校验" if _ed.is_basic() else "批间差总结与栏目", check_lot)

    # V0.40：默认 CV 依据三档。重点验 config → aqs 的注入链路在打包 exe 里也生效，
    # 不能只在源码环境跑得通（漏打包会静默回落到旧口径）。
    def check_cv_basis():
        from core import aqs as _aqs
        _orig = (a.get_settings().get("config") or {}).get("cv_basis") or "wst"
        try:
            # 各院可能把默认档保存成了 eqa / custom，自检先显式回到 wst 做基线，
            # 跑完在 finally 里恢复用户原来的设置，不覆盖现场配置。
            a.save_settings({"cv_basis": "wst"})
            pv = a.cv_preview()
            assert pv.get("ok") and len(pv.get("rows") or []) == 5, "三档预览没出来"
            assert a.aqs_spec("钾", "", 100).get("cv") == 2.5, "基线档不是 WS/T 2.5%"
            a.save_settings({"cv_basis": "eqa"})
            assert _aqs.basis() == "eqa", "设置没灌进 aqs"
            assert a.aqs_spec("钾", "", 100).get("cv") == 2.0, "EQA 档没生效"
            assert "EQA" in (a.dataset(dsid).get("cv_note") or ""), "数据页口径没同步"
            a.save_settings({"cv_basis": "custom"})
            s = a.aqs_spec("钾", "", 100)
            assert s.get("kind") == "custom" and s.get("cv") == 6.67, "自建档没生效"
            assert _aqs.allow_bias("钾")["pct"] == 2.0, "比对标准被误改"
            return {"ok": True, "name": "wst/eqa/custom 三档"}
        finally:
            a.save_settings({"cv_basis": _orig})

    step("默认 CV 依据三档", check_cv_basis)

    # 清理自检产物
    try:
        if rid:
            a.delete_report(rid)
        if dsid:
            a.delete_dataset(dsid)
        if lt.get("id"):
            a.delete_lot(lt["id"])
        # save_lot 不一定回 id（老版本只回 ok），按自检专用标记再扫一遍，
        # 否则每跑一次自检就在批号簿里多一条 SELFTEST
        from core import model as _m
        with _m.conn() as _c:
            _c.execute("DELETE FROM qc_lot_item WHERE lot_id IN "
                       "(SELECT id FROM qc_lot WHERE instrument='SELFTEST' OR lot='SELFTEST-LOT')")
            _c.execute("DELETE FROM qc_lot WHERE instrument='SELFTEST' OR lot='SELFTEST-LOT'")
            _c.execute("DELETE FROM lot_info WHERE lot='SELFTEST-LOT'")
            # 本次自检新登记的批号（演示数据带的）也一并清掉，批号簿里不留垃圾
            if LOT_MAX:
                _c.execute("DELETE FROM qc_lot_item WHERE lot_id IN "
                           "(SELECT id FROM qc_lot WHERE id>?)", (LOT_MAX,))
                _c.execute("DELETE FROM qc_lot WHERE id>?", (LOT_MAX,))
        if ex.get("path") and os.path.exists(ex["path"]):
            os.remove(ex["path"])
        for _r in (hw, hx, mx):
            _p = (_r or {}).get("path") or ""
            if _p and os.path.exists(_p):
                os.remove(_p)
        for f in os.listdir(EXPORT_DIR):
            if "自检" in f:
                os.remove(os.path.join(EXPORT_DIR, f))
    except Exception as e:
        lines.append(f"[WARN] 清理自检数据失败：{e}")

    bad = sum(1 for x in lines if x.startswith("[FAIL") or x.startswith("[EXC"))
    lines.append("")
    lines.append(f"结论：{'全部通过' if bad == 0 else f'{bad} 项失败'}")
    text = "\n".join(lines)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(run_selftest())
    if not single_instance():
        msgbox("程序已经在运行了。\n请在任务栏里找到它的窗口。", APP_TITLE, 0x40)
        sys.exit(0)
    try:
        main()
    except Exception:
        detail = traceback.format_exc()
        log("启动失败：\n" + detail)
        msgbox("启动失败，详细信息已写入 data\\error.log：\n\n" + detail[-900:], APP_TITLE, 0x10)
        sys.exit(1)
