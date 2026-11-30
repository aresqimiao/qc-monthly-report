"""接口层全链路自检（不打开窗口，直接调 Api 方法）。

自检会临时造一个演示数据集，跑完自动删掉，不污染真实库。
"""

from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from api import Api
from core import edition as _ed

# 同一份测试脚本两个档位都要跑：基础版只把「依赖比对数据」的断言换成
# 「确实没有比对数据」，其余全链路断言一字不改。
BASIC = _ed.is_basic()

ok = True
created = []


def step(name, fn):
    global ok
    try:
        r = fn()
        flag = "OK " if isinstance(r, dict) and r.get("ok") else "FAIL"
        if flag == "FAIL":
            ok = False
        extra = ""
        if isinstance(r, dict):
            extra = r.get("error") or ""
            for k in ("rows", "dsid", "rid", "points", "name", "size"):
                if k in r and k != "name":
                    extra += f" {k}={r[k]}"
        print(f"[{flag}] {name} {extra}".rstrip())
        return r
    except Exception as e:
        ok = False
        print(f"[EXC ] {name}: {type(e).__name__}: {e}")
        return {}


a = Api()

print("=" * 62)
print("档位:", _ed.EDITION, "| features:", _ed.features())
b = step("bootstrap", lambda: a.bootstrap())
print("        版本:", b.get("version"), "| 栏目:", len(b.get("sections") or []))

w = step("workbench", lambda: a.workbench())
print("        已有数据集:", len(w.get("datasets") or []), "报告:", len(w.get("reports") or []))

d = step("import_demo", lambda: a.import_demo("2026-09", "自检临时数据集"))
dsid = d.get("dsid")
if dsid:
    created.append(dsid)

ds = step("dataset", lambda: a.dataset(dsid))
tg = ds.get("targets") or []
lots = ds.get("lots") or {}
print("        靶值行:", len(tg), "| 月份:", ds.get("months"),
      "| 质控批号:", len(lots.get("qc") or []), "| 试剂批号:", len(lots.get("reagent") or []))
print("        导入记录:", len(ds.get("imports") or []))

# ---- V0.37：多仪器维度（仪器/专业组清单、靶值口径、整组回写）
_insts = ds.get("ds_instruments") or []
_groups = ds.get("ds_groups") or []
print("        数据集仪器:", [(x["name"], x["n"], x["group"]) for x in _insts])
print("        数据集专业组:", [(x["name"], x["items"]) for x in _groups],
      "| 口径:", ds.get("target_scope"))
sc = step("set_target_scope", lambda: a.set_target_scope(dsid, "shared"))
print("        切到:", sc.get("target_scope"))
# 同项目同水平的多台仪器合成一行后，值要写到每一台
_key = {}
for t in tg:
    _key.setdefault((t["item_code"], t["level"] or ""), []).append(t)
_same = next((v for v in _key.values() if len(v) > 1), [])
if _same:
    _m = step("update_targets(整组)", lambda: a.update_targets([{
        "id": _same[0]["id"], "ids": [x["id"] for x in _same],
        "mean": _same[0]["mean"], "sd": _same[0]["sd"], "cv": None, "reagent_lot": None}]))
    print("        写入行数:", _m.get("rows_written"), "（应为", len(_same), "）")
step("set_target_scope(回独立)", lambda: a.set_target_scope(dsid, "instrument"))

# ---- V0.37：多文件解析与合并导入（用自检临时 csv，跑完删掉）
import csv as _csv
_tmp1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_selftest_a.csv")
_tmp2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_selftest_b.csv")
_hdr = ["日期", "仪器", "专业组", "项目代码", "项目名称", "单位", "质控水平",
        "质控品批号", "试剂批号", "测定值"]
with open(_tmp1, "w", newline="", encoding="utf-8-sig") as f:
    w = _csv.writer(f)
    w.writerow(_hdr)
    for i in range(6):
        w.writerow([f"2026-08-{i + 1:02d}", "AU5831-1", "生化", "ALT", "丙氨酸氨基转移酶",
                    "U/L", "低", "L1", "R1", 30 + i * 0.1])
with open(_tmp2, "w", newline="", encoding="utf-8-sig") as f:
    w = _csv.writer(f)
    w.writerow(_hdr)
    for i in range(6):
        w.writerow([f"2026-08-{i + 1:02d}", "AU5831-2", "生化", "ALT", "丙氨酸氨基转移酶",
                    "U/L", "低", "L1", "R1", 31 + i * 0.1])
pf = step("probe_files", lambda: a.probe_files([_tmp1, _tmp2]))
print("        文件:", [(x["file"], x["rows"], x["ok"]) for x in (pf.get("files") or [])])
_mf = step("import_tables(合并)", lambda: a.import_tables([_tmp1, _tmp2], "自检多文件", {}, "merge"))
if _mf.get("ok"):
    created.append(_mf["dsid"])
    print("        合并:", _mf.get("rows"), "行 /", _mf.get("files"), "份 / 仪器",
          _mf.get("instruments"), "|", (a.dataset(_mf["dsid"]).get("ds_instruments") or []))
_me = step("import_tables(分开)", lambda: a.import_tables([_tmp1, _tmp2], "自检分开", {}, "each"))
for _x in (_me.get("datasets") or []):
    created.append(_x["dsid"])
