"""分析质量规范：目标 CV 的唯一来源。

两层依据，优先级从高到低：

1. **WS/T 403—2024《临床化学检验常用项目分析质量标准》** 附录 A 的「允许不精密度」，
   共 81 项。这是卫生行业标准，直接给出 CV% 上限，拿来当目标 CV 最合适。
2. 标准里没有的项目，退到 **2026 年全国临床检验室间质量评价计划的允许总误差(TEa)**
   取 1/3 作为目标 CV（278 项，覆盖生化、血气、内分泌、肿瘤标志物、特殊蛋白、
   治疗药物、维生素等专业组）。
3. 两层都没有，按 TEa 20% 的 1/3 = 6.7% 兜底，并在界面上标明"默认值"。

数据从两份 PDF 的程序化解析得到（附录 A 表 A.1 三页 + 计划第 8 章），
解析时做了交叉校验：同项目的 WST TEa 与 EQA 允许范围基本一致（多数完全相同，
仅 HDL/LDL、ALT、HCY、催乳素 5 项存在 1~10 个百分点的真实差异）。

一条口径要记住：**这里给的是"允许"上限，不是"应达到"的目标**。用它设 SD 属于
"按标准最低要求定控制限"，实验室若有室间质评历史 CV 或生物学变异数据，
应当用更严格的值——所以界面上永远允许手改。

V0.40 起查表顺序可在「设置 → 默认 CV 依据」里切换（WS/T 优先 / EQA 优先 /
全部自建），三档都是「选中的先查、没收录自动回落」。比对可接受偏差
（allow_bias）不跟着切，仍是 V0.38 定案的三层标准。
"""

from __future__ import annotations


WST403 = {
    # 项目名: (允许不精密度 CV%, 允许偏倚 Bias%, 允许总误差 TEa%)
    "钾": (2.5, 2, 6),
    "钠": (1.5, 1.5, 4),
    "氯": (1.5, 1.5, 4),
    "钙": (2, 2, 5),
    "磷酸根离子": (4, 3, 10),
    "葡萄糖": (3, 2, 7),
    "尿素": (3, 3, 8),
    "尿酸": (4.5, 4.5, 12),
    "肌酐": (4, 5.5, 12),
    "总蛋白": (2, 2, 5),
    "白蛋白": (2.5, 2, 6),
    "总胆固醇": (3, 4, 9),
    "甘油三酯": (5, 5, 14),
    "高密度脂蛋白胆固醇": (6, 8, 20),
    "低密度脂蛋白胆固醇": (6, 8, 20),
    "载脂蛋白AⅠ": (8, 10, 25),
    "载脂蛋白B": (8, 10, 25),
    "脂蛋白(a)": (10, 10, 30),
    "总胆红素": (6, 5, 15),
    "直接胆红素/结合胆红素": (8, 6.7, 20),
    "丙氨酸氨基转移酶": (6, 5, 15),
    "天门冬氨酸氨基转移酶": (6, 5, 15),
    "碱性磷酸酶": (5, 10, 18),
    "淀粉酶": (4.5, 7.5, 15),
    "肌酸激酶": (5.5, 5.5, 15),
    "乳酸脱氢酶": (4, 4, 11),
    "γ-谷氨酰基转移酶": (3.5, 5.5, 11),
    "α-羟丁酸脱氢酶": (7.5, 10, 25),
    "胆碱酯酶": (6, 8, 20),
    "铁": (6.5, 4.5, 15),
    "镁": (5.5, 5.5, 15),
    "胱抑素C": (6, 8, 20),
    "肌酸激酶-MB(μg/L)": (10, 10, 30),
    "肌酸激酶-MB(U/L)": (10, 8, 25),
    "肌红蛋白": (10, 10, 30),
    "同型半胱氨酸": (8, 10, 25),
    "HbA1c(NGSP单位)": (2, 3, 6.7),
    "HbA1c(IFCC单位)": (3, 3.6, 8.6),
    "CO2分压": (4, 4, 8),
    "O2分压": (5, 5, 10),
    "免疫球蛋白G": (6, 8, 20),
    "免疫球蛋白A": (6, 8, 20),
    "免疫球蛋白M": (7.5, 10, 25),
    "补体C3": (6, 8, 20),
    "补体C4": (7.5, 10, 25),
    "C-反应蛋白": (7.5, 10, 25),
    "类风湿因子": (7.5, 10, 25),
    "抗链球菌溶血素O": (7.5, 10, 25),
    "前白蛋白": (7.5, 10, 25),
    "游离三碘甲状腺原氨酸": (7, 8, 20),
    "总三碘甲状腺原氨酸": (7, 8, 20),
    "游离甲状腺素": (7, 8, 20),
    "总甲状腺素": (7, 8, 20),
    "促甲状腺刺激激素": (7, 8, 20),
    "皮质醇": (7, 8, 20),
    "雌二醇": (8, 10, 25),
    "卵泡刺激素": (7, 8, 20),
    "黄体生成素": (7, 8, 20),
    "孕酮": (7, 8, 20),
    "催乳素": (7, 8, 20),
    "睾酮": (7, 8, 20),
    "C-肽": (7, 8, 20),
    "胰岛素": (8, 12, 25),
    "叶酸": (9, 12, 30),
    "维生素B12": (8, 10, 25),
    "甲状腺球蛋白": (8, 10, 25),
    "甲状旁腺激素": (10, 10, 30),
    "总前列腺特异抗原": (7.5, 10, 25),
    "游离前列腺特异抗原": (7.5, 10, 25),
    "癌胚抗原": (7.5, 10, 25),
    "甲胎蛋白": (7.5, 10, 25),
    "糖链抗原19-9": (7.5, 10, 25),
    "糖链抗原125": (7.5, 10, 25),
    "糖链抗原15-3": (7.5, 10, 25),
    "β2-微球蛋白": (7.5, 10, 25),
    "铁蛋白": (7.5, 10, 25),
    "糖链抗原72-4": (7.5, 10, 25),
    "细胞角蛋白19片段": (7.5, 10, 25),
    "特异性神经元烯醇酶": (7.5, 10, 25),
    "鳞状细胞癌抗原": (7.5, 10, 25),
    "葡萄糖（便携式血糖仪）": (7.5, None, 20),
}

