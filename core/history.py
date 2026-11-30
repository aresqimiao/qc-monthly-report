"""历史数据回顾。

职责边界
--------
月度报告（core/report.py）只看一个月；这里解决「跨月看趋势」：
  1. 把库里的数据按月份索引出来，跨数据集合并（同一个月可能分几次导入）
  2. 多月合并成一条连续序列做统一汇总，判定口径与月报完全一致
  3. 单项目 / 多项目逐月明细，出 L-J 图与月度趋势图
  4. 月度归档：归档后该月的数据集不允许删除，避免历史被误删

判定口径沿用 core/qc.py，不在这里重复实现，避免两处算法漂移。
"""
from __future__ import annotations

import os
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402

from . import advice, edition, model, qc, report as rp, store  # noqa: E402
from .paths import CHART_DIR  # noqa: E402

# 图不再设数量上限：勾多少项目就出多少张。
# 一次性把几十张图编码成 base64 塞进一次 JS 桥调用会明显卡顿，
# 所以这里只产出「出图任务清单」，由界面按视口逐张取图（见 render_chart）。


# ---------------------------------------------------------------- 月份索引
def index() -> dict:
    """跨数据集的月份清单，供历史回顾页做多选。"""
    arch = store.archives()
    with model.conn() as c:
        base = c.execute(
            "SELECT substr(d,1,7) m, COUNT(*) n, COUNT(DISTINCT item_code) items,"
            " COUNT(DISTINCT instrument) insts, COUNT(DISTINCT lot) lots,"
            " COUNT(DISTINCT NULLIF(reagent_lot,'')) rlots"
            " FROM qc_result WHERE d IS NOT NULL AND d!='' GROUP BY m ORDER BY m DESC"
        ).fetchall()
        ds_map: dict[str, list] = defaultdict(list)
        for r in c.execute("SELECT DISTINCT dataset_id, substr(d,1,7) m FROM qc_result"):
            ds_map[r["m"]].append(r["dataset_id"])
        rep_map = {r["month"]: r["n"] for r in c.execute(
            "SELECT month, COUNT(*) n FROM report WHERE month IS NOT NULL GROUP BY month")}
        names = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM dataset")}
        pair = c.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT item_code, item_name FROM qc_result)"
        ).fetchone()[0]
        items = [dict(r) for r in c.execute(
            "SELECT item_code, item_name, group_name, MIN(unit) unit, COUNT(*) n"
            " FROM qc_result GROUP BY item_code, item_name, group_name ORDER BY group_name, item_code"
        ).fetchall()]
        groups = [r[0] for r in c.execute(
            "SELECT DISTINCT group_name FROM qc_result WHERE group_name!='' ORDER BY group_name").fetchall()]
        insts = [dict(r) for r in c.execute(
            "SELECT instrument name, COUNT(*) n, COUNT(DISTINCT item_code) items,"
            " COUNT(DISTINCT group_name) n_groups FROM qc_result"
            " WHERE instrument IS NOT NULL AND instrument!=''"
            " GROUP BY instrument ORDER BY instrument").fetchall()]
        # 每台仪器涉及的专业组，界面筛仪器时顺带说明
        inst_groups: dict = defaultdict(list)
        for r in c.execute("SELECT DISTINCT instrument, group_name FROM qc_result"
                           " WHERE instrument!='' AND group_name!='' ORDER BY group_name"):
            inst_groups[r["instrument"]].append(r["group_name"])
        for x in insts:
            x["groups"] = inst_groups.get(x["name"]) or []

    months = []
    for r in base:
        m = r["m"]
        a = arch.get(m) or {}
        months.append({
            "month": m,
            "n_points": r["n"],
            "n_items": r["items"],
            "n_instruments": r["insts"],
            "n_lots": r["lots"],
            "n_reagent_lots": r["rlots"],
            "datasets": [names.get(i, str(i)) for i in ds_map.get(m, [])],
            "reports": rep_map.get(m, 0),
            "archived": bool(a),
            "archived_at": a.get("archived_at") or "",
        })
    return {"months": months, "items": items, "groups": groups,
            "instruments": insts,
            "inst_groups": {k: v for k, v in inst_groups.items()},
            "n_pairs": pair,
            "total_months": len(months)}


