# -*- coding: utf-8 -*-
"""报告文案引擎：把统计数据翻译成检验科能直接用的书面语。

放在单独一层的原因：这些文字以前散在 report.py 里，靠固定几句话套，
换了月份、换了数据还是同一段话，评审时一眼就能看出是模板。这里改成
先看清数据特征（CV、失控构成、批号更换、同侧聚集、靶值来源），再选说法。

约定：所有函数只吃 analysis 的 items/events/overview，不碰数据库、不写文件，
便于单元测试与历史回顾复用。
"""
from __future__ import annotations

from . import aqs, edition

LEVEL_ORDER = {"低": 0, "中": 1, "高": 2, "未标注": 9}

_ITEM_DEFAULTS = {
    "item_code": "", "item_name": "", "level": "", "instrument": "", "unit": "",
    "n": 0, "calc_mean": None, "calc_sd": None, "calc_cv": None,
    "target_mean": None, "target_sd": None, "target_src": "", "target_cv": 0,
    "bias_pct": None, "cv_ok": True, "sd_ratio": None, "n_reject": 0,
    "reagent_lot": "", "lot": "", "points": [],
}


def _fix(items):
    """补齐字段。

    这些函数除了报告装配，还会被历史回顾和自检脚本调用，传进来的 item
    不一定带全 qc.build_analysis 的所有键；缺键直接 KeyError 会让整页白掉。
    """
    out = []
    for i in items or []:
        d = dict(_ITEM_DEFAULTS)
        d.update(i or {})
        out.append(d)
    return out


def _ov(ov):
    d = {"total_points": 0, "n_items": 0, "n_instruments": 0, "n_groups": 0,
         "in_control_rate": None, "cv_ok_rate": None, "n_reject_events": 0,
         "n_warn_events": 0, "n_reject_points": 0, "groups": []}
    d.update(ov or {})
    return d


def _mean(vals):
    return sum(vals) / len(vals) if vals else None


def _fmt(v, n=2):
    return f"{v:.{n}f}" if isinstance(v, (int, float)) else "-"


def _kinds(rule: str) -> set:
    """规则串可能是「2-2s/4-1s」这种叠加写法，逐条取内置的误差类型。"""
    from core import rules as rl
    out = set()
    for code in (rule or "").split("/"):
        k = rl.ERR_KIND.get(code.strip())
        if k:
            out.add(k)
    return out


def is_system_rule(rule: str) -> bool:
    return bool(_kinds(rule) & {"system", "both"})


def is_random_rule(rule: str) -> bool:
    return bool(_kinds(rule) & {"random", "both"})


# ---------------------------------------------------------------- 批号更换
def batch_changes(items: list[dict]) -> list[dict]:
    """找出试剂 / 质控品换批前后均值明显移动的项目。

    做法：把同一「仪器 × 项目 × 水平」的点按时间切开，批号一变就是新的一段；
    相邻两段各有 ≥3 点才比较，避免刚换批一两个点就被判成偏移。
    判据取 1.5 SD 与 3% 中较大者 —— 纯用百分比会让低浓度项目（如钾 3.8）误报，
    纯用 SD 又会把高浓度项目的真实漂移漏掉。
    """
    out = []
    for it in items:
        sd = it.get("target_sd") or it.get("calc_sd")
        for field, kind in (("reagent_lot", "试剂"), ("lot", "质控品")):
            pts = [p for p in it.get("points") or [] if (p.get(field) or "").strip()]
            if len(pts) < 6:
                continue
            segs: list[dict] = []
            for p in pts:
                k = (p.get(field) or "").strip()
                if not segs or segs[-1]["lot"] != k:
                    segs.append({"lot": k, "d": p.get("d") or "", "vals": []})
                segs[-1]["vals"].append(p["value"])
            for a, b in zip(segs, segs[1:]):
                if len(a["vals"]) < 3 or len(b["vals"]) < 3:
                    continue
                ma, mb = _mean(a["vals"]), _mean(b["vals"])
                if not ma or mb is None:
                    continue
                diff = mb - ma
                pct = diff / ma * 100.0
                limit = 0.03 * abs(ma)
                if sd:
                    limit = max(limit, 1.5 * sd)
                if abs(diff) < limit:
                    continue
                z = (diff / sd) if sd else None
                out.append({
                    "kind": kind, "item_code": it["item_code"], "item_name": it["item_name"],
                    "level": it["level"], "instrument": it["instrument"], "d": b["d"],
                    "before_lot": a["lot"], "after_lot": b["lot"],
                    "before_mean": ma, "after_mean": mb,
                    "diff": diff, "diff_pct": pct, "z_shift": z,
                    "n_before": len(a["vals"]), "n_after": len(b["vals"]),
                    "severity": "明显" if (z is not None and abs(z) >= 2) else "轻度",
                })
    out.sort(key=lambda x: (0 if x["severity"] == "明显" else 1, -abs(x["diff_pct"])))
    return out


def change_text(ch: dict) -> str:
    name = ch["item_name"]
    lv = f"（{ch['level']}水平）" if ch["level"] else ""
    return (f"{name}{lv}于 {ch['d'][5:]} 更换{ch['kind']}批号"
            f"（{ch['before_lot']} → {ch['after_lot']}），更换后均值由 "
            f"{ch['before_mean']:.2f} 变为 {ch['after_mean']:.2f}"
            f"（{ch['diff_pct']:+.1f}%"
            + (f"，约 {ch['z_shift']:+.1f}SD" if ch["z_shift"] is not None else "")
            + f"），偏移{ch['severity']}")


