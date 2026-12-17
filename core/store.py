"""数据落库与查询。"""
from __future__ import annotations

import datetime as dt
import json
import os
from statistics import mean as _mean

from . import aqs, model, qc


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def save_dataset(name: str, rows: list[dict], source: str = "", note: str = "",
                 file: str = "", parts=None) -> int:
    """写入一个数据集，自动建立靶值。返回 dataset_id。

    rows 里若带 reagent_lot，会一并落库；同时把出现过的质控品批号/试剂批号
    登记进 lot_info（src=import），使批号可以跨月复用、也可以事后补录。

    parts 用于多文件合并导入：[(文件名, 该文件的行)]，这样导入记录里逐文件留痕，
    日后看得出「这个数据集是哪几个文件拼起来的、各贡献了多少条」。
    """
    if not rows:
        raise ValueError("没有可保存的数据行")
    ds = sorted(r["d"] for r in rows if r.get("d"))
    with model.conn() as c:
        cur = c.execute(
            "INSERT INTO dataset(name,source,created_at,period_start,period_end,note) VALUES(?,?,?,?,?,?)",
            (name, source, now(), ds[0], ds[-1], note),
        )
        dsid = cur.lastrowid
        c.executemany(
            "INSERT INTO qc_result(dataset_id,ts,d,instrument,group_name,item_code,item_name,unit,level,lot,reagent_lot,value)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [(dsid, r.get("ts"), r["d"], r.get("instrument"), r.get("group_name"), r.get("item_code"),
              r.get("item_name"), r.get("unit"), r.get("level"), r.get("lot"),
              r.get("reagent_lot") or "", r.get("value")) for r in rows],
        )
        _build_targets(c, dsid, rows)
        _register_lots(c, rows)
        if parts:
            for fn, prs in parts:
                if prs:
                    _log_import(c, dsid, fn, prs, note)
        else:
            _log_import(c, dsid, file or source, rows, note)
    return dsid


def _register_lots(c, rows: list[dict]):
    """把数据里出现的批号登记进批号簿，已存在则把启用/停用日期放宽到覆盖范围。

    质控品按「一瓶一条」登记到 qc_lot（同一批号的多个项目只建一条主档），
    各项目的靶值落在 qc_lot_item；试剂仍按「一项一批号」记在 lot_info。
    """
    qc_lots: dict[tuple, list] = {}
    rg_lots: dict[tuple, list] = {}
    for r in rows:
        if r.get("lot"):
            k = (r.get("instrument") or "", r.get("level") or "", r["lot"])
            qc_lots.setdefault(k, []).append(r["d"])
        if r.get("reagent_lot"):
            k = (r.get("instrument") or "", r.get("item_code") or "", "", r["reagent_lot"])
            rg_lots.setdefault(k, []).append(r["d"])
    ts = now()

    def pick(match: dict, field: str) -> str:
        """从行里取某个匹配条件下的附属信息（效期、质控品名称、试剂厂家）。"""
        for r in rows:
            if r.get(field) and all((r.get(k) or "") == v for k, v in match.items()):
                return str(r[field]).strip()
        return ""

    for (inst, level, lot), dates in qc_lots.items():
        ds = [d for d in dates if d]
        lo, hi = (min(ds), max(ds)) if ds else (None, None)
        key = {"instrument": inst, "level": level, "lot": lot}
        expire = pick(key, "lot_expire")
        qname = pick(key, "qc_name")
        row = c.execute("SELECT id,start_d,end_d FROM qc_lot WHERE instrument=? AND level=? AND lot=?",
                        (inst, level, lot)).fetchone()
        if row:
            c.execute(
                "UPDATE qc_lot SET start_d=?,end_d=?,"
                " name=COALESCE(NULLIF(?,''),name), expire_d=COALESCE(NULLIF(?,''),expire_d),"
                " updated_at=? WHERE id=?",
                (min(filter(None, [row["start_d"], lo]), default=lo),
                 max(filter(None, [row["end_d"], hi]), default=hi), qname, expire, ts, row["id"]))
            lid = row["id"]
        else:
            cur = c.execute(
                "INSERT INTO qc_lot(instrument,level,lot,name,start_d,end_d,expire_d,src,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,'import',?,?)",
                (inst, level, lot, qname or None, lo, hi, expire or None, ts, ts))
            lid = cur.lastrowid
        # 把这一批号在数据里出现过的项目建成明细，只有名字没有靶值，用户点开就能直接填。
        # 已存在的批号也要走这一步：同一瓶质控品后来加了新项目（或换了以名称为主键的导入），
        # 明细不补就会出现「靶值表有这一项、批号明细里却没有」，两栏自然对不上。
        for code in sorted({r.get("item_code") for r in rows
                            if (r.get("instrument") or "") == inst
                            and (r.get("level") or "") == level and r.get("lot") == lot
                            and r.get("item_code")}):
            nm = next((r.get("item_name") for r in rows
                       if (r.get("item_code") or "") == code), "")
            c.execute(
                "INSERT OR IGNORE INTO qc_lot_item(lot_id,item_code,item_name,unit,updated_at)"
                " VALUES(?,?,?,'',?)", (lid, code, nm or "", ts))

    for (inst, code, level, lot), dates in rg_lots.items():
        name = next((r.get("item_name") for r in rows
                     if (r.get("instrument") or "") == inst and (r.get("item_code") or "") == code), "")
        ds = [d for d in dates if d]
        lo, hi = (min(ds), max(ds)) if ds else (None, None)
        key = {"instrument": inst, "item_code": code, "reagent_lot": lot}
        expire = pick(key, "reagent_expire")
        vendor = pick(key, "reagent_vendor")
        row = c.execute(
            "SELECT id,start_d,end_d FROM lot_info WHERE kind='reagent' AND instrument=?"
            " AND item_code=? AND lot=?", (inst, code, lot)).fetchone()
        if row:
            c.execute(
                "UPDATE lot_info SET start_d=?,end_d=?,"
                " expire_d=COALESCE(NULLIF(?,''),expire_d), vendor=COALESCE(NULLIF(?,''),vendor),"
                " updated_at=? WHERE id=?",
                (min(filter(None, [row["start_d"], lo]), default=lo),
                 max(filter(None, [row["end_d"], hi]), default=hi), expire, vendor, ts, row["id"]))
        else:
            c.execute(
                "INSERT INTO lot_info(kind,instrument,item_code,item_name,level,lot,start_d,end_d,"
                "expire_d,vendor,src,created_at,updated_at)"
                " VALUES('reagent',?,?,?,?,?,?,?,?,?,'import',?,?)",
                (inst, code, name or "", level, lot, lo, hi, expire or None, vendor or None, ts, ts))


def _log_import(c, dsid: int, file: str, rows: list[dict], note: str):
    months = sorted({(r.get("d") or "")[:7] for r in rows if r.get("d")})
    ql = sorted({r["lot"] for r in rows if r.get("lot")})
    rl = sorted({r["reagent_lot"] for r in rows if r.get("reagent_lot")})
    c.execute(
        "INSERT INTO import_log(dataset_id,at,file,rows,months,qc_lots,reagent_lots,note)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (dsid, now(), file, len(rows), ",".join(months), ",".join(ql), ",".join(rl), note or ""),
    )


def _sig(v, n: int = 6):
    """收敛浮点尾数：0.36119999999999997 → 0.3612。None / 非数值原样返回。"""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    if f == 0 or not (abs(f) < float("inf")):
        return f
    return float(f"{f:.{n}g}")