print("        分开:", [(x["name"], x["rows"]) for x in (_me.get("datasets") or [])])
for _p in (_tmp1, _tmp2):
    try:
        os.remove(_p)
    except OSError:
        pass

lt = step("save_qc_lot", lambda: a.save_qc_lot({
    "lot": "SELFTEST-LOT", "instrument": "AU5831-1", "level": "低",
    "start_d": "2026-09-01", "vendor": "自检",
}))
print("        质控品批号 id:", lt.get("id"))
if lt.get("id"):
    li = step("save_qc_lot_item", lambda: a.save_qc_lot_item(lt["id"], {
        "item_code": "CREA", "item_name": "肌酐", "mean": 78.5, "sd": 2.05}))
    print("        明细 id:", li.get("id"))
    print("        主档条数:", len((a.qc_lots()).get("items") or []))
    # V0.35 反向同步：在批号栏把批号文字改掉，靶值行与结果要跟着改名
    step("save_qc_lot(改名)", lambda: a.save_qc_lot({
        "lot": "SELFTEST-LOT2", "instrument": "AU5831-1", "level": "低",
        "old_lot": "SELFTEST-LOT", "old_instrument": "AU5831-1",
        "old_level": "低"}))
    _all = (a.qc_lots()).get("items") or []
    _hit = [(x.get("lot"), x.get("n_items")) for x in _all
            if (x.get("lot") or "") in ("SELFTEST-LOT", "SELFTEST-LOT2")]
    print("        改名后:", _hit, "->",
          "OK" if _hit and all(l == "SELFTEST-LOT2" for l, _ in _hit) else "BAD")
rg = step("save_reagent_lot", lambda: a.save_lot({
    "kind": "reagent", "lot": "SELFTEST-RG", "instrument": "AU5831-1",
    "item_code": "CREA", "item_name": "肌酐", "start_d": "2026-09-01"}))
print("        试剂批号 id:", rg.get("id"))

cat = step("catalog", lambda: a.catalog())
items = cat.get("items") or []
print("        项目字典:", len(items), "个 | 仪器:", len(cat.get("instruments") or []))
if items:
    print("        前 3 个:", [(x["code"], x["name"], x["n"]) for x in items[:3]])
    print("        CREA 在字典里:", any(x["code"] == "CREA" for x in items))

tpl = step("export_template", lambda: a.export_template())
if tpl.get("ok"):
    from core import importer as _imp
    with open(tpl["path"], "rb") as f:
        _raw = f.read()
    _df = _imp.read_table(_raw, tpl["name"])
    _map = _imp.detect_columns(_df)
    print("        模板:", tpl.get("name"), tpl.get("size"), "KB | 行×列:",
          _df.shape, "| 自动识别字段:", len(_map), "/ 12")
    print("        识别结果:", "全部命中" if len(_map) == 12 else "缺 " + str(sorted(set(
        ["d", "item_code", "item_name", "level", "lot", "reagent_lot", "value",
         "target_mean", "target_sd", "instrument", "unit", "group_name"]) - set(_map))))
    _rows, _m, _w = _imp.to_long(_df, {})
    print("        模板示例行可解析:", len(_rows), "行 | 带靶值:",
          sum(1 for r in _rows if r.get("_target_mean")))

if tg:
    t0 = tg[0]
    u = step("update_target", lambda: a.update_target(t0["id"], 40.0, 1.25))
    print("        CV:", u.get("cv"))

rf = step("report_form", lambda: a.report_form(dsid))
print("        默认标题:", (rf.get("defaults") or {}).get("title"))
print("        可选仪器:", [(x["name"], x["items"]) for x in (rf.get("instruments") or [])])
if rf.get("instruments"):
    _i0 = rf["instruments"][0]["name"]
    cr_i = step("create_report 按仪器", lambda: a.create_report(dsid, {
        "month": "2026-09", "title": "单仪器用例", "instruments": [_i0]}))
    if cr_i.get("rid"):
        created.append(("report", cr_i["rid"]))
        print("        仅", _i0, ":", cr_i.get("points"), "点 /", cr_i.get("n_items"), "个项目")

print("-" * 62)
print("按专业组与项目筛选（V0.17）")
rf_g = rf.get("groups") or []
print("        专业组:", [(g["name"], len(g["items"])) for g in rf_g])
cr_f = {}
if rf_g:
    g0 = rf_g[0]
    pick = [it["code"] for it in g0["items"][:2]]
    cr_f = step("create_report 筛选", lambda: a.create_report(dsid, {
        "month": "2026-09", "title": "筛选用例", "dept": "检验科",
        "groups": [g0["name"]], "items": pick}))
    if cr_f.get("rid"):
        created.append(("report", cr_f["rid"]))
        f_rep = a.get_report(cr_f["rid"])
        f_blocks = (f_rep.get("rep") or {}).get("blocks") or []
        sec3 = [b for b in f_blocks if b["key"].startswith("sec3_table_")]
        n_row = sum(len((b.get("data") or {}).get("rows") or []) for b in sec3)
        print("        筛后:", cr_f.get("n_items"), "个项目 /", cr_f.get("points"), "点",
              "| 组:", cr_f.get("groups"), "| 分项目表行:", n_row,
              "| 未选组未进报告:", all(b["key"] == f"sec3_table_{g0['name']}" for b in sec3))