# ---------------------------------------------------------------- 概况
def overview_text(ov: dict, items: list[dict]) -> str:
    """一、本月质控工作概况。在统计口径说明之外，补一句最值得关注的项目。"""
    ov, items = _ov(ov), _fix(items)
    if not ov.get("total_points"):
        return "本月未导入有效的质控数据，无法进行质控情况分析。"
    parts = [
        f"本月共开展室内质控 {ov['total_points']} 次，覆盖 {ov['n_items']} 个项目、"
        f"{ov['n_instruments']} 台检测仪器（{('、'.join(ov.get('groups') or [])) or '未标注专业组'}）。"
    ]
    n_ev = ov.get("n_reject_events", 0)
    n_pt = ov.get("n_reject_points", 0)
    n_cross = ov.get("n_cross_events", 0)
    if ov.get("in_control_rate") is not None:
        tail = f"，其中 {n_cross} 起为同批跨水平判定" if n_cross else ""
        parts.append(
            f"按「{ov.get('rule_name') or 'Westgard 多规则'}」判定，在控率 {ov['in_control_rate']:.2f}%，"
            f"共 {n_pt} 个质控点被判失控{tail}"
            f"（合计失控事件 {n_ev} 起），1-2s 警告 {ov.get('n_warn_events', 0)} 次。"
        )
    if ov.get("cv_ok_rate") is not None:
        parts.append(f"变异系数达标率 {ov['cv_ok_rate']:.1f}%（{aqs.basis_note()}）。")

    # 补一句具体结论：最差 CV、偏差最大的项目，比笼统说"运行平稳"有用
    worst = sorted([i for i in items if i.get("calc_cv") is not None and i["n"] >= 10],
                   key=lambda x: -x["calc_cv"])
    if worst and not worst[0]["cv_ok"]:
        w = worst[0]
        parts.append(f"其中{w['item_name']}（{w['level']}水平）CV 达 {w['calc_cv']:.2f}%，"
                     f"高于目标值 {w['target_cv']}%，为本月精密度最薄弱环节。")
    worst_bias = sorted([i for i in items if i.get("bias_pct") is not None],
                        key=lambda x: -abs(x["bias_pct"]))
    if worst_bias and abs(worst_bias[0]["bias_pct"]) >= 5:
        w = worst_bias[0]
        parts.append(f"{w['item_name']}（{w['level']}水平）均值较靶值偏离 {w['bias_pct']:+.1f}%，"
                     f"提示存在系统偏差，已列入本月风险评估。")
    if n_ev == 0:
        parts.append("本月未发生失控事件，检测系统运行稳定。")
    return "".join(parts)


# ---------------------------------------------------------------- 存在问题
def problem_lines(items, events, ov, changes) -> str:
    """六、存在问题与风险评估。按严重程度排，每条都带具体项目与数值。"""
    items, ov, events, changes = _fix(items), _ov(ov), events or [], changes or []
    ps: list[str] = []

    bad_cv = sorted([i for i in items if not i["cv_ok"] and i["n"] >= 10 and i.get("calc_cv") is not None],
                    key=lambda x: -x["calc_cv"])
    if bad_cv:
        txt = "、".join(f"{i['item_name']}（{i['level']}水平）CV {i['calc_cv']:.2f}%（目标 {i['target_cv']}%）"
                       for i in bad_cv[:4])
        more = f" 等 {len(bad_cv)} 个分组" if len(bad_cv) > 4 else ""
        ps.append(f"{txt} 等分组精密度超出科室质量目标，存在结果离散度增大、复测率上升的风险。")

    if changes:
        seg = "；".join(change_text(c) for c in changes[:4])
        more = f"，另有 {len(changes) - 4} 处批号更换需一并核查" if len(changes) > 4 else ""
        ps.append(f"批号更换后结果出现偏移：{seg}{more}。批间差异若未做比对与靶值转移，"
                  f"会造成该时间段结果系统性偏高或偏低，需评估对已发报告的影响。")

    rej = [e for e in events if e["kind"] == "reject"]
    if rej:
        sys_n = sum(1 for e in rej if is_system_rule(e["rule"]))
        rnd_n = sum(1 for e in rej if is_random_rule(e["rule"]))
        kind_txt = []
        if sys_n:
            kind_txt.append(f"系统误差类 {sys_n} 起")
        if rnd_n:
            kind_txt.append(f"随机误差类 {rnd_n} 起")
        r4 = any("R-4s" in (e["rule"] or "") for e in rej)
        ps.append(f"本月判定失控 {len(rej)} 起（{'，'.join(kind_txt) or '未分类'}），"
                  f"反映试剂批间差异、校准状态与操作规范仍是主要风险点"
                  + ("；其中 R-4s 提示同批不同水平间离散度增大，需关注加样与混匀环节。" if r4 else "。"))

    # 同侧聚集：不触发规则但预示系统偏移
    same_side = []
    for i in items:
        zs = [p["z"] for p in i["points"] if p.get("z") is not None]
        if len(zs) >= 10:
            pos = sum(1 for z in zs if z > 0)
            if max(pos, len(zs) - pos) / len(zs) >= 0.85:
                same_side.append((i, pos, len(zs)))
    if same_side:
        i, pos, n = same_side[0]
        ps.append(f"{i['item_name']}（{i['level']}水平）{n} 个质控点中 {max(pos, n - pos)} 点"
                  f"位于靶值同侧，虽未触发失控规则，但呈系统性偏移趋势，"
                  f"存在校准漂移或试剂批间差异的潜在风险。")

    few = [i for i in items if i["n"] < 10]
    if few:
        ps.append(f"{len(few)} 个质控分组本月质控次数不足 10 次"
                  f"（{'、'.join(sorted({i['item_name'] for i in few})[:5])}"
                  f"{'等' if len({i['item_name'] for i in few}) > 5 else ''}），"
                  f"统计结果代表性有限，难以支撑精密度评价。")

    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month:
        ps.append(f"{n_month} 个质控分组未取得设定靶值，暂按本月实测值推算，"
                  f"该靶值会随本月数据波动，控制限与实际精密度可能不匹配。")

    if not ps:
        ps.append("本月各项质控指标均满足要求，未发现明显质控缺陷，检测系统处于稳定受控状态。")
    return "\n".join(f"{n}. {t}" for n, t in enumerate(ps, 1))


