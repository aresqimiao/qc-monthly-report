"""数据模型层：应用库（SQLite）建表与连接。

设计要点
- qc_result 是唯一事实表，所有导入源（Excel / CSV / LIS）都归一到这里
- qc_target 按「仪器 × 项目 × 水平 × 批号」分段存靶值，支持换批/累积均值更新
- report_block 承载报告章节，正文可编辑，表格数据锁定
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
from contextlib import contextmanager

from .paths import APP_DIR as BASE, DATA_DIR, DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS dataset(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source TEXT,
  created_at TEXT,
  period_start TEXT,
  period_end TEXT,
  note TEXT
);

CREATE TABLE IF NOT EXISTS qc_result(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dataset_id INTEGER NOT NULL,
  ts TEXT,                 -- 原始时间戳文本，用于排序
  d TEXT,                  -- 日期 YYYY-MM-DD
  instrument TEXT,         -- 仪器
  group_name TEXT,         -- 专业组：生化 / 免疫
  item_code TEXT,          -- 项目代码
  item_name TEXT,          -- 项目名称
  unit TEXT,
  level TEXT,              -- 质控水平：低/中/高 或 1/2/3
  lot TEXT,                -- 质控品批号
  reagent_lot TEXT,        -- 试剂批号（V0.11 新增，老库靠迁移补列）
  value REAL
);
CREATE INDEX IF NOT EXISTS ix_qcr ON qc_result(dataset_id, group_name, item_code, instrument, level, d);

CREATE TABLE IF NOT EXISTS qc_target(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dataset_id INTEGER NOT NULL,
  instrument TEXT,
  item_code TEXT,
  item_name TEXT,
  unit TEXT,
  level TEXT,
  lot TEXT,
  mean REAL,               -- 设定均值（靶值）
  sd REAL,                 -- 设定标准差
  cv REAL,
  src TEXT,                -- manual 手工 / lab 实验室累积 / month 本月推算
  reagent_lot TEXT,        -- 本段用的试剂批号（V0.35，换批时按批号分段看批间差）
  start_d TEXT,
  end_d TEXT
);
CREATE INDEX IF NOT EXISTS ix_qt ON qc_target(dataset_id, item_code, instrument, level, lot);

CREATE TABLE IF NOT EXISTS report(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dataset_id INTEGER,
  title TEXT,
  month TEXT,              -- 2026-09
  lab_name TEXT,
  dept TEXT,
  campus TEXT,
  author TEXT,
  reviewer TEXT,
  report_date TEXT,
  rules_json TEXT,         -- 生成时的判定规则快照，保证历史报告口径可追溯
  meta_json TEXT,          -- 生成时的筛选条件（专业组/项目），供「按新规则重算」复现
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS report_block(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  report_id INTEGER NOT NULL,
  ord INTEGER,
  key TEXT,
  type TEXT,               -- form / text / table / chart / table_custom
  title TEXT,
  body TEXT,               -- 可编辑正文（type=text 时生效）
  data_json TEXT,          -- 表格/图表数据快照
  dirty INTEGER DEFAULT 0, -- 用户改过则不再被自动重算覆盖
  hidden INTEGER DEFAULT 0 -- 栏目被关闭后隐藏：正文留着，重新开启重算即可恢复
);
CREATE INDEX IF NOT EXISTS ix_rb ON report_block(report_id, ord);

CREATE TABLE IF NOT EXISTS phrase(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category TEXT,           -- cause 原因 / action 措施 / verify 验证 / problem 问题 / plan 计划
  text TEXT NOT NULL,
  use_count INTEGER DEFAULT 0,
  last_used TEXT,
  UNIQUE(category, text)
);

-- 失控处置记录：与失控事件按「日期 + 项目 + 水平」对应。
-- 单独成表而不是塞进 report_block，是因为同一批处置要在多月报告、多次重生成之间复用。
CREATE TABLE IF NOT EXISTS qc_action(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dataset_id INTEGER,
  d TEXT,
  item_code TEXT,
  item_name TEXT,
  level TEXT,
  cause TEXT,              -- 原因分析
  action TEXT,             -- 纠正措施
  verify TEXT,             -- 验证结果
  updated_at TEXT,
  UNIQUE(dataset_id, d, item_code, level)
);
CREATE INDEX IF NOT EXISTS ix_qa ON qc_action(dataset_id, d, item_code);

CREATE TABLE IF NOT EXISTS setting(
  k TEXT PRIMARY KEY,
  v TEXT
);

-- 批号登记簿：质控品批号与试剂批号，可导入也可手工录入。
-- 质控品批号带 mean/sd 时，可作为靶值来源（src='lot'），避免每次重设。
CREATE TABLE IF NOT EXISTS lot_info(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,      -- qc 质控品 / reagent 试剂
  instrument TEXT DEFAULT '',
  item_code TEXT DEFAULT '',
  item_name TEXT DEFAULT '',
  level TEXT DEFAULT '',   -- 仅质控品有水平
  lot TEXT NOT NULL,
  start_d TEXT,            -- 启用日期
  end_d TEXT,              -- 停用日期（空=在用）
  expire_d TEXT,           -- 有效期
  vendor TEXT,             -- 厂家/品牌
  mean REAL,
  sd REAL,
  note TEXT,
  src TEXT,                -- import 随数据导入 / manual 手工录入
  created_at TEXT,
  updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_lot ON lot_info(kind,instrument,item_code,level,lot);
CREATE INDEX IF NOT EXISTS ix_lot_lot ON lot_info(lot);

-- 质控品批号主档（V0.30）：一瓶质控品（仪器 × 水平 × 批号）只登记一次。
-- 启用/停用/有效期/厂家都挂在主档上，项目层面只留靶值与 SD（见 qc_lot_item）。
CREATE TABLE IF NOT EXISTS qc_lot(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument TEXT DEFAULT '',
  level TEXT DEFAULT '',
  lot TEXT NOT NULL,
  name TEXT,               -- 质控品名称/品牌，如 伯乐 生化质控品
  vendor TEXT,
  start_d TEXT,            -- 启用日期
  end_d TEXT,              -- 停用日期（空=在用）
  expire_d TEXT,           -- 效期
  note TEXT,
  src TEXT,                -- import 随数据登记 / manual 手工
  created_at TEXT,
  updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_qc_lot ON qc_lot(instrument,level,lot);

-- 批号下的项目明细：只有靶值、SD 逐项录，不再重复录批号与日期
CREATE TABLE IF NOT EXISTS qc_lot_item(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lot_id INTEGER NOT NULL,
  item_code TEXT DEFAULT '',
  item_name TEXT DEFAULT '',
  unit TEXT DEFAULT '',
  mean REAL,
  sd REAL,
  note TEXT,
  src TEXT DEFAULT 'import',  -- import 随数据回填 / manual 本人手工存过
  updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_qc_lot_item ON qc_lot_item(lot_id,item_code);

-- 导入记录：每次落库留痕，便于回溯「这份数据是哪天从哪个文件进来的」
CREATE TABLE IF NOT EXISTS import_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dataset_id INTEGER,
  at TEXT,
  file TEXT,
  rows INTEGER,
  months TEXT,
  qc_lots TEXT,
  reagent_lots TEXT,
  note TEXT
);

-- 月度归档：归档后该月禁删数据集，历史回顾以归档快照为准
CREATE TABLE IF NOT EXISTS archive(
  month TEXT PRIMARY KEY,
  n_points INTEGER,
  n_items INTEGER,
  n_datasets INTEGER,
  datasets TEXT,
  summary_json TEXT,
  archived_at TEXT,
  note TEXT
);

"""


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)