def _build_targets(c, dsid: int, rows: list[dict]):
    """优先用行内自带靶值（实验室累积值）；其次批号登记簿；最后用本月数据推算。"""
    groups: dict[tuple, list] = {}
    for r in rows:
        k = (r.get("instrument") or "", r.get("item_code") or "", r.get("level") or "", r.get("lot") or "")
        groups.setdefault(k, []).append(r)

    for k, pts in groups.items():
        inst, code, level, lot = k
        first = pts[0]
        tm = first.get("_target_mean")
        tsd = first.get("_target_sd")
        src = "lab"
        if tm is None or not tsd:
            # 批号登记簿里若已录过该批号的靶值/SD，直接采用，不必每月重推
            reg = c.execute(
                "SELECT i.mean,i.sd FROM qc_lot_item i JOIN qc_lot l ON l.id=i.lot_id"
                " WHERE l.instrument=? AND i.item_code=? AND l.level=? AND l.lot=?"
                " AND i.mean IS NOT NULL AND i.sd IS NOT NULL",
                (inst, code, level, lot),
            ).fetchone() if lot else None
            if reg:
                tm, tsd, src = reg["mean"], reg["sd"], "lot"
        if tm is not None and tsd:
            mean_v, sd_v = float(tm), float(tsd)
        else:
            st = qc.compute_stats([p["value"] for p in pts])
            mean_v, sd_v, src = st["mean"], st["sd"], "month"
        # 统计量会带出 0.36119999999999997 这类浮点尾数，直接存会在界面上把输入框撑爆、
        # 显示成一串截断的数字。入库前统一收敛到 6 位有效数字。
        mean_v, sd_v = _sig(mean_v), _sig(sd_v)
        cv = (sd_v / mean_v * 100.0) if (mean_v and sd_v) else None
        cv = _sig(cv)
        # 这一段用到的试剂批号：文件里带了就存下来，靶值栏直接显示，省得再去登记一遍
        rg = next((p.get("reagent_lot") for p in pts if p.get("reagent_lot")), "") or ""
        c.execute(
            "INSERT INTO qc_target(dataset_id,instrument,item_code,item_name,unit,level,lot,"
            "mean,sd,cv,src,reagent_lot,start_d,end_d)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dsid, inst, code, first.get("item_name"), first.get("unit"), level, lot,
             mean_v, sd_v, cv, src, rg, None, None),
        )


def list_datasets() -> list[dict]:
    with model.conn() as c:
        rs = c.execute(
            "SELECT d.*, (SELECT COUNT(*) FROM qc_result r WHERE r.dataset_id=d.id) n "
            "FROM dataset d ORDER BY d.id DESC"
        ).fetchall()
        return [dict(r) for r in rs]


def get_dataset(dsid: int) -> dict | None:
    with model.conn() as c:
        r = c.execute("SELECT * FROM dataset WHERE id=?", (dsid,)).fetchone()
        return dict(r) if r else None


def load_rows(dsid: int, month: str | None = None) -> list[dict]:
    sql = "SELECT * FROM qc_result WHERE dataset_id=?"
    args: list = [dsid]
    if month:
        sql += " AND d LIKE ?"
        args.append(month + "%")
    sql += " ORDER BY ts, id"
    with model.conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def load_targets(dsid: int) -> dict:
    with model.conn() as c:
        rs = c.execute("SELECT * FROM qc_target WHERE dataset_id=?", (dsid,)).fetchall()
    out = {}
    for r in rs:
        k = (r["instrument"] or "", r["item_code"] or "", r["level"] or "", r["lot"] or "")
        out[k] = dict(r)
    return out


def months_of(dsid: int) -> list[str]:
    with model.conn() as c:
        rs = c.execute(
            "SELECT DISTINCT substr(d,1,7) m FROM qc_result WHERE dataset_id=? ORDER BY m DESC", (dsid,)
        ).fetchall()
        return [r["m"] for r in rs if r["m"]]


def update_target(tid: int, mean_v, sd_v, reagent_lot=None):
    """保存一行的靶值/SD。返回 (cv, 受影响行数)——行数为 0 说明 id 不存在。

    V0.35 起这一行还带试剂批号，并且**双向同步**：
      · 质控品批号的「项目明细」里同一瓶同一项的靶值/SD 跟着改，两栏不再各说各话；
      · 试剂批号改了，本数据集这一段的结果也一起改，批间差才分得出来。
    """
    mean_v, sd_v = _sig(mean_v), _sig(sd_v)
    cv = _sig((sd_v / mean_v * 100.0) if (mean_v and sd_v) else None)
    with model.conn() as c:
        t = c.execute("SELECT * FROM qc_target WHERE id=?", (tid,)).fetchone()
        if not t:
            return cv, 0
        inst, code, level, lot = (t["instrument"] or "", t["item_code"] or "",
                                  t["level"] or "", t["lot"] or "")
        if reagent_lot is None:
            c.execute("UPDATE qc_target SET mean=?,sd=?,cv=?,src='manual' WHERE id=?",
                      (mean_v, sd_v, cv, tid))
        else:
            rg = str(reagent_lot or "").strip()
            # 「A / B」是多批号的展示值，不是单个批号；落库会把两段合并且不可逆
            if "/" in rg:
                rg = ""
            # 这一段本月已经用过别的批号（换批当月），就不能整段覆盖——
            # 否则 12 点 A + 10 点 B 会变成 22 点 A，批间差再也分不出来。
            # 这种情形改批号一律走【＋登记批号】按启用日期分段。
            cur_lots = {x[0] for x in c.execute(
                "SELECT DISTINCT reagent_lot FROM qc_result WHERE dataset_id=?"
                " AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
                " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?"
                " AND COALESCE(reagent_lot,'')!=''",
                (t["dataset_id"], inst, code, level, lot)).fetchall()}
            if rg and cur_lots - {rg}:
                rg = ""            # 只更新靶值/SD，不动结果上的批号
            if rg:
                c.execute("UPDATE qc_target SET mean=?,sd=?,cv=?,src='manual',reagent_lot=? WHERE id=?",
                          (mean_v, sd_v, cv, rg, tid))
            else:
                c.execute("UPDATE qc_target SET mean=?,sd=?,cv=?,src='manual' WHERE id=?",
                          (mean_v, sd_v, cv, tid))
            # 这一段结果改用新批号：按「数据集 + 仪器 + 项目 + 水平 + 质控批号」定位，
            # 时间上不动其余段，换批当月两段各归各的批号。
            if rg:
                sp = c.execute(
                    "SELECT MIN(d) s, MAX(d) e FROM qc_result WHERE dataset_id=?"
                    " AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
                    " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?",
                    (t["dataset_id"], inst, code, level, lot)).fetchone()
                c.execute(
                    "UPDATE qc_result SET reagent_lot=? WHERE dataset_id=?"
                    " AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
                    " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?",
                    (rg, t["dataset_id"], inst, code, level, lot))
                _ensure_reagent_lot(c, inst, code, t["item_name"] or "", rg,
                                    (sp or {})["s"] if sp else None,
                                    (sp or {})["e"] if sp else None)
        # 同步质控品批号明细（同一瓶同一项只存在一条）
        if lot:
            c.execute(
                "UPDATE qc_lot_item SET mean=?,sd=?,src='manual',updated_at=?"
                " WHERE item_code=? AND lot_id IN (SELECT id FROM qc_lot"
                " WHERE instrument=? AND level=? AND lot=?)",
                (_sig(mean_v), _sig(sd_v), now(), code, inst, level, lot))
    return cv, 1