cr = step("create_report", lambda: a.create_report(dsid, {
    "title": "检验科室内质控月度总结报告",
    "month": "2026-09",
    "lab_name": "示例医院",
    "dept": "检验科",
    "campus": "东院区",
    "author": "李明",
    "reviewer": "王主任",
    "report_date": "2026-11-02",
}))
rid = cr.get("rid")
if rid:
    created.append(("report", rid))

rep = step("get_report", lambda: a.get_report(rid))
blocks = (rep.get("rep") or {}).get("blocks") or []
charts = [x for x in blocks if x["type"] == "chart"]
texts = [x for x in blocks if x["type"] == "text"]
tables = [x for x in blocks if x["type"].startswith("table")]
print("        区块:", len(blocks), f"(text {len(texts)} / table {len(tables)} / chart {len(charts)})")
if charts:
    src = (charts[0].get("data") or {}).get("src") or ""
    print("        首图 base64 长度:", len(src), "| 前缀:", src[:22])
print("        常用语:", {k: len(v) for k, v in (rep.get("phrases") or {}).items()})

sec2 = [x for x in blocks if x["key"] == "sec2_table"]
if sec2:
    hdr = (sec2[0].get("data") or {}).get("header") or []
    print("        第二部分表头:", hdr, "| 含试剂批号:", "试剂批号" in hdr)

if texts:
    tid = texts[0]["id"]
    step("save_block", lambda: a.save_block(tid, "【接口自检】文字已修改。", None))
    again = a.get_report(rid)
    got = [x for x in (again.get("rep") or {}).get("blocks", []) if x["id"] == tid]
    print("        回读一致:", got and got[0]["body"].startswith("【接口自检】"))

print("-" * 62)
print("失控处置记录与常用表述（V0.17）")
sec4_0 = [x for x in blocks if x["key"] == "sec4_table"]
if sec4_0:
    d0 = sec4_0[0].get("data") or {}
    print("        可编辑列:", d0.get("editable"), "| 行元数据:", len(d0.get("rows_meta") or []))
    print("        测定值样例:", [r[6] for r in (d0.get("rows") or [])[:3]])

rej = [r for r in ((sec4_0[0].get("data") or {}).get("rows") or []) if r[0]]
if rej:
    r0 = rej[0]
    act = [{"d": r0[0], "item_code": (sec4_0[0]["data"]["rows_meta"][0] or {}).get("item_code", ""),
            "item_name": r0[1], "level": r0[2],
            "cause": "自检-原因", "action": "自检-措施", "verify": "自检-验证"}]
    step("save_actions", lambda: a.save_actions(dsid, act))
    la = step("load_actions", lambda: a.load_actions(dsid))
    print("        回读条数:", len(la.get("items") or []))
    cr_b = a.create_report(dsid, {"month": "2026-09", "title": "回填用例"})
    if cr_b.get("rid"):
        created.append(("report", cr_b["rid"]))
        b_rep = a.get_report(cr_b["rid"])
        s4 = [b for b in b_rep["rep"]["blocks"] if b["key"] == "sec4_table"]
        if s4:
            hit = [x for x in (s4[0]["data"]["rows"] or []) if x[7] == "自检-原因"]
            print("        回填到报告:", len(hit), "行 | 内容:", hit[0][7:10] if hit else "-")

ph = step("phrase_save 新增", lambda: a.phrase_save(0, "verify", "自检-新增表述"))
if ph.get("id"):
    step("phrase_save 修改", lambda: a.phrase_save(ph["id"], "verify", "自检-改后表述"))
    got = [x["text"] for x in (a.phrases("verify").get("items") or [])]
    print("        改后可见:", "自检-改后表述" in got, "| verify 条数:", len(got))
    step("phrase_delete", lambda: a.phrase_delete(ph["id"], "verify"))
    print("        删除后条数:", len((a.phrases("verify").get("items") or [])))

step("set_current", lambda: a.set_current(dsid, rid))
cur_info = a.bootstrap().get("current") or {}
print("        当前数据:", cur_info.get("dsid"), "| 当前月报:", cur_info.get("rid"),
      "| 名称:", cur_info.get("ds_name"))

ex = step("export_docx", lambda: a.export_docx(rid))
p = ex.get("path")
print("        文件存在:", os.path.exists(p or ""), "|", ex.get("name"), ex.get("size"), "KB")

print("-" * 62)
print("栏目开关测试：关掉「图表」和「六、存在问题」后重建报告")
from core import config as cfgmod
cur = cfgmod.load()
saved = dict(cur["report"]["sections"])
cur["report"]["sections"]["charts"] = False
cur["report"]["sections"]["sec6_problem"] = False
cfgmod.save(cur)

cr2 = a.create_report(dsid, {"month": "2026-09", "title": "开关测试", "dept": "检验科"})
if cr2.get("rid"):
    created.append(("report", cr2["rid"]))