# ---------------------------------------------------------------- CAPA
def capa_rows(items, events, ov, changes, due: str = "下月 10 日前") -> list[list[str]]:
    """七、纠正与预防措施：按本月实际问题预填，责任人与时限留可改的默认值。

    只预填「问题 + 措施 + 验证」三列，责任人写「质控负责人」占位，
    时限按科室习惯写下月 10 日前 —— 这三格一定要人工确认，不能当成系统结论。
    """
    items, events, changes = _fix(items), events or [], changes or []
    rows: list[list[str]] = []
    rej = [e for e in events if e["kind"] == "reject"]

    if rej:
        sys_n = sum(1 for e in rej if is_system_rule(e["rule"]))
        rnd_n = sum(1 for e in rej if is_random_rule(e["rule"]))
        tail = "，".join(x for x in (f"系统误差 {sys_n} 起" if sys_n else "",
                                     f"随机误差 {rnd_n} 起" if rnd_n else "") if x)
        rows.append([
            f"本月发生质控失控 {len(rej)} 起（{tail}）",
            "按失控处理 SOP 逐条排查：核查质控品复溶与保存、试剂批号与效期、定标状态、"
            "仪器加样与光路，复测在控后方可恢复检测并审核发布报告",
            "质控负责人", due,
            "复测 3 次在控并留存原始记录，下月质控数据中该项目不再触发同类规则",
        ])

    bad_cv = [i for i in items if not i["cv_ok"] and i["n"] >= 10 and i.get("calc_cv") is not None]
    if bad_cv:
        names = "、".join(sorted({i["item_name"] for i in bad_cv})[:5])
        rows.append([
            f"{names} 等项目 CV 超出目标值（最高 {max(i['calc_cv'] for i in bad_cv):.2f}%）",
            "复核校准曲线与试剂批号，检查加样系统精度；上述项目增加至每日双水平质控，"
            "连续观察 1 周后再评估是否恢复常规频次",
            "质控负责人", due,
            "连续 1 周 CV 回落至目标值以内，质控图无同侧聚集",
        ])

    if changes:
        c0 = changes[0]
        rows.append([
            f"{c0['item_name']} 等 {len(changes)} 处换批后结果偏移（最大 {max(abs(c['diff_pct']) for c in changes):.1f}%）",
            "规范试剂与质控品换批流程：换批前用新旧批号平行测定 5 例患者样本做批间比对，"
            "偏差不超过允许标准（WS/T 允许偏倚，未收录时按 1/4 TEa）方可启用；新批号质控品按实测累积值重新确认靶值与 SD",
            "专业组长", due,
            "批间比对记录归档，换批后连续 5 天质控在控，靶值转移记录可追溯",
        ])

    same_side = [i for i in items
                 if len([p for p in i["points"] if p.get("z") is not None]) >= 10
                 and max(sum(1 for p in i["points"] if (p.get("z") or 0) > 0),
                         len([p for p in i["points"] if p.get("z") is not None])
                         - sum(1 for p in i["points"] if (p.get("z") or 0) > 0))
                 / len([p for p in i["points"] if p.get("z") is not None]) >= 0.85]
    if same_side and len(rows) < 4:
        rows.append([
            f"{same_side[0]['item_name']} 等 {len(same_side)} 个分组质控点持续偏于靶值一侧",
            "重新定标并做校准验证，核对试剂批号与反应杯状态，必要时联系厂家工程师做光路与加样精度检查",
            "仪器管理员", due,
            "复测 5 个浓度水平校准验证通过，质控点恢复正常随机分布",
        ])

    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month and len(rows) < 5:
        rows.append([
            f"{n_month} 个质控分组使用本月推算靶值，控制限尚未固定",
            "按新批号质控品实测数据累积靶值与 SD，至少累积 20 个数据点后转为实验室累积值，"
            "并在 LIS/中间件中同步更新",
            "质控负责人", due,
            "累积满 3 个月后靶值与设定 SD 固定，且与厂家参考值偏差在可接受范围",
        ])

    few = [i for i in items if i["n"] < 10]
    if few and len(rows) < 5:
        rows.append([
            f"{len(few)} 个质控分组本月质控次数不足 10 次",
            "调整质控频次：稳定项目每日至少 1 次，新批号、更换试剂或维修后加密至每日双水平",
            "专业组长", due,
            "下月质控次数达到计划要求，质控记录完整可追溯",
        ])

    while len(rows) < 3:      # 表格至少给三行，避免用户面对空白模板无从下手
        rows.append(["", "", "", "", ""])
    return rows[:6]