WST403_SD = {
    # 血气 pH 的允许不精密度以 SD 表示（0.02），换算成 CV% 需要靶值
    "pH（血气）": 0.02,
}

EQA2026 = {
    # 2026 年全国 EQA 计划允许总误差 TEa(%)；同项目在多个专业组出现时取常规化学那组
    "钾": 6,
    "钠": 4,
    "氯": 4,
    "钙": 5,
    "磷": 10,
    "葡萄糖": 7,
    "尿素": 8,
    "尿酸": 12,
    "肌酐": 12,
    "总蛋白": 5,
    "白蛋白": 6,
    "总胆固醇": 9,
    "甘油三酯": 14,
    "总胆红素": 15,
    "丙氨酸氨基转移酶": 16,
    "天门冬氨酸氨基转移酶": 15,
    "碱性磷酸酶": 18,
    "淀粉酶": 15,
    "肌酸激酶": 15,
    "乳酸脱氢酶": 11,
    "直接胆红素": 20,
    "结合胆红素": 20,
    "铁": 15,
    "总铁结合力": 20,
    "镁": 15,
    "锂": 20,
    "铜": 20,
    "锌": 20,
    "γ- 谷氨酰基转移酶": 11,
    "α- 羟丁酸脱氢酶": 30,
    "胆碱酯酶": 20,
    "脂肪酶": 20,
    "肌酸激酶-MB(U/L)": 25,
    "糖化血清蛋白": 20,
    "肌酸激酶-MB(μg/L)": 30,
    "肌红蛋白": 30,
    "肌钙蛋白-I": 30,
    "肌钙蛋白-T": 30,
    "高敏CRP": 30,
    "同型半胱氨酸": 20,
    "胆固醇": 9,
    "高密度脂蛋白胆固醇": 30,
    "低密度脂蛋白胆固醇": 30,
    "载脂蛋白 A Ⅰ": 30,
    "载脂蛋白 B": 30,
    "脂蛋白(a)": 30,
    "pCO2": 8,
    "pO2": 12.5,
    "+": 4,
    "2+": 5,
    "-": 4,
    "免疫球蛋白G": 20,
    "免疫球蛋白A": 20,
    "免疫球蛋白E": 25,
    "免疫球蛋白M": 25,
    "补体C3": 20,
    "补体C4": 25,
    "C- 反应蛋白": 25,
    "类风湿因子": 25,
    "抗链球菌溶血素O": 25,
    "转铁蛋白": 25,
    "前白蛋白": 25,
    "κ 轻链": 25,
    "λ 轻链": 25,
    "结合珠蛋白": 25,
    "免疫球蛋白G4": 25,
    "游离T3": 20,
    "总T3": 20,
    "游离T4": 20,
    "总T4": 20,
    "TSH": 20,
    "皮质醇": 20,
    "雌二醇": 25,
    "FSH": 25,
    "LH": 25,
    "孕酮": 20,
    "催乳素": 25,
    "睾酮": 20,
    "C- 肽": 25,
    "叶酸": 30,
    "胰岛素": 25,
    "维生素B12": 25,
    "25-OH-VD2": 25,
    "25-OH-VD3": 25,
    "总25-OH-VD": 25,
    "甲状腺球蛋白(TG)": 25,
    "生长激素(GH)": 25,
    "甲状旁腺激素(PTH)": 30,
    "促肾上腺皮质激素(ACTH)": 30,
    "醛固酮(ALD)": 25,
    "性激素结合球蛋白(SHBG)": 25,
    "17-α- 羟孕酮(17OHP)": 25,
    "硫酸脱氢表雄酮(DHEA-S)": 25,
    "游离PSA": 25,
    "环孢霉素、他克莫司、西罗莫司": 20,
    "卡马西平": 20,
    "地高辛": 20,
    "苯妥英": 20,
    "茶碱": 20,
    "丙戊酸": 20,
    "拉莫三嗪": 20,
    "左乙拉西坦": 20,
    "托吡酯": 20,
    "10-OH- 卡马西平": 20,
    "HbA1c": 6.7,
    "BNP、NT-proBNP": 30,
    "微量白蛋白": 30,
    "半胱氨酸蛋白酶抑制剂C": 20,
    "视黄醇结合蛋白": 25,
    "尿免疫球蛋白G(UIGG)": 25,
    "尿转铁蛋白(UTRF)": 25,
    "α1 微球蛋白(α1-MG)": 25,
    "β2 微球蛋白(β2-MG)": 25,
    "尿液视黄醇结合蛋白(RBP)": 25,
    "CA50、CA242": 25,
    "胃蛋白酶原I（PGI）": 25,
    "胃蛋白酶原II（PGII）": 25,
    "PGI/PGII 比率（PGR）": 25,
    "胃泌素17（G-17）": 25,
    "抗缪勒管激素（AMH）": 25,
    "血清淀粉样蛋白A（SAA）": 25,
    "血铅": 10,
    "氯化物": 5,
    "IgA": 25,
    "IgG": 25,
    "IgM": 25,
    "乳酸": 20,
    "清蛋白": 20,
    "α1 球蛋白": 30,
    "α2 球蛋白": 30,
    "β 球蛋白": 30,
    "β1 球蛋白": 25,
    "β2 球蛋白": 30,
    "г 球蛋白": 25,
    "M 蛋白": 25,
    "尿碘": 25,
    "降钙素原": 30,
    "腺苷脱氨酶": 25,
    "β- 羟丁酸": 30,
    "超氧化物歧化酶": 25,
    "总胆汁酸": 25,
    "碳酸氢根": 25,
    "游离脂肪酸": 25,
    "透明质酸（HA）": 20,
    "层黏连蛋白（LN）": 20,
    "Ⅲ型前胶原N 端肽（P ⅢNP）": 20,
    "Ⅳ型胶原（Col Ⅳ）": 20,
    "甘胆酸（CG）": 25,
    "白细胞介素6（IL-6）": 30,
    "白细胞介素8（IL-8）": 30,
    "白细胞介素10（IL-10）": 30,
    "奥氮平": 25,
    "氯氮平": 25,
    "去甲氯氮平": 25,
    "利培酮": 25,
    "帕利哌酮": 25,
    "阿立哌唑": 25,
    "脱氢阿立哌唑": 25,
    "氨磺必利": 25,
    "喹硫平": 25,
    "氯丙嗪": 25,
    "齐拉西酮": 25,
    "舒必利": 25,
    "奋乃静": 25,
    "N- 脱烷基喹硫平": 25,
    "万古霉素": 25,
    "美罗培南": 25,
    "亚胺培南": 25,
    "利奈唑胺": 25,
    "替考拉宁": 25,
    "左氧氟沙星": 25,
    "莫西沙星": 25,
    "糖化白蛋白(GA)": 20,
    "α-L- 岩藻糖苷酶（AFU）": 30,
    "5'- 核苷酸酶（5'-NT）": 30,
    "乳酸脱氢酶同工酶-1（LDH1）": 30,
    "天门冬氨酸氨基转移酶线粒体同工酶（m-AST）": 30,
    "唾液酸（SA）": 30,
    "载脂蛋白E（Apo E）": 30,
    "磷脂（PL）": 30,
    "小而密低密度脂蛋白胆固醇（sd LDL-C）": 30,
    "脂联素（ADPN）": 30,
    "反T3（rT3）": 25,
    "促甲状腺受体抗体 （TRAb）": 30,
    "甲状腺球蛋白抗体（TGAb）": 30,
    "抗甲状腺过氧化物酶抗体（TPOAb）": 30,
    "幽门螺杆菌总抗体（Hp antibody）": 30,
    "尿素酶（UreA/B）": 30,
    "细胞毒素（CagA）": 30,
    "空泡毒素（VacA）": 30,
    "骨钙素(OST)": 30,
    "甲状旁腺素(PTH)": 30,
    "降钙素(CT)": 30,
    "25- 羟基维生素D(25-OH-VD)": 25,
    "1 型前胶原氨基端前肽（PINP）": 30,
    "β 胶原特殊序列（β-CTX）": 30,
    "血管内皮生长因子165（VEGF165）": 30,
    "肝素结合蛋白（HBP）": 30,
    "白细胞计数": 15,
    "红细胞计数": 6,
    "血红蛋白测定": 6,
    "血细胞比容": 9,
    "血小板计数": 20,
    "MCV": 7,
    "MCH": 7,
    "MCHC": 8,
    "PT": 15,
    "INR": 20,
    "APTT": 15,
    "Fbg": 20,
    "TT": 20,
    "切变率为1/s 下的粘度(mPa.s)": 30,
    "切变率为50/s 下的粘度(mPa.s)": 30,
    "切变率为200/s 下的粘度(mPa.s)": 30,
    "F Ⅷ、F Ⅸ 、F Ⅺ、F Ⅻ、F Ⅱ、F Ⅴ、F Ⅶ、F Ⅹ": 25,
    "D-Dimer": 50,
    "FDP": 35,
    "抗凝血酶": 40,
    "蛋白C": 60,
    "蛋白S": 40,
    "血红蛋白A2": 15,
    "血红蛋白F": 30,
    "苯丙氨酸": 30,
    "促甲状腺素": 30,
    "AFP(μg/L)": 25,
    "AFP(KIU/L)": 25,
    # 注意：产前筛查几项在 EQA 计划里是按「靶值区间」给允许偏差的（如 靶值±4…），
    # 解析 PDF 时这几行只有判定口径、没有项目名，曾被误当成 3 个项目名收进表里，
    # 结果出现在「项目匹配」下拉中，被选中后项目代码就变成了那段文字、L-J 图也画不出。
    # 这里不再收这类条目：真遇到这类项目，由「新增自定义项目」登记为自建。
    "hCG": 25,
    "β-hCG": 25,
    "Free-β-hCG (μg/L)": 25,
    "Free-β-hCG(mIU/mL)": 25,
    "游离雌三醇": 30,
    "G6PD(U/g Hb)": 30,
    "G6PD(U/dL)": 30,
    "17- 羟孕酮": 30,
    "丙氨酸(Ala)": 25,
    "缬氨酸(Val)": 25,
    "精氨酸(Arg)": 25,
    "亮氨酸族（Xle）": 25,
    "甲硫氨酸(Met)": 25,
    "苯丙氨酸(Phe)": 25,
    "酪氨酸(Tyr)": 25,
    "瓜氨酸（Cit）": 25,
    "游离肉碱（C0）": 30,
    "乙酰肉碱(C2)": 30,
    "丙酰肉碱（C3）": 30,
    "丁酰肉碱(C4)": 30,
    "3- 羟基丁酰肉碱(C4OH)": 30,
    "异戊酰肉碱(C5)": 30,
    "戊二酰肉碱（C5DC）": 30,
    "己酰肉碱（C6）": 30,
    "辛酰肉碱(C8)": 30,
    "癸酰肉碱（C10）": 30,
    "月桂酰肉碱(C12)": 30,
    "十四烷酰肉碱（C14）": 30,
    "3- 羟基棕榈烯酰肉碱(C16OH)": 30,
    "棕榈酰肉碱(C16)": 30,
    "十八碳酰肉碱(C18)": 30,
    "PAPP-A(μg/L)": 25,
    "PAPP-A(mU/L)": 25,
    "Free-β-HCG(μg/L)": 25,
    "Free-β-HCG(mIU/mL)": 25,
    "总β-HCG(mIU/mL)": 25,
    "抑制素A（pg/mL）": 20,
    "胎盘生长因子（PIGF）": 25,
    "可溶性内皮生长因子受体1（sFlt-1）": 25,
    "3- 羟基丙酸": 30,
    "甲基丙二酸": 30,
    "戊二酸": 30,
    "琥珀酰丙酮": 30,
    "3- 羟基-3- 甲基戊二酸": 30,
    "4- 羟基苯乳酸": 30,
    "2- 羟基异己酸": 30,
    "2- 羟基异戊酸": 30,
    "正二十四烷（质控）": 20,
    "托品酸（质控）": 20,
}