def _ensure_reagent_lot(c, inst: str, code: str, name: str, lot: str,
                        lo: str | None = None, hi: str | None = None,
                        widen: bool = True) -> None:
    """登记一个试剂批号（已存在就只把启用/停用区间放宽）。

    widen=False 时只管登记、不动已有区间：靶值栏把一段改成一个批号，
    不该顺手把这个批号的生效日期撑到整段——那会把「A 到 10-15、B 从 10-16」
    的用料历史抹平，事后想按日期再分段就分不出来了。
    """
    row = c.execute(
        "SELECT id,start_d,end_d FROM lot_info WHERE kind='reagent' AND instrument=?"
        " AND item_code=? AND lot=?", (inst, code, lot)).fetchone()
    ts = now()
    if row:
        if not widen:
            return
        c.execute("UPDATE lot_info SET start_d=?,end_d=?,updated_at=? WHERE id=?",
                  (min(filter(None, [row["start_d"], lo]), default=lo),
                   max(filter(None, [row["end_d"], hi]), default=hi), ts, row["id"]))
        return
    c.execute(
        "INSERT INTO lot_info(kind,instrument,item_code,item_name,level,lot,start_d,end_d,"
        "src,created_at,updated_at) VALUES('reagent',?,?,?,'',?,?,?,'manual',?,?)",
        (inst, code, name or "", lot, lo, hi, ts, ts))


def set_target_lots(tid: int, lots) -> dict:
    """把某一段的试剂批号设为所选的一个或多个批号。

    V0.38 起靶值栏的试剂批号改成多选下拉，选两个以上时不能整段改成一个值
    （那会把 12 点 A + 10 点 B 变成 22 点 A，批间差再也分不出来），
    所以按各批号在 lot_info 里登记的启用 / 停用日期把这一段结果分开归位：
      · 只有一个批号：整段覆盖，与以前一致
      · 多个批号：逐点判断落在哪个批号的日期区间内，落在谁的区间就记谁
      · 没有任何区间覆盖到的点保持原样，回来告诉前端有多少点没分到
    靶值 / SD 不受影响，仍是整段一套（qc_target 的粒度是质控批号）。
    """
    lots = [str(x).strip() for x in (lots or []) if str(x).strip()]
    with model.conn() as c:
        t = c.execute("SELECT * FROM qc_target WHERE id=?", (tid,)).fetchone()
        if not t:
            raise ValueError("该行已不存在，请刷新页面")
        inst, code, level, lot = (t["instrument"] or "", t["item_code"] or "",
                                  t["level"] or "", t["lot"] or "")
        where = (" WHERE dataset_id=? AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
                 " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?")
        args = (t["dataset_id"], inst, code, level, lot)
        rows = c.execute("SELECT id,d,COALESCE(reagent_lot,'') rg FROM qc_result" + where,
                         args).fetchall()
        ds = sorted({r["d"] for r in rows if r["d"]})
        d0, d1 = (ds[0], ds[-1]) if ds else (None, None)

        if not lots:
            return {"ok": True, "mode": "clear", "lots": [], "n": len(rows),
                    "assigned": 0, "unmatched": len(rows), "no_range": []}

        if len(lots) == 1:
            # 这一段原本只有这一个批号时才补登日期区间；原本还有别的批号，
            # 说明是多批号段被改成了单批号，此时登记整段日期会把用料历史抹平。
            only_one = not ({r["rg"] for r in rows if r["rg"]} - {lots[0]})
            c.execute("UPDATE qc_result SET reagent_lot=?" + where, (lots[0],) + args)
            c.execute("UPDATE qc_target SET reagent_lot=? WHERE id=?", (lots[0], tid))
            _ensure_reagent_lot(c, inst, code, t["item_name"] or "", lots[0],
                                d0 if only_one else None, d1 if only_one else None,
                                widen=False)
            return {"ok": True, "mode": "single", "lots": lots, "n": len(rows),
                    "assigned": len(rows), "unmatched": 0, "no_range": []}

        rng, no_range = {}, []
        for lt in lots:
            r = c.execute(
                "SELECT start_d,end_d FROM lot_info WHERE kind='reagent' AND instrument=?"
                " AND item_code=? AND lot=?", (inst, code, lt)).fetchone()
            if r and (r["start_d"] or r["end_d"]):
                rng[lt] = (r["start_d"] or "", r["end_d"] or "9999-12-31")
            else:
                no_range.append(lt)

        per = {lt: 0 for lt in lots}
        unmatched = 0
        for row in rows:
            d = row["d"] or ""
            hit = None
            for lt in lots:            # 按选择顺序优先，区间重叠时以先选的为准
                a, b = rng.get(lt, ("", ""))
                if a and a <= d <= b:
                    hit = lt
                    break
            if not hit:
                unmatched += 1
                continue
            per[hit] += 1
            if row["rg"] != hit:
                c.execute("UPDATE qc_result SET reagent_lot=? WHERE id=?", (hit, row["id"]))
        # 靶值行上记第一个批号：报表的「试剂批号」列只有一个格子，
        # 真正的分段信息在结果表里（批间差按结果的 reagent_lot 分组）。
        c.execute("UPDATE qc_target SET reagent_lot=? WHERE id=?", (lots[0], tid))
        return {"ok": True, "mode": "multi", "lots": lots, "n": len(rows),
                "assigned": len(rows) - unmatched, "unmatched": unmatched,
                "per_lot": per, "no_range": no_range}


def update_target_lot(tid: int, lot=None, expire_d=None) -> dict:
    """在「靶值 / SD」栏就地改质控批号或效期。

    改批号不能只改 qc_target：图上画的是 qc_result.lot，两处不一致就会出现
    「靶值页写着新批号、质控图上还标着旧批号」。所以这一段结果一起改，
    批号主档也一并改名或并入。
    """
    with model.conn() as c:
        t = c.execute("SELECT * FROM qc_target WHERE id=?", (tid,)).fetchone()
        if not t:
            raise ValueError("该行已不存在，请刷新页面")
        inst, code, level = (t["instrument"] or "", t["item_code"] or "", t["level"] or "")
        old = t["lot"] or ""
        new = old if lot is None else str(lot or "").strip()
        if new != old:
            c.execute(
                "UPDATE qc_result SET lot=? WHERE dataset_id=?"
                " AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
                " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?",
                (new, t["dataset_id"], inst, code, level, old))
            c.execute("UPDATE qc_target SET lot=? WHERE id=?", (new, tid))
            _rename_qc_lot(c, inst, level, old, new, code, t["item_name"] or "")
        if expire_d is not None:
            _set_qc_lot_expire(c, inst, level, new, t["item_name"] or "", expire_d)
    return {"old": old, "lot": new}