@contextmanager
def conn(path: str | None = None):
    ensure_dirs()
    c = sqlite3.connect(path or DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        # WAL 下 synchronous=NORMAL 仍然是崩溃安全的（只会丢最近几条未落盘的事务，
        # 不会把库写坏）。默认的 FULL 每次提交都 fsync，机械盘或开着杀毒软件的
        # 客户机上单次保存能到几十毫秒，连续改靶值时会被感觉成「一顿一顿」。
        c.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db(path: str | None = None):
    with conn(path) as c:
        c.executescript(SCHEMA)
        _migrate(c)
    seed_phrases(path)


def _table_cols(c, table: str) -> set:
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _migrate(c):
    """老库补列。CREATE TABLE IF NOT EXISTS 不会改既有表结构，字段升级只能 ALTER。"""
    add = {
        "qc_result": [("reagent_lot", "TEXT")],
        "qc_target": [("reagent_lot", "TEXT")],
        "report": [("rules_json", "TEXT"), ("meta_json", "TEXT")],
        "report_block": [("hidden", "INTEGER DEFAULT 0")],
        "qc_lot_item": [("src", "TEXT DEFAULT 'import'")],
    }
    for table, cols in add.items():
        have = _table_cols(c, table)
        for name, typ in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    _migrate_qc_lot(c)
    _backfill_qc_lot_items(c)
    _fix_bad_item_codes(c)
    _fix_qc_lot_item_codes(c)
    _backfill_target_reagent(c)


# V0.34 及以前，EQA 计划里有 3 条「按靶值区间给允许偏差」的判定口径被误当成项目名，
# 用户在「项目匹配」里选中后，项目代码就变成了那段文字（含 ± > 等字符），
# L-J 图文件名在 Windows 上非法、直接画不出来。这里把历史数据改回项目名称。
_BAD_CODE_LIKE = ("靶值±%", "靶值±%", "%或±%")


def _fix_bad_item_codes(c):
    try:
        if c.execute("SELECT v FROM setting WHERE k='fix_bad_item_code_v35'").fetchone():
            return
    except sqlite3.Error:
        return
    cond = " OR ".join("item_code LIKE ?" for _ in _BAD_CODE_LIKE)
    args = tuple(_BAD_CODE_LIKE)
    for table in ("qc_result", "qc_target", "qc_lot_item", "lot_info"):
        cols = _table_cols(c, table)
        if "item_code" not in cols:
            continue
        name_col = "item_name" if "item_name" in cols else "''"
        c.execute(f"UPDATE {table} SET item_code={name_col} "
                  f"WHERE ({cond}) AND COALESCE({name_col},'')<>''", args)
    c.execute("INSERT OR REPLACE INTO setting(k,v) VALUES('fix_bad_item_code_v35','1')")


def _fix_qc_lot_item_codes(c):
    """批号明细里的项目代码恢复成项目名称，并去掉重复行。

    V0.34 起导入以「项目名称」为主键，但更早的版本是按 LIS 的项目代码建的明细，
    于是同一瓶质控品的明细里会留下 '84'、'00093' 这类代码，和靶值表的项目名称
    对不上——用户在两栏里改靶值时看着像"没同步"，其实是两边根本不是同一行。
    这里把纯数字的代码改回名称；改名后若与本瓶已有行重名，保留有靶值的那条。
    """
    try:
        if c.execute("SELECT v FROM setting WHERE k='fix_lot_item_code_v35'").fetchone():
            return
    except sqlite3.Error:
        return
    rows = c.execute(
        "SELECT id,lot_id,item_code,item_name,mean,sd FROM qc_lot_item"
    ).fetchall()
    for r in rows:
        code = (r["item_code"] or "").strip()
        name = (r["item_name"] or "").strip()
        if not code or not name or code == name:
            continue
        if not code.replace(".", "").isdigit():
            continue        # 只处理纯数字代码，别的代码可能是本院自己的命名
        dup = c.execute("SELECT id,mean FROM qc_lot_item WHERE lot_id=? AND item_code=? AND id<>?",
                        (r["lot_id"], name, r["id"])).fetchone()
        if dup:
            # 保留有靶值的那条，另一条删掉
            keep, drop = (r["id"], dup["id"]) if r["mean"] is not None else (dup["id"], r["id"])
            c.execute("DELETE FROM qc_lot_item WHERE id=?", (drop,))
        else:
            c.execute("UPDATE qc_lot_item SET item_code=? WHERE id=?", (name, r["id"]))
    c.execute("INSERT OR REPLACE INTO setting(k,v) VALUES('fix_lot_item_code_v35','1')")


def _backfill_target_reagent(c):
    """靶值行的试剂批号：首次升级时从已导入的结果里取该段出现最多的那个批号。

    只补空白，不动用户已经填过的值；标记写进 setting，之后不再重复扫。
    """
    try:
        if c.execute("SELECT v FROM setting WHERE k='fill_target_reagent_v35'").fetchone():
            return
    except sqlite3.Error:
        return
    rows = c.execute(
        "SELECT id,dataset_id,instrument,item_code,level,lot FROM qc_target"
        " WHERE reagent_lot IS NULL OR reagent_lot=''"
    ).fetchall()
    for r in rows:
        got = c.execute(
            "SELECT reagent_lot, COUNT(*) n FROM qc_result"
            " WHERE dataset_id=? AND COALESCE(instrument,'')=? AND COALESCE(item_code,'')=?"
            " AND COALESCE(level,'')=? AND COALESCE(lot,'')=? AND COALESCE(reagent_lot,'')<>''"
            " GROUP BY reagent_lot ORDER BY n DESC LIMIT 1",
            (r["dataset_id"], r["instrument"] or "", r["item_code"] or "",
             r["level"] or "", r["lot"] or ""),
        ).fetchone()
        if got:
            c.execute("UPDATE qc_target SET reagent_lot=? WHERE id=?", (got["reagent_lot"], r["id"]))
    c.execute("INSERT OR REPLACE INTO setting(k,v) VALUES('fill_target_reagent_v35','1')")


def _migrate_qc_lot(c):
    """v0.30：把 lot_info 里逐项目的质控品批号，归并成「批号主档 + 项目明细」。

    老结构每个项目一条（ALT 低、ALT 高、AST 低…），同一个批号的启用/停用日期
    重复了 N 遍，改一次要改 N 行。新结构按 (仪器, 水平, 批号) 建档，靶值/SD 落到明细。
    迁移只做一次，标记写进 setting，重复启动不会重复搬迁。
    """
    try:
        if c.execute("SELECT v FROM setting WHERE k='mig_qc_lot_v30'").fetchone():
            return
    except sqlite3.Error:
        return
    rows = c.execute(
        "SELECT * FROM lot_info WHERE kind='qc' ORDER BY instrument, level, lot, item_code"
    ).fetchall()
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    heads: dict[tuple, int] = {}
    for r in rows:
        inst = r["instrument"] or ""
        level = r["level"] or ""
        lot = r["lot"] or ""
        if not lot:
            continue
        key = (inst, level, lot)
        lid = heads.get(key)
        if not lid:
            cur = c.execute(
                "INSERT INTO qc_lot(instrument,level,lot,name,vendor,start_d,end_d,expire_d,note,src,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (inst, level, lot, "", r["vendor"], r["start_d"], r["end_d"], r["expire_d"],
                 "", "import", ts, ts),
            )
            lid = cur.lastrowid
            heads[key] = lid
        else:
            # 同批号不同项目的日期可能略有差异，取并集，别把日期抹窄
            h = c.execute("SELECT start_d,end_d FROM qc_lot WHERE id=?", (lid,)).fetchone()
            s = min([x for x in (h["start_d"], r["start_d"]) if x], default=None)
            e = max([x for x in (h["end_d"], r["end_d"]) if x], default=None)
            c.execute("UPDATE qc_lot SET start_d=?,end_d=?,vendor=COALESCE(vendor,?) WHERE id=?",
                      (s, e, r["vendor"], lid))
        if r["item_code"]:
            c.execute(
                "INSERT OR IGNORE INTO qc_lot_item(lot_id,item_code,item_name,unit,mean,sd,note,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (lid, r["item_code"], r["item_name"] or "", "", r["mean"], r["sd"], "", ts),
            )
    c.execute("DELETE FROM lot_info WHERE kind='qc'")
    c.execute("INSERT OR REPLACE INTO setting(k,v) VALUES('mig_qc_lot_v30','1')")
    _backfill_qc_lot_items(c)


