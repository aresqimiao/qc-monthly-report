"""质控统计与规则判定。

口径约定（重要，写死在代码里避免歧义）
- 判失控用「设定 SD」（qc_target.sd），当月计算 SD 只用于分析，绝不参与判定
- 判定规则由 core.rules 提供，可在设置里逐条开关、调阈值、改严重度
- 跨批号、跨仪器不连点；「连续」的观察序列由规则的 scope 决定
"""
from __future__ import annotations

import math
from collections import defaultdict

from core import aqs, rules

# 目标 CV 与允许总误差统一从 core.aqs 取（WS/T 403-2024 → 2026 EQA 计划 → 兜底），
# 原来写在这里的 CLIA'88 粗略值已废弃：同一个钾，旧表按 TEa 6%/3 算 2.0%，
# 标准给的允许不精密度是 2.5%，差异会直接改变"本月 CV 是否达标"的结论。
DEFAULT_TEA = aqs.DEFAULT_TEA

# 专业组展示顺序
GROUP_ORDER = {"生化": 0, "免疫": 1, "临检": 2, "微生物": 3, "分子": 4}


def group_key(g: str):
    return (GROUP_ORDER.get(g, 9), g or "")


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def tea_of(item_code: str, item_name: str = "") -> float:
    return aqs.tea_of(item_code, item_name)


def target_cv(item_code: str, item_name: str = "") -> float:
    """目标 CV：优先 WS/T 403-2024 允许不精密度，没有再按 EQA 计划 TEa 的 1/3。"""
    return aqs.target_cv(item_code, item_name)


def compute_stats(values):
    """返回 n, mean, sd(样本标准差), cv%。n<2 时 sd/cv 为 None。"""
    vals = [v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))]
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "cv": None}
    mean = sum(vals) / n
    if n < 2:
        return {"n": n, "mean": mean, "sd": None, "cv": None}
    var = sum((x - mean) ** 2 for x in vals) / (n - 1)
    sd = math.sqrt(var)
    cv = (sd / mean * 100.0) if mean else None
    return {"n": n, "mean": mean, "sd": sd, "cv": cv}


def _z(v, mean, sd):
    if v is None or mean is None or sd in (None, 0):
        return None
    return (v - mean) / sd