# ---------------------------------------------------------------- 合并取数
def _pick_rows(months: list[str], item_codes=None, group=None, instruments=None):
    """把选定月份的行从所有数据集里取出来，顺带确定靶值表。

    靶值以「最新数据集」为准：同一批号跨月应当同一靶值，若不同以最近一次导入的为准，
    这样换批前后不会互相污染。

    同一个月被重复导入（同一文件导两遍）会让点数翻倍，这里按
    (时间戳, 仪器, 项目, 水平, 批号, 测定值) 去重，重复条数回传给界面提示。
    """
    want_items = {x for x in (item_codes or []) if x}
    want_insts = {x for x in (instruments or []) if x}
    rows: list[dict] = []
    targets: dict = {}
    used_ds: list[int] = []
    seen: set = set()
    n_dup = 0
    for ds in store.list_datasets():          # 已按 id 倒序，即新→旧
        have = set(store.months_of(ds["id"]))
        picked = [m for m in months if m in have]
        if not picked:
            continue
        used_ds.append(ds["id"])
        for k, v in store.targets_for(ds["id"]).items():
            targets.setdefault(k, v)          # 保留最新的
        for m in picked:
            for r in store.load_rows(ds["id"], m):
                if want_items and r["item_code"] not in want_items:
                    continue
                if group and (r.get("group_name") or "") != group:
                    continue
                if want_insts and (r.get("instrument") or "") not in want_insts:
                    continue
                key = (r.get("ts") or "", r.get("instrument") or "", r["item_code"],
                       r.get("level") or "", r.get("lot") or "", r.get("value"))
                if key in seen:
                    n_dup += 1
                    continue
                seen.add(key)
                rows.append(r)
    return rows, targets, used_ds, n_dup


def _month_stats(pts: list[dict], target_mean, target_sd, target_cv: float) -> dict:
    st = qc.compute_stats([p["value"] for p in pts])
    bias = None
    if target_mean not in (None, 0) and st["mean"] is not None:
        bias = (st["mean"] - target_mean) / target_mean * 100.0
    return {
        "n": st["n"],
        "mean": st["mean"],
        "sd": st["sd"],
        "cv": st["cv"],
        "bias": bias,
        "cv_ok": (st["cv"] is not None and st["cv"] <= target_cv),
        "reject": sum(1 for p in pts if p.get("status") == "reject"),
        "warn": sum(1 for p in pts if p.get("status") == "warn"),
    }