rep2 = a.get_report(cr2.get("rid"))
b2 = (rep2.get("rep") or {}).get("blocks") or []
print("        区块数:", len(b2),
      "| 含图表:", any(x["type"] == "chart" for x in b2),
      "| 含第六章:", any(x["key"] == "sec6_problem" for x in b2))

cur["report"]["sections"] = saved
cfgmod.save(cur)
print("        已恢复栏目配置")

print("-" * 62)
print("历史回顾")
hi = step("history_index", lambda: a.history_index())
mss = [m["month"] for m in (hi.get("months") or [])]
print("        月份:", mss[:6], "| 项目:", len(hi.get("items") or []))

ha = step("history_analyze", lambda: a.history_analyze(mss[:2] or ["2026-09"]))
if ha.get("ok"):
    ov = ha["overview"]
    print("        点数:", ov["total_points"], "| 在控率:", round(ov["in_control_rate"] or 0, 2),
          "| 月度行:", len(ha["monthly"]), "| 图任务:", len(ha.get("chart_plan") or []))

one = step("history_analyze 单项目", lambda: a.history_analyze(mss[:2] or ["2026-09"], ["CREA"]))
if one.get("ok"):
    print("        单项目分组:", len(one["items"]), "| 图任务:", len(one.get("chart_plan") or []))

# V0.37：按仪器筛（多选）。只用一台仪器时点数应减少，两台时应等于不限定
_hi = (hi.get("instruments") or []) if isinstance(hi, dict) else []
print("        历史页仪器:", [(x["name"], x["n"]) for x in _hi])
if len(_hi) >= 2:
    _n0, _n1 = _hi[0]["name"], _hi[1]["name"]
    _h1 = step("history 仅一台仪器",
               lambda: a.history_analyze(mss[:2] or ["2026-09"], ["CREA"], "", [_n0]))
    _h2 = step("history 两台仪器",
               lambda: a.history_analyze(mss[:2] or ["2026-09"], ["CREA"], "", [_n0, _n1]))
    if _h1.get("ok") and _h2.get("ok"):
        print("        仅", _n0, ":", _h1["overview"]["total_points"], "点 →",
              "两台:", _h2["overview"]["total_points"], "点 |",
              "仪器列:", _h1.get("instruments"), "/", _h2.get("instruments"))

# 图不再有上限：全选项目时任务数应等于「可出图项目数 × 各类型」
all_it = [i["item_code"] for i in (hi.get("items") or [])]
many = step("history 全选项目", lambda: a.history_analyze(mss[:6] or ["2026-09"], all_it))
if many.get("ok"):
    plan = many.get("chart_plan") or []
    blocks = []
    for t in plan:
        if not blocks or blocks[-1] != t["item_code"]:
            blocks.append(t["item_code"])
    print("        项目:", len(all_it), "| 图任务:", len(plan), "（不设上限）",
          "| 项目块:", len(blocks), "| 分块连续:", "是" if len(blocks) == len(set(blocks)) else "否")
    head = [(t["kind"], t["level"]) for t in plan[:6]]
    print("        前 6 张:", head)

if (many.get("chart_plan") or []):
    k0 = many["chart_plan"][0]["key"]
    c1 = step("取单张图", lambda: a.history_chart(k0, mss[:6] or ["2026-09"], all_it))
    if c1.get("ok"):
        print("        图:", k0, "| 大小:", round(len(c1["src"]) / 1024), "KB")

wd = step("导出回顾 Word", lambda: a.history_export("docx", mss[:2] or ["2026-09"], ["CREA"]))
if wd.get("ok"):
    print("        ", wd["name"], round(wd["size"]), "KB | 图:", wd.get("n_charts"))
xl = step("导出回顾 Excel", lambda: a.history_export("xlsx", mss[:2] or ["2026-09"], ["CREA"]))
if xl.get("ok"):
    print("        ", xl["name"], round(xl["size"]), "KB | 图:", xl.get("n_charts"))

print("-" * 62)
print("V0.38 比对口径与新增分析")
from core import aqs as _aqs, qc as _qc
_b1 = _aqs.allow_bias("K", "钾", 4.0, 0.08)
_b2 = _aqs.allow_bias("XYZ", "自建项目甲", 10, 0.5)
_b3 = _aqs.allow_bias("ABC", "无靶值项目", None, None)
step("allow_bias 优先级", lambda: {"ok": _b1["kind"] == "wst" and _b2["kind"] == "sd2"
                                   and _b3["pct"] is None})
print("        钾:", _b1["pct"], _b1["src"], "| 自建:", _b2["pct"], _b2["src"],
      "| 无依据:", _b3["src"])
_tea_only = _aqs.allow_bias("", "降钙素原", 1.0, 0.1)
print("        降钙素原:", _tea_only["pct"], _tea_only["src"])

# 仪器间比对：演示数据有两台同型号生化，应能比出结果
_cmp0 = _qc.inst_compare(ha["items"])
step("qc.inst_compare", lambda: {"ok": _cmp0["n_groups"] > 0 and _cmp0["n_insts"] >= 2})
if _cmp0:
    print("        参与组:", _cmp0["n_groups"], "| 仪器:", _cmp0["n_insts"])
    _r0 = (_cmp0["rows"] or [{}])[0]
    print("        首组:", _r0.get("item_name"), _r0.get("level"), "参考", _r0.get("ref_inst"),
          "允许 ±", _r0.get("allow_pct"), _r0.get("allow_src"))