# ---------------------------------------------------------------- 计划与总结
def plan_lines(items, ov, changes, events=None) -> str:
    """八、下月质控工作计划。按本月暴露的问题排序，问题多则条目多。"""
    items, ov, changes, events = _fix(items), _ov(ov), changes or [], events or []
    plan: list[str] = []
    bad_cv = sorted([i for i in items if not i["cv_ok"] and i["n"] >= 10],
                    key=lambda x: -(x.get("calc_cv") or 0))
    if bad_cv:
        names = "、".join(sorted({i["item_name"] for i in bad_cv})[:5])
        plan.append(f"对 CV 超目标的 {names} 增加质控频次至每日双水平，连续监测 1 个月。")
    if changes:
        plan.append("规范试剂与质控品换批流程：换批前完成 5 例患者样本批间比对，"
                    "偏差不超过允许标准（WS/T 允许偏倚，未收录时按 1/4 TEa）方可启用，比对记录纳入科室质量档案。")
    if any(e["kind"] == "reject" for e in (events or [])):
        plan.append("针对本月失控项目开展专项培训，重点讲解 2-2s、R-4s 的识别与处置流程。")
    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month:
        plan.append(f"继续累积 {n_month} 个新批号质控分组的实测数据，3 个月后固定靶值与 SD。")
    if ov.get("n_warn_events", 0) > 0:
        plan.append("关注 1-2s 警告集中的项目，结合质控图趋势判断是否存在系统偏移，必要时提前干预。")
    plan.append("每月开展一次质控数据回顾，统计失控原因分布并纳入科室质量分析会。")
    plan.append("持续跟踪本月 CAPA 措施落实情况，并在下月质控报告中评价有效性。")
    return "\n".join(f"{n}. {t}" for n, t in enumerate(plan[:6], 1))


def summary_text(ov, items, events) -> str:
    """九、总结。按在控率与失控构成给出不同结论，不用一句通用话套到底。"""
    ov, items, events = _ov(ov), _fix(items), events or []
    if not ov.get("total_points"):
        return "本月未导入有效质控数据。"
    rate = ov.get("in_control_rate") or 0
    head = (f"本月检验科室内质控共完成检测 {ov['total_points']} 次，覆盖 {ov['n_items']} 个项目、"
            f"{ov['n_instruments']} 台仪器，在控率 {rate:.2f}%，"
            f"CV 达标率 {ov.get('cv_ok_rate') or 0:.1f}%。")
    rej = [e for e in events if e["kind"] == "reject"]
    if not rej:
        body = ("本月未发生失控事件，质控图呈随机分布，检测系统精密度与正确度均满足质量目标要求。")
    elif rate >= 98:
        body = (f"本月发生失控事件 {len(rej)} 起，均在发现后完成原因排查与纠正，复测在控后恢复检测，"
                f"未对报告质量造成实质影响。整体检测系统运行平稳。")
    else:
        body = (f"本月发生失控事件 {len(rej)} 起，在控率 {rate:.2f}%，低于科室质量目标，"
                f"暴露出试剂批间差异与操作规范性方面的薄弱环节，已通过 CAPA 制定针对性改进措施。")
    tail = "下月将重点落实上述措施，持续跟踪关键项目质控趋势，保障检验结果准确可靠。"
    return head + body + tail


# ---------------------------------------------------------------- 历史回顾质控总结
def history_summary(result: dict) -> dict:
    """历史回顾页的「质控总结」，针对所选月份区间 + 项目动态生成四段文字。

    与月报的九段式不同，这里只给四段便于快速成文的结构：
      overview —— 概况总结（区间范围、体量、在控率/CV 达标率与走向）
      problem  —— 常见问题（CV 超限、换批偏移、失控构成、同侧聚集、质控次数不足）
      action   —— 修正措施（针对上述问题的 CAPA，责任人/时限占位待确认）
      plan     —— 未来计划（下一阶段的改进方向）

    措辞统一用「所选区间 / 回顾区间」，避免跨月回顾时出现「本月」这种单月口吻。
    只在 history.analyze 成功后有数据时调用；数据为空时返回空字符串四件套。
    """
    if not result or not result.get("ok"):
        return {"overview": "", "problem": "", "action": "", "plan": ""}
    months = result.get("months") or []
    ov = _ov(result.get("overview"))
    items = _fix(result.get("items"))
    events = result.get("events") or []
    monthly = result.get("monthly") or []
    changes = batch_changes(items)

    span = f"{months[0]} ~ {months[-1]}" if len(months) > 1 else (months[0] if months else "")

    overview = _hist_overview(span, months, ov, monthly)
    problem = _hist_problem(items, events, ov, changes)
    action = _hist_action(items, events, changes)
    plan = _hist_plan(items, ov, changes, events)
    return edition.neutralize({"overview": overview, "problem": problem,
                               "action": action, "plan": plan})