def analyze(months: list[str], item_codes=None, group: str | None = None,
            instruments=None) -> dict:
    months = sorted({m for m in (months or []) if m})
    if not months:
        return {"ok": False, "error": "没有选择月份"}
    insts = [x for x in (instruments or []) if x]
    rows, targets, used_ds, n_dup = _pick_rows(months, item_codes, group, insts)
    if not rows:
        return {"ok": False, "error": "所选月份与筛选条件下没有质控数据"}

    analysis = qc.build_analysis(rows, targets)
    items, ov = analysis["items"], analysis["overview"]

    # 逐项目拆出每月明细。合并序列只用于「整个区间」的统计，
    # 月度明细必须回到各自月份重算，否则 CV 会被跨月漂移放大。
    for it in items:
        buckets: dict[str, list] = defaultdict(list)
        for p in it["points"]:
            buckets[(p.get("d") or "")[:7]].append(p)
        it["by_month"] = {m: _month_stats(pts, it["target_mean"], it["target_sd"], it["target_cv"])
                          for m, pts in buckets.items()}

    # 月度汇总
    monthly = []
    for m in months:
        sub = [(it, it["by_month"][m]) for it in items if m in it["by_month"]]
        n = sum(s["n"] for _, s in sub)
        rej = sum(s["reject"] for _, s in sub)
        monthly.append({
            "month": m,
            "n_points": n,
            "n_groups": len(sub),
            "reject": rej,
            "warn": sum(s["warn"] for _, s in sub),
            "in_control_rate": ((n - rej) / n * 100.0) if n else None,
            "cv_ok_rate": (sum(1 for _, s in sub if s["cv_ok"]) / len(sub) * 100.0) if sub else None,
            "n_reject_items": sum(1 for _, s in sub if s["reject"]),
        })

    lots = {"qc": sorted({it["lot"] for it in items if it["lot"]}),
            "reagent": sorted({x for it in items for x in (it.get("reagent_lots") or [])})}

    # 失控项目小结：只挑出现过失控的分组，文字由 advice 按数据生成
    rej_items = [it for it in items if (it.get("n_reject") or 0) > 0]
    rej_items.sort(key=lambda i: (-(i.get("n_reject") or 0), qc.group_key(i.get("group_name") or ""),
                                  i["item_code"], _lv_rank(i.get("level")),
                                  i.get("instrument") or ""))
    reject_items = []
    for k, it in enumerate(rej_items):
        s = advice.item_summary(it)
        s["chart_key"] = f"rj{k}"
        s["has_chart"] = (it.get("n") or 0) >= 3
        reject_items.append(s)

    # 比对类分析只在高级版算。基础版返回空结果：页面卡片、图任务、导出章节
    # 都读这两个字段，一处空掉三处同时不出现，且不会白跑一遍统计。
    if edition.is_pro():
        # 仪器间比对：同一项目同一水平出现在两台以上仪器上才比
        cmp = qc.inst_compare(items)
        inst_cmp = {**cmp, "summary": advice.cmp_summary(cmp)}

        # 试剂批间差：区间内换过批号的分组才比，判定口径与月报同一出口
        diff = qc.lot_diff_rows(items)
        lot_diff = {**diff, "summary": advice.lot_summary(diff)}
    else:
        inst_cmp = {"rows": [], "n_groups": 0, "n_insts": 0, "summary": {"text": ""}}
        lot_diff = {"rows": [], "summary": {"text": ""}}

    return {
        "ok": True,
        "months": months,
        "overview": ov,
        "monthly": monthly,
        "items": items,
        "events": analysis["events"],
        "lots": lots,
        "instruments": sorted({(it.get("instrument") or "") for it in items
                               if it.get("instrument")}),
        "reject_items": reject_items,
        "inst_cmp": inst_cmp,
        "lot_diff": lot_diff,
        "datasets": used_ds,
        "n_dup": n_dup,
        "narrative": _narrative(months, ov, monthly),
    }


def _narrative(months: list[str], ov: dict, monthly: list[dict]) -> str:
    span = f"{months[0]} ~ {months[-1]}" if len(months) > 1 else months[0]
    parts = [f"本次回顾覆盖 {span}，共 {len(months)} 个月份、{ov['total_points']} 个质控点、"
             f"{ov['n_items']} 个项目、{ov['n_instruments']} 台仪器。"]
    if ov.get("in_control_rate") is not None:
        parts.append(f"区间内在控率 {ov['in_control_rate']:.2f}%，"
                     f"{ov.get('n_reject_points', 0)} 个质控点被判失控，"
                     f"合计失控事件 {ov.get('n_reject_events', 0)} 起、"
                     f"1-2s 警告 {ov.get('n_warn_events', 0)} 次。")
    if ov.get("cv_ok_rate") is not None:
        parts.append(f"CV 达标率 {ov['cv_ok_rate']:.1f}%。")
    # 月度走向
    rates = [m for m in monthly if m["in_control_rate"] is not None]
    if len(rates) >= 3:
        first, last = rates[0], rates[-1]
        d = last["in_control_rate"] - first["in_control_rate"]
        if abs(d) < 0.5:
            parts.append("各月在控率基本持平。")
        elif d > 0:
            parts.append(f"在控率由 {first['in_control_rate']:.2f}% 升至 {last['in_control_rate']:.2f}%，"
                         f"整体稳定性改善。")
        else:
            parts.append(f"在控率由 {first['in_control_rate']:.2f}% 降至 {last['in_control_rate']:.2f}%，"
                         f"需关注是否存在系统性漂移或人员/试剂变动。")
    return "".join(parts)