if ha.get("ok"):
    _rej = ha.get("reject_items") or []
    _ic = ha.get("inst_cmp") or {}
    step("history 失控小结", lambda: {"ok": all((x.get("text") or "") and x.get("chart_key")
                                              for x in _rej)})
    print("        失控分组:", len(_rej), "| 首条:", (_rej[0]["text"][:40] if _rej else "无"))
    step("history 仪器比对",
         lambda: {"ok": (not (_ic.get("rows") or []) and
                         not (_ic.get("summary") or {}).get("text")) if BASIC
                        else bool((_ic.get("summary") or {}).get("text"))})
    print("        比对组:", _ic.get("n_groups"), "|", (_ic.get("summary") or {}).get("text", "")[:50])
    if _rej:
        _k = _rej[0]["chart_key"]
        _rc = step("取小结图", lambda: a.history_chart(_k, mss[:2] or ["2026-09"], all_it))
        print("        小结图:", _k, "| 大小:", round(len(_rc.get("src") or "") / 1024), "KB")
    if (_ic.get("rows") or []):
        _cc = step("取比对图", lambda: a.history_chart("cmp", mss[:2] or ["2026-09"], all_it))
        print("        比对图: 大小:", round(len(_cc.get("src") or "") / 1024), "KB")
    _sum = {"reject": {x["chart_key"]: x["text"] for x in _rej},
            "cmp": (_ic.get("summary") or {}).get("text", "")}
    _w2 = step("导出回顾（含小结与比对）",
               lambda: a.history_export("docx", mss[:2] or ["2026-09"], all_it, "", [], True, _sum))
    if _w2.get("ok"):
        print("        ", _w2["name"], round(_w2["size"]), "KB | 图:", _w2.get("n_charts"))

# 多批号下拉：单批号整段覆盖、多批号按日期分段
_ds_all = a.dataset(dsid)
_multi = [t for t in (_ds_all.get("targets") or []) if len(t.get("rg_used") or []) >= 2]
if _multi:
    _t0 = _multi[0]
    _lots = [x["lot"] for x in _t0["rg_used"]]
    _one = step("set_target_lots 单批号", lambda: a.set_target_lots(_t0["id"], [_lots[0]]))
    print("        ", _one)
    _back = step("set_target_lots 多批号", lambda: a.set_target_lots(_t0["id"], _lots))
    print("        ", _back)
    step("分段点数复原", lambda: {"ok": sum((_back.get("per_lot") or {}).values()) == _back.get("n")})

print("-" * 62)
print("V0.39 批间差总结 / 历史栏目开关 / 月报 Excel")
from core import config as _cfg, history as _hist, advice as _adv
_v39_files = []

# 1) 批间差文字小结 + 条形图
_ld = ha.get("lot_diff") or {}
_ls = _adv.lot_summary(_ld)
step("advice.lot_summary", lambda: {"ok": bool(_ls.get("text"))
                                   and _ls.get("n_groups") == len(_ld.get("rows") or [])})
print("        分组:", _ls.get("n_groups"), "| 合格/超限/待定:",
      _ls.get("n_ok"), "/", _ls.get("n_bad"), "/", _ls.get("n_na"),
      "|", (_ls.get("text") or "")[:52])
if _ld.get("rows"):
    _lc = a.history_chart("lot", mss[:2] or ["2026-09"], all_it)
    step("取批间差图", lambda: {"ok": bool(_lc.get("src"))})
    print("        批间差图:", round(len(_lc.get("src") or "") / 1024), "KB")

# 2) 栏目状态随接口一起下发给前端
_ha2 = step("history_analyze 栏目", lambda: a.history_analyze(mss[:2] or ["2026-09"], all_it))
# 批间差图只在真的存在「换批」数据时才该出现：单月演示数据按设计整月同一试剂批号，
# 断言不能硬编码 True/False，否则换了演示数据口径就会误报。这里按实际数据判定。
_lot_rows = len((_ha2.get("lot_diff") or {}).get("rows") or [])
step("has_lot_chart / sections",
     lambda: {"ok": _ha2.get("has_lot_chart") is bool(_lot_rows and not BASIC)
              and (_ha2.get("has_cmp_chart") is False if BASIC else "has_cmp_chart" in _ha2)
              and len(_ha2.get("sections") or {}) == len(_cfg.HIST_SECTIONS)})
print("        批间差图:", _ha2.get("has_lot_chart"), "| 批间差数据:", _lot_rows,
      "行 | 栏目数:", len(_ha2.get("sections") or {}), "| 全开:",
      all((_ha2.get("sections") or {}).values()))

# 2b) 真正覆盖批间差图：临时导入跨月数据（换批发生）→ 高级版必须给出图任务
if not BASIC:
    _dl = a.import_demo("2026-10", "自检跨月换批", months=2)
    if _dl.get("ok"):
        try:
            _hal = a.history_analyze(_dl.get("months") or ["2026-10", "2026-11"])
            _nl = len((_hal.get("lot_diff") or {}).get("rows") or [])
            step("跨月换批出图", lambda: {"ok": _nl > 0 and _hal.get("has_lot_chart") is True})
            print("        跨月批间差:", _nl, "行 | has_lot_chart:",
                  _hal.get("has_lot_chart"))
        finally:
            step("删跨月数据集", lambda: a.delete_dataset(_dl["dsid"]))