# ---------------------------------------------------------------- 匹配
DEFAULT_TEA = 20.0
SRC_WST = "WS/T 403-2024"
SRC_EQA = "2026 EQA 计划"
SRC_DEF = "默认值"
SRC_CUSTOM = "自建"

# ---------------------------------------------------------------- 默认 CV 依据（V0.40）
# 以前查表顺序写死 WS/T → EQA；现在设置页可切三档，都是「优先级重排」：
# 选中的那份先查，该项目没收录就自动回落到另一份，两份都没有才走自建/兜底。
# 自建档是另一个意思：所有项目一律不套标准，按本院自定的目标 CV 走。
# 注意这一层只管「目标 CV / 精密度判定」；比对可接受偏差仍是 allow_bias() 的
# 三层口径（WS/T 允许偏倚 → TEa/4 → 2SD），与本开关无关，别让它跟着变。
BASIS_WST = "wst"
BASIS_EQA = "eqa"
BASIS_CUSTOM = "custom"
CV_BASIS = (BASIS_WST, BASIS_EQA, BASIS_CUSTOM)
BASIS_LABEL = {
    BASIS_WST: "WS/T 403—2024（优先）",
    BASIS_EQA: "2026 EQA 计划（优先）",
    BASIS_CUSTOM: "自建（全部按本院自定）",
}
_BASIS = BASIS_WST