# ---------------------------------------------------------------- 图表
def _fmt_month(m: str) -> str:
    return m[2:] if len(m) == 7 else m          # 26-09，横轴省地方


def trend_chart(item: dict, path: str | None = None) -> str:
    """月度趋势：上图均值随月变化（带 ±2s 带），下图 CV 与目标 CV 对比。"""
    by = item.get("by_month") or {}
    ms = [m for m in sorted(by) if by[m]["mean"] is not None]
    if len(ms) < 2:
        return ""
    means = [by[m]["mean"] for m in ms]
    cvs = [by[m]["cv"] for m in ms]
    tm, tsd = item.get("target_mean"), item.get("target_sd")

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6.4, 3.4), dpi=170,
                                   gridspec_kw={"height_ratios": [1.15, 1]})
    x = list(range(len(ms)))
    ax1.plot(x, means, "-o", color="#185FA5", linewidth=1.3, markersize=4, zorder=3)
    if tm is not None:
        ax1.axhline(tm, color="#5F5E5A", linewidth=0.9, zorder=1)
        if tsd:
            for k, col in ((2, "#EF9F27"), (3, "#E24B4A")):
                for s in (1, -1):
                    ax1.axhline(tm + s * k * tsd, color=col, linewidth=0.7, linestyle="--", zorder=1)
            lo, hi = tm - 3 * tsd, tm + 3 * tsd
            pad = (hi - lo) * 0.25
            y_lo, y_hi = min(min(means), lo) - pad, max(max(means), hi) + pad
            ax1.set_ylim(y_lo, y_hi)
    ax1.set_title(f"{item['item_name']} {item['level']}水平 · 月度均值趋势 · {item['instrument']}",
                  fontsize=8.5, pad=4)
    ax1.set_xticks(x)
    ax1.set_xticklabels([_fmt_month(m) for m in ms], fontsize=6.5)
    ax1.tick_params(axis="y", labelsize=6.5)
    ax1.grid(axis="y", color="#D3D1C7", linewidth=0.4, alpha=0.7)
    ax1.yaxis.set_major_locator(MaxNLocator(5))
    ax1.set_xlim(-0.35, len(ms) - 0.65)
    for s in ("top", "right"):
        ax1.spines[s].set_visible(False)

    tcv = item.get("target_cv") or 0
    ax2.plot(x, cvs, "-o", color="#1D9E75", linewidth=1.3, markersize=4, zorder=3)
    if tcv:
        ax2.axhline(tcv, color="#E24B4A", linewidth=0.8, linestyle="--", zorder=1)
        # 用 offset points 定位，既不压住虚线，也不会跑到坐标区外撑歪边距
        ax2.annotate(f"目标 CV {tcv}%", xy=(0.995, tcv), xycoords=ax2.get_yaxis_transform(),
                     xytext=(0, 4), textcoords="offset points",
                     fontsize=6.5, color="#E24B4A", va="bottom", ha="right")
    ys = [c for c in cvs if c is not None] + ([tcv] if tcv else [])
    if ys:
        lo, hi = min(ys), max(ys)
        pad = (hi - lo) * 0.18 or (abs(hi) * 0.2 or 1.0)
        ax2.set_ylim(min(0, lo - pad), hi + pad)
    ax2.set_title("CV% 月度变化", fontsize=8, pad=3)
    ax2.set_xticks(x)
    ax2.set_xticklabels([_fmt_month(m) for m in ms], fontsize=6.5)
    ax2.tick_params(axis="y", labelsize=6.5)
    ax2.grid(axis="y", color="#D3D1C7", linewidth=0.4, alpha=0.7)
    ax2.yaxis.set_major_locator(MaxNLocator(5))
    ax2.set_xlim(-0.35, len(ms) - 0.65)
    for s in ("top", "right"):
        ax2.spines[s].set_visible(False)

    fig.tight_layout(pad=0.6)
    path = path or os.path.join(CHART_DIR, f"hist_trend_{item['item_code']}_{item['level']}.png")
    fig.savefig(path)
    plt.close(fig)
    return path