# 3) 月报 Excel（与 Word 同一份内容，一表一工作表）
_xm = step("export_xlsx 月报", lambda: a.export_xlsx(rid))
if _xm.get("ok"):
    _v39_files.append(_xm["path"])
    try:
        import openpyxl as _opx
        _wb = _opx.load_workbook(_xm["path"])
        step("月报 Excel 工作表", lambda: {"ok": len(_wb.sheetnames) > 1})
        print("        ", _xm["name"], _xm["size"], "KB | 工作表:",
              len(_wb.sheetnames), _wb.sheetnames[:6])
        _wb.close()
    except Exception as e:
        ok = False
        print("[EXC ] 月报 Excel 校验:", type(e).__name__, e)

# 4) 关掉「试剂批间差总结」后，Word / Excel 都不应再出这一章；随后恢复
_orig_sec = dict((a.get_settings().get("config") or {}).get("history", {}).get("sections") or {})
try:
    _off = {**_orig_sec, "h_lot": False}
    a.save_settings({"history": {"sections": _off}})
    step("设置保存 h_lot=关",
         lambda: {"ok": _cfg.hist_sections_enabled().get("h_lot") is False})
    _woff = a.history_export("docx", mss[:2] or ["2026-09"], ["CREA"], "", [], False)
    _xoff = a.history_export("xlsx", mss[:2] or ["2026-09"], ["CREA"], "", [], False)
    for _r in (_woff, _xoff):
        if _r.get("ok"):
            _v39_files.append(_r["path"])
    try:
        from docx import Document as _Doc
        import openpyxl as _opx
        _d = _Doc(_woff["path"])
        _titles = [p.text.strip() for p in _d.paragraphs]
        _wb2 = _opx.load_workbook(_xoff["path"])
        step("栏目关闭生效", lambda: {"ok": "试剂批间差总结" not in _titles
                                      and "试剂批间差" not in _wb2.sheetnames})
        print("        Word 章节:", len(_titles), "段 | Excel 工作表:",
              len(_wb2.sheetnames), "| 批间差已隐藏:",
              "试剂批间差总结" not in _titles and "试剂批间差" not in _wb2.sheetnames)
        _wb2.close()
    except Exception as e:
        ok = False
        print("[EXC ] 栏目关闭校验:", type(e).__name__, e)
finally:
    a.save_settings({"history": {"sections": _orig_sec}})
    step("恢复栏目配置",
         lambda: {"ok": _cfg.hist_sections_enabled().get("h_lot") is (False if BASIC else True)})

