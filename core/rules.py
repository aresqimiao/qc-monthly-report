"""可配置的质控判定规则引擎。

规则不再写死在判定函数里，而是由「内置注册表 + 用户配置」驱动：

- SPEC      内置规则定义：元数据 + 默认参数，决定一条规则怎么算
- PRESETS   预设组合，一键套用后仍可逐条调整
- evaluate() 按 scope 决定「连续」在哪个序列上成立

scope 的含义（这是补齐「批内跨水平」的关键）
- point       单点，逐点判
- same_level  同一水平按时间排成序列，跨批次累计
- run         同一批次（同一天、同仪器、同项目）内跨水平排成序列
- any         上面两种序列都判，同一窗口只记一次
- range       同批次跨水平取极差（R-4s 专用）

严重度可配：warn 只警告、不计入失控；reject 计入失控并拉低在控率。
"""
from __future__ import annotations

from collections import defaultdict

# 水平排序：低 < 中 < 高，未识别的水平排在后面
LEVEL_RANK = {
    "低": 0, "L": 0, "LO": 0, "1": 0,
    "中": 1, "M": 1, "2": 1,
    "高": 2, "H": 2, "HI": 2, "3": 2,
}


def level_rank(lv: str) -> int:
    return LEVEL_RANK.get((lv or "").strip().upper(), 5)


# 内置规则。顺序即界面显示顺序。
SPEC: list[dict] = [
    dict(code="1-2s", title="单点超 2s", err="提示", type="single", scope="point",
         severity="warn", param={"limit": 2.0},
         desc="单个质控点超出 ±2s。只作警告，不单独判失控——WS/T 641 明确指出，"
              "把 1-2s 当失控规则会让假失控率过高。"),
    dict(code="1-2.5s", title="单点超 2.5s", err="随机", type="single", scope="point",
         severity="reject", param={"limit": 2.5},
         desc="单个质控点超出 ±2.5s。介于 1-2s 与 1-3s 之间，用于性能中等项目的单点规则。"),
    dict(code="1-3s", title="单点超 3s", err="随机 / 大系统", type="single", scope="point",
         severity="reject", param={"limit": 3.0},
         desc="单个质控点超出 ±3s。最核心的失控规则，对随机误差和大系统误差都敏感。"),
    dict(code="2-2s", title="连续 2 点同侧超 2s", err="系统", type="multi", scope="any",
         severity="reject", param={"limit": 2.0, "n": 2, "k": 2},
         desc="连续 2 个质控点在同一侧超出 ±2s。批内高低水平各一点同时超限也算，"
              "这是当天就能发现系统偏移的关键。"),
    dict(code="R-4s", title="同批跨水平极差超 4s", err="随机", type="range", scope="range",
         severity="reject", param={"range": 4.0},
         desc="同一批次内两个水平质控值之差超过 4s（一高一低）。需要双水平质控才成立，"
              "用于捕捉批内随机误差。"),
    dict(code="4-1s", title="连续 4 点同侧超 1s", err="系统（缓慢）", type="multi", scope="any",
         severity="reject", param={"limit": 1.0, "n": 4, "k": 4},
         desc="连续 4 个质控点在同一侧超出 ±1s。也可理解为两个水平各连续 2 次超 1s，"
              "用于监测缓慢漂移，灵敏度高但假报警也更多。"),
    dict(code="2of3-2s", title="3 点中 2 点同侧超 2s", err="系统", type="multi", scope="any",
         severity="reject", param={"limit": 2.0, "n": 3, "k": 2},
         desc="连续 3 个质控点中有 2 点在同一侧超过 ±2s。比 2-2s 更快检出系统误差。"),
    dict(code="7T", title="连续 7 点单调升降", err="趋势", type="trend", scope="same_level",
         severity="reject", param={"n": 7},
         desc="连续 7 个质控点持续上升或持续下降。检出不伴随数值超限的趋势性漂移，"
              "常见于试剂老化、光路衰减。"),
    dict(code="7x", title="连续 7 点同侧", err="偏倚", type="multi", scope="same_level",
         severity="reject", param={"limit": 0.0, "n": 7, "k": 7},
         desc="连续 7 个质控点落在均值同一侧，不要求超出 1s。偏倚规则的另一种取值。"),
    dict(code="8x", title="连续 8 点同侧", err="偏倚", type="multi", scope="same_level",
         severity="reject", param={"limit": 0.0, "n": 8, "k": 8},
         desc="连续 8 个质控点落在均值同一侧。WS/T 641 附录 A 列出的偏倚规则。"),
    dict(code="10x", title="连续 10 点同侧", err="偏倚", type="multi", scope="same_level",
         severity="reject", param={"limit": 0.0, "n": 10, "k": 10},
         desc="连续 10 个质控点落在均值同一侧。国内月报最常用的偏倚规则。"),
    dict(code="12x", title="连续 12 点同侧", err="偏倚", type="multi", scope="same_level",
         severity="reject", param={"limit": 0.0, "n": 12, "k": 12},
         desc="连续 12 个质控点落在均值同一侧。比 10x 更宽松，用于减少假报警。"),
]