# ---------------------------------------------------------------- 求值缓存
# spec() 会被成百上千次调用（数据集页每个靶值行、每个批号明细行各一次），
# 每次都要走 resolve() 的别名表与包含匹配。结果只取决于「项目代码、名称、
# 靶值、全局口径、自建项目表」这五项，所以按它们做 key 缓存。
# 自建项目表或口径一改就整体清空（由 set_custom / set_basis 触发）。
_SPEC_CACHE: dict = {}
_SPEC_LIMIT = 6000
_SPEC_GEN = 0


def _cache_clear() -> None:
    global _SPEC_GEN
    _SPEC_GEN += 1
    _SPEC_CACHE.clear()


def gen() -> int:
    """口径版本号。外部缓存（如 api 层的批号缓存）据此判断 CV 结果是否过期。"""
    return _SPEC_GEN


def cache_size() -> int:
    """自检用：缓存里现在有多少条。"""
    return len(_SPEC_CACHE)


def set_basis(value) -> str:
    """由 config.load() 灌入设置值。未知值回落到默认，脏配置不该改判定。"""
    global _BASIS
    new = value if value in CV_BASIS else BASIS_WST
    if new != _BASIS:
        _cache_clear()
    _BASIS = new
    return _BASIS


def basis() -> str:
    return _BASIS


def basis_options() -> list[dict]:
    return [{"key": k, "label": BASIS_LABEL[k]} for k in CV_BASIS]


def basis_note(b=None) -> str:
    """报告 / 导出写「CV 达标按什么判定」时统一取这句，界面与 Word 不打架。

    传 b 可取某一档的说明（设置页预览用），不传就是当前全局生效的口径。
    """
    m = b if b in CV_BASIS else _BASIS
    if m == BASIS_EQA:
        return "按 2026 EQA 计划允许总误差的 1/3 判定（未收录时取 WS/T 403—2024 允许不精密度）"
    if m == BASIS_CUSTOM:
        return "按本院自定目标 CV 判定（设置里选了「自建」）"
    return "按 WS/T 403—2024 允许不精密度判定（未收录时取 2026 EQA 计划 TEa 的 1/3）"


def _table_order(b) -> tuple:
    """查表顺序。EQA 档把 EQA 提到最前；其余按原来的 WS/T → SD → EQA。"""
    return ("eqa", "wst", "sd") if b == BASIS_EQA else ("wst", "sd", "eqa")

# 标准表里不可能出现「项目名」的文本。这些是 EQA 计划中「按靶值区间给允许偏差」的
# 判定口径（PDF 解析时粘到了项目名位置），必须挡在匹配之外，否则会被当成一个项目，
# 轻则依据算错，重则项目代码里出现「±」「>」这类字符，连图都存不下来。
_BAD_LABEL_MARKS = ("靶值±", "靶值±", "或±", "允许范围", "可接受范围")


def is_bad_label(text) -> bool:
    t = str(text or "")
    if not t:
        return False
    return any(m in t for m in _BAD_LABEL_MARKS)


# ---------------------------------------------------------------- 自建项目
# 各院的「自建项目」：标准两份表都没收录、由本院自己定靶值/SD 的项目。
# key 是归一化后的项目名称，value = (显示名, 目标 CV 或 None)。
# 由 config.load() 每次把配置灌进来，保证界面、判定、报告三处口径一致。
_CUSTOM: dict[str, tuple] = {}