def _safe(it: dict) -> str:
    """文件名用，避免项目代码里带路径分隔符。"""
    raw = f"{it['item_code']}_{it['level']}_{it['instrument']}"
    return raw.replace("/", "_").replace("\\", "_").replace(":", "_")


def _find_item(result: dict, code: str, level: str, instrument: str) -> dict | None:
    for it in result.get("items") or []:
        if (it["item_code"] == code and (it.get("level") or "") == (level or "")
                and (it.get("instrument") or "") == (instrument or "")):
            return it
    return None


# 质控水平的排列次序。低→中→高是检验科看图的习惯顺序，
# 直接按字符串排会变成「中、低、高」或者把「高」排到前面。
_LV_ORDER = {"低": 1, "中": 2, "高": 3}


def _lv_rank(level) -> tuple:
    """水平排序键：低=1 中=2 高=3，未标注/自定义水平统一排在本项目最后。"""
    s = (level or "").strip()
    if s in _LV_ORDER:
        return (0, _LV_ORDER[s], "")
    low = s.lower()
    for k, v in (("低", 1), ("low", 1), ("中", 2), ("mid", 2), ("normal", 2),
                 ("高", 3), ("high", 3)):
        if k in low:
            return (0, v, "")
    return (1, 0, s)


def chart_plan(result: dict, item_codes=None) -> list[dict]:
    """列出要出的图（不出图，只给任务）。顺序固定，便于前端按 key 逐张取。

    规则：
      - 合并 L-J：选中项目里有 3 个以上质控点的都出
      - 月度趋势：至少跨 2 个月才有意义

    排序按「项目」分块，不再跨项目按失控数混排 —— 原来混排会把同一项目的
    低/高水平甩到几十张图之外，看似毫无规律。现在：
      1. 项目之间：总失控数多的在前 → 总点数多的在前 → 项目代码
      2. 项目内部：先全部 L-J（低→中→高），再全部趋势图（低→中→高）
    这样同一项目的图始终连在一起，同一水平的 L-J 与趋势也相邻。
    """
    want = {x for x in (item_codes or []) if x}
    if not want:
        return []
    months_n = len(result.get("months") or [])
    items = result.get("items") or []
    pool = [i for i in items if i["item_code"] in want and i["n"] >= 3]
    if not pool:
        return []

    groups: dict[str, dict] = {}
    for it in pool:
        g = groups.setdefault(it["item_code"], {
            "code": it["item_code"], "name": it["item_name"],
            "n_reject": 0, "n": 0, "items": [],
        })
        g["n_reject"] += it.get("n_reject") or 0
        g["n"] += it.get("n") or 0
        g["items"].append(it)
    ordered = sorted(groups.values(), key=lambda g: (-g["n_reject"], -g["n"], g["code"]))

    lj_title = f"{months_n} 个月合并质控图" if months_n > 1 else "合并质控图"
    plan: list[dict] = []
    for g in ordered:
        # 组内：水平优先，同水平不同仪器再按仪器名，保证顺序稳定
        its = sorted(g["items"], key=lambda i: (_lv_rank(i.get("level")), i.get("instrument") or ""))
        tag = {"group_code": g["code"], "group": g["name"]}
        for it in its:
            plan.append({
                **tag,
                "key": f"lj{len(plan)}", "kind": "lj",
                "item_code": it["item_code"], "level": it.get("level") or "",
                "instrument": it.get("instrument") or "",
                "item_name": it["item_name"],
                "title": f"{it['item_name']}（{it.get('level') or '未标注'}）{lj_title}",
            })
        for it in its:
            if len(it.get("by_month") or {}) < 2:
                continue
            plan.append({
                **tag,
                "key": f"tr{len(plan)}", "kind": "trend",
                "item_code": it["item_code"], "level": it.get("level") or "",
                "instrument": it.get("instrument") or "",
                "item_name": it["item_name"],
                "title": f"{it['item_name']}（{it.get('level') or '未标注'}）月度趋势",
            })
    return plan