def build_analysis(rows, targets, ruleset=None):
    """rows: dict 列表（qc_result 行）。targets: {(instrument,item_code,level,lot): dict(mean,sd)}。

    ruleset 为 None 时读取当前生效配置。
    返回 {items, events, overview, rules}
    """
    rs = rules.normalize(ruleset) if isinstance(ruleset, dict) else rules.load()

    # 先按「仪器 × 项目」归拢，同项目的各水平才能放进同一个批次里互判
    big = defaultdict(list)
    for r in rows:
        big[(r.get("instrument") or "", r.get("item_code") or "")].append(r)

    items, all_events = [], []
    total_points = total_reject_points = warn_points = 0
    n_cross = 0
    rule_cache: dict = {}

    for (inst, code), grp_rows in big.items():
        sub = defaultdict(list)
        for r in grp_rows:
            sub[(r.get("level") or "", (r.get("lot") or "").strip())].append(r)

        meta = {}
        for (level, lot), prs in sub.items():
            st = compute_stats([p["value"] for p in prs])
            tgt = targets.get((inst, code, level, lot)) or {}
            mean, sd = tgt.get("mean"), tgt.get("sd")
            src = tgt.get("src") or "none"
            if mean is None or sd in (None, 0):
                mean, sd, src = st["mean"], st["sd"], "month"
            meta[(level, lot)] = {
                "st": st, "mean": mean, "sd": sd, "src": src,
                # 靶值行里存的 CV 要一并带进来，判定时才认得出「本院自定 CV」；
                # 早先漏了这个键，导致页面上改了 CV、报告里仍按 WS/T 的 5.5% 判。
                "cv": _f(tgt.get("cv")),
                "name": prs[0].get("item_name") or code,
                "unit": prs[0].get("unit") or "",
                "group": prs[0].get("group_name") or "",
            }

        # 统一排队：同一项目的高低水平放进同一条时间轴，跨水平规则才有窗口
        pts = []
        for (level, lot), prs in sub.items():
            m = meta[(level, lot)]
            for p in prs:
                pts.append({
                    "level": level, "lot": lot, "d": p.get("d"), "ts": p.get("ts"),
                    "value": p["value"], "z": _z(p["value"], m["mean"], m["sd"]),
                    "instrument": inst, "item_code": code,
                    "reagent_lot": (p.get("reagent_lot") or "").strip(),
                })
        pts.sort(key=lambda p: (p.get("ts") or "", rules.level_rank(p["level"])))

        rule_list = rule_cache.get(code)
        if rule_list is None:
            rule_list = rules.for_item(rs, code)
            rule_cache[code] = rule_list
        by_anchor = defaultdict(list)
        for v in rules.evaluate(pts, rule_list):
            by_anchor[v["anchor"]].append(v)

        for i, p in enumerate(pts):
            vs = by_anchor.get(i) or []
            p["rules"] = [v["code"] for v in vs]
            p["status"] = ("reject" if any(v["severity"] == "reject" for v in vs)
                           else ("warn" if vs else "ok"))

        idx_by_group = defaultdict(list)
        for i, p in enumerate(pts):
            idx_by_group[(p["level"], p["lot"])].append(i)

        for (level, lot), idxs in idx_by_group.items():
            m = meta[(level, lot)]
            st = m["st"]
            pt_flags = [{
                "d": pts[i]["d"], "ts": pts[i]["ts"], "value": pts[i]["value"],
                "z": pts[i]["z"], "rules": pts[i]["rules"], "status": pts[i]["status"],
                "lot": pts[i]["lot"], "reagent_lot": pts[i]["reagent_lot"],
            } for i in idxs]
            n_rej = sum(1 for f in pt_flags if f["status"] == "reject")
            n_warn = sum(1 for f in pt_flags if f["status"] == "warn")
            total_points += st["n"]
            total_reject_points += n_rej
            warn_points += n_warn

            bias = None
            if m["mean"] not in (None, 0) and st["mean"] is not None:
                bias = (st["mean"] - m["mean"]) / m["mean"] * 100.0

            spec = aqs.spec(code, m["name"], m.get("mean"))
            tcv = spec["cv"] if spec["cv"] is not None else target_cv(code, m["name"])
            # 实验室自己设了靶值/SD（src=manual）就尊重他设的 CV——他可能按历史累积
            # 或更严的生物学变异定了目标；导入推算的靶值不算，否则"自己比自己"永远达标。
            own_cv = _f(m.get("cv"))
            if own_cv is None and m.get("src") == "manual":
                # 老数据或别的入口只存了 mean/sd，没写 cv：按 SD÷靶值补算一次。
                mm, sdv = _f(m.get("mean")), _f(m.get("sd"))
                if mm and sdv:
                    own_cv = round(sdv / mm * 100.0, 3)
            cv_own = bool(m.get("src") == "manual" and own_cv and own_cv > 0)
            # 与规范值一致就不算自建：页面上两种情况显示的数字本来就一样，
            # 这里退回规范口径，免得「依据」写自建、页面却写 WS/T。
            if cv_own and spec["cv"] and abs(own_cv - float(spec["cv"])) <= max(0.1, float(spec["cv"]) * 0.02):
                cv_own = False
            if cv_own:
                # 自定 CV 保留两位（页面上写 1.21% 报告里也写 1.21），
                # 规范值本身是一位小数，不受影响。
                tcv = round(own_cv, 2)
            rg = sorted({p["reagent_lot"] for p in pts if p["reagent_lot"]})
            items.append({
                "instrument": inst, "group_name": m["group"], "item_code": code,
                "item_name": m["name"], "unit": m["unit"], "level": level, "lot": lot,
                "reagent_lots": rg, "reagent_lot": "/".join(rg),
                "n": st["n"], "calc_mean": st["mean"], "calc_sd": st["sd"], "calc_cv": st["cv"],
                "target_mean": m["mean"], "target_sd": m["sd"], "target_src": m["src"],
                "bias_pct": bias, "target_cv": tcv,
                "cv_spec_src": "自定义" if cv_own else spec["src"],
                "cv_spec_note": f"按设定 SD 折算 {tcv}%" if cv_own else spec["basis"],
                "cv_own": cv_own,
                "cv_ok": (st["cv"] is not None and st["cv"] <= tcv),
                "sd_ratio": (st["sd"] / m["sd"]) if (st["sd"] and m["sd"]) else None,
                "n_reject": n_rej, "n_warn": n_warn, "points": pt_flags,
                "rule_codes": rules.enabled_codes(rule_list),
            })

        # 一个触发点只出一条事件，多条规则叠加写在「违反规则」列
        for anchor, vs in by_anchor.items():
            p = pts[anchor]
            m = meta[(p["level"], p["lot"])]
            idxs = sorted({i for v in vs for i in v["idx"]})
            lvs = sorted({pts[i]["level"] for i in idxs}, key=rules.level_rank)
            multi = len(lvs) > 1
            codes = [v["code"] for v in vs]
            sev = "reject" if any(v["severity"] == "reject" for v in vs) else "warn"
            ev = {
                "d": p["d"], "ts": p["ts"], "instrument": inst,
                "group_name": m["group"], "item_code": code, "item_name": m["name"],
                "level": " / ".join(lvs) if multi else (p["level"] or "未标注"),
                "lot": "" if multi else p["lot"],
                "value": None if multi else p["value"],
                "z": p["z"],
                "rule": "/".join(codes), "kind": sev,
                "err": rules.err_text(codes),
            }
            if multi:
                ev["_level_detail"] = {pts[i]["level"]: pts[i]["z"] for i in idxs}
                ev["values"] = {pts[i]["level"]: pts[i]["value"] for i in idxs}
                if sev == "reject":
                    n_cross += 1
            all_events.append(ev)

    all_events.sort(key=lambda e: (0 if e["kind"] == "reject" else 1, e["d"] or "",
                                   e["instrument"] or "", e["item_code"] or ""))
    items.sort(key=lambda i: (i["group_name"] or "", i["item_code"], str(i["level"])))

    n_items = len({(i["item_code"], i["instrument"]) for i in items})
    in_control = total_points - total_reject_points
    n_reject_ev = sum(1 for e in all_events if e["kind"] == "reject")
    overview = {
        "total_points": total_points,
        "n_groups": len(items),
        "n_items": n_items,
        "n_instruments": len({i["instrument"] for i in items}),
        "n_reject_events": n_reject_ev,
        "n_warn_events": len(all_events) - n_reject_ev,
        "n_reject_points": total_reject_points,
        "n_warn_points": warn_points,
        "n_cross_events": n_cross,
        "in_control_rate": (in_control / total_points * 100.0) if total_points else None,
        "cv_ok_rate": (sum(1 for i in items if i["cv_ok"]) / len(items) * 100.0) if items else None,
        "groups": sorted({i["group_name"] for i in items if i["group_name"]}, key=group_key),
        "rule_name": rs["name"],
        "rule_codes": rules.enabled_codes(rs["rules"]),
        "rule_note": rules.summary_text(rs),
    }
    return {"items": items, "events": all_events, "overview": overview, "rules": rs}