def _backfill_qc_lot_items(c):
    """明细里还没有靶值的，从已导入的 qc_target 里补上。

    迁移只搬了批号和项目名，靶值其实早就随数据导进来了（qc_target）。
    不补的话用户打开明细看到的是一片空白，得把现成的靶值重录一遍。
    同仪器/项目/水平/批号取最新一条。
    """
    try:
        if c.execute("SELECT v FROM setting WHERE k='fill_qc_lot_item_v30'").fetchone():
            return
    except sqlite3.Error:
        return
    rows = c.execute(
        "SELECT id,lot_id,item_code,mean,sd FROM qc_lot_item WHERE mean IS NULL OR sd IS NULL"
    ).fetchall()
    for r in rows:
        h = c.execute("SELECT instrument,level,lot FROM qc_lot WHERE id=?", (r["lot_id"],)).fetchone()
        if not h:
            continue
        t = c.execute(
            "SELECT mean,sd FROM qc_target WHERE instrument=? AND item_code=? AND level=? AND lot=?"
            " AND mean IS NOT NULL AND sd IS NOT NULL ORDER BY id DESC LIMIT 1",
            (h["instrument"], r["item_code"], h["level"], h["lot"])).fetchone()
        if t:
            c.execute("UPDATE qc_lot_item SET mean=COALESCE(mean,?),sd=COALESCE(sd,?) WHERE id=?",
                      (t["mean"], t["sd"], r["id"]))
    c.execute("INSERT OR REPLACE INTO setting(k,v) VALUES('fill_qc_lot_item_v30','1')")