def render_chart(result: dict, task: dict, path: str | None = None) -> str:
    """按任务清单里的一条出图，返回 PNG 路径；数据不够时返回空串。"""
    os.makedirs(CHART_DIR, exist_ok=True)
    kind = task.get("kind")
    if kind == "cmp":
        return cmp_chart(result.get("inst_cmp") or {}, path)
    if kind == "lot":
        return lot_chart(result.get("lot_diff") or {}, path)
    it = _find_item(result, task["item_code"], task.get("level"), task.get("instrument"))
    if not it:
        return ""
    path = path or os.path.join(CHART_DIR, f"hist_{kind}_{_safe(it)}.png")
    if kind == "lj":
        return rp.lj_chart(it, path)
    if kind == "trend":
        return trend_chart(it, path)
    return ""


def reject_plan(result: dict) -> list[dict]:
    """失控项目小结要用的图：每个出现过失控的分组一张 L-J。

    与 chart_plan 分开的原因：chart_plan 只画「用户勾选的项目」，
    而小结是自动针对失控项目生成的 —— 一个项目都没勾（＝看全部）时
    chart_plan 是空的，小结却仍需要图。键前缀 rj 与 lj/tr 区分开，
    两套任务互不覆盖。
    """
    items = [i for i in (result.get("items") or [])
             if (i.get("n_reject") or 0) > 0 and (i.get("n") or 0) >= 3]
    items.sort(key=lambda i: (-(i.get("n_reject") or 0), qc.group_key(i.get("group_name") or ""),
                              i["item_code"], _lv_rank(i.get("level")),
                              i.get("instrument") or ""))
    plan = []
    for k, it in enumerate(items):
        plan.append({
            "key": f"rj{k}", "kind": "lj",
            "item_code": it["item_code"], "level": it.get("level") or "",
            "instrument": it.get("instrument") or "",
            "item_name": it["item_name"],
            "title": f"{it['item_name']}（{it.get('level') or '未标注'}）"
                     f"{it.get('instrument') or ''} 失控点分布",
        })
    return plan