def narrative_overview(ov: dict) -> str:
    if not ov["total_points"]:
        return "本月未导入有效的质控数据，无法进行质控情况分析。"
    parts = []
    parts.append(
        f"本月共开展室内质控 {ov['total_points']} 次，覆盖 {ov['n_items']} 个项目、"
        f"{ov['n_instruments']} 台检测仪器（{('、'.join(ov['groups'])) or '未标注专业组'}）。"
    )
    if ov["in_control_rate"] is not None:
        n_ev = ov.get("n_reject_events", 0)
        n_pt = ov.get("n_reject_points", 0)
        n_cross = ov.get("n_cross_events", 0)
        tail = f"，其中同批跨水平判定 {n_cross} 起" if n_cross else ""
        parts.append(
            f"按「{ov.get('rule_name') or 'Westgard 多规则'}」判定，在控率 {ov['in_control_rate']:.2f}%，"
            f"共 {n_pt} 个质控点被判失控（合计失控事件 {n_ev} 起{tail}），"
            f"1-2s 警告 {ov.get('n_warn_events', 0)} 次。"
        )
    if ov["cv_ok_rate"] is not None:
        parts.append(f"变异系数达标率 {ov['cv_ok_rate']:.1f}%（{aqs.basis_note()}）。")
    if ov["n_reject_events"] == 0:
        parts.append("本月未发生失控事件，检测系统运行稳定。")
    return "".join(parts)