def _rename_qc_lot(c, inst: str, level: str, old: str, new: str, code: str, name: str):
    """批号改名：新批号没有主档就把旧主档改名，已有主档就把项目并过去。"""
    if not old and not new:
        return
    ts = now()
    src = c.execute("SELECT id FROM qc_lot WHERE instrument=? AND level=? AND lot=?",
                    (inst, level, old)).fetchone() if old else None
    dst = c.execute("SELECT id FROM qc_lot WHERE instrument=? AND level=? AND lot=?",
                    (inst, level, new)).fetchone() if new else None
    if not new:
        # 清空批号：明细归到「未标注」这一档，不删瓶子（数据还在，只是没批号）
        if src:
            c.execute("UPDATE qc_lot SET lot='',updated_at=? WHERE id=?", (ts, src["id"]))
        return
    if src and not dst:
        c.execute("UPDATE qc_lot SET lot=?,updated_at=? WHERE id=?", (new, ts, src["id"]))
        return
    if src and dst:
        c.execute("UPDATE OR IGNORE qc_lot_item SET lot_id=? WHERE lot_id=?", (dst["id"], src["id"]))
        c.execute("DELETE FROM qc_lot_item WHERE lot_id=?", (src["id"],))
        c.execute("DELETE FROM qc_lot WHERE id=?", (src["id"],))
        c.execute("UPDATE qc_lot SET updated_at=? WHERE id=?", (ts, dst["id"]))
        return
    if not src and not dst:
        cur = c.execute(
            "INSERT INTO qc_lot(instrument,level,lot,start_d,src,created_at,updated_at)"
            " VALUES(?,?,?,?,'manual',?,?)", (inst, level, new, None, ts, ts))
        c.execute("INSERT OR IGNORE INTO qc_lot_item(lot_id,item_code,item_name,unit,"
                  "mean,sd,src,updated_at) VALUES(?,?,?,'',NULL,NULL,'manual',?)",
                  (cur.lastrowid, code, name, ts))


def _set_qc_lot_expire(c, inst: str, level: str, lot: str, name: str, expire_d: str):
    ts = now()
    row = c.execute("SELECT id FROM qc_lot WHERE instrument=? AND level=? AND lot=?",
                    (inst, level, lot)).fetchone() if lot else None
    if row:
        c.execute("UPDATE qc_lot SET expire_d=?,updated_at=? WHERE id=?",
                  (str(expire_d or "").strip(), ts, row["id"]))
        return
    cur = c.execute(
        "INSERT INTO qc_lot(instrument,level,lot,expire_d,src,created_at,updated_at)"
        " VALUES(?,?,?,?,'manual',?,?)", (inst, level, lot, str(expire_d or "").strip(), ts, ts))
    c.execute("INSERT OR IGNORE INTO qc_lot_item(lot_id,item_code,item_name,unit,src,updated_at)"
              " VALUES(?,?,?,'','manual',?)", (cur.lastrowid, "", name, ts))


def targets_for(dsid: int) -> dict:
    """返回 {(instrument,item,level,lot): {mean,sd,src,...}} 供分析使用。"""
    t = load_targets(dsid)
    out = {}
    for k, v in t.items():
        out[k] = {"mean": v["mean"], "sd": v["sd"], "src": v["src"], "id": v["id"], "cv": v["cv"]}
    return out


def list_targets(dsid: int) -> list[dict]:
    with model.conn() as c:
        rs = c.execute(
            "SELECT * FROM qc_target WHERE dataset_id=? ORDER BY item_code, level", (dsid,)
        ).fetchall()
        return [dict(r) for r in rs]


# ---------------------------------------------------------------- 项目字典
def item_catalog() -> list[dict]:
    """项目字典，供登记表单做下拉与模糊搜索。

    来源有两处：
      1. 已导入的质控结果（带名称、单位、出现次数，最可信）
      2. 批号登记簿里手工录过的项目（新开展、还没导入数据时也能选到）
    数据来源优先，批号簿只补名称/补遗漏，不覆盖已有名称。
    """
    with model.conn() as c:
        rs = c.execute(
            "SELECT item_code code, MAX(item_name) name, MAX(unit) unit,"
            " COUNT(*) n, MAX(d) last_d"
            " FROM qc_result WHERE item_code IS NOT NULL AND item_code!=''"
            " GROUP BY item_code"
        ).fetchall()
        out = {r["code"]: {"code": r["code"], "name": r["name"] or "",
                           "unit": r["unit"] or "", "n": r["n"],
                           "last_d": r["last_d"] or "", "src": "data"}
               for r in rs}
        extra = c.execute(
            "SELECT item_code code, MAX(item_name) name FROM qc_lot_item"
            " WHERE item_code IS NOT NULL AND item_code!='' GROUP BY item_code"
            " UNION ALL "
            "SELECT item_code code, MAX(item_name) name FROM lot_info"
            " WHERE item_code IS NOT NULL AND item_code!='' GROUP BY item_code"
        ).fetchall()
    for r in extra:
        o = out.get(r["code"])
        if o:
            if not o["name"] and r["name"]:
                o["name"] = r["name"]
        else:
            out[r["code"]] = {"code": r["code"], "name": r["name"] or "", "unit": "",
                              "n": 0, "last_d": "", "src": "lot"}
    return sorted(out.values(), key=lambda x: (x["code"] or "").upper())


def instrument_list() -> list[dict]:
    """仪器清单，同样供下拉选择。"""
    with model.conn() as c:
        rs = c.execute(
            "SELECT instrument name, COUNT(*) n FROM qc_result"
            " WHERE instrument IS NOT NULL AND instrument!=''"
            " GROUP BY instrument ORDER BY instrument"
        ).fetchall()
        extra = c.execute(
            "SELECT DISTINCT instrument name FROM qc_lot"
            " WHERE instrument IS NOT NULL AND instrument!=''"
            " UNION SELECT DISTINCT instrument FROM lot_info"
            " WHERE instrument IS NOT NULL AND instrument!=''"
        ).fetchall()
    out = [{"name": r["name"], "n": r["n"]} for r in rs]
    have = {x["name"] for x in out}
    for r in extra:
        if r["name"] not in have:
            out.append({"name": r["name"], "n": 0})
    return out


def dataset_instruments(dsid: int) -> list[dict]:
    """这个数据集里的仪器清单（带专业组与点数），供数据页/月报/历史页筛选。

    多台仪器混在一个数据集里很常见（同一院多台生化、生化+免疫一起导），
    只给一台仪器的项目做报表时，先要知道有哪些仪器可选。
    """
    with model.conn() as c:
        rs = c.execute(
            "SELECT instrument name, group_name grp, COUNT(*) n,"
            " COUNT(DISTINCT item_code) items, MIN(d) d0, MAX(d) d1"
            " FROM qc_result WHERE dataset_id=? AND instrument IS NOT NULL AND instrument!=''"
            " GROUP BY instrument, group_name ORDER BY instrument", (dsid,)
        ).fetchall()
    out: dict = {}
    for r in rs:
        o = out.setdefault(r["name"], {"name": r["name"], "n": 0, "items": 0,
                                       "groups": [], "d0": "", "d1": ""})
        o["n"] += r["n"]
        o["items"] = max(o["items"], r["items"])
        if r["grp"]:
            o["groups"].append(r["grp"])
        o["d0"] = min(filter(None, [o["d0"], r["d0"]]), default="")
        o["d1"] = max(filter(None, [o["d1"], r["d1"]]), default="")
    for o in out.values():
        o["groups"] = sorted(set(o["groups"]), key=qc.group_key)
        o["group"] = "/".join(o["groups"])
    return sorted(out.values(), key=lambda x: x["name"])