SPEC_MAP = {s["code"]: s for s in SPEC}
ALL_CODES = [s["code"] for s in SPEC]

# 每条规则主要针对的误差类型，用于报告「误差类型」列
ERR_KIND = {
    "1-2s": "hint", "1-2.5s": "random", "1-3s": "both",
    "2-2s": "system", "R-4s": "random", "4-1s": "system", "2of3-2s": "system",
    "7T": "system", "7x": "system", "8x": "system", "10x": "system", "12x": "system",
}


def err_text(codes) -> str:
    """把若干条规则归并成报告里的误差类型文字。"""
    kinds = {ERR_KIND.get(c) for c in (codes or [])} - {None}
    if not kinds:
        return ""
    if kinds == {"hint"}:
        return "提示"
    if "both" in kinds or ("random" in kinds and "system" in kinds):
        return "随机 / 系统误差"
    if "random" in kinds:
        return "随机误差"
    return "系统误差"

# 默认开启的组合：WS/T 641 推荐的基础组合
DEFAULT_ON = ["1-2s", "1-3s", "2-2s", "R-4s", "10x"]

PRESETS: list[dict] = [
    dict(id="basic", name="WS/T 641 基础组合",
         on=["1-2s", "1-3s", "2-2s", "R-4s", "10x"],
         note="国内月报最常用：1-3s / 2-2s / R-4s / 10x，1-2s 仅警告。假失控率低，适合常规项目。"),
    dict(id="strict", name="严格组合（高风险项目）",
         on=["1-2s", "1-3s", "2-2s", "R-4s", "4-1s", "2of3-2s", "7T", "10x"],
         note="在基础组合上增加 4-1s、2of3-2s、7T，对缓慢漂移和早期趋势更敏感，"
              "适合急诊项目、血药浓度、决定临床处置的项目。假失控率会升高。"),
    dict(id="single", name="单规则 1-3s",
         on=["1-2s", "1-3s"],
         note="只判单点超 3s。误报最少，但漏检系统误差，仅适合 σ≥6 的高性能项目。"),
    dict(id="all", name="全部规则",
         on=list(ALL_CODES),
         note="所有规则全开，用于排查或验证规则配置，不建议长期使用。"),
]

PRESET_MAP = {p["id"]: p for p in PRESETS}

# 规则模板：新建配置时按 SPEC 逐条生成
def _blank_rule(sp: dict, on: bool = False) -> dict:
    r = {"code": sp["code"], "on": on, "severity": sp["severity"], "scope": sp["scope"]}
    r.update(sp["param"])
    return r


def default_ruleset() -> dict:
    return apply_preset("basic", name="WS/T 641 基础组合")


def apply_preset(pid: str, name: str | None = None) -> dict:
    """按预设生成一套完整规则集（每人一条，未在预设内的规则为关闭）。"""
    p = PRESET_MAP.get(pid) or PRESET_MAP["basic"]
    on = set(p["on"])
    rules = [_blank_rule(sp, sp["code"] in on) for sp in SPEC]
    return {"name": name or p["name"], "preset": p["id"], "rules": rules, "overrides": {}}


def normalize(cfg: dict | None) -> dict:
    """把任意来源的配置补全成完整规则集：缺的规则补默认、非法值回退。"""
    cfg = cfg or {}
    raw = {str(r.get("code")): r for r in (cfg.get("rules") or []) if isinstance(r, dict)}
    out = []
    for sp in SPEC:
        base = _blank_rule(sp, sp["code"] in DEFAULT_ON)
        src = raw.get(sp["code"]) or {}
        r = dict(base)
        if "on" in src:
            r["on"] = bool(src["on"])
        sev = src.get("severity")
        r["severity"] = sev if sev in ("warn", "reject") else base["severity"]
        scope = src.get("scope")
        r["scope"] = scope if scope in ("point", "same_level", "run", "any", "range") else base["scope"]
        for k in sp["param"]:
            if k in src:
                try:
                    v = float(src[k])
                except (TypeError, ValueError):
                    v = base[k]
                # 点数/个数必须是正整数，阈值/极差必须为正
                if k in ("n", "k"):
                    v = max(1, int(round(v)))
                elif v <= 0:
                    v = base[k]
                r[k] = v
        out.append(r)

    ov = {}
    for code, o in (cfg.get("overrides") or {}).items():
        if not isinstance(o, dict):
            continue
        if o.get("preset") in PRESET_MAP:
            ov[str(code)] = {"preset": o["preset"], "name": PRESET_MAP[o["preset"]]["name"]}
        elif isinstance(o.get("rules"), list):
            ov[str(code)] = {"rules": o["rules"], "name": o.get("name") or "自定义"}
    return {"name": cfg.get("name") or "自定义规则集", "preset": cfg.get("preset") or "custom",
            "rules": out, "overrides": ov}