def _hist_overview(span: str, months: list, ov: dict, monthly: list[dict]) -> str:
    if not ov.get("total_points"):
        return "所选区间内未导入有效的质控数据。"
    parts = [
        f"回顾区间 {span}，共 {len(months)} 个月份，累计开展室内质控 {ov['total_points']} 次，"
        f"覆盖 {ov['n_items']} 个项目、{ov['n_instruments']} 台仪器"
        f"（{('、'.join(ov.get('groups') or [])) or '未标注专业组'}）。"
    ]
    if ov.get("in_control_rate") is not None:
        n_ev = ov.get("n_reject_events", 0)
        n_pt = ov.get("n_reject_points", 0)
        n_cross = ov.get("n_cross_events", 0)
        tail = f"，其中 {n_cross} 起为同批跨水平判定" if n_cross else ""
        parts.append(
            f"区间整体在控率 {ov['in_control_rate']:.2f}%，共 {n_pt} 个质控点被判失控{tail}"
            f"（合计失控事件 {n_ev} 起），1-2s 警告 {ov.get('n_warn_events', 0)} 次。"
        )
    if ov.get("cv_ok_rate") is not None:
        parts.append(f"CV 达标率 {ov['cv_ok_rate']:.1f}%（{aqs.basis_note()}）。")
    # 区间走向：至少 2 个月才有意义
    rates = [m for m in monthly if m.get("in_control_rate") is not None]
    if len(rates) >= 2:
        first, last = rates[0], rates[-1]
        d = last["in_control_rate"] - first["in_control_rate"]
        if abs(d) < 0.5:
            parts.append("各月在控率基本持平，运行较为稳定。")
        elif d > 0:
            parts.append(f"在控率由 {first['in_control_rate']:.2f}% 升至 {last['in_control_rate']:.2f}%，"
                         f"整体稳定性趋于改善。")
        else:
            parts.append(f"在控率由 {first['in_control_rate']:.2f}% 降至 {last['in_control_rate']:.2f}%，"
                         f"需关注是否存在系统性漂移或人员/试剂变动。")
    if ov.get("n_reject_events", 0) == 0:
        parts.append("区间内未发生失控事件，检测系统运行稳定。")
    return "".join(parts)


def _hist_problem(items, events, ov, changes) -> str:
    items, ov, events, changes = _fix(items), _ov(ov), events or [], changes or []
    ps: list[str] = []

    bad_cv = sorted([i for i in items if not i["cv_ok"] and i["n"] >= 10 and i.get("calc_cv") is not None],
                    key=lambda x: -x["calc_cv"])
    if bad_cv:
        txt = "、".join(f"{i['item_name']}（{i['level']}水平）CV {i['calc_cv']:.2f}%（目标 {i['target_cv']}%）"
                       for i in bad_cv[:4])
        more = f" 等 {len(bad_cv)} 个分组" if len(bad_cv) > 4 else ""
        ps.append(f"{txt}{more}精密度超出科室质量目标，存在结果离散度增大、复测率上升的风险。")

    if changes:
        seg = "；".join(change_text(c) for c in changes[:4])
        more = f"，另有 {len(changes) - 4} 处批号更换需一并核查" if len(changes) > 4 else ""
        ps.append(f"批号更换后结果出现偏移：{seg}{more}。批间差异若未做比对与靶值转移，"
                  f"会造成该时间段结果系统性偏高或偏低，需评估对已发报告的影响。")

    rej = [e for e in events if e["kind"] == "reject"]
    if rej:
        sys_n = sum(1 for e in rej if is_system_rule(e["rule"]))
        rnd_n = sum(1 for e in rej if is_random_rule(e["rule"]))
        kind_txt = []
        if sys_n:
            kind_txt.append(f"系统误差类 {sys_n} 起")
        if rnd_n:
            kind_txt.append(f"随机误差类 {rnd_n} 起")
        r4 = any("R-4s" in (e["rule"] or "") for e in rej)
        ps.append(f"区间内判定失控 {len(rej)} 起（{'，'.join(kind_txt) or '未分类'}），"
                  f"反映试剂批间差异、校准状态与操作规范仍是主要风险点"
                  + ("；其中 R-4s 提示同批不同水平间离散度增大，需关注加样与混匀环节。" if r4 else "。"))

    # 同侧聚集：不触发规则但预示系统偏移
    same_side = []
    for i in items:
        zs = [p["z"] for p in i["points"] if p.get("z") is not None]
        if len(zs) >= 10:
            pos = sum(1 for z in zs if z > 0)
            if max(pos, len(zs) - pos) / len(zs) >= 0.85:
                same_side.append((i, pos, len(zs)))
    if same_side:
        i, pos, n = same_side[0]
        ps.append(f"{i['item_name']}（{i['level']}水平）{n} 个质控点中 {max(pos, n - pos)} 点"
                  f"位于靶值同侧，虽未触发失控规则，但呈系统性偏移趋势。")

    few = [i for i in items if i["n"] < 10]
    if few:
        ps.append(f"{len(few)} 个质控分组区间内质控次数不足 10 次"
                  f"（{'、'.join(sorted({i['item_name'] for i in few})[:5])}"
                  f"{'等' if len({i['item_name'] for i in few}) > 5 else ''}），"
                  f"统计结果代表性有限，难以支撑精密度评价。")

    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month:
        ps.append(f"{n_month} 个质控分组未取得设定靶值，暂按实测值推算，"
                  f"该靶值会随数据波动，控制限与实际精密度可能不匹配。")

    if not ps:
        ps.append("区间内各项质控指标均满足要求，未发现明显质控缺陷，检测系统处于稳定受控状态。")
    return "\n".join(f"{n}. {t}" for n, t in enumerate(ps, 1))