def dataset_groups(dsid: int) -> list[dict]:
    """数据集里的专业组清单（带项目数与点数），供「生化/免疫分开看」的下拉。

    顺带把每个组的项目代码带出来：靶值行本身没有专业组字段，
    前端要靠这张表把「项目代码 → 专业组」反查出来，才能按组筛选。
    """
    with model.conn() as c:
        rs = c.execute(
            "SELECT group_name grp, COUNT(*) n, COUNT(DISTINCT item_code) items,"
            " COUNT(DISTINCT instrument) insts FROM qc_result WHERE dataset_id=?"
            " GROUP BY group_name", (dsid,)
        ).fetchall()
        codes: dict = {}
        for r in c.execute(
                "SELECT DISTINCT group_name grp, item_code FROM qc_result WHERE dataset_id=?",
                (dsid,)):
            codes.setdefault(r["grp"] or "未分组", []).append(r["item_code"])
    out = [{"name": r["grp"] or "未分组", "n": r["n"], "items": r["items"],
            "n_instruments": r["insts"],
            "codes": sorted(x for x in codes.get(r["grp"] or "未分组", []) if x)}
           for r in rs]
    return sorted(out, key=lambda x: qc.group_key(x["name"]))


def get_target_scope(dsid: int) -> str:
    """靶值口径：instrument=各仪器各设一套（默认）；shared=所有仪器共用一套。

    存在 setting 里而不是 dataset 表，是为了不动老库结构；键带数据集 id，
    不同数据集可以各选各的——有的院两台仪器完全一致，有的差得多。
    """
    v = (get_setting(f"target_scope:{dsid}", "") or "").strip()
    return v if v in ("instrument", "shared") else "instrument"


def set_target_scope(dsid: int, scope: str) -> str:
    v = "shared" if (scope or "").strip() == "shared" else "instrument"
    set_setting(f"target_scope:{dsid}", v)
    return v


# ---------------------------------------------------------------- 批号登记
LOT_KINDS = {"qc": "质控品批号", "reagent": "试剂批号"}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def list_lots(kind: str | None = None, instrument: str | None = None,
              item_code: str | None = None) -> list[dict]:
    """试剂批号列表。质控品已改为「批号主档 + 项目明细」，走 qc_lot_list()。"""
    sql = "SELECT * FROM lot_info WHERE kind='reagent'"
    args: list = []
    if instrument:
        sql += " AND instrument=?"
        args.append(instrument)
    if item_code:
        sql += " AND item_code=?"
        args.append(item_code)
    sql += " ORDER BY item_code, lot"
    with model.conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


# ---- 质控品批号：一瓶（仪器 × 水平 × 批号）一条主档，靶值/SD 挂在项目明细上 ----
def qc_lot_list(with_items: bool = True) -> list[dict]:
    with model.conn() as c:
        heads = [dict(r) for r in c.execute(
            "SELECT * FROM qc_lot ORDER BY level, lot, instrument").fetchall()]
        items = [dict(r) for r in c.execute(
            "SELECT * FROM qc_lot_item ORDER BY item_code").fetchall()]
    bucket: dict[int, list] = {}
    for it in items:
        bucket.setdefault(it["lot_id"], []).append(it)
    for h in heads:
        its = bucket.get(h["id"], []) if with_items else []
        h["items"] = its
        h["n_items"] = len(bucket.get(h["id"], []))
    return heads


def save_qc_lot(d: dict) -> int:
    """新增或更新批号主档。(仪器, 水平, 批号) 相同即同一条，只传要改的字段。

    传 old_lot 表示这是「改批号」而不是新建：主档改名/合并之外，靶值行与结果
    也要一起改，否则会出现「批号栏叫新名字、靶值栏还挂着旧名字」。
    """
    lot = (d.get("lot") or "").strip()
    if not lot:
        raise ValueError("批号不能为空")
    inst = (d.get("instrument") or "").strip()
    level = (d.get("level") or "").strip()
    old_lot = (d.get("old_lot") or "").strip()
    old_inst = (d.get("old_instrument") or inst).strip() or inst
    old_level = (d.get("old_level") or level).strip() or level
    ts = now()
    with model.conn() as c:
        if old_lot and (old_lot != lot or old_inst != inst or old_level != level):
            _rename_qc_lot(c, old_inst, old_level, old_lot, lot, "", "")
            _retag_lot(c, old_inst, old_level, old_lot, lot)
        row = c.execute("SELECT * FROM qc_lot WHERE instrument=? AND level=? AND lot=?",
                        (inst, level, lot)).fetchone()

        def pick(k):
            if k in d:
                v = d.get(k)
                return (v or "").strip() if isinstance(v, str) else v
            return row[k] if row else None

        name, vendor = pick("name"), pick("vendor")
        start_d, end_d = pick("start_d"), pick("end_d")
        expire_d, note = pick("expire_d"), pick("note")
        if row:
            c.execute(
                "UPDATE qc_lot SET name=?,vendor=?,start_d=?,end_d=?,expire_d=?,note=?,"
                "src='manual',updated_at=? WHERE id=?",
                (name, vendor, start_d, end_d, expire_d, note, ts, row["id"]))
            return row["id"]
        cur = c.execute(
            "INSERT INTO qc_lot(instrument,level,lot,name,vendor,start_d,end_d,expire_d,note,src,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'manual',?,?)",
            (inst, level, lot, name, vendor, start_d, end_d, expire_d, note, ts, ts))
        return cur.lastrowid


def _retag_lot(c, inst: str, level: str, old: str, new: str) -> None:
    """批号改名后，把靶值行与结果里的旧批号换成新批号。

    只改完全相同的 (仪器, 水平, 旧批号) —— 换了批号文字就是换了瓶子，
    别的仪器/水平的同号批号不受影响。
    """
    if not old or not new or old == new:
        return
    c.execute("UPDATE qc_target SET lot=? WHERE instrument=? AND level=? AND lot=?",
              (new, inst, level, old))
    c.execute("UPDATE qc_result SET lot=? WHERE COALESCE(instrument,'')=?"
              " AND COALESCE(level,'')=? AND COALESCE(lot,'')=?",
              (new, inst, level, old))



def save_qc_lot_item(lot_id, d: dict) -> int:
    """录一项靶值/SD。改完把同批号的 qc_target 一并同步，省得逐月点「存」。"""
    lot_id = int(lot_id)
    code = (d.get("item_code") or "").strip()
    name = (d.get("item_name") or "").strip()
    if not code and not name:
        raise ValueError("项目代码与名称至少填一个")
    mean_v, sd_v = _num(d.get("mean")), _num(d.get("sd"))
    if mean_v is not None and mean_v <= 0:
        raise ValueError("靶值必须大于 0")
    if sd_v is not None and sd_v <= 0:
        raise ValueError("SD 必须大于 0")
    ts = now()
    with model.conn() as c:
        head = c.execute("SELECT * FROM qc_lot WHERE id=?", (lot_id,)).fetchone()
        if not head:
            raise ValueError("批号不存在")
        row = c.execute("SELECT * FROM qc_lot_item WHERE lot_id=? AND item_code=?",
                        (lot_id, code)).fetchone()
        if row:
            c.execute(
                "UPDATE qc_lot_item SET item_name=COALESCE(?,item_name),unit=COALESCE(?,unit),"
                "mean=?,sd=?,note=COALESCE(?,note),src='manual',updated_at=? WHERE id=?",
                (name or None, d.get("unit") or None, mean_v, sd_v,
                 (d.get("note") or None), ts, row["id"]))
            iid = row["id"]
        else:
            cur = c.execute(
                "INSERT INTO qc_lot_item(lot_id,item_code,item_name,unit,mean,sd,note,src,updated_at)"
                " VALUES(?,?,?,?,?,?,?,'manual',?)",
                (lot_id, code, name, d.get("unit") or "", mean_v, sd_v, d.get("note"), ts))
            iid = cur.lastrowid

        # 批号簿里定了靶值，就把已导入数据里同批号的靶值一并改过来，
        # 否则用户得逐个数据集点「存」，很容易漏。
        # src 写 manual：这是本人这次亲手定的 SD，靶值页「依据」要据此标「自建」。
        # V0.35 起不再跳过 src=manual 的行——两栏（靶值与SD / 质控品批号）要求双向同步，
        # 留着这个过滤会出现「在批号栏改完、靶值栏还是旧值」的错觉。
        if mean_v and sd_v:
            m, s2 = _sig(mean_v), _sig(sd_v)
            cv = _sig(s2 / m * 100.0)
            c.execute(
                "UPDATE qc_target SET mean=?,sd=?,cv=?,src='manual'"
                " WHERE instrument=? AND item_code=? AND level=? AND lot=?",
                (m, s2, cv, head["instrument"], code, head["level"], head["lot"]))
    return iid