def narrative_item(it: dict) -> str:
    """单个项目的一句话结论，基于数据而非套话。"""
    name = it["item_name"]
    lv = f"{it['level']}水平" if it["level"] else ""
    n = it["n"]
    if n == 0:
        return ""
    if n < 10:
        head = f"{name}{lv}本月质控 {n} 次，次数较少，统计结果仅供参考。"
    else:
        head = f"{name}{lv}本月质控 {n} 次。"

    bits = []
    if it["target_mean"] and it["calc_mean"] is not None:
        b = it["bias_pct"]
        if b is None:
            pass
        elif abs(b) < 2:
            bits.append(f"均值 {it['calc_mean']:.2f}，与靶值 {it['target_mean']:.2f} 偏差 {b:+.1f}%，一致性良好")
        elif abs(b) < 5:
            bits.append(f"均值 {it['calc_mean']:.2f}，较靶值 {it['target_mean']:.2f} 偏离 {b:+.1f}%，存在轻微系统偏差")
        else:
            bits.append(f"均值 {it['calc_mean']:.2f}，较靶值 {it['target_mean']:.2f} 偏离 {b:+.1f}%，提示明显系统偏差，需排查校准与试剂")

    if it["calc_cv"] is not None:
        cv, tcv = it["calc_cv"], it["target_cv"]
        if it["cv_ok"]:
            bits.append(f"CV {cv:.2f}%，优于目标值 {tcv}%")
        else:
            bits.append(f"CV {cv:.2f}%，超出目标值 {tcv}%，精密度需改善")

    if it["sd_ratio"] is not None:
        r = it["sd_ratio"]
        if r > 1.2:
            bits.append("当月计算 SD 明显大于设定 SD，实际精密度低于预期")
        elif r < 0.5:
            bits.append("当月计算 SD 明显小于设定 SD，控制限偏宽，可考虑收窄以提高预警灵敏度")

    if it["n_reject"]:
        bits.append(f"本月发生失控 {it['n_reject']} 次")
    elif n >= 10:
        bits.append("本月未发生失控")

    return head + "，".join(bits) + "。"


def lot_diff_rows(items: list[dict], allow_div: float = 4.0) -> dict:
    """试剂批间差：同一项目同一水平在当月用过两个以上试剂批号时，按月分段比对均值。

    换批当月的两批各占一段时间，靶值与 SD 仍是一套（qc_target 粒度是质控批号），
    所以「换批后均值是否平移」只能靠这里分段算：以第一个有批号的段为基准，
    偏差超过可接受标准视为批间差没消化，需要重新确认靶值或排查试剂/校准。

    可接受标准见 aqs.allow_bias()：WS/T 403 允许偏倚 → TEa/4 → 靶值 2SD。
    V0.37 及以前一律按 TEa/4 判，遇到 WS/T 直接给了偏倚的项目（钾 ±2%、肌酐 ±5.5%）
    会算出与行业标准不一致的结论，V0.38 起统一走 allow_bias。

    返回 {"rows": 每段一行, "n_items": 有多批号的项目数, "allow_div": 4}
    """
    groups: dict = {}
    for it in items:
        lots = it.get("reagent_lots") or []
        if len(lots) < 2:
            continue
        k = (it["instrument"], it["item_code"], it.get("level") or "")
        g = groups.setdefault(k, {
            "item_code": it["item_code"], "item_name": it.get("item_name") or it["item_code"],
            "unit": it.get("unit") or "", "group_name": it.get("group_name") or "未分组",
            "level": it.get("level") or "", "instrument": it["instrument"],
            "tea": tea_of(it["item_code"], it.get("item_name") or ""),
            "mean": it.get("target_mean"), "sd": it.get("target_sd"), "segs": {},
        })
        if g["mean"] is None and it.get("target_mean") is not None:
            g["mean"], g["sd"] = it.get("target_mean"), it.get("target_sd")
        for p in it.get("points") or []:
            lt = (p.get("reagent_lot") or "").strip()
            if not lt:
                continue
            g["segs"].setdefault(lt, []).append(p)

    rows = []
    for g in groups.values():
        if len(g["segs"]) < 2:
            continue
        std = aqs.allow_bias(g["item_code"], g["item_name"], g["mean"], g["sd"])
        allow = std["pct"]
        segs = []
        for lt, ps in g["segs"].items():
            ds = sorted(p.get("d") or "" for p in ps)
            st = compute_stats([p.get("value") for p in ps])
            segs.append({
                "lot": lt, "n": st["n"], "mean": st["mean"], "sd": st["sd"], "cv": st["cv"],
                "start_d": ds[0] if ds else "", "end_d": ds[-1] if ds else "",
            })
        segs.sort(key=lambda s: (s["start_d"], s["lot"]))
        base = next((s["mean"] for s in segs if s["mean"]), None)
        for s in segs:
            if base and s["mean"] is not None:
                d = s["mean"] - base
                s["diff"] = d
                s["diff_pct"] = d / base * 100.0
                s["ok"] = (abs(s["diff_pct"]) <= allow) if allow is not None else None
            else:
                s["diff"] = s["diff_pct"] = None
                s["ok"] = None
        worst = max((abs(s["diff_pct"]) for s in segs if s["diff_pct"] is not None), default=0.0)
        rows.append({
            "item_code": g["item_code"], "item_name": g["item_name"], "unit": g["unit"],
            "group_name": g["group_name"], "level": g["level"], "instrument": g["instrument"],
            "tea": g["tea"], "allow_pct": allow, "allow_src": std["src"],
            "allow_basis": std["basis"], "n_lots": len(segs),
            "worst_pct": worst,
            "ok": (worst <= allow) if allow is not None else None,
            "segs": segs,
        })
    rows.sort(key=lambda r: (group_key(r["group_name"]), r["item_name"], r["level"], r["instrument"]))
    return {"rows": rows, "n_items": len(rows), "allow_div": allow_div}