print("-" * 62)
print("V0.40 默认 CV 依据（三档 / 优先级重排 / 全局联动）")
_orig_basis = (a.get_settings().get("config") or {}).get("cv_basis") or "wst"
_orig_custom = dict((_cfg.load().get("import") or {}).get("custom_items") or {})
_v40_rids = []
try:
    # 1) 三档显式取值：钾两表都收录但数值不同，EQA 档必须真的换成 TEa/3。
    #    显式传 basis_mode，别依赖机器当前保存的默认依据（各院可能不同）。
    _w = _aqs.spec("钾", "", 100, basis_mode="wst")
    _e = _aqs.spec("钾", "", 100, basis_mode="eqa")
    _c = _aqs.spec("钾", "", 100, basis_mode="custom")
    step("spec 三档取值", lambda: {"ok": _w["cv"] == 2.5 and _w["src"] == _aqs.SRC_WST
                                   and _e["cv"] == 2.0 and _e["src"] == _aqs.SRC_EQA
                                   and _c["kind"] == "custom" and _c["cv"] == 6.67})
    print("        钾 wst/eqa/custom:", _w["cv"], _e["cv"], _c["cv"], "| 标签:", _c["src"])

    # 2) 优先级重排后自动回落：只在 WS/T 的、只在 EQA 的、两份都没有的
    _fb = [(k, _aqs.spec(k, "", 100, basis_mode="eqa")["src"]) for k in ("磷酸根离子", "锂", "PCT")]
    step("EQA 档自动回落", lambda: {"ok": _fb[0][1] == _aqs.SRC_WST
                                    and _fb[1][1] == _aqs.SRC_EQA
                                    and _fb[2][1] == _aqs.SRC_DEF})
    print("        ", _fb)

    # 3) 自建档：登记过 CV 的用登记值，其余按 6.67% 起步
    _aqs.set_custom({**_orig_custom, "V0.40自建校验": {"cv": 3.3}})
    _own = _aqs.spec("V0.40自建校验", "", 100, basis_mode="custom")
    step("自建档取登记 CV", lambda: {"ok": _own["cv"] == 3.3
                                     and _own["src"] == _aqs.SRC_CUSTOM})
    _aqs.set_custom(_orig_custom)

    # 4) 比对可接受偏差与 σ 用的 TEa 不跟着 CV 口径变（V0.38 三层标准保持不变）
    for b in ("eqa", "custom"):
        _aqs.set_basis(b)
        _ab = _aqs.allow_bias("钾")["pct"]
        _tea = _aqs.tea_of("钾")
        step(f"{b} 档比对标准不变",
             lambda x=_ab, t=_tea: {"ok": x == 2.0 and t == 6.0})
    _aqs.set_basis("wst")
    step("wst 档零回归",
         lambda: {"ok": _aqs.spec("钾", "", 100)["cv"] == 2.5
                  and _aqs.spec("肌钙蛋白-I", "", 100)["src"] == _aqs.SRC_EQA})

    # 5) 设置保存后立刻生效：界面查规范、当前数据页说明、历史页口径、预览表
    _pv = a.cv_preview()
    step("cv_preview 三档预览", lambda: {"ok": len(_pv.get("rows") or []) == 5
                                         and len(_pv.get("notes") or {}) == 3})
    a.save_settings({"cv_basis": "eqa"})
    _s_eqa = {
        "cfg": (a.get_settings().get("config") or {}).get("cv_basis"),
        "spec": a.aqs_spec("钾", "", 100),
        "ds": a.dataset(dsid),
        "hist": a.history_analyze(mss[:1] or ["2026-09"], [], "", [], False),
    }
    step("保存 eqa 后全局联动",
         lambda: {"ok": _s_eqa["cfg"] == "eqa" and _s_eqa["spec"]["cv"] == 2.0
                  and "EQA" in (_s_eqa["ds"].get("cv_note") or "")
                  and "EQA" in (_s_eqa["hist"].get("cv_note") or "")})
    print("        钾目标 CV:", _s_eqa["spec"]["cv"],
          "| 数据页口径:", _s_eqa["ds"].get("cv_note"))

    # 6) 月报附注按当前口径生成，不能还写着 WS/T
    _cr = a.create_report(dsid, {"month": "2026-09", "title": "V0.40口径校验"})
    if _cr.get("ok"):
        _v40_rids.append(_cr["rid"])
        _rr = a.get_report(_cr["rid"])
        _annex = " ".join(str(b.get("body") or "") for b in
                          ((_rr.get("rep") or {}).get("blocks") or [])
                          if b.get("key") == "annex_note")
        step("月报附注按 eqa 生成",
             lambda: {"ok": "2026 EQA 计划" in _annex and "目标 CV 口径" in _annex})
        print("        附注片段:", _annex[:96])
    else:
        ok = False
        print("[FAIL] eqa 报告没生成:", _cr)

    # 7) 自建档界面依据与判定同源
    a.save_settings({"cv_basis": "custom"})
    _sc = a.aqs_spec("钾", "", 100)
    step("自建档界面依据", lambda: {"ok": _sc["kind"] == "custom"
                                    and _sc["cv"] == 6.67
                                    and _sc["src"] == _aqs.SRC_CUSTOM})
finally:
    a.save_settings({"cv_basis": _orig_basis})
    _aqs.set_custom(_orig_custom)
    _exp_cv = {"wst": 2.5, "eqa": 2.0, "custom": 6.67}.get(_orig_basis)
    step("恢复默认 CV 依据", lambda: {"ok": _aqs.basis() == _orig_basis
                                      and (_exp_cv is None or
                                           _aqs.spec("钾", "", 100)["cv"] == _exp_cv)})
for _rid in _v40_rids:
    step("delete_report V0.40", lambda _rid=_rid: a.delete_report(_rid))

print("-" * 62)
# 批量删除：一次勾多条，接口逐条删干净，且不影响未勾选的
_xs = []
for _t in ("批量删除A", "批量删除B"):
    _r = a.create_report(dsid, {"month": "2026-09", "title": _t})
    if _r.get("ok"):
        _xs.append(_r["rid"])
if len(_xs) == 2:
    bd = step("delete_reports 批量", lambda: a.delete_reports(_xs))
    left = {r["id"] for r in (a.workbench().get("reports") or [])}
    clean = not any(i in left for i in _xs)
    print("        删除:", bd.get("deleted"), "| 跳过:", len(bd.get("skipped") or []),
          "| 库内已清:", "是" if clean else "否")
    if bd.get("deleted") != 2 or not clean:
        ok = False
else:
    ok = False
    print("[FAIL] 批量删除用例的报告没造出来")

from core import store as _st
_rows = _st.load_rows(dsid)[:20]
_d1 = _st.save_dataset("批量删除数据集A", _rows, source="自检")
_d2 = _st.save_dataset("批量删除数据集B", _rows, source="自检")
bd2 = step("delete_datasets 批量", lambda: a.delete_datasets([_d1, _d2, 0]))
left_ds = {d["id"] for d in (a.workbench().get("datasets") or [])}
clean_ds = not any(i in left_ds for i in (_d1, _d2))
print("        删除:", bd2.get("deleted"), "| 库内已清:", "是" if clean_ds else "否")
if bd2.get("deleted") != 2 or not clean_ds:
    ok = False

print("-" * 62)
print("V0.41 双版本档位（features / 栏目 / 常用表述 / 导出正文）")
from core import config as _cfg2, edition as _ed2, model as _mdl, report as _rp