def delete_qc_lot(lid) -> None:
    with model.conn() as c:
        c.execute("DELETE FROM qc_lot_item WHERE lot_id=?", (int(lid),))
        c.execute("DELETE FROM qc_lot WHERE id=?", (int(lid),))


def delete_qc_lot_item(iid) -> None:
    with model.conn() as c:
        c.execute("DELETE FROM qc_lot_item WHERE id=?", (int(iid),))


def lot_spans(dsid: int) -> dict:
    """各批号在本数据集里实际覆盖的日期区间与点数。

    换批当月的两批货各占一段时间，界面上要把这段时间显示出来，
    否则两个批号的靶值行看起来一模一样，分不清哪行管哪几天。
    """
    with model.conn() as c:
        rs = c.execute(
            "SELECT instrument,item_code,level,lot,MIN(d) s,MAX(d) e,COUNT(*) n"
            " FROM qc_result WHERE dataset_id=? AND lot IS NOT NULL AND lot!=''"
            " GROUP BY instrument,item_code,level,lot", (dsid,)).fetchall()
    out = {}
    for r in rs:
        out[(r["instrument"] or "", r["item_code"] or "", r["level"] or "", r["lot"] or "")] = {
            "s": r["s"] or "", "e": r["e"] or "", "n": r["n"] or 0}
    return out


def reagent_lot_spans(dsid: int) -> dict:
    """各质控段（仪器×项目×水平×质控批号）在本数据集里**实际用过的试剂批号**。

    靶值/SD 仍是整段一套、不随批次变；但同一个质控批号在一个月里换过两次试剂时，
    界面上只显示一个批号会让人以为整月同批，所以这里把这一段出现过的批号
    连同各自的日期区间与点数一起返回，按启用日排序。
    """
    with model.conn() as c:
        rs = c.execute(
            "SELECT COALESCE(instrument,'') inst, COALESCE(item_code,'') code,"
            " COALESCE(level,'') level, COALESCE(lot,'') qlot, reagent_lot rg,"
            " MIN(d) s, MAX(d) e, COUNT(*) n"
            " FROM qc_result WHERE dataset_id=? AND COALESCE(reagent_lot,'')!=''"
            " GROUP BY 1,2,3,4,5 ORDER BY MIN(d)", (dsid,)).fetchall()
    out: dict = {}
    for r in rs:
        out.setdefault((r["inst"], r["code"], r["level"], r["qlot"]), []).append({
            "lot": r["rg"] or "", "start_d": r["s"] or "", "end_d": r["e"] or "",
            "n": r["n"] or 0})
    return out


def save_lot(d: dict) -> int:
    """保存一条批号登记。

    试剂仍走 lot_info（(类型, 仪器, 项目, 批号) 相同即同一条）。
    质控品转给 save_qc_lot / save_qc_lot_item——老调用方不必改。
    """
    kind = (d.get("kind") or "reagent").strip()
    if kind == "qc":
        lid = save_qc_lot({
            "instrument": d.get("instrument"), "level": d.get("level"),
            "lot": d.get("lot"), "start_d": d.get("start_d"),
            "end_d": d.get("end_d"), "expire_d": d.get("expire_d"),
            "vendor": d.get("vendor"), "note": d.get("note"),
        })
        if d.get("item_code") and (d.get("mean") not in (None, "") or d.get("sd") not in (None, "")):
            save_qc_lot_item(lid, d)
        return lid
    if kind != "reagent":
        raise ValueError("批号类型只能是 qc 或 reagent")

    lot = (d.get("lot") or "").strip()
    if not lot:
        raise ValueError("批号不能为空")
    inst = (d.get("instrument") or "").strip()
    code = (d.get("item_code") or "").strip()
    ts = now()
    with model.conn() as c:
        row = c.execute(
            "SELECT * FROM lot_info WHERE kind='reagent' AND instrument=? AND item_code=? AND lot=?",
            (inst, code, lot)).fetchone()

        def keep(key: str, val):
            return val if key in d else (row[key] if row else None)

        vals = (
            keep("item_name", (d.get("item_name") or "").strip() or None),
            keep("start_d", (d.get("start_d") or "").strip() or None),
            keep("end_d", (d.get("end_d") or "").strip() or None),
            keep("expire_d", (d.get("expire_d") or "").strip() or None),
            keep("vendor", (d.get("vendor") or "").strip() or None),
            keep("note", (d.get("note") or "").strip() or None),
            ts,
        )
        if row:
            c.execute(
                "UPDATE lot_info SET item_name=?,start_d=?,end_d=?,expire_d=?,vendor=?,note=?,"
                "src='manual',updated_at=? WHERE id=?", vals + (row["id"],))
            lid = row["id"]
        else:
            cur = c.execute(
                "INSERT INTO lot_info(kind,instrument,item_code,item_name,level,lot,start_d,end_d,"
                "expire_d,vendor,note,src,created_at,updated_at)"
                " VALUES('reagent',?,?,?,'',?,?,?,?,?,?,'manual',?,?)",
                (inst, code, vals[0], lot, vals[1], vals[2], vals[3], vals[4], vals[5], ts, ts))
            lid = cur.lastrowid
        # 登记了批号就把落在启用区间内、原本没有试剂批号的结果补上——
        # 用户看到的「导入后试剂批号栏是空的」大多是因为导出文件里本来没这一列，
        # 手工登记一次就该反过来把数据补齐。
        _apply_reagent_lot(c, inst, code, lot, vals[1], vals[2], overwrite=False)
        return lid


def _apply_reagent_lot(c, inst: str, code: str, lot: str, lo, hi, overwrite: bool = False):
    """把某段日期内的结果/靶值行的试剂批号对齐到 lot。

    overwrite=False 只补空白（登记批号时的默认动作，不覆盖已导入的批号）；
    overwrite=True 强制改（在靶值栏直接改批号时由 update_target 自己处理，不在这里）。
    """
    if not lot:
        return
    where = ["COALESCE(instrument,'')=?", "COALESCE(item_code,'')=?"]
    args: list = [lot, inst, code]
    if not overwrite:
        where.append("COALESCE(reagent_lot,'')=''")
    if lo:
        where.append("d>=?")
        args.append(lo)
    if hi:
        where.append("d<=?")
        args.append(hi)
    c.execute("UPDATE qc_result SET reagent_lot=? WHERE " + " AND ".join(where), tuple(args))
    # 靶值行：这一段（质控批号）在日期上与该试剂批号有交集、且还没填批号的，一并标上
    for t in c.execute(
        "SELECT id,lot FROM qc_target WHERE COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
        " AND COALESCE(reagent_lot,'')=''", (inst, code)).fetchall():
        sp = c.execute(
            "SELECT MIN(d) s, MAX(d) e FROM qc_result WHERE COALESCE(instrument,'')=?"
            " AND COALESCE(item_code,'')=? AND COALESCE(lot,'')=?",
            (inst, code, t["lot"] or "")).fetchone()
        if not sp or not sp["s"]:
            continue
        if lo and sp["e"] and sp["e"] < lo:
            continue
        if hi and sp["s"] > hi:
            continue
        c.execute("UPDATE qc_target SET reagent_lot=? WHERE id=?", (lot, t["id"]))