# 历史回顾的「质控总结」「失控项目小结」「仪器间比对」用 h_ 前缀的分类，
# 与月报处置记录的 cause/action 分开，避免在月报里插进「回顾区间」这种口径的字。
HIST_PHRASES = {
    "h_overview": [
        "回顾区间内室内质控整体运行平稳，在控率与 CV 达标率均达到科室质量目标。",
        "区间内质控在控率较前一阶段有所改善，检测系统稳定性趋于好转。",
        "区间内多个项目出现失控，需结合校准、试剂与人员变动逐项追溯。",
    ],
    "h_problem": [
        "部分项目 CV 超出允许不精密度，精密度需进一步改善。",
        "失控集中在个别项目且反复出现，提示存在未消除的系统性因素。",
        "区间内更换过试剂批号，换批后未及时确认靶值转移。",
        "质控次数偏少的项目统计代表性不足，结论仅供参考。",
    ],
    "h_action": [
        "对失控项目逐项追溯校准、试剂批号与操作记录，形成书面分析。",
        "按新批号实测值重新确认靶值与 SD，并完成批间比对验证。",
        "复核设定 SD 与实际离散程度，收窄明显偏宽的控制限。",
        "组织当事人复训质控规则与失控处理流程，处置记录归档。",
    ],
    "h_plan": [
        "下一阶段对高失控项目提高质控频次，连续监测 1 个月评价改进效果。",
        "规范试剂与质控品换批流程，换批前完成批间比对并留档。",
        "按月统计失控原因分布，纳入科室质量分析会讨论。",
        "继续累积新批号质控品的实测数据，3 个月后固定靶值与 SD。",
    ],
    "h_item": [
        "失控点集中在单日，复测后在控，考虑为偶然误差，已记录处置过程。",
        "失控以系统误差成分为主，已重新校准并复测，偏倚回到允许范围。",
        "失控以随机误差成分为主，已检查加样针与混匀状态，后续连续在控。",
        "该点触发 1-3s 与 1-2s 叠加规则，结合趋势判断为失控前兆，已提前干预。",
        "失控后按 SOP 停发报告、排查原因、复测确认，处置记录完整可追溯。",
        "同批次另一水平未失控，提示为单水平随机波动，暂不调整靶值。",
    ],
    "h_cmp": [
        "各台仪器偏差均在允许范围内，结果可互认，无需调整。",
        "个别项目两台仪器偏差超出允许范围，建议用新鲜患者样本做比对后确认。",
        "比对提示某台仪器存在系统性偏倚，已安排校准并复测验证。",
        "偏差接近允许上限，虽判定合格，仍建议纳入下一阶段重点监测。",
        "参与比对的仪器使用同一批质控品与同一靶值，比对结果可直接用于结果互认。",
    ],
    "h_lot": [
        "各批次均值偏差均在允许范围内，换批后原靶值可继续沿用。",
        "换批后均值出现明显平移，已按新批号重新确认靶值并复核控制限。",
        "批间偏差接近允许上限，虽判定合格，仍将新批号纳入重点监测。",
        "已核对新批号试剂的运输与储存条件，并同步复核校准曲线。",
        "后续换批一律先做批间比对再用于患者标本检测，比对记录随批归档。",
    ],
}

