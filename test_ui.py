"""按页自检：一次进程只测一个页面，避免跨页跳转拖死 evaluate_js。

用法：python _t_ui.py index|dataset|report|settings|import
"""

from __future__ import annotations
import os
import sys
import threading
import time

import webview

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api import Api
from core import config as _cfg, edition as _ed, report as rp, store
from core.paths import UI_DIR

# 两个档位跑同一套 UI 断言：基础版额外验「界面零比对字样 + 卡片已移除」，
# 栏目数量与 CV 默认档按当前档位/当前配置取期望，不写死。
BASIC = _ed.is_basic()
CV_BASIS = _cfg.load().get("cv_basis") or "wst"

_ds = store.list_datasets()
_rp = rp.list_reports()
DS = _ds[0]["id"] if _ds else 1
RID = _rp[0]["id"] if _rp else 1

PAGES = {
    "index": ("index.html", ""),
    "dataset": ("dataset.html", f"#ds={DS}"),
    "report": ("report_edit.html", f"#id={RID}"),
    "report_new": ("report_new.html", f"#ds={DS}"),
    "settings": ("settings.html", ""),
    "import": ("import.html", ""),
    "history": ("history.html", ""),
    "compare": ("compare.html", ""),
}

CHECKS = {
    "index": [
        ("版本标签", "document.getElementById('verTag').textContent", None),
        ("品牌名", "document.getElementById('brandName').textContent", None),
        ("调试", "window.__dbg || 'none'", None),
        ("boot显示", "document.getElementById('boot').style.display || 'empty'", None),
        ("数据集行数", "document.querySelectorAll('#dsBox tbody tr').length", None),
        ("报告条数", "document.querySelectorAll('#repBox .rep-row').length", None),
        ("可点击步骤", "document.querySelectorAll('.step.link[data-step]').length", 3),
        ("步骤2提示", "document.getElementById('goTarget').textContent", None),
        ("免责声明", "document.querySelectorAll('.disc-card .note').length", 1),
        ("数据集勾选框", "document.querySelectorAll('#dsBox input[data-pick=ds]').length", None),
        ("报告勾选框", "document.querySelectorAll('#repBox input[data-pick=rp]').length", None),
        ("批处理条常显置灰",
         "Array.from(document.querySelectorAll('.bulk')).every(b => !b.classList.contains('on')"
         " && b.querySelector('b').textContent === '0'"
         " && Array.from(b.querySelectorAll('button[data-bulk]')).every(x => x.disabled))", True),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "dataset": [
        ("标题", "document.getElementById('dsName') ? document.getElementById('dsName').textContent : 'NULL'", None),
        ("靶值行数", "document.querySelectorAll('#tgtTable tbody tr').length", None),
        ("质控品批号行数", "document.querySelectorAll('#qcLotTable tbody tr').length", None),
        ("试剂批号行数", "document.querySelectorAll('#rgLotTable tbody tr').length", None),
        ("导入记录行数", "document.querySelectorAll('#logTable tbody tr').length", None),
        ("概况行数", "document.querySelectorAll('#sumBox div').length", None),
        ("月份标签数", "document.querySelectorAll('#monthBox .tag').length", None),
        ("顶部信息条", "!!document.querySelector('.ds-head .ds-sum') && !!document.querySelector('.ds-head .ds-act')", True),
        ("下拉挂载数", "document.querySelectorAll('input[data-combo]').length", 6),
        ("项目字典条数", "typeof CATALOG !== 'undefined' ? CATALOG.length : -1", None),
        ("时间段筛选项", "document.querySelectorAll('#tgtMonth option').length", None),
        ("批号筛选项", "document.querySelectorAll('#tgtLot option').length", None),
        ("聚焦弹出候选", "document.querySelector('#qcLotTable [data-act=open]').click(), document.getElementById('qcItemBox').style.display === '' ? document.querySelectorAll('#qcItemTable tbody tr').length : -1", None),
        ("输入筛选 cra", "document.getElementById('rlCode').focus(), document.getElementById('rlCode').value='cra', document.getElementById('rlCode').dispatchEvent(new Event('input')), document.querySelectorAll('.combo-pop.on .combo-item').length", None),
        ("筛出 CREA", "Array.from(document.querySelectorAll('.combo-pop.on .combo-item')).some(e => e.textContent.includes('肌酐'))", None),
        # V0.35：靶值栏三列（质控批号 / 效期 / 试剂批号）与批间差卡片
        ("靶值表列数", "document.querySelectorAll('#tgtTable thead th').length", 7),
        # V0.40：说明区要显示设置里当前生效的 CV 依据，不能还写死 WS/T
        ("CV口径提示", "(() => {const t=document.getElementById('cvBasisTip');"
                    "return t ? (t.textContent.length > 10 ? t.textContent.slice(0,4) : 'EMPTY') : 'NULL';})()", "当前生效"),
        ("质控批号输入框", "document.querySelectorAll('#tgtTable input[data-f=lot]').length", None),
        ("效期日期框", "document.querySelectorAll('#tgtTable input[data-f=expire]').length", None),
        # V0.38：试剂批号改成多选下拉按钮，弹层里勾选（可多选）
        ("试剂批号按钮", "document.querySelectorAll('#tgtTable [data-f=rgbtn]').length", None),
        ("旧输入框已移除", "document.querySelectorAll('#tgtTable input[data-f=rg]').length", 0),
        ("多批号展示", "(() => {const e=[...document.querySelectorAll('#tgtTable [data-f=rgbtn]')];"
                    "if (!e.length) return 'NONE';"
                    "const m=e.find(x => x.classList.contains('multi'));"
                    "return (m ? m.querySelector('.rg-t').textContent : e[0].querySelector('.rg-t').textContent)"
                    "+ ' | ' + (m ? 'multi' : 'single');})()", None),
        ("批号弹层可打开", "(() => {const b=document.querySelector('#tgtTable [data-f=rgbtn]');"
                      "if (!b) return 'NO_BTN';b.click();"
                      "const p=document.querySelector('.lot-pop');"
                      "return p ? p.querySelectorAll('.lp-row').length : 'NO_POP';})()", None),
        ("弹层可勾多项", "(() => {const p=document.querySelector('.lot-pop');if(!p) return 'NO_POP';"
                     "const cbs=p.querySelectorAll('.lp-list input');return cbs.length;})()", None),
        ("弹层关闭", "(() => {const p=document.querySelector('.lot-pop');if(p){p.remove();}return !document.querySelector('.lot-pop');})()", True),
        # 列宽：首屏不横向滚动（表宽不应超过容器）
        ("靶值表无横向滚动", "(() => {const w=document.querySelector('#tgtTable').closest('.tbl-wrap');"
                        "if(!w) return 'NO_WRAP';return w.scrollWidth <= w.clientWidth + 4;})()", None),
        # V0.36：批间差移到月报自动生成，数据页不再有按钮与卡片
        ("批间差按钮已移除", "document.querySelectorAll('#tgtTable [data-act=cmp]').length", 0),
        ("批间差卡片已移除", "!document.getElementById('cmpCard')", True),
        # 试剂批号空着的解释条：文件里没有批号列时必须给原因，不能只留空白
        ("批号空值提示", "(() => {const n=document.getElementById('rgNotice');"
                      "if(!n) return 'NO_EL';"
                      "const has = [...document.querySelectorAll('#tgtTable input[data-f=rg]')].some(i => i.value.trim());"
                      "if (has) return 'HAS_LOT';"
                      "return n.style.display === 'none' ? 'HIDDEN' : n.textContent.length > 10;})()", None),
        # 自建项目依据标签：kind=custom 时走 tag custom，否则 tag info/warn/mute
        ("依据标签可用", "(() => {const t=[...document.querySelectorAll('#tgtTable .tag')];"
                       "if (!t.length) return 'NONE';"
                       "return t.every(e => e.classList.contains('tag') &&"
                       " ['custom','info','warn','mute'].some(c => e.classList.contains(c)));})()", True),
        # V0.37：多仪器筛选（专业组 / 仪器）与靶值口径切换
        ("专业组下拉项", "document.querySelectorAll('#tgtGroup option').length", None),
        ("仪器下拉项", "document.querySelectorAll('#tgtInst option').length", None),
        ("靶值口径栏", "!!document.getElementById('scopeBar') && document.querySelectorAll('#scopeBar input[name=tgtScope]').length", 2),
        ("口径已选中", "([...document.querySelectorAll('#scopeBar input[name=tgtScope]')].find(r => r.checked) || {}).value", None),
        ("口径提示", "document.getElementById('scopeHint').textContent.slice(0,4)", None),
        ("合并行 ids 属性", "(() => {const tr=document.querySelector('#tgtTable tbody tr');"
                        "return tr ? (tr.dataset.ids ? 'HAS' : 'NO') : 'EMPTY';})()", "HAS"),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "report": [
        ("区块数", "document.querySelectorAll('#blockBox .block').length", None),
        ("目录项", "document.querySelectorAll('#tocBox a').length", None),
        ("规则快照行", "document.getElementById('repRule').textContent.slice(0,12)", None),
        ("重算按钮", "!!document.getElementById('btnRecalc')", None),
        ("Excel导出按钮", "!!document.getElementById('btnXlsx')", True),
        ("文本框", "document.querySelectorAll('.body-edit').length", None),
        ("图表数", "document.querySelectorAll('.chart-img').length", None),
        ("图片前缀", "document.querySelector('.chart-img') ? document.querySelector('.chart-img').src.slice(0,21) : 'NULL'", None),
        ("常用语chips", "document.querySelectorAll('.pick .chip').length", None),
        # 插入光标：光标停在 'AAA|AA' 中间，应原地插入、不换行、不劈行
        ("插入行中", "(() => {const t=document.createElement('textarea');document.body.appendChild(t);"
                     "t.value='AAA\\nBBB';t.focus();t.dataset.touched='1';t.setSelectionRange(1,1);"
                     "insertAtCaret(t,'常用语');const v=t.value;t.remove();return v;})()",
         "A 常用语 AA\nBBB"),
        ("插入行尾", "(() => {const t=document.createElement('textarea');document.body.appendChild(t);"
                     "t.value='AAA\\nBBB';t.focus();t.dataset.touched='1';t.setSelectionRange(3,3);"
                     "insertAtCaret(t,'常用语');const v=t.value;t.remove();return v;})()",
         "AAA 常用语\nBBB"),
        ("插入末尾", "(() => {const t=document.createElement('textarea');document.body.appendChild(t);"
                     "t.value='AAA\\nBBB';t.focus();t.dataset.touched='1';t.setSelectionRange(7,7);"
                     "insertAtCaret(t,'常用语');const v=t.value;t.remove();return v;})()",
         "AAA\nBBB 常用语"),
        ("插入后光标位置", "(() => {const t=document.createElement('textarea');document.body.appendChild(t);"
                           "t.value='AAA';t.focus();t.dataset.touched='1';t.setSelectionRange(0,0);"
                           "insertAtCaret(t,'X');const p=t.selectionStart;t.remove();return p;})()", 1),
        ("表格数", "document.querySelectorAll('#blockBox table').length", None),
        ("可编辑表格", "document.querySelectorAll('.tbl-edit').length", None),
        # V0.36：批间差自动进月报、分项目小结改表格
        ("批间差栏目", "Array.from(document.querySelectorAll('#blockBox h3'))"
                   ".some(h => h.textContent.includes('批间差'))", None),
        ("小结表格行", "(() => {const w=[...document.querySelectorAll('#blockBox .block')]"
                   ".find(b => (b.querySelector('h3')||{}).textContent &&"
                   " b.querySelector('h3').textContent.includes('小结'));"
                   "if(!w) return 'NO_BLOCK';"
                   "return w.querySelector('table') ? w.querySelectorAll('tbody tr').length : 'NO_TABLE';})()", None),
        ("处置单元格", "document.querySelectorAll('.tbl-edit textarea.cell-ta').length", None),
        ("表头表述按钮", "document.querySelectorAll('.tbl-edit th .th-ph').length", None),
        ("删除行按钮", "document.querySelectorAll('.tbl-edit .row-del').length", None),
        ("保存处置按钮", "Array.from(document.querySelectorAll('.btn')).some(b => b.textContent.includes('保存处置记录'))", True),
        ("表述管理按钮", "!!document.getElementById('btnManage')", True),
        ("查表头列数", "document.querySelectorAll('.tbl-edit thead th').length", None),
        ("列宽colgroup", "document.querySelectorAll('.tbl-edit colgroup col').length", None),
        ("列宽手柄", "document.querySelectorAll('.tbl-edit .col-grip').length", None),
        ("表格定宽布局", "document.querySelector('.tbl-edit').style.tableLayout", "fixed"),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "report_new": [
        ("专业组块", "document.querySelectorAll('.pk-group').length", None),
        ("项目勾选项", "document.querySelectorAll('.pk-chip').length", None),
        ("已选汇总", "document.getElementById('pickSum').textContent.slice(0,10)", None),
        ("全选按钮", "!!document.getElementById('btnAll') && !!document.getElementById('btnNone')", True),
        ("默认全选", "document.querySelectorAll('.pk-chip input:checked').length === document.querySelectorAll('.pk-chip input').length", True),
        ("生成按钮", "!!document.getElementById('btnCreate')", True),
        ("图范围下拉", "document.getElementById('fChart').value", "reject"),
        ("图范围提示", "document.getElementById('chartTip').textContent.slice(0,6)", "只画本月发生"),
        ("切全部项目后提示",
         "(function(){var s=document.getElementById('fChart');s.value='all';"
         "s.dispatchEvent(new Event('change'));return document.getElementById('chartTip').textContent.slice(0,6);})()",
         "按当前勾选约"),
        # V0.37：仪器多选（数据集只有一台仪器时这张卡隐藏，断言按存在与否都能过）
        ("仪器卡片", "(() => {const c=document.getElementById('instCard');"
                  "return c ? (c.style.display === 'none' ? 'HIDDEN' : 'SHOW') : 'NO_EL';})()", None),
        ("仪器勾选项", "document.querySelectorAll('#instBox input[data-inst]').length", None),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "settings": [
        ("栏目勾选", "document.querySelectorAll('#sectList input').length", 13 if BASIC else 14),
        ("已勾选数", "document.querySelectorAll('#sectList input:checked').length", None),
        ("色板", "document.querySelectorAll('#swatch button').length", None),
        ("数据目录", "document.getElementById('dataDir') ? document.getElementById('dataDir').textContent.slice(0,26) : 'NULL'", None),
        ("规则行数", "document.querySelectorAll('#ruleTbl tbody tr').length", 12),
        ("规则开关", "document.querySelectorAll('#ruleTbl input[data-k=on]').length", 12),
        ("预设数", "document.querySelectorAll('#rulePresets .preset-btn').length", 4),
        ("规则说明", "document.getElementById('ruleNote').textContent.slice(0,16)", None),
        ("跨水平下拉", "document.querySelectorAll('#ruleTbl select[data-k=scope]').length", None),
        ("Sigma按钮", "!!document.getElementById('btnSigma')", None),
        # V0.35：自建项目登记卡片
        ("自建项目卡片", "!!document.getElementById('cusTable') && !!document.getElementById('btnCusAdd')", True),
        ("自建项目输入框", "!!document.getElementById('cusName') && !!document.getElementById('cusCv')", True),
        ("自建项目行数", "document.querySelectorAll('#cusTable tbody tr').length", None),
        ("自建提示文案", "document.getElementById('cusHint').textContent.slice(0,4)", "目标 C"),
        # V0.39：历史回顾栏目开关
        ("历史栏目勾选", "document.querySelectorAll('#histSectList input[data-hk]').length", 6 if BASIC else 8),
        ("历史栏目已勾选", "document.querySelectorAll('#histSectList input[data-hk]:checked').length", 6 if BASIC else 8),
        ("历史栏目首项", "(() => {const s=document.querySelector('#histSectList .sect-item span');"
                    "return s ? s.textContent.slice(0,4) : 'NULL';})()", "总体情况"),
        # V0.40：默认 CV 依据（三选一 + 三档数值预览 + 当前口径说明）
        ("CV依据选项", "document.querySelectorAll('#cvBasisList input[name=cvBasis]').length", 3),
        ("CV依据已选中", "document.querySelectorAll('#cvBasisList input[name=cvBasis]:checked').length", 1),
        ("CV依据默认档", "(() => {const i=document.querySelector('#cvBasisList input:checked');"
                    "return i ? i.value : 'NULL';})()", CV_BASIS),
        ("CV依据预览行", "document.querySelectorAll('#cvPreview tbody tr').length", 5),
        ("CV依据预览列", "document.querySelectorAll('#cvPreview tbody tr:first-child td[data-b]').length", 3),
        ("CV依据高亮列", "document.querySelectorAll('#cvPreview [data-b].on').length", 6),
        ("CV依据口径说明", "(() => {const t=document.getElementById('cvNote');"
                     "return t ? t.textContent.slice(0,4) : 'NULL';})()", "当前生效"),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "import": [
        ("浏览按钮", "!!document.getElementById('btnPick')", None),
        ("模板按钮", "!!document.getElementById('btnTpl')", None),
        ("模板字段条数", "document.querySelectorAll('.tpl-fields .tf').length", 12),
        ("映射区", "document.getElementById('mapArea').style.display || 'empty'", None),
        ("字段标签数", "document.querySelectorAll('.field label').length", None),
        # V0.47：Remisol 备份导入已移除（实测取不到质控数据）。
        # 反向断言：入口若被误加回来，这里会立刻报错。
        ("Remisol 入口已移除",
         "!!document.getElementById('btnRmScan') || !!document.getElementById('rmTable') || "
         "!!document.getElementById('rmPath') || !!document.getElementById('btnRmProbe')", False),
        # V1.01：「对应标准项目」为可输入筛选的下拉，隐藏 select 继续承载真实值
        ("自建选项常量", "typeof CUSTOM_OPT === 'string' ? CUSTOM_OPT : 'NULL'", "__new_custom__"),
        ("自建入口保留", "typeof STD_OPTIONS_TPL === 'string' && STD_OPTIONS_TPL.indexOf(CUSTOM_LABEL) >= 0", True),
        ("标准项目候选数", "typeof STD_OPTIONS_TPL === 'string' ? (STD_OPTIONS_TPL.match(/<option /g)||[]).length : -1", None),
        ("包含式筛选", "typeof containsMatch === 'function' && !!containsMatch('镁','镁（CV 5.5%）') "
                    "&& containsMatch('锌','镁（CV 5.5%）') === null", True),
        ("空结果判定", "typeof containsMatch === 'function' && containsMatch('无此项目','镁（CV 5.5%）') === null", True),
        ("下拉筛选交互", "(() => {const d=document.createElement('div');"
                    "d.innerHTML='<input id=zz><select id=zs><option value=镁>镁（CV 5.5%）</option>"
                    "<option value=锌>锌（CV 6%）</option></select>';document.body.appendChild(d);"
                    "const i=d.querySelector('#zz'),s=d.querySelector('#zs');"
                    "attachCombo(i,{rows:()=>stdOptionRows(s),value:r=>r.text,title:r=>r.text,"
                    "match:containsMatch,focusAll:true,empty:'没有匹配的项目'});"
                    "i.value='镁';i.dispatchEvent(new Event('input'));"
                    "const a=document.querySelectorAll('.combo-pop.on .combo-item').length===1;"
                    "i.value='';i.dispatchEvent(new Event('input'));"
                    "const b=document.querySelectorAll('.combo-pop.on .combo-item').length===2;"
                    "i.value='无此';i.dispatchEvent(new Event('input'));"
                    "const c=!!document.querySelector('.combo-pop.on .combo-empty');"
                    "closeCombos();d.remove();return a&&b&&c;})()", True),
        # V0.37：多文件导入
        ("选多份按钮", "!!document.getElementById('btnPickMany')", True),
        ("文件列表区", "!!document.getElementById('fileBox') && !!document.getElementById('fileTable')", True),
        ("合并方式单选", "document.querySelectorAll('input[name=mergeMode]').length", 2),
        ("演示月数输入", "document.getElementById('demoMonths').value", "3"),
        # 解析过的文件应出现在列表里，且映射区显示「当前编辑：文件名」
        ("文件列表行", "document.querySelectorAll('#fileTable tbody tr[data-i]').length", None),
        ("当前编辑文件", "document.getElementById('mapWho').textContent.slice(0,5)", None),
        # 自检环境不固定带样例 csv；没有解析文件时映射区应保持隐藏。
        ("映射区可见", "document.getElementById('mapArea').style.display || 'empty'", None),
        ("JS错误", "window.__err || 'none'", None),
    ],
    "history": [
        ("月份条数", "document.querySelectorAll('#monthBox .mrow').length", None),
        ("已选月份", "document.querySelectorAll('#monthBox input:checked').length", None),
        ("项目条数", "document.querySelectorAll('#itemBox .irow').length", None),
        ("汇总叙事", "document.getElementById('narr').textContent.slice(0,18)", None),
        ("KPI 数", "document.querySelectorAll('#kpis .kpi').length", None),
        ("月度行", "document.querySelectorAll('#monTable tbody tr').length", None),
        ("明细行", "document.querySelectorAll('#itemTable tbody tr').length", None),
        ("图数", "document.querySelectorAll('#gal .gal-item').length", None),
        ("项目分组条", "document.querySelectorAll('#gal .gal-group').length", 3),
        ("首组张数", "document.querySelectorAll('#gal .gal-group .gg-n')[0].textContent", None),
        ("前两张标题", "document.querySelectorAll('#gal .gal-item .cap.top')[0].textContent.slice(0,12) + ' / ' + document.querySelectorAll('#gal .gal-item .cap.top')[1].textContent.slice(0,12)", None),
        ("导出按钮", "!!document.getElementById('btnWord') && !!document.getElementById('btnXlsx')", True),
        ("含图开关", "document.getElementById('expChart').checked", True),
        ("图区提示", "document.getElementById('chartTip').textContent.slice(0,10)", None),
        ("总结卡片", "document.getElementById('summaryCard').style.display === 'none' ? 'none' : 'show'", "show"),
        ("总结段落数", "document.querySelectorAll('#summaryBox .sum-seg').length", None),
        ("总结文本框", "document.querySelectorAll('#summaryBox textarea[data-key]').length", None),
        ("总结chips", "document.querySelectorAll('#summaryBox .pick .chip').length", None),
        ("总结管理按钮", "!!document.getElementById('btnSummaryManage') && !!document.getElementById('btnSummaryReset')", True),
        # V0.37：仪器筛选（多选）
        ("仪器卡片", "(() => {const c=document.getElementById('instCard');"
                  "return c ? (c.style.display === 'none' ? 'HIDDEN' : 'SHOW') : 'NO_EL';})()", None),
        ("仪器筛选行", "document.querySelectorAll('#instBox .irow').length", None),
        ("仪器提示", "document.getElementById('instHint').textContent.slice(0,4)", None),
        # V0.38：两张新卡片的静态部分（内容依赖是否选中了失控 / 多仪器项目，
        # 由 CHECKS_HIST2 在第二阶段「统计全部项目」时验）
        ("小结管理按钮", "!!document.getElementById('btnRejManage') && !!document.getElementById('btnRejReset')", True),
        ("比对卡片存在", "!!document.getElementById('cmpCard') && !!document.getElementById('cmpTable')",
         False if BASIC else True),
        ("JS错误", "window.__err || 'none'", None),
    ],
}

# 第二阶段：清空项目勾选（＝统计全部），失控项目小结与仪器间比对才有内容
CHECKS_HIST2 = [
    # V0.40：小结 / 比对 / 批间差三张卡片只在数据满足条件时才显示（有失控、
    # 两台以上仪器同项目、换过批号）。干净库里没有演示数据时隐藏是正确行为，
    # 所以断言改成「显示状态与数据一致」，不硬编码 SHOW，避免清库后误报。
    ("小结卡片", "(() => {const c=document.getElementById('rejCard');"
             "const has=((S.last||{}).reject_items||[]).length>0;"
             "const shown=!!c && c.style.display !== 'none';"
             "return shown===has ? 'OK' : (shown ? 'SHOW_NO_DATA' : 'HIDDEN_HAS_DATA');})()", "OK"),
    ("小结条目数", "document.querySelectorAll('#rejBox .sum-seg').length", None),
    ("小结文本框", "document.querySelectorAll('#rejBox textarea[data-rj]').length", None),
    ("小结标签", "(() => {const h=document.querySelector('#rejBox .sum-seg h3');"
             "return h ? h.textContent.slice(0,22) : 'NONE';})()", None),
    ("小结配图位", "document.querySelectorAll('#rejBox .rej-chart').length", None),
    ("小结已出图", "document.querySelectorAll('#rejBox .rej-chart img').length", None),
    ("小结chips", "document.querySelectorAll('#rejBox .pick[data-cat=h_item] .chip').length", None),
    ("小结正文长度", "(() => {const t=document.querySelector('#rejBox textarea[data-rj]');"
                "return t ? t.value.length : 0;})()", None),
    ("比对卡片", "(() => {const c=document.getElementById('cmpCard');"
             "const has=(((S.last||{}).inst_cmp||{}).rows||[]).length>0;"
             "const shown=!!c && c.style.display !== 'none';"
             "return shown===has ? 'OK' : (shown ? 'SHOW_NO_DATA' : 'HIDDEN_HAS_DATA');})()", "OK"),
    ("比对行数", "document.querySelectorAll('#cmpTable tbody tr').length", None),
    ("比对文本框", "(() => {const has=(((S.last||{}).inst_cmp||{}).rows||[]).length>0;"
              "const t=!!document.querySelector('#cmpTextBox textarea[data-cmp]');"
              "return has===t ? 'OK' : (t ? 'TRUE_NO_DATA' : 'FALSE_HAS_DATA');})()", "OK"),
    ("比对chips", "document.querySelectorAll('#cmpTextBox .pick[data-cat=h_cmp] .chip').length", None),
    ("比对图", "document.querySelectorAll('#cmpChartBox img').length", None),
    ("比对含参考行", "Array.from(document.querySelectorAll('#cmpTable tbody tr'))"
               ".filter(tr => tr.textContent.includes('参考')).length", None),
    ("比对判定多样", "Array.from(new Set(Array.from(document.querySelectorAll('#cmpTable tbody tr'))"
                ".map(tr => tr.lastElementChild.textContent.trim()))).join('/')", None),
    ("批间差卡片", "(() => {const c=document.getElementById('lotCard');"
              "const has=(((S.last||{}).lot_diff||{}).rows||[]).length>0;"
              "const shown=!!c && c.style.display !== 'none';"
              "return shown===has ? 'OK' : (shown ? 'SHOW_NO_DATA' : 'HIDDEN_HAS_DATA');})()", "OK"),
    ("批间差行数", "document.querySelectorAll('#lotTable tbody tr').length", None),
    ("批间差文本框", "(() => {const t=document.querySelector('#lotBox textarea[data-lot]');"
               "return t ? t.value.length : 0;})()", None),
    ("批间差chips", "document.querySelectorAll('#lotBox .pick[data-cat=h_lot] .chip').length", None),
    ("批间差图", "document.querySelectorAll('#lotChartBox img').length", None),
    ("批间差含基准", "Array.from(document.querySelectorAll('#lotTable tbody tr'))"
               ".filter(tr => tr.textContent.includes('基准')).length", None),
    ("批间差判定多样", "Array.from(new Set(Array.from(document.querySelectorAll('#lotTable tbody tr'))"
                ".map(tr => tr.lastElementChild.textContent.trim()))).join('/')", None),
    ("JS错误", "window.__err || 'none'", None),
]

which = (sys.argv[1] if len(sys.argv) > 1 else "index").lower()
# 连续跑 7 页时 WebView2 反复启停，首屏初始化会被拖慢，页面还没渲染完就断言
# 会误报「分组条 0 / 下拉 0 / 提示为空」。各页统一留足时间，历史页还要跑统计+异步出图。
WAIT = {"history": 18, "settings": 12, "report": 12, "dataset": 12, "report_new": 12, "index": 12}

# 固定 sleep 在连续跑 7 页（WebView2 反复启停）时不够：页面还停在「正在计算…」、
# 靶值表 0 行、下拉没挂载就开始断言，会误报一堆 BAD。改成按页轮询等数据到齐。
READY = {
    "index": "document.querySelectorAll('#dsBox tbody tr').length > 0",
    "dataset": "document.querySelectorAll('input[data-combo]').length >= 6",
    "report": "document.querySelectorAll('#blockBox .block').length > 0",
    "report_new": "!!document.getElementById('chartTip') && "
                  "document.getElementById('chartTip').textContent.trim().length > 0",
    "settings": "document.querySelectorAll('#ruleTbl tbody tr').length >= 12 && "
                 "document.querySelectorAll('#histSectList input[data-hk]').length === " +
                 str(6 if BASIC else 8) + " && "
                 "document.querySelectorAll('#cvPreview tbody tr').length === 5",
    "import": "1",       # 导入页候选本来就是自检里手动触发的
    "history": "1",      # 统计由下面的脚本主动触发，各自另有轮询
}