def set_custom(items) -> None:
    """登记自建项目。items 可以是 {名称: {"cv": x}} 或 {名称: x}。"""
    global _CUSTOM
    out: dict[str, tuple] = {}
    for name, v in (items or {}).items():
        nm = str(name or "").strip()
        if not nm or is_bad_label(nm):
            continue
        cv = None
        if isinstance(v, dict):
            try:
                cv = float(v.get("cv")) if v.get("cv") not in (None, "") else None
            except (TypeError, ValueError):
                cv = None
        elif v not in (None, ""):
            try:
                cv = float(v)
            except (TypeError, ValueError):
                cv = None
        out[_norm(nm)] = (nm, cv)
    _CUSTOM = out
    _cache_clear()          # 自建项目变了，按项目求出来的 CV 全部作废


def custom_names() -> list[str]:
    return sorted({v[0] for v in _CUSTOM.values()})

# 英文缩写 → 规范中文名。导入来源不同缩写会变，所以同时认 item_code 与 item_name。
CODES = {
    "K": "钾", "K_S": "钾", "NA": "钠", "NA_S": "钠", "CL": "氯", "CL_S": "氯",
    "CA": "钙", "CA_S": "钙", "P": "磷酸根离子", "IP": "磷酸根离子", "PHOS": "磷酸根离子",
    "GLU": "葡萄糖", "GLU_S": "葡萄糖", "BG": "葡萄糖",
    "UREA": "尿素", "BUN": "尿素", "CREA": "肌酐", "CRE": "肌酐", "CREm_S": "肌酐",
    "UA": "尿酸", "TP": "总蛋白", "ALB": "白蛋白", "GLB": "球蛋白",
    "CHOL": "总胆固醇", "TC": "总胆固醇", "TG": "甘油三酯",
    "HDLC": "高密度脂蛋白胆固醇", "HDL": "高密度脂蛋白胆固醇",
    "LDLC": "低密度脂蛋白胆固醇", "LDL": "低密度脂蛋白胆固醇",
    "APOA1": "载脂蛋白AⅠ", "APOA": "载脂蛋白AⅠ", "APOB": "载脂蛋白B",
    "LPA": "脂蛋白(a)", "LP(a)": "脂蛋白(a)",
    "TBIL": "总胆红素", "TB": "总胆红素", "DBIL": "直接胆红素/结合胆红素",
    "DB": "直接胆红素/结合胆红素",
    "ALT": "丙氨酸氨基转移酶", "GPT": "丙氨酸氨基转移酶",
    "AST": "天门冬氨酸氨基转移酶", "GOT": "天门冬氨酸氨基转移酶",
    "ALP": "碱性磷酸酶", "AKP": "碱性磷酸酶",
    "GGT": "γ-谷氨酰基转移酶", "GGT_S": "γ-谷氨酰基转移酶",
    "AMY": "淀粉酶", "AMY_S": "淀粉酶", "AMY_P": "淀粉酶",
    "CK": "肌酸激酶", "CK_S": "肌酸激酶",
    "CKMB": "肌酸激酶-MB(U/L)", "CK_MB": "肌酸激酶-MB(U/L)",
    "LDH": "乳酸脱氢酶", "LDH_S": "乳酸脱氢酶", "LD": "乳酸脱氢酶",
    "HBDH": "α-羟丁酸脱氢酶", "CHE": "胆碱酯酶",
    "FE": "铁", "FE_S": "铁", "MG": "镁", "MG_S": "镁",
    "CYSC": "胱抑素C", "CYS": "胱抑素C", "CYC": "胱抑素C",
    "HCY": "同型半胱氨酸", "HBA1C": "HbA1c(NGSP单位)", "GHB": "HbA1c(NGSP单位)",
    "PALB": "前白蛋白", "PA": "前白蛋白",
    "CRP": "C-反应蛋白", "CRP_S": "C-反应蛋白",
    "HSCRP": "高敏CRP", "HCRP": "高敏CRP", "HS_CRP": "高敏CRP",
    "RF": "类风湿因子", "ASO": "抗链球菌溶血素O",
    "IGG": "免疫球蛋白G", "IGA": "免疫球蛋白A", "IGM": "免疫球蛋白M",
    "C3": "补体C3", "C4": "补体C4",
    "B2MG": "β2-微球蛋白", "BMG": "β2-微球蛋白", "B2M": "β2-微球蛋白",
    "TSH": "促甲状腺刺激激素", "FT3": "游离三碘甲状腺原氨酸", "FT4": "游离甲状腺素",
    "TT3": "总三碘甲状腺原氨酸", "T3": "总三碘甲状腺原氨酸",
    "TT4": "总甲状腺素", "T4": "总甲状腺素",
    "TNI": "肌钙蛋白-I", "CTNI": "肌钙蛋白-I", "TROP_I": "肌钙蛋白-I",
    "TNT": "肌钙蛋白-T", "CTNT": "肌钙蛋白-T", "TROP_T": "肌钙蛋白-T",
    "AFP": "甲胎蛋白", "CEA": "癌胚抗原",
    "PSA": "总前列腺特异抗原", "TPSA": "总前列腺特异抗原",
    "FPSA": "游离前列腺特异抗原", "FER": "铁蛋白", "FERR": "铁蛋白",
    "HCG": "hCG", "BHCG": "β-hCG", "HCG_B": "β-hCG",
    "CA125": "糖链抗原125", "CA199": "糖链抗原19-9",
    "CA153": "糖链抗原15-3", "CA724": "糖链抗原72-4",
    "E2": "雌二醇", "FSH": "卵泡刺激素", "LH": "黄体生成素", "PRL": "催乳素",
    "TES": "睾酮", "TESTO": "睾酮", "PROG": "孕酮", "P4": "孕酮",
    "COR": "皮质醇", "CORT": "皮质醇", "INS": "胰岛素", "CP": "C-肽",
    "FOL": "叶酸", "FA": "叶酸", "VB12": "维生素B12", "B12": "维生素B12",
    "PTH": "甲状旁腺激素",
}