def cmp_chart(cmp: dict, path: str | None = None) -> str:
    """仪器间比对图：横轴是「偏差 / 允许偏差」，1.0 是判定线。

    为什么不用原始偏差%做横轴：每个项目的允许值不同（钾 ±2%、肌酐 ±5.5%、
    自建项目按 2SD），画在一张图上没法共用一条判定线。除以各自的允许值后
    统一成「用掉了几成额度」，>1 即超限，一眼能看出哪些台需要处理。
    """
    rows = [r for r in (cmp.get("rows") or []) if r.get("allow_pct")]
    if not rows:
        return ""
    bars = []          # (标签, 比值, 实际偏差, 是否参考/超限)
    for r in rows:
        for s in r["segs"]:
            if s.get("ref") or s.get("diff_pct") is None:
                continue
            ratio = s["diff_pct"] / r["allow_pct"]
            lv = f"（{r['level']}）" if r.get("level") else ""
            bars.append((f"{r['item_name']}{lv} · {s['instrument']}",
                         ratio, s["diff_pct"], r["allow_pct"]))
    if not bars:
        return ""
    bars.sort(key=lambda b: b[1])          # 从上到下比值由小到大
    labels = [b[0] for b in bars]
    vals = [b[1] for b in bars]

    h = max(2.0, 0.30 * len(bars) + 1.2)
    fig, ax = plt.subplots(figsize=(6.4, min(h, 7.6)), dpi=170)
    y = list(range(len(bars)))
    colors = ["#E24B4A" if abs(v) > 1 else "#1D9E75" for v in vals]
    ax.barh(y, vals, color=colors, height=0.62, zorder=3)
    ax.axvline(0, color="#5F5E5A", linewidth=0.8, zorder=2)
    ax.axvline(1, color="#E24B4A", linewidth=0.9, linestyle="--", zorder=2)
    ax.axvline(-1, color="#E24B4A", linewidth=0.9, linestyle="--", zorder=2)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=7)
    ax.tick_params(axis="x", labelsize=6.5)
    ax.set_xlabel("偏差 / 允许偏差（±1.0 为判定线，>1 超限）", fontsize=7)
    ax.set_title(f"仪器间比对 · {len(rows)} 个项目 × 水平", fontsize=8.5, pad=5)
    span = max(max(abs(v) for v in vals), 1.15) * 1.25
    # 右侧留出一整列写数值，柱条与文字不重叠（40 行时挤在一起根本没法读）
    ax.set_xlim(-span, span * 1.92)
    ax.axvline(span * 1.02, color="#D3D1C7", linewidth=0.6, zorder=1)
    ax.set_xticks([t for t in ax.get_xticks() if -span <= t <= span])
    for i, (lb, v, pct, allow) in enumerate(bars):
        ax.annotate(f"{pct:+.2f}% / 允许 ±{allow:.2f}%",
                    xy=(span * 1.90, i), ha="right", va="center",
                    fontsize=6.2, color=("#A32D2D" if abs(v) > 1 else "#3A3A38"))
    ax.grid(axis="x", color="#D3D1C7", linewidth=0.4, alpha=0.7, zorder=1)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    fig.tight_layout(pad=0.6)
    path = path or os.path.join(CHART_DIR, "hist_cmp.png")
    fig.savefig(path)
    plt.close(fig)
    return path