_bs = a.bootstrap()
_bs_sec = [x["key"] for x in (_bs.get("sections") or [])]
_bs_hist = [x["key"] for x in (_bs.get("hist_sections") or [])]
step("档位 features 下发",
     lambda: {"ok": (_bs.get("features") or {}).get("edition") == _ed2.EDITION
              and (_bs.get("features") or {}).get("lot_compare") is (not BASIC)
              and (_bs.get("features") or {}).get("inst_compare") is (not BASIC)})
step("栏目列表按档位裁剪",
     lambda: {"ok": len(_bs_sec) == (13 if BASIC else 14)
              and len(_bs_hist) == (6 if BASIC else 8)
              and ("sec3_lots" in _bs_sec) is (not BASIC)
              and ("h_cmp" in _bs_hist) is (not BASIC)})
step("比对开关强制关闭",
     lambda: {"ok": _cfg2.report_sections_enabled()["sec3_lots"] is (not BASIC)
              and _cfg2.hist_sections_enabled()["h_cmp"] is (not BASIC)
              and _cfg2.hist_sections_enabled()["h_lot"] is (not BASIC)})

_blk_keys = [x.get("key") for x in ((_rp.get_report(rid) or {}).get("blocks") or [])]
# 高级版有没有这一栏取决于当月是否换过批号，只验「基础版一定没有」
step("月报区块按档位",
     lambda: {"ok": (not BASIC) or ("sec3_lots" not in _blk_keys)},
     )

_ph_hits = []
for _cat in ("cause", "action", "verify", "problem", "plan", "h_cmp", "h_lot", "h_item"):
    for _p in (a.phrases(_cat).get("items") or []):
        if _ed2.bad_words(_p.get("text") or ""):
            _ph_hits.append((_cat, _p.get("text")))
step("常用表述按档位过滤",
     lambda: {"ok": ((not _ph_hits and not (a.phrases("h_cmp").get("items") or []))
                     if BASIC else True),
              "error": str(_ph_hits[:2]) if (BASIC and _ph_hits) else ""})

if BASIC:
    _allp = {**_mdl.DEFAULT_PHRASES, **_mdl.HIST_PHRASES}
    _resid = [(c, t) for c, items in _allp.items() if c not in ("h_cmp", "h_lot")
              for t in items if _ed2.bad_words(_ed2.clean_text(t))]
    step("内置表述清洗无残留",
         lambda: {"ok": not _resid, "error": str(_resid[:2])})

# 基础版：把月报 Word/Excel、回顾 Word/Excel 四份文件逐字扫一遍，一个字样都不留
_v41_files = []
_w41 = a.history_export("docx", mss[:2] or ["2026-09"], ["CREA"], "", [], False)
_x41 = a.history_export("xlsx", mss[:2] or ["2026-09"], ["CREA"], "", [], False)
_m41 = a.export_xlsx(rid)
_d41 = a.export_docx(rid)
for _r in (_w41, _x41, _m41, _d41):
    if isinstance(_r, dict) and _r.get("ok") and _r.get("path"):
        _v41_files.append(_r["path"])


def _scan_compare(paths):
    from docx import Document
    import openpyxl
    texts = []
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        if p.lower().endswith(".docx"):
            d = Document(p)
            texts += [x.text for x in d.paragraphs]
            for t in d.tables:
                texts += [c.text for row in t.rows for c in row.cells]
        elif p.lower().endswith(".xlsx"):
            w = openpyxl.load_workbook(p, read_only=True)
            for s in w.worksheets:
                texts.append(s.title)
                for row in s.iter_rows(values_only=True):
                    texts += [str(v) for v in row if isinstance(v, str)]
            w.close()
    return sorted({w for t in texts for w in _ed2.bad_words(t)})


_hits = _scan_compare(_v41_files)
step("导出正文零比对字样" if BASIC else "导出正文可读",
     lambda: {"ok": (not _hits) if BASIC else len(_v41_files) == 4,
              "error": str(_hits[:3]) if (BASIC and _hits) else ""})
print("        扫描文件:", len(_v41_files), "| 残留字样:",
      (_hits or "无") if BASIC else "（高级版不检查）")
_v39_files.extend(_v41_files)

print("-" * 62)
print("清理自检数据")
from core.paths import EXPORT_DIR as _ED
for _f in os.listdir(_ED):
    if _f.startswith("质控数据标准模板(") and _f.endswith(".xlsx"):
        try:
            os.remove(os.path.join(_ED, _f))
        except OSError:
            pass
for x in created:
    if isinstance(x, tuple):
        step(f"delete_report {x[1]}", lambda x=x: a.delete_report(x[1]))
    else:
        step(f"delete_dataset {x}", lambda x=x: a.delete_dataset(x))
if lt.get("id"):
    step("delete_qc_lot", lambda: a.delete_qc_lot(lt["id"]))
if rg.get("id"):
    step("delete_reagent_lot", lambda: a.delete_lot(rg["id"]))
for _r in (wd, xl):
    _p = (_r or {}).get("path") or ""
    if _p and os.path.exists(_p):
        try:
            os.remove(_p)
        except OSError:
            pass
for _p in _v39_files:
    if _p and os.path.exists(_p):
        try:
            os.remove(_p)
        except OSError:
            pass

print("=" * 62)
print("结果:", "全部通过" if ok else "有失败项")
sys.exit(0 if ok else 1)