# 中文别名：导入数据里的叫法 → 标准/计划里的叫法
ALIAS = {
    "糖类抗原125": "糖链抗原125",
    "糖类抗原19-9": "糖链抗原19-9",
    "糖类抗原199": "糖链抗原19-9",
    "糖类抗原153": "糖链抗原15-3",
    "糖类抗原15-3": "糖链抗原15-3",
    "糖类抗原72-4": "糖链抗原72-4",
    "γ-谷氨酰转移酶": "γ-谷氨酰基转移酶",
    "谷氨酰转肽酶": "γ-谷氨酰基转移酶",
    "r-谷氨酰转移酶": "γ-谷氨酰基转移酶",
    "促甲状腺激素": "促甲状腺刺激激素",
    "促甲状腺素": "促甲状腺刺激激素",
    "磷": "磷酸根离子",
    "无机磷": "磷酸根离子",
    "血磷": "磷酸根离子",
    "C反应蛋白": "C-反应蛋白",
    "超敏C反应蛋白": "高敏CRP",
    "高敏C反应蛋白": "高敏CRP",
    "超敏CRP": "高敏CRP",
    "肌钙蛋白I": "肌钙蛋白-I",
    "肌钙蛋白T": "肌钙蛋白-T",
    "糖化血红蛋白": "HbA1c(NGSP单位)",
    "糖化血红蛋白A1c": "HbA1c(NGSP单位)",
    "肌酸激酶同工酶": "肌酸激酶-MB(U/L)",
    "肌酸激酶-MB": "肌酸激酶-MB(U/L)",
    "结合胆红素": "直接胆红素/结合胆红素",
    "直接胆红素": "直接胆红素/结合胆红素",
    "载脂蛋白A1": "载脂蛋白AⅠ",
    "载脂蛋白AI": "载脂蛋白AⅠ",
    "β2微球蛋白": "β2-微球蛋白",
    "癌抗原125": "糖链抗原125",
    "人绒毛膜促性腺激素": "hCG",
    "绒毛膜促性腺激素": "hCG",
    "β-人绒毛膜促性腺激素": "β-hCG",
    "游离β-hCG": "Free-β-hCG(mIU/mL)",
    "pH": "pH（血气）",
    "血气pH": "pH（血气）",
}


def _norm(s: str) -> str:
    """去空白、全角括号转半角、去掉"测定/定量"这类尾巴。"""
    t = "".join((s or "").split())
    t = t.replace("（", "(").replace("）", ")").replace("：", ":")
    for suf in ("测定", "定量", "检测"):
        if t.endswith(suf) and len(t) > len(suf) + 1:
            t = t[: -len(suf)]
    return t


_WST = {_norm(k): (k, v) for k, v in WST403.items()}
_SD = {_norm(k): (k, v) for k, v in WST403_SD.items()}
_EQA = {_norm(k): (k, v) for k, v in EQA2026.items()}
_ALIAS = {_norm(k): _norm(v) for k, v in ALIAS.items()}


# 各家 LIS 对同一项目的叫法差异。这里只收「医学上是同一个东西、只是用字不同」
# 的等价写法，不做模糊相似度——肿瘤标志物之间错配比不匹配更糟。
_SYNONYM = (
    ("糖类抗原", "糖链抗原"),
    ("特异性抗原", "特异抗原"),
    ("促甲状腺素", "促甲状腺激素"),
    ("游离三碘甲腺原氨酸", "游离三碘甲状腺原氨酸"),
    ("总三碘甲腺原氨酸", "总三碘甲状腺原氨酸"),
    ("r-谷氨酰", "γ-谷氨酰"),
    ("r谷氨酰", "γ-谷氨酰"),
)


def _strip_paren(s: str) -> str:
    """去掉首/尾的括号段：'(CA 15-3)糖类抗原 15-3' → '糖类抗原15-3'。"""
    import re
    t = re.sub(r"^\([^)]*\)", "", s)
    t = re.sub(r"\([^)]*\)$", "", t)
    return t or s


def _cands(k: str) -> list[str]:
    """一个名称的可能写法，原样排在最前，保证原有精确匹配的优先级不变。"""
    out = [k]
    st = _strip_paren(k)
    if st != k:
        out.append(st)
    for base in list(out):
        for a, b in _SYNONYM:
            if a != b and a in base:
                v = base.replace(a, b)
                if v not in out:
                    out.append(v)
    return out


def _find(key: str, order=None):
    """返回 (规范名, 表名) ；表名是 'wst' / 'sd' / 'eqa' / None。

    order 用来重排查表先后（V0.40 设置页切「默认 CV 依据」）。默认顺序时沿用
    原来的代码路径，一个字不改；只有换成 EQA 优先时才走重排分支——匹配规则本身
    完全相同，只是先看哪张表，避免改坏已经跑了多个版本的名称匹配。
    """
    k = _norm(key)
    if not k or is_bad_label(k):
        return None, None
    cands = _cands(k)
    tbls = {"wst": _WST, "sd": _SD, "eqa": _EQA}
    seq = tuple(order or ("wst", "sd", "eqa"))

    def contains(tag):
        # 2) 包含匹配（"血清钾"、"钾(K)" 这类），取最长的键，避免"总胆固醇"落到"胆固醇"。
        #    单字键（钾、钠、钙…）只在短名且位于首尾时才算，否则"降钙素原"会被当成"钙"。
        tbl = tbls[tag]
        hit = []
        for kk in tbl:
            for c in cands:
                if len(kk) >= 2 and kk in c:
                    hit.append((len(kk), kk))
                    break
                if len(kk) == 1 and c != kk and len(c) <= 5 and (c.startswith(kk) or c.endswith(kk)):
                    hit.append((1, kk))
                    break
                # 3) 反向包含：「前列腺特异抗原」落在「总前列腺特异抗原」里。
                #    要求候选够长（≥4），且优先"总"开头的标准名（临床 PSA 默认指总 PSA）。
                if len(c) >= 4 and c in kk:
                    hit.append((len(c) - 0.5, kk))
                    break
        if hit:
            best = max(hit, key=lambda x: (x[0], tbl[x[1]][0].startswith("总")))
            return (best[1] if tag == "eqa" else tbl[best[1]][0]), tag
        return None

    if seq == ("wst", "sd", "eqa"):
        # 1) 精确：原样 → 去括号 → 同义词归一，逐层试（原逻辑，保持零回归）
        for c in cands:
            if c in _WST:
                return _WST[c][0], "wst"
            if c in _SD:
                return _SD[c][0], "sd"
            a = _ALIAS.get(c, c)
            if a in _WST:
                return _WST[a][0], "wst"
            if a in _SD:
                return _SD[a][0], "sd"
            if a in _EQA:
                return _EQA[a][0], "eqa"
            if c in _EQA:
                return _EQA[c][0], "eqa"
        for tag in seq:
            r = contains(tag)
            if r:
                return r
        return None, None

    # EQA 优先：精确与包含都按 seq 扫。WS/T、SD 先试原样再试别名；EQA 先别名再原样，
    # 与上面的原逻辑保持一致，只是表的先后换了。
    for c in cands:
        a = _ALIAS.get(c, c)
        for tag in seq:
            tbl = tbls[tag]
            for kk in ((a, c) if tag == "eqa" else (c, a)):
                if kk in tbl:
                    return tbl[kk][0], tag
    for tag in seq:
        r = contains(tag)
        if r:
            return r
    return None, None