DEFAULT_PHRASES = {
    "cause": [
        "质控品复溶后未充分混匀，导致测定值偏低",
        "新批号试剂启用前未做批间比对，试剂活性存在差异",
        "仪器加样针轻微堵塞，加样量不足",
        "校准曲线漂移，未按期重新定标",
        "质控品开瓶时间过长，稳定性下降",
        "实验室温度超出允许范围，影响反应体系",
        "操作人员未按 SOP 执行，复溶水温不足",
        "反应杯污染，光路本底升高",
        "质控品复溶用水电导率不合格，影响酶类项目活性",
        "试剂余量不足或试剂仓控温异常，试剂活性下降",
        "样本针液面感应异常，加样精度下降",
        "质控品分装冻存后反复冻融，稳定性下降",
        "光源老化导致吸光度漂移，比色结果偏低",
        "质控品批号更换后靶值未及时转移确认",
        "同批质控品不同水平测定顺序间隔过长，蒸发影响结果",
        "同月更换试剂批号，新旧批号未做批间比对，试剂活性存在差异",
        "新旧试剂批号混合上机，未按启用日期断开，批间偏移被当成随机误差",
        "新批号试剂开瓶后未平衡至室温即上机，反应速率偏低",
    ],
    "action": [
        "重新复溶质控品并连续复测 3 次，结果在控后恢复检测",
        "重新定标，定标后质控在控",
        "清洗加样针及管路，维护后复测在控",
        "更换新批号试剂并完成批间比对验证",
        "对操作人员进行现场培训并考核",
        "调节空调使室温恢复至 18~25℃，复测在控",
        "延长复溶静置时间至 15 分钟，规范混匀操作",
        "更换反应杯并执行清洗程序，复测在控",
        "停用该支质控品，重新复溶新开瓶质控品后复测",
        "通知工程师检修加样系统并做加样精度验证",
        "暂缓该批次报告发放，复测在控后审核发布",
        "重新做批间比对，按新批号实测值转移靶值与 SD",
        "检查试剂仓控温并更换异常模块，恢复 2~8℃ 存储条件",
        "完善质控品复溶与冻存记录，实行双人核对",
        "增加该项目质控频次至每日双水平，连续观察 1 周",
        "按试剂启用日期分段统计，新批号单独累积靶值并做批间比对",
        "新旧批号各连续测定 20 次，计算均值偏差与 F 检验，确认无显著差异后放行新批号",
        "在 LIS/中间件登记试剂启用与停用日期，避免两个批号的数据混在同一段靶值里",
    ],
    "verify": [
        "连续复测 3 次结果均在控，恢复常规检测",
        "重新定标后连续 3 天质控在控，验证有效",
        "维护后复测在控，且连续 1 周未再触发规则",
        "批间比对偏差小于 1/4 TEa，符合要求",
        "更换批号后连续 5 天在控，偏倚在允许范围内",
        "复测结果与靶值偏差小于 2%，判定为偶然误差",
        "工程师检修后加样精度验证合格，质控在控",
        "培训后现场考核合格，操作规范已落实",
        "室温恢复后连续 2 天在控，验证有效",
        "连续 3 个月在控，新靶值可固定为常用值",
        "新旧批号均值偏差小于 1/4 TEa，批间差可接受",
        "按批号分段后各段均在控，批间偏移已消除",
    ],
    "problem": [
        "个别项目 CV 较上月上升，精密度有波动趋势",
        "质控品复溶操作存在个体差异，缺乏统一计时",
        "仪器维护记录填写不完整",
        "新批号质控品靶值仍需继续累积观察",
        "部分项目质控次数不足，统计代表性有限",
        "试剂批号更换前后结果存在偏移，批间比对不够规范",
        "同一月份内使用两个批次试剂，两段数据共用一套靶值，批间差看不出来",
        "试剂启用/停用日期未登记，无法按批号追溯质控偏移",
        "同侧聚集现象提示存在未被发现的系统偏差",
        "失控处理记录原因分析笼统，缺乏针对性证据",
        "部分项目设定 SD 偏宽，预警灵敏度不足",
        "质控图未及时审核签字，记录可追溯性待加强",
    ],
    "plan": [
        "对 CV 上升项目增加质控频次，每日双水平监测",
        "统一质控品复溶 SOP，明确水温与静置时间",
        "完成仪器维护记录电子化，组长每周核查",
        "继续累积新批号质控品数据，3 个月后固定靶值",
        "组织一次失控处理应急演练",
        "规范试剂批号更换流程，换批前完成批间比对并留档",
        "在「当前数据」里按批号登记试剂启用/停用日期，按月看批间差",
        "对同侧聚集项目开展校准验证与试剂批号排查",
        "按月统计失控原因分布，纳入科室质量分析会",
        "复核全部项目设定 SD，收窄明显偏宽的控制限",
        "落实质控图双人审核签字，完善原始记录归档",
    ],
}


def seed_phrases(path: str | None = None):
    # 月报处置记录用 cause/action/verify/problem/plan，
    # 历史回顾的总结与小结用 h_ 开头的一组，两边互不串味。
    all_ph = dict(DEFAULT_PHRASES)
    all_ph.update(HIST_PHRASES)
    with conn(path) as c:
        for cat, items in all_ph.items():
            for t in items:
                c.execute(
                    "INSERT OR IGNORE INTO phrase(category,text,use_count) VALUES(?,?,0)",
                    (cat, t),
                )