def for_item(ruleset: dict, item_code: str) -> list[dict]:
    """取某个项目实际生效的规则（项目覆盖优先于全局默认）。"""
    rs = normalize(ruleset)
    o = rs["overrides"].get(str(item_code or ""))
    if not o:
        return rs["rules"]
    if o.get("preset"):
        return apply_preset(o["preset"])["rules"]
    return normalize({"name": o.get("name") or "", "rules": o.get("rules") or []})["rules"]


def enabled_codes(rules: list[dict]) -> list[str]:
    return [r["code"] for r in rules if r["on"]]


def summary_text(ruleset: dict) -> str:
    """一句话描述规则集，用于报告附注。"""
    rs = normalize(ruleset)
    codes = enabled_codes(rs["rules"])
    warn_only = [r["code"] for r in rs["rules"] if r["on"] and r["severity"] == "warn"]
    txt = "、".join(codes) or "未启用任何规则"
    if warn_only:
        txt += f"（其中 {'、'.join(warn_only)} 仅作警告，不判失控）"
    if rs["overrides"]:
        txt += f"；{len(rs['overrides'])} 个项目使用独立规则"
    return txt


# ---------------------------------------------------------------- Sigma 推荐

def recommend_by_sigma(sigma: float | None) -> dict:
    """按 Westgard Sigma Rules（双水平）给出规则组合与质控次数建议。

    σ = (TEa - |bias|) / CV。分界点取自 Westgard 2014 的 Sigma Rules 图：
    6σ 只需 1-3s，5σ 加 2-2s/R-4s，4σ 再加 4-1s，<4σ 需 8x 且增加测定次数。
    注意 Sigma Rules 本身不含 1-2s 警告规则，这里保留它只作提示。
    """
    if sigma is None:
        return dict(preset="", level="未知", codes=[], n=2,
                    note="缺少 CV 或 TEa，无法计算 σ 值。")
    if sigma >= 6.0:
        return dict(preset="single", level="优秀（≥6σ）", codes=["1-2s", "1-3s"], n=2,
                    note="6σ 及以上只需 1-3s 单规则、每批 2 个质控（双水平各 1 次），"
                         "即可可靠检出有临床意义的误差。")
    if sigma >= 5.0:
        return dict(preset="", level="良好（5σ~6σ）", codes=["1-2s", "1-3s", "2-2s", "R-4s"], n=2,
                    note="5σ 建议 1-3s / 2-2s / R-4s 多规则，每批 2 个质控，"
                         "兼顾系统误差与批内随机误差。")
    if sigma >= 4.0:
        return dict(preset="", level="一般（4σ~5σ）", codes=["1-2s", "1-3s", "2-2s", "R-4s", "4-1s"], n=4,
                    note="4σ 需在上一档基础上加 4-1s，质控次数建议增加到每批 4 个"
                         "（或双水平各做 2 次），用 4-1s 跨批次观察。")
    return dict(preset="all", level="偏低（<4σ）", codes=["1-2s", "1-3s", "2-2s", "R-4s", "4-1s", "8x"], n=4,
                note="σ 低于 4 时单靠增加规则难以弥补，建议先改进方法性能（校准、试剂、"
                     "仪器维护），同时用含 8x 的多规则并把质控次数提高到每批 4 个以上。")


def ruleset_for_codes(codes: list[str], name: str = "") -> dict:
    """按规则代码列表生成规则集，供 Sigma 推荐直接套用。"""
    on = set(codes)
    rules = [_blank_rule(sp, sp["code"] in on) for sp in SPEC]
    return {"name": name or "Sigma 推荐组合", "preset": "custom", "rules": rules, "overrides": {}}


# ---------------------------------------------------------------- 判定

def _seqs(points: list[dict], key) -> dict:
    """按 key 分组并排序，返回 {分组: [索引]}。"""
    g = defaultdict(list)
    for i, p in enumerate(points):
        g[key(p)].append(i)
    for k in g:
        g[k].sort(key=lambda i: (points[i].get("ts") or "", level_rank(points[i].get("level")), i))
    return g


def _side_hit(zs: list[float], limit: float, k: int) -> bool:
    """窗口内同一侧超过 limit 的点数是否达到 k 个。"""
    pos = sum(1 for z in zs if z > limit)
    neg = sum(1 for z in zs if z < -limit)
    return max(pos, neg) >= k