def resolve(item_code: str = "", item_name: str = "", order=None):
    """代码优先、名称兜底，返回 (规范名, 表名)。

    自建项目排在最前：用户明确登记过「这个项目本院自己做」，就不该再被模糊
    匹配到某个近似标准项目上（proPSA 被认成总 PSA 之类）。
    order 只影响查表先后，不传就是原来的 WS/T 优先（allow_bias 走这条）。
    """
    for k in (item_name, item_code):
        hit = _CUSTOM.get(_norm(k))
        if hit:
            return hit[0], "custom"
    code = _norm(item_code).upper().replace("-", "_")
    for k in (code, code.replace("_S", ""), code.replace("_", "")):
        cn = CODES.get(k)
        if cn:
            hit = _find(cn, order)
            if hit[0]:
                return hit
    # 名称兜底；再不行把代码本身当名称试一次——导入时项目代码就是项目名称，
    # 只传 code 不传 name 的调用点不少，漏了这一步会白白落到默认值。
    hit = _find(item_name, order)
    if hit[0]:
        return hit
    return _find(item_code, order)


def spec(item_code: str = "", item_name: str = "", mean=None, basis_mode=None) -> dict:
    """目标 CV 的唯一出口。mean 给定时顺便换算成 SD。

    basis_mode 不传就用设置页选的全局口径；显式传值只用于自检/预览，不改全局。
    三档都会「优先级重排」：选中的表先查，没收录自动回落到另一张表；
    custom 档则是全部项目一律按本院自定，不套任何标准。
    """
    b = basis_mode if basis_mode in CV_BASIS else _BASIS
    ck = (item_code or "", item_name or "",
          "" if mean is None else str(mean), b)
    hit = _SPEC_CACHE.get(ck)
    if hit is not None:
        return dict(hit)
    name, tag = resolve(item_code, item_name, _table_order(b))
    if b == BASIS_CUSTOM:
        # 找一遍规范名只是为了界面能显示「对应标准条目」，判定不参考标准值
        tag = "custom"
        name = name or item_name or item_code
    cv = tea = bias = None
    if tag == "wst":
        cv, bias, tea = WST403[name]
        src, kind = SRC_WST, "cv"
        basis = f"允许不精密度 {cv}%"
    elif tag == "sd":
        abs_sd = WST403_SD[name]
        src, kind = SRC_WST, "sd"
        try:
            m = float(mean)
        except (TypeError, ValueError):
            m = 0
        cv = round(abs_sd / m * 100, 2) if m > 0 else None
        basis = f"允许不精密度 {abs_sd}（SD），按靶值折算 CV"
    elif tag == "eqa":
        tea = EQA2026[name]
        cv = round(tea / 3.0, 2)
        src, kind = SRC_EQA, "eqa"
        basis = (f"按 TEa {tea:g}% 的 1/3"
                 if b == BASIS_EQA else f"标准未收录，按 TEa {tea:g}% 的 1/3")
    elif tag == "custom":
        # 自建：登记过 CV 的用登记值，没登记按 TEa 20% 的 1/3 起步，
        # 依据一律写「自建」，不再冒用 WS/T 或 EQA 的名义。
        own = None
        for k in (name, item_name, item_code):
            hit = _CUSTOM.get(_norm(k))
            if hit:
                own = hit[1]
                break
        cv = round(own, 2) if own else round(DEFAULT_TEA / 3.0, 2)
        src, kind = SRC_CUSTOM, "custom"
        if own:
            basis = f"本院自建项目，目标 CV {cv:g}% 由实验室自定"
        elif b == BASIS_CUSTOM:
            basis = (f"设置选了「自建」：该项目未登记目标 CV，按 TEa "
                     f"{DEFAULT_TEA:g}% 的 1/3 起步")
        else:
            basis = f"本院自建项目，标准未收录，按 TEa {DEFAULT_TEA:g}% 的 1/3 起步"
    else:
        tea = DEFAULT_TEA
        cv = round(DEFAULT_TEA / 3.0, 2)
        src, kind = SRC_DEF, "default"
        basis = f"两份文件均未收录，按 TEa {DEFAULT_TEA:g}% 的 1/3 兜底"

    sd = None
    try:
        if cv is not None and mean is not None and float(mean) > 0:
            sd = round(float(mean) * cv / 100.0, 6)
    except (TypeError, ValueError):
        sd = None
    out = {"name": name or "", "cv": cv, "sd": sd, "src": src, "kind": kind,
           "basis": basis, "tea": tea, "bias": bias, "mode": b,
           "in_std": tag in ("wst", "sd")}
    # 靶值每次都不一样的场景（不同批号不同均值）会让 key 飞快变多，超上限就整体清一次，
    # 宁可丢缓存也不让内存慢慢涨。
    if len(_SPEC_CACHE) >= _SPEC_LIMIT:
        _SPEC_CACHE.clear()
    _SPEC_CACHE[ck] = out
    return dict(out)