def lot_chart(diff: dict, path: str | None = None) -> str:
    """试剂批间差图：横轴同样是「偏差 / 允许偏差」，1.0 是判定线。

    纵轴一个刻度是「一个批号的分段」，不是「一个项目」—— 同一项目换过两批
    就有两根柱子，正好看出是哪一批开始平移的。基准批次不画（它恒等于 0，
    画上去只是一条空柱），只在标签里保留，让人知道跟谁比。
    """
    rows = (diff or {}).get("rows") or []
    bars, n_na = [], 0
    for r in rows:
        if not r.get("allow_pct"):
            n_na += 1
            continue
        segs = [s for s in (r.get("segs") or []) if s.get("diff_pct") is not None]
        for s in segs:
            if s["diff_pct"] == 0:        # 基准段恒为 0，画上去只是一条空柱
                continue
            ratio = s["diff_pct"] / r["allow_pct"]
            lv = f"（{r['level']}）" if r.get("level") else ""
            inst = f" · {r['instrument']}" if r.get("instrument") else ""
            # 标签不带基准批号：matplotlib 的默认中文字体里没有 ←，会渲染成一条横线
            # 反而看不懂；「与各组首个批号比较」已写在轴标题里，逐条对应关系在表格里。
            bars.append((f"{r['item_name']}{lv}{inst} · {s['lot']}",
                         ratio, s["diff_pct"], r["allow_pct"]))
    if not bars:
        return ""
    # 一个项目换一次批就是一根柱子，全院三个月下来轻松上百根 —— 全画出来每根
    # 不到 2 像素，等于看不清。改为：超限的必画，其余按偏差绝对值补到 18 根，
    # 标题里写明「显示 X / 共 Y」，表格里仍是全量数据。
    TOP = 18
    bad = [b for b in bars if abs(b[1]) > 1]
    same = sorted((b for b in bars if abs(b[1]) <= 1), key=lambda b: -abs(b[1]))
    if len(bad) >= TOP:
        show = sorted(bad, key=lambda b: b[1])[:TOP]
    else:
        show = sorted(bad + same[:TOP - len(bad)], key=lambda b: b[1])
    n_all = len(bars)
    bars = show
    vals = [b[1] for b in bars]

    h = max(2.0, 0.32 * len(bars) + 1.2)
    fig, ax = plt.subplots(figsize=(6.4, min(h, 7.6)), dpi=170)
    y = list(range(len(bars)))
    colors = ["#E24B4A" if abs(v) > 1 else "#1D9E75" for v in vals]
    ax.barh(y, vals, color=colors, height=0.62, zorder=3)
    ax.axvline(0, color="#5F5E5A", linewidth=0.8, zorder=2)
    ax.axvline(1, color="#E24B4A", linewidth=0.9, linestyle="--", zorder=2)
    ax.axvline(-1, color="#E24B4A", linewidth=0.9, linestyle="--", zorder=2)
    ax.set_yticks(y)
    ax.set_yticklabels([b[0] for b in bars], fontsize=7)
    ax.tick_params(axis="x", labelsize=6.5)
    ax.set_xlabel("批间偏差 / 允许偏差（±1.0 为判定线，>1 超限；与每组首个批号比较）", fontsize=7)
    title = f"试剂批间差 · 显示 {len(bars)} / {n_all} 个换批分段（按偏差排序）"
    if n_na:
        title += f"（另 {n_na} 组无判定依据未画）"
    ax.set_title(title, fontsize=8.5, pad=5)
    span = max(max(abs(v) for v in vals), 1.15) * 1.25
    ax.set_xlim(-span, span * 1.92)
    ax.axvline(span * 1.02, color="#D3D1C7", linewidth=0.6, zorder=1)
    ax.set_xticks([t for t in ax.get_xticks() if -span <= t <= span])
    for i, (_lb, v, pct, allow) in enumerate(bars):
        ax.annotate(f"{pct:+.2f}% / 允许 ±{allow:.2f}%",
                    xy=(span * 1.90, i), ha="right", va="center",
                    fontsize=6.2, color=("#A32D2D" if abs(v) > 1 else "#3A3A38"))
    ax.grid(axis="x", color="#D3D1C7", linewidth=0.4, alpha=0.7, zorder=1)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    fig.tight_layout(pad=0.6)
    path = path or os.path.join(CHART_DIR, "hist_lot.png")
    fig.savefig(path)
    plt.close(fig)
    return path


def build_charts(result: dict, item_codes=None) -> list[dict]:
    """一次把清单里的图全画出来（导出、自检用）。界面走的是逐张懒加载。"""
    charts = []
    for task in chart_plan(result, item_codes):
        p = render_chart(result, task)
        if p:
            charts.append({**task, "path": p})
    return charts


# ---------------------------------------------------------------- 归档
def archive(month: str, note: str = "") -> dict:
    """把一个月的数据统计固化下来。归档不是复制原始数据，而是冻结口径：
    记下当月点数、项目数、涉及数据集与关键指标，日后即使原始行被删也能看出当时的结论。"""
    month = (month or "").strip()
    if len(month) != 7:
        raise ValueError("月份格式应为 YYYY-MM")
    rows, targets, used, _ = _pick_rows([month])
    if not rows:
        raise ValueError(f"{month} 没有质控数据，无法归档")
    analysis = qc.build_analysis(rows, targets)
    ov = analysis["overview"]
    store.archive_month(month, {
        "n_points": ov["total_points"],
        "n_items": ov["n_items"],
        "n_datasets": len(used),
        "datasets": used,
        "summary": {
            "in_control_rate": ov.get("in_control_rate"),
            "n_reject_events": ov.get("n_reject_events"),
            "n_warn_events": ov.get("n_warn_events"),
            "cv_ok_rate": ov.get("cv_ok_rate"),
            "n_instruments": ov.get("n_instruments"),
            "groups": ov.get("groups"),
        },
        "note": note,
    })
    return {"ok": True, "month": month, "n_points": ov["total_points"]}