def _trend_hit(zs: list[float]) -> bool:
    return all(zs[i] < zs[i + 1] for i in range(len(zs) - 1)) or \
           all(zs[i] > zs[i + 1] for i in range(len(zs) - 1))


def evaluate(points: list[dict], rules: list[dict]) -> list[dict]:
    """points 需含 level / d / ts / z，且已按 (ts, 水平) 排序。

    返回违规列表，每条：
        {code, severity, anchor, idx:[涉及的索引], levels:[...], detail:{}}
    anchor 是触发该规则的那个点（窗口末点），只有 anchor 计入失控点数，
    窗口内的其他点仅用于图上一并标出，避免同一次失控被算成两次。
    """
    n_pt = len(points)
    out: list[dict] = []
    if not n_pt:
        return out

    # 三条观察序列：同水平跨批、同批跨水平、以及全组按时间的原始测定顺序
    run_seqs = _seqs(points, lambda p: p.get("d"))
    lv_seqs = _seqs(points, lambda p: p.get("level"))
    grp_seqs = _seqs(points, lambda p: "all")

    for r in rules:
        if not r.get("on"):
            continue
        code = r["code"]
        sp = SPEC_MAP.get(code)
        if not sp:
            continue
        sev = r.get("severity") or sp["severity"]
        scope = r.get("scope") or sp["scope"]
        typ = sp["type"]

        if typ == "single":
            limit = float(r.get("limit", sp["param"]["limit"]))
            for i, p in enumerate(points):
                z = p.get("z")
                if z is not None and abs(z) > limit:
                    out.append(dict(code=code, severity=sev, anchor=i, idx=[i],
                                    levels=[p.get("level")], detail={}))

        elif typ == "range":
            rng = float(r.get("range", sp["param"]["range"]))
            for _, idxs in run_seqs.items():
                if len(idxs) < 2:
                    continue
                # 每个水平取偏离最大的那个点，避免同水平重复测定被拆成多个"水平"
                per: dict = {}
                for i in idxs:
                    z = points[i].get("z")
                    if z is None:
                        continue
                    lv = points[i].get("level")
                    if lv not in per or abs(z) > abs(points[per[lv]]["z"]):
                        per[lv] = i
                if len(per) < 2:
                    continue
                hi = max(per, key=lambda l: points[per[l]]["z"])
                lo = min(per, key=lambda l: points[per[l]]["z"])
                span = points[per[hi]]["z"] - points[per[lo]]["z"]
                if span > rng:
                    pair = [per[hi], per[lo]]
                    anchor = max(pair, key=lambda i: (points[i].get("ts") or "", level_rank(points[i].get("level"))))
                    out.append(dict(code=code, severity=sev, anchor=anchor, idx=pair,
                                    levels=[points[per[hi]]["level"], points[per[lo]]["level"]],
                                    detail={"span": span, "hi": per[hi], "lo": per[lo]}))

        else:
            n = int(r.get("n", sp["param"].get("n", 2)))
            limit = float(r.get("limit", sp["param"].get("limit", 0.0)))
            k = int(r.get("k", sp["param"].get("k", n)))
            seqs = {}
            if scope in ("same_level", "any"):
                seqs.update({("lv", kk): v for kk, v in lv_seqs.items()})
            if scope in ("run", "any"):
                seqs.update({("run", kk): v for kk, v in run_seqs.items()})
            if scope == "any":
                # 全组按时间的原始顺序：让「本批高低各 1 点」和「两批各 2 点」都能连成窗口
                seqs.update({("grp", kk): v for kk, v in grp_seqs.items()})

            seen = set()
            for _, idxs in seqs.items():
                if len(idxs) < n:
                    continue
                for end in range(n - 1, len(idxs)):
                    win = idxs[end - n + 1:end + 1]
                    zs = [points[i].get("z") for i in win]
                    if any(z is None for z in zs):
                        continue
                    hit = _trend_hit(zs) if typ == "trend" else _side_hit(zs, limit, k)
                    if not hit:
                        continue
                    sig = tuple(win)
                    if sig in seen:
                        continue
                    seen.add(sig)
                    out.append(dict(code=code, severity=sev, anchor=win[-1], idx=list(win),
                                    levels=[points[i].get("level") for i in win],
                                    detail={"z": zs}))
    return out


# ---------------------------------------------------------------- 读写配置

KEY = "qc_rules"


def load() -> dict:
    """读取当前生效的规则集；未配置过时返回默认组合。"""
    try:
        from core import store
        raw = store.get_setting(KEY, "")
    except Exception:
        raw = ""
    if not raw:
        return default_ruleset()
    try:
        import json
        return normalize(json.loads(raw))
    except Exception:
        return default_ruleset()


def save(cfg: dict) -> dict:
    import json
    from core import store
    rs = normalize(cfg)
    store.set_setting(KEY, json.dumps(rs, ensure_ascii=False))
    return rs