def delete_lot(lid: int) -> None:
    with model.conn() as c:
        c.execute("DELETE FROM lot_info WHERE id=? AND kind='reagent'", (int(lid),))


def lots_used_in(dsid: int) -> dict:
    """该数据集里实际出现过的批号（质控品 + 试剂），按出现次数排。"""
    with model.conn() as c:
        qc_rows = c.execute(
            "SELECT instrument,item_code,item_name,level,lot,COUNT(*) n,MIN(d) s,MAX(d) e"
            " FROM qc_result WHERE dataset_id=? AND lot IS NOT NULL AND lot!=''"
            " GROUP BY instrument,item_code,level,lot ORDER BY item_code,level,lot",
            (dsid,),
        ).fetchall()
        rg_rows = c.execute(
            "SELECT instrument,item_code,item_name,'' level,reagent_lot lot,COUNT(*) n,MIN(d) s,MAX(d) e"
            " FROM qc_result WHERE dataset_id=? AND reagent_lot IS NOT NULL AND reagent_lot!=''"
            " GROUP BY instrument,item_code,reagent_lot ORDER BY item_code,lot",
            (dsid,),
        ).fetchall()
    return {"qc": [dict(r) for r in qc_rows], "reagent": [dict(r) for r in rg_rows]}


def reagent_lot_index(instrument: str = "") -> dict:
    """{项目代码: [试剂批号行…]}，一次查完，供靶值表逐行显示批号。

    批号簿登记过的 + 数据里出现过但没登记的，都算，后者标 src='data'，
    让用户一眼看出「这个批号是从数据里读出来的，还没登记日期」。
    """
    with model.conn() as c:
        rs = [dict(r) for r in c.execute(
            "SELECT * FROM lot_info WHERE kind='reagent' AND (?='' OR COALESCE(instrument,'')=?)"
            " ORDER BY COALESCE(start_d,''), lot", (instrument or "", instrument or "")).fetchall()]
        seen = {(r["item_code"] or "", r["lot"] or "") for r in rs}
        for r in c.execute(
            "SELECT item_code, reagent_lot lot, MAX(item_name) item_name,"
            " MIN(d) s, MAX(d) e, COUNT(*) n FROM qc_result"
            " WHERE COALESCE(reagent_lot,'')<>'' AND (?='' OR COALESCE(instrument,'')=?)"
            " GROUP BY item_code, reagent_lot", (instrument or "", instrument or "")).fetchall():
            if (r["item_code"] or "", r["lot"] or "") in seen:
                continue
            rs.append({"id": 0, "kind": "reagent", "instrument": instrument or "",
                       "item_code": r["item_code"] or "", "item_name": r["item_name"] or "",
                       "lot": r["lot"], "start_d": r["s"], "end_d": r["e"],
                       "src": "data", "n": r["n"]})
    out: dict = {}
    for r in rs:
        out.setdefault(r.get("item_code") or "", []).append(r)
    return out


def qc_lot_heads() -> dict:
    """{(仪器, 水平, 批号): 主档行}，靶值表里就地显示/修改效期用。"""
    with model.conn() as c:
        rs = c.execute("SELECT * FROM qc_lot").fetchall()
    return {(r["instrument"] or "", r["level"] or "", r["lot"] or ""): dict(r) for r in rs}


def reagent_lots_of(item_code: str, instrument: str = "") -> list[dict]:
    """某项目登记过的试剂批号（带启用/停用/效期），供靶值栏就地选与改。

    同一个月用两个批次试剂时，这里会有两条，各带自己的日期区间。
    """
    sql = ("SELECT * FROM lot_info WHERE kind='reagent' AND item_code=?"
           " AND (?='' OR COALESCE(instrument,'')=?)")
    args = [item_code or "", instrument or "", instrument or ""]
    sql += " ORDER BY COALESCE(start_d,'') , lot"
    with model.conn() as c:
        rs = [dict(r) for r in c.execute(sql, args).fetchall()]
        # 数据里出现过、但批号簿没登记的，也列出来——否则用户会以为「导入没同步」
        seen = {(r["lot"] or "") for r in rs}
        for r in c.execute(
            "SELECT DISTINCT reagent_lot lot, MIN(d) s, MAX(d) e FROM qc_result"
            " WHERE COALESCE(item_code,'')=? AND COALESCE(instrument,'')=?"
            " AND COALESCE(reagent_lot,'')<>'' GROUP BY reagent_lot",
            (item_code or "", instrument or "")).fetchall():
            if (r["lot"] or "") in seen:
                continue
            rs.append({"id": 0, "kind": "reagent", "instrument": instrument or "",
                       "item_code": item_code or "", "lot": r["lot"],
                       "start_d": r["s"], "end_d": r["e"], "src": "data"})
    return rs


def lot_compare(dsid: int, item_code: str, level: str = "", instrument: str = "") -> dict:
    """诊断批间差：同一项目在数据集内按**试剂批号**分段统计。

    换批当月两个批号各占一段时间，如果两段的均值有明显偏移，说明批间差没消化，
    不是随机误差。判定口径与月报一致，统一走 aqs.allow_bias()
    （WS/T 403 允许偏倚 → TEa/4 → 靶值 2SD），避免两处标准打架。
    """
    with model.conn() as c:
        tgt = c.execute(
            "SELECT mean, sd FROM qc_target WHERE dataset_id=? AND COALESCE(item_code,'')=?"
            " AND COALESCE(level,'')=? AND (?='' OR COALESCE(instrument,'')=?)"
            " ORDER BY CASE WHEN mean IS NULL THEN 1 ELSE 0 END, n DESC LIMIT 1",
            (dsid, item_code or "", level or "", instrument or "", instrument or ""),
        ).fetchone()
        rs = c.execute(
            "SELECT COALESCE(reagent_lot,'') lot, COUNT(*) n, MIN(d) s, MAX(d) e,"
            " AVG(value) mean FROM qc_result WHERE dataset_id=?"
            " AND COALESCE(item_code,'')=? AND COALESCE(level,'')=?"
            " AND (?='' OR COALESCE(instrument,'')=?)"
            " GROUP BY COALESCE(reagent_lot,'') ORDER BY COALESCE(MIN(d),''), lot",
            (dsid, item_code or "", level or "", instrument or "", instrument or ""),
        ).fetchall()
        vals = {}
        for r in rs:
            vv = [x["value"] for x in c.execute(
                "SELECT value FROM qc_result WHERE dataset_id=? AND COALESCE(item_code,'')=?"
                " AND COALESCE(level,'')=? AND COALESCE(reagent_lot,'')=?"
                " AND (?='' OR COALESCE(instrument,'')=?)",
                (dsid, item_code or "", level or "", r["lot"],
                 instrument or "", instrument or "")).fetchall()]
            vals[r["lot"]] = vv
    std = aqs.allow_bias(item_code or "", "", (tgt or {})["mean"] if tgt else None,
                         (tgt or {})["sd"] if tgt else None)
    allow = std["pct"]
    out = []
    base = None
    for r in rs:
        st = qc.compute_stats(vals.get(r["lot"]) or [])
        row = {"lot": r["lot"] or "", "n": st["n"], "start_d": r["s"] or "",
               "end_d": r["e"] or "", "mean": _sig(st["mean"]), "sd": _sig(st["sd"]),
               "cv": _sig(st["cv"])}
        if row["lot"] and base is None and st["mean"]:
            base = st["mean"]
        if base and st["mean"] is not None and allow is not None:
            d = st["mean"] - base
            row["diff"] = _sig(d)
            row["diff_pct"] = _sig(d / base * 100.0)
            row["ok"] = abs(row["diff_pct"]) <= allow
        else:
            row["diff"] = row["diff_pct"] = None
            row["ok"] = None
        out.append(row)
    return {"ok": True, "items": out, "tea": std["tea"],
            "allow_pct": allow if allow is not None else 0,
            "allow_src": std["src"],
            "n_lots": len([x for x in out if x["lot"]]),
            "note": (f"以第一个有批号的段为基准，允许偏差 ±{allow:.2f}%（{std['src']}）。"
                     if (out and allow is not None) else "缺乏判定依据：标准未收录且无设定 SD。")}