def inst_compare(items: list[dict]) -> dict:
    """仪器间比对：同一项目同一水平在多台仪器上开展时，逐台与参考仪器比均值。

    为什么以「一台仪器」而不是「全体均值」为基准
    ------------------------------------------------
    比对要回答的是「这两台的结果能不能互认」，判断的是**两台之差**。
    若以全体均值为基准，两台各差 d/2，把「允许 ±10%」套在 d/2 上，
    实际上是放宽到 20% 才算超限，与标准口径对不上。所以固定选一台当参考，
    其余各台直接与它比，偏差就是两台的实测差。

    参考仪器怎么选：点数最多的那台（统计最稳）；并列时取仪器名排序第一个，
    保证同一份数据反复算出来的参考不变，报告不会一天一个样。

    判定标准：aqs.allow_bias()（WS/T 允许偏倚 → TEa/4 → 靶值 2SD）。
    返回 {"rows": [...], "n_groups": 参与比对的项目×水平数, "n_insts": 仪器数}
    """
    groups: dict = {}
    for it in items:
        k = (it["item_code"], it.get("level") or "")
        g = groups.setdefault(k, {
            "item_code": it["item_code"],
            "item_name": it.get("item_name") or it["item_code"],
            "unit": it.get("unit") or "", "group_name": it.get("group_name") or "未分组",
            "level": it.get("level") or "", "insts": [],
        })
        if it.get("target_mean") is not None and not g.get("mean"):
            g["mean"], g["sd"] = it.get("target_mean"), it.get("target_sd")
        elif g.get("mean") is None and it.get("target_mean") is not None:
            g["mean"], g["sd"] = it.get("target_mean"), it.get("target_sd")
        g["insts"].append(it)

    rows = []
    for g in groups.values():
        insts = [x for x in g["insts"] if x.get("instrument")]
        if len(insts) < 2:
            continue
        insts.sort(key=lambda x: (-(x.get("n") or 0), x.get("instrument") or ""))
        ref = insts[0]
        ref_mean = ref.get("calc_mean")
        if not ref_mean:
            continue
        std = aqs.allow_bias(g["item_code"], g["item_name"],
                             g.get("mean"), g.get("sd"))
        allow = std["pct"]
        segs = []
        for x in insts:
            m = x.get("calc_mean")
            diff = (m - ref_mean) if m is not None else None
            pct = (diff / ref_mean * 100.0) if (diff is not None and ref_mean) else None
            is_ref = x is ref
            segs.append({
                "instrument": x.get("instrument") or "",
                "n": x.get("n") or 0, "mean": m,
                "sd": x.get("calc_sd"), "cv": x.get("calc_cv"),
                "target_mean": x.get("target_mean"), "bias_pct": x.get("bias_pct"),
                "reject": x.get("n_reject") or 0,
                "ref": is_ref, "diff": diff, "diff_pct": pct,
                "ok": True if is_ref else ((abs(pct) <= allow) if (pct is not None and allow is not None) else None),
            })
        worst = max((abs(s["diff_pct"]) for s in segs if s["diff_pct"] is not None), default=0.0)
        rows.append({
            "item_code": g["item_code"], "item_name": g["item_name"], "unit": g["unit"],
            "group_name": g["group_name"], "level": g["level"],
            "ref_inst": segs[0]["instrument"], "n_insts": len(segs),
            "target_mean": g.get("mean"), "target_sd": g.get("sd"),
            "allow_pct": allow, "allow_src": std["src"], "allow_basis": std["basis"],
            "worst_pct": worst, "segs": segs,
            "ok": (worst <= allow) if allow is not None else None,
        })
    rows.sort(key=lambda r: (group_key(r["group_name"]), r["item_name"], str(r["level"])))
    return {"rows": rows, "n_groups": len(rows),
            "n_insts": len({s["instrument"] for r in rows for s in r["segs"]})}