def _hist_action(items, events, changes) -> str:
    """修正措施：针对区间内暴露的问题逐条给出 CAPA，责任人/时限占位待人工确认。"""
    items, events, changes = _fix(items), events or [], changes or []
    due = "下月 10 日前"
    lines: list[str] = []

    rej = [e for e in events if e["kind"] == "reject"]
    if rej:
        sys_n = sum(1 for e in rej if is_system_rule(e["rule"]))
        rnd_n = sum(1 for e in rej if is_random_rule(e["rule"]))
        tail = "，".join(x for x in (f"系统误差 {sys_n} 起" if sys_n else "",
                                     f"随机误差 {rnd_n} 起" if rnd_n else "") if x)
        lines.append(
            f"区间内发生质控失控 {len(rej)} 起（{tail}）：按失控处理 SOP 逐条排查，"
            f"核查质控品复溶与保存、试剂批号与效期、定标状态、仪器加样与光路，"
            f"复测在控后方可恢复检测并审核发布报告"
            f"（责任人 质控负责人，时限 {due}；验证：复测 3 次在控并留存原始记录）。"
        )

    bad_cv = [i for i in items if not i["cv_ok"] and i["n"] >= 10 and i.get("calc_cv") is not None]
    if bad_cv:
        names = "、".join(sorted({i["item_name"] for i in bad_cv})[:5])
        lines.append(
            f"{names} 等项目 CV 超出目标值（最高 {max(i['calc_cv'] for i in bad_cv):.2f}%）："
            f"复核校准曲线与试剂批号，检查加样系统精度；上述项目增加至每日双水平质控，"
            f"连续观察 1 周后再评估是否恢复常规频次"
            f"（责任人 质控负责人，时限 {due}；验证：连续 1 周 CV 回落至目标值以内）。"
        )

    if changes:
        c0 = changes[0]
        lines.append(
            f"{c0['item_name']} 等 {len(changes)} 处换批后结果偏移（最大 {max(abs(c['diff_pct']) for c in changes):.1f}%）："
            f"规范试剂与质控品换批流程，换批前用新旧批号平行测定 5 例患者样本做批间比对，"
            f"偏差不超过允许标准（WS/T 允许偏倚，未收录时按 1/4 TEa）方可启用；新批号质控品按实测累积值重新确认靶值与 SD"
            f"（责任人 专业组长，时限 {due}；验证：批间比对记录归档，靶值转移记录可追溯）。"
        )

    same_side = [i for i in items
                 if len([p for p in i["points"] if p.get("z") is not None]) >= 10
                 and max(sum(1 for p in i["points"] if (p.get("z") or 0) > 0),
                         len([p for p in i["points"] if p.get("z") is not None])
                         - sum(1 for p in i["points"] if (p.get("z") or 0) > 0))
                 / len([p for p in i["points"] if p.get("z") is not None]) >= 0.85]
    if same_side:
        lines.append(
            f"{same_side[0]['item_name']} 等 {len(same_side)} 个分组质控点持续偏于靶值一侧："
            f"重新定标并做校准验证，核对试剂批号与反应杯状态，必要时联系厂家工程师做光路与加样精度检查"
            f"（责任人 仪器管理员，时限 {due}；验证：复测校准验证通过，质控点恢复正常随机分布）。"
        )

    if not lines:
        lines.append("区间内未发现需要纠正的问题，继续按现有质控方案执行并做好日常记录。")
    return "\n".join(f"{n}. {t}" for n, t in enumerate(lines, 1))


def _hist_plan(items, ov, changes, events) -> str:
    """未来计划：沿用 plan_lines 的条目，把「下月」统一改成「下一阶段」。"""
    items, ov, changes, events = _fix(items), _ov(ov), changes or [], events or []
    plan: list[str] = []
    bad_cv = sorted([i for i in items if not i["cv_ok"] and i["n"] >= 10],
                    key=lambda x: -(x.get("calc_cv") or 0))
    if bad_cv:
        names = "、".join(sorted({i["item_name"] for i in bad_cv})[:5])
        plan.append(f"对 CV 超目标的 {names} 增加质控频次至每日双水平，连续监测 1 个月。")
    if changes:
        plan.append("规范试剂与质控品换批流程：换批前完成 5 例患者样本批间比对，"
                    "偏差不超过允许标准（WS/T 允许偏倚，未收录时按 1/4 TEa）方可启用，比对记录纳入科室质量档案。")
    if any(e["kind"] == "reject" for e in (events or [])):
        plan.append("针对失控项目开展专项培训，重点讲解 2-2s、R-4s 的识别与处置流程。")
    n_month = sum(1 for i in items if i["target_src"] == "month")
    if n_month:
        plan.append(f"继续累积 {n_month} 个新批号质控分组的实测数据，3 个月后固定靶值与 SD。")
    if ov.get("n_warn_events", 0) > 0:
        plan.append("关注 1-2s 警告集中的项目，结合质控图趋势判断是否存在系统偏移，必要时提前干预。")
    plan.append("持续跟踪各项改进措施落实情况，并在下一阶段质控回顾中评价有效性。")
    return "\n".join(f"{n}. {t}" for n, t in enumerate(plan[:6], 1))


# ---------------------------------------------------------------- 失控项目小结
def _level_text(it: dict) -> str:
    lv = (it.get("level") or "").strip()
    return f"{lv}水平" if lv else ""