# ---------------------------------------------------------------- 导入记录
def import_logs(dsid: int | None = None, limit: int = 200) -> list[dict]:
    sql = "SELECT * FROM import_log"
    args: list = []
    if dsid:
        sql += " WHERE dataset_id=?"
        args.append(dsid)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with model.conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


# ---------------------------------------------------------------- 月度归档
def archives() -> dict:
    with model.conn() as c:
        return {r["month"]: dict(r) for r in c.execute("SELECT * FROM archive").fetchall()}


def archive_month(month: str, payload: dict) -> None:
    with model.conn() as c:
        c.execute(
            "INSERT INTO archive(month,n_points,n_items,n_datasets,datasets,summary_json,archived_at,note)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(month) DO UPDATE SET n_points=excluded.n_points,n_items=excluded.n_items,"
            "n_datasets=excluded.n_datasets,datasets=excluded.datasets,summary_json=excluded.summary_json,"
            "archived_at=excluded.archived_at,note=excluded.note",
            (month, payload.get("n_points"), payload.get("n_items"), payload.get("n_datasets"),
             json.dumps(payload.get("datasets") or [], ensure_ascii=False),
             json.dumps(payload.get("summary") or {}, ensure_ascii=False), now(),
             payload.get("note") or ""),
        )


def unarchive_month(month: str) -> None:
    with model.conn() as c:
        c.execute("DELETE FROM archive WHERE month=?", (month,))


def archived_months() -> set:
    with model.conn() as c:
        return {r["month"] for r in c.execute("SELECT month FROM archive").fetchall()}


# ---------------------------------------------------------------- 常用语
def phrases(category: str) -> list[dict]:
    with model.conn() as c:
        rs = c.execute(
            "SELECT * FROM phrase WHERE category=? ORDER BY use_count DESC, last_used DESC, id ASC",
            (category,),
        ).fetchall()
        return [dict(r) for r in rs]


def add_phrase(category: str, text: str) -> int:
    text = (text or "").strip()
    if not text:
        return 0
    with model.conn() as c:
        c.execute(
            "INSERT INTO phrase(category,text,use_count,last_used) VALUES(?,?,1,?) "
            "ON CONFLICT(category,text) DO UPDATE SET use_count=use_count+1, last_used=excluded.last_used",
            (category, text, now()),
        )
        r = c.execute("SELECT id FROM phrase WHERE category=? AND text=?", (category, text)).fetchone()
        return r["id"] if r else 0


def touch_phrase(pid: int):
    with model.conn() as c:
        c.execute("UPDATE phrase SET use_count=use_count+1, last_used=? WHERE id=?", (now(), pid))


def update_phrase(pid: int, text: str, category: str | None = None) -> bool:
    """改表述内容。同一类别里重名会被 UNIQUE 挡下，返回 False 让前端提示。"""
    text = (text or "").strip()
    if not text:
        return False
    with model.conn() as c:
        try:
            if category:
                c.execute("UPDATE phrase SET text=?, category=? WHERE id=?", (text, category, pid))
            else:
                c.execute("UPDATE phrase SET text=? WHERE id=?", (text, pid))
            return True
        except Exception:      # noqa: BLE001  UNIQUE 冲突
            return False


def delete_phrase(pid: int):
    with model.conn() as c:
        c.execute("DELETE FROM phrase WHERE id=?", (pid,))


# ---------------------------------------------------------------- 键值设置（当前数据集/当前报告）
def get_setting(k: str, default: str = "") -> str:
    with model.conn() as c:
        r = c.execute("SELECT v FROM setting WHERE k=?", (k,)).fetchone()
        return (r["v"] if r else default) or default


def set_setting(k: str, v) -> None:
    with model.conn() as c:
        c.execute("INSERT INTO setting(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (k, str(v)))


# ---------------------------------------------------------------- 失控处置记录
def save_actions(dataset_id: int, rows: list[dict]) -> int:
    """整表覆盖式保存：前端把失控表的当前内容整份提交，这里按 key 对齐。

    key = (日期, 项目代码, 水平)。空行（日期和项目都空）直接跳过，
    否则用户加了一行没填就保存，会在库里堆一堆空记录。
    """
    n = 0
    with model.conn() as c:
        for r in rows or []:
            d = (r.get("d") or "").strip()
            code = (r.get("item_code") or "").strip()
            if not d and not code:
                continue
            lv = (r.get("level") or "").strip()
            cause = (r.get("cause") or "").strip()
            action = (r.get("action") or "").strip()
            verify = (r.get("verify") or "").strip()
            if not (cause or action or verify):
                # 三列都空的，删掉旧记录即可，不留空壳
                c.execute("DELETE FROM qc_action WHERE dataset_id=? AND d=? AND item_code=? AND level=?",
                          (dataset_id, d, code, lv))
                continue
            c.execute(
                "INSERT INTO qc_action(dataset_id,d,item_code,item_name,level,cause,action,verify,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(dataset_id,d,item_code,level) DO UPDATE SET"
                " cause=excluded.cause, action=excluded.action, verify=excluded.verify,"
                " item_name=excluded.item_name, updated_at=excluded.updated_at",
                (dataset_id, d, code, (r.get("item_name") or "").strip(), lv,
                 cause, action, verify, now()),
            )
            n += 1
    return n


def load_actions(dataset_id: int) -> dict:
    """返回 {(日期, 项目代码, 水平): {cause, action, verify}}，供报告生成时回填。"""
    with model.conn() as c:
        rs = c.execute("SELECT * FROM qc_action WHERE dataset_id=?", (dataset_id,)).fetchall()
    out = {}
    for r in rs:
        out[(r["d"] or "", r["item_code"] or "", r["level"] or "")] = {
            "cause": r["cause"] or "", "action": r["action"] or "", "verify": r["verify"] or "",
        }
    return out


def actions_by_item(dataset_id: int) -> dict:
    """按 (日期, 项目) 建的宽松索引，用于 R-4s 这种水平是「低高」合写的行。"""
    out = {}
    for (d, code, _lv), v in load_actions(dataset_id).items():
        out.setdefault((d, code), v)
    return out