# ---------------------------------------------------------------- 比对可接受标准
# 批间比对、仪器间比对这类「两段/两台均值之差」的判定口径，与目标 CV 是两套东西：
# 目标 CV 管的是「精密度够不够」，比对管的是「两套系统/两批试剂是不是同一个东西」。
# 三层依据，优先级从高到低（V0.38 定案）：
#   1. WS/T 403—2024 的「允许偏倚」——直接给偏差上限，不用折算，最权威
#   2. 允许总误差的 1/4——标准没有偏倚条目时用（TEa 20% → 允许偏差 10%）
#   3. 质控靶值的 2SD——两份文件都没有该项目时，用本院自己的控制限兜底
SRC_BIAS_WST = "WS/T 403-2024 允许偏倚"
SRC_BIAS_TEA = "允许总误差 1/4"
SRC_BIAS_SD = "质控靶值 2SD"


def allow_bias(item_code: str = "", item_name: str = "", mean=None, sd=None) -> dict:
    """比对可接受偏差（%）。返回 {pct, src, basis, kind, tea, bias, limited}。

    mean / sd 传该段的靶值与设定 SD，用于第 3 层兜底与界面展示；
    都没给（且标准也没收录）时 pct 为 None，调用方应标「无法判定」而不是硬套 20%。
    """
    name, tag = resolve(item_code, item_name)
    bias = tea = None
    if tag == "wst":
        _cv, bias, tea = WST403[name]
    elif tag == "eqa":
        tea = EQA2026[name]

    if bias is not None:
        return {"pct": round(float(bias), 2), "src": SRC_BIAS_WST, "kind": "wst",
                "basis": f"WS/T 403—2024 允许偏倚 ±{bias:g}%",
                "tea": tea, "bias": bias, "limited": True, "name": name}
    if tea is not None:
        return {"pct": round(float(tea) / 4.0, 2), "src": SRC_BIAS_TEA, "kind": "tea",
                "basis": f"允许总误差 TEa {tea:g}% 的 1/4（±{tea / 4.0:.2f}%）",
                "tea": tea, "bias": None, "limited": True, "name": name}
    # 第 3 层：靶值 2SD。换算成百分比才与上面两层可比。
    try:
        m, s = float(mean), float(sd)
    except (TypeError, ValueError):
        m = s = 0
    if m > 0 and s > 0:
        pct = 2.0 * s / m * 100.0
        return {"pct": round(pct, 2), "src": SRC_BIAS_SD, "kind": "sd2",
                "basis": f"两份标准均未收录，按质控靶值 2SD 折算（2×{s:g} / {m:g} = ±{pct:.2f}%）",
                "tea": None, "bias": None, "limited": False, "name": name}
    return {"pct": None, "src": "无法判定", "kind": "none",
            "basis": "两份标准均未收录，且该段没有设定 SD，无法给出比对标准",
            "tea": None, "bias": None, "limited": False, "name": name}


def target_cv(item_code: str = "", item_name: str = "") -> float:
    """只要一个数字时用它：目标 CV%，保留 1 位小数（跟随设置里的依据口径）。"""
    v = spec(item_code, item_name)["cv"]
    return round(float(v), 1) if v is not None else round(DEFAULT_TEA / 3.0, 1)


def tea_of(item_code: str = "", item_name: str = "") -> float:
    """允许总误差：标准里有就用标准，没有再退到计划表，最后兜底。

    σ 计算与比对的 TEa 是标准给的客观上限，不该随「本院自定 CV」开关变成 20%，
    所以这里固定按标准表顺序查，与 CV 口径解耦。
    """
    s = spec(item_code, item_name, basis_mode=BASIS_WST)
    return float(s["tea"]) if s.get("tea") is not None else DEFAULT_TEA


def coverage() -> dict:
    """给设置页/自检用：两张表各覆盖多少项。"""
    return {"wst403": len(WST403) + len(WST403_SD), "eqa2026": len(EQA2026)}


def std_options() -> list[dict]:
    """标准项目清单，供「项目映射」下拉选择。

    行标优先：同一个项目两处都收录时只列一次，以 WS/T 403 的定值为准。
    本院自建项目排在最前，标「自建」，方便下次直接选回同一个名字。
    """
    out: list[dict] = []
    seen: set = set()
    for nm in custom_names():
        seen.add(_norm(nm))
        own = (_CUSTOM.get(_norm(nm)) or (nm, None))[1]
        out.append({"name": nm, "cv": round(own, 2) if own else None, "tea": None,
                    "src": SRC_CUSTOM, "custom": True})
    for k, v in WST403.items():
        cv, _bias, tea = v
        seen.add(_norm(k))
        out.append({"name": k, "cv": cv, "tea": tea, "src": SRC_WST})
    for k, sd in WST403_SD.items():
        seen.add(_norm(k))
        out.append({"name": k, "cv": None, "tea": None, "src": SRC_WST, "abs_sd": sd})
    for k, tea in EQA2026.items():
        if _norm(k) in seen or is_bad_label(k):
            continue
        out.append({"name": k, "cv": round(tea / 3.0, 2), "tea": tea, "src": SRC_EQA})
    out.sort(key=lambda x: (not x.get("custom"), x["src"] != SRC_WST, x["name"]))
    return out