def _day_list(days, limit: int = 6) -> str:
    """日期列表压成「09-12、09-18 等 5 天」这种写法。"""
    uniq = sorted({d for d in days if d})
    if not uniq:
        return ""
    short = [d[5:] if len(d) >= 10 else d for d in uniq]
    if len(short) <= limit:
        return "、".join(short)
    return "、".join(short[:limit]) + f" 等 {len(short)} 天"


def item_summary(it: dict) -> dict:
    """单个「项目 × 水平 × 仪器」的失控分析小结（历史回顾页用）。

    只对所选区间出现过失控的分组调用。文字全部由数据推出来：
    均值与靶值的偏差、CV 与目标 CV、失控点的日期与规则、误差类型，
    再据此给一句处置方向；没有失控的点不会被凑进这段话里。
    """
    it = _fix([it])[0]
    name = it["item_name"] or it["item_code"]
    lv, inst = _level_text(it), it.get("instrument") or ""
    who = f"{inst} " if inst else ""
    n = it["n"] or 0
    pts = it.get("points") or []
    rej = [p for p in pts if p.get("status") == "reject"]
    warn = [p for p in pts if p.get("status") == "warn"]

    head = f"区间内{who}{name}{lv}共质控 {n} 次"
    bits = []
    if it.get("calc_mean") is not None and it.get("target_mean"):
        bits.append(f"均值 {it['calc_mean']:.2f}（靶值 {it['target_mean']:.2f}，"
                    f"偏差 {it['bias_pct']:+.1f}%）" if it.get("bias_pct") is not None
                    else f"均值 {it['calc_mean']:.2f}（靶值 {it['target_mean']:.2f}）")
    if it.get("calc_cv") is not None:
        bits.append(f"CV {it['calc_cv']:.2f}%（目标 {it['target_cv']}%，"
                    f"{'达标' if it.get('cv_ok') else '超限'}）")
    text = head + ("，" + "，".join(bits) if bits else "") + "。"

    if rej:
        days = _day_list([p.get("d") for p in rej])
        rules = sorted({r for p in rej for r in (p.get("rules") or [])})
        sys_err = any(is_system_rule(r) for r in rules)
        rnd_err = any(is_random_rule(r) for r in rules)
        if sys_err and not rnd_err:
            kind_txt = "以系统误差为主"
        elif rnd_err and not sys_err:
            kind_txt = "以随机误差为主"
        elif sys_err and rnd_err:
            kind_txt = "系统误差与随机误差并存"
        else:
            kind_txt = "误差类型需结合质控图判断"
        text += (f"其中 {len(rej)} 个质控点被判失控"
                 + (f"，出现在 {days}" if days else "")
                 + (f"，触发 {' / '.join(rules)}" if rules else "")
                 + f"，{kind_txt}。")
        if warn:
            text += f"另有 {len(warn)} 次 1-2s 警告，需结合趋势判断是否为失控前兆。"
    else:
        text += f"区间内未发生失控，出现 {len(warn)} 次 1-2s 警告。" if warn else "区间内未发生失控。"

    # 处置方向：按数据特征选一句，不套模板
    advice = []
    if rej:
        all_rules = [r for p in rej for r in (p.get("rules") or [])]
        sys_err = any(is_system_rule(r) for r in all_rules)
        rnd_err = any(is_random_rule(r) for r in all_rules)
        if sys_err:
            advice.append("存在系统误差成分，优先核查校准曲线、试剂批号与参数设置")
        if rnd_err or not all_rules:
            advice.append("存在随机误差成分，重点检查加样精度、混匀与光路状态")
        if len(rej) >= 3 and len({(p.get("d") or "")[:7] for p in rej}) > 1:
            advice.append("失控跨月反复出现，建议连同该项目的校准与质控品批号一并追溯")
    if abs(it.get("bias_pct") or 0) >= 5:
        advice.append(f"均值较靶值偏离 {it['bias_pct']:+.1f}%，提示存在系统性偏倚")
    if it.get("calc_cv") is not None and not it.get("cv_ok"):
        advice.append(f"CV 超出目标 {it['target_cv']}%，精密度需改善")
    if len(it.get("reagent_lots") or []) >= 2:
        advice.append("区间内更换过试剂批号，需确认批间差是否已消化")
    if advice:
        text += "建议：" + "；".join(advice[:3]) + "。"

    return {
        "text": text,
        "item_code": it["item_code"], "item_name": name, "level": it.get("level") or "",
        "instrument": inst, "unit": it.get("unit") or "",
        "n": n, "n_reject": len(rej), "n_warn": len(warn),
        "days": _day_list([p.get("d") for p in rej], 20),
        "rules": sorted({r for p in rej for r in (p.get("rules") or [])}),
        "bias_pct": it.get("bias_pct"), "calc_cv": it.get("calc_cv"),
        "target_cv": it.get("target_cv"), "cv_ok": bool(it.get("cv_ok")),
    }


def cmp_summary(cmp: dict) -> dict:
    """仪器间比对的分析小结。

    文字只讲三件事：比了几组、哪些通过、哪些超限及其差值；
    判定依据统一取 allow_bias 的结论（WS/T 允许偏倚 → TEa/4 → 靶值 2SD）。
    """
    rows = (cmp or {}).get("rows") or []
    if not rows:
        return {"text": "所选区间没有两个以上仪器同时开展的项目，未进行仪器间比对。",
                "rows": [], "n_ok": 0, "n_bad": 0}
    ok = [r for r in rows if r.get("ok")]
    bad = [r for r in rows if r.get("ok") is False]
    na = [r for r in rows if r.get("ok") is None]
    srcs = sorted({r["allow_src"] for r in rows if r.get("allow_src")})
    n_inst = len({s["instrument"] for r in rows for s in r["segs"]})

    text = (f"所选区间共有 {len(rows)} 个「项目 × 水平」在 {n_inst} 台仪器上同时开展，"
            f"以点数最多的仪器为参考逐台比对，判定依据为{'、'.join(srcs)}。")
    if ok:
        text += f"其中 {len(ok)} 组各台偏差均在允许范围内（{'、'.join(sorted({r['item_name'] for r in ok})[:6])}），结果可互认。"
    if bad:
        detail = []
        for r in bad:
            for s in r["segs"]:
                if s.get("ref") or s.get("diff_pct") is None:
                    continue
                detail.append(f"{r['item_name']}{_level_text(r)}的 {s['instrument']} 与 "
                              f"{r['ref_inst']} 相差 {s['diff_pct']:+.2f}%"
                              f"（允许 ±{r['allow_pct']:.2f}%）")
        text += (f"{len(bad)} 组超出允许范围：" + "；".join(detail[:4]) +
                 "。提示两台结果不能直接互认，建议用新鲜患者样本做比对，"
                 "并按比对结果校准或调整参数后复测。")
    if na:
        text += f"另有 {len(na)} 组因缺乏靶值 SD 或标准未收录且无设定 SD，暂无法判定。"
    return {"text": text, "n_ok": len(ok), "n_bad": len(bad), "n_na": len(na),
            "n_groups": len(rows), "n_insts": n_inst, "srcs": srcs}


def lot_summary(diff: dict) -> dict:
    """试剂批间差的分析小结（历史回顾页用）。

    只讲四件事：换了多少组、以什么为基准、哪些在允许内、哪些超限以及超多少。
    判定依据与月报的「试剂批间差分析」同一出口（aqs.allow_bias 三层优先级），
    两处不会出现同一组数据一边合格一边超限。
    """
    rows = (diff or {}).get("rows") or []
    if not rows:
        return {"text": "所选区间各项目的试剂批号未发生更换，未产生批间比对数据。"
                       "若确已换批，请先在「当前数据 → 靶值与 SD」里登记各批号的启用日期，"
                       "程序才能按批号分段比对。",
                "rows": [], "n_groups": 0, "n_lots": 0,
                "n_ok": 0, "n_bad": 0, "n_na": 0, "srcs": [],
                "worst_pct": None, "worst_who": ""}

    ok = [r for r in rows if r.get("ok")]
    bad = [r for r in rows if r.get("ok") is False]
    na = [r for r in rows if r.get("ok") is None]
    srcs = sorted({r["allow_src"] for r in rows if r.get("allow_src")})
    n_lots = len({s["lot"] for r in rows for s in (r.get("segs") or []) if s.get("lot")})

    def who(r):
        lv = (r.get("level") or "").strip()
        inst = r.get("instrument") or ""
        return r["item_name"] + (f"（{lv}）" if lv else "") + (f"·{inst}" if inst else "")

    # 最大偏差按「非基准段」取：基准段恒为 0，混进来会把结论说轻
    worst, worst_who, worst_allow = None, "", None
    for r in rows:
        for s in r.get("segs") or []:
            if s.get("diff_pct") is None or s.get("diff_pct") == 0:
                continue
            if worst is None or abs(s["diff_pct"]) > abs(worst):
                worst, worst_who, worst_allow = s["diff_pct"], who(r), r.get("allow_pct")

    text = (f"所选区间共 {len(rows)} 个「项目 × 水平 × 仪器」分组更换过试剂批号"
            f"（涉及 {n_lots} 个批号），以各组首个批号为基准、按启用日期逐段比对均值"
            + (f"，判定依据为{'、'.join(srcs)}" if srcs else "") + "。")

    if ok:
        if not bad and worst is not None and worst_allow is not None:
            text += (f"其中 {len(ok)} 组各批次均值偏差均在允许范围内，"
                     f"最大 {worst:+.2f}%（{worst_who}，允许 ±{worst_allow:.2f}%），"
                     "换批后原靶值可继续沿用。")
        else:
            text += f"其中 {len(ok)} 组各批次均值偏差均在允许范围内。"

    if bad:
        detail = []
        for r in bad:
            for s in r.get("segs") or []:
                if s.get("diff_pct") in (None, 0):
                    continue
                detail.append(f"{who(r)} 的 {s['lot']} 较基准批次 {s['diff_pct']:+.2f}%"
                              f"（允许 ±{r['allow_pct']:.2f}%）")
                break                     # 每组只举偏差最大的那一批，避免一段话太长
        text += (f"{len(bad)} 组超出允许范围：" + "；".join(detail[:5]) +
                 "。提示换批后均值发生平移，应重新确认靶值，并核查试剂状态与校准曲线后再判读该批数据。")

    if na:
        text += f"另有 {len(na)} 组缺乏靶值 SD 或标准未收录且无设定 SD，暂无法判定。"

    return {"text": text, "n_groups": len(rows), "n_lots": n_lots,
            "n_ok": len(ok), "n_bad": len(bad), "n_na": len(na), "srcs": srcs,
            "worst_pct": worst, "worst_who": worst_who}
