/* 前端公共层：等待宿主就绪、统一调用 Python 接口、渲染通用组件。
   所有页面只依赖这个文件和 app.css，不再有任何模板引擎语法。 */

/* 档位由 Python 端 bootstrap 下发（编译期决定，用户改不了）。
   默认按高级版初始化，bootstrap 回来后再收敛成基础版；比对类卡片本来就是
   display:none，加上渲染函数里的 hasFeat 判断，不会出现先闪一下再消失。 */
window.__feat = { edition: 'pro', pro: true, lot_compare: true, inst_compare: true };

function hasFeat(k) { return !!(window.__feat && window.__feat[k]); }

function applyEdition(f) {
  if (!f) return;
  window.__feat = f;
  if (f.edition !== 'basic') return;
  document.documentElement.classList.add('ed-basic');
  window.__openSource = true;
  // 普通版是开源线：院名由用户自由填写，不再只读；授权已在构建时移除。
  document.querySelectorAll('[data-open-editable]').forEach(el => el.removeAttribute('readonly'));
  // 基础版：比对类 DOM 直接移除，不做「禁用 + 提示」，界面上不留痕迹
  document.querySelectorAll('[data-pro-only]').forEach(el => el.remove());
  document.querySelectorAll('[data-basic-text]').forEach(el => {
    const t = el.getAttribute('data-basic-text');
    if (t != null) el.textContent = t;
  });
  document.querySelectorAll('[data-basic-html]').forEach(el => {
    const t = el.getAttribute('data-basic-html');
    if (t != null) el.innerHTML = t;
  });
}

let _ready = false;
const _waiters = [];

function onReady(fn) {
  if (_ready) { try { fn(); } catch (e) { console.error(e); } return; }
  _waiters.push(fn);
}

function _fire() {
  if (_ready) return;
  _ready = true;
  document.documentElement.classList.add('ready');
  _waiters.splice(0).forEach(f => { try { f(); } catch (e) { console.error(e); } });
}

/* 两种运行方式，界面代码完全一样：
     桌面版   —— pywebview 建窗，window.pywebview.api.xxx() 直接调 Python
     浏览器壳 —— 本机 HTTP 服务，fetch('/api/xxx') 调同一个 Python 方法

   **不能按 location.protocol 判断**：桌面版把本地文件交给 pywebview，
   而 pywebview 默认用内置 http server 托管界面，协议同样是 http:。
   按协议判会把桌面版当成浏览器壳，接口打到 pywebview 的静态服务器上，
   只会得到 405（页面一片空白，右上角弹出 HTML 错误源码）。
   改由浏览器壳的服务端在返回 HTML 时注入 window.__QC_SHELL__ 记号；
   桌面版读的是磁盘原文件、不带这个记号，两种方式才分得开。 */
const _HTTP = !!window.__QC_SHELL__;

/* pywebview 的 pywebviewready 事件早于 api 方法注入完成，
   只判断 window.pywebview.api 存在会拿到一个空壳对象。所以按「具体方法可用」判定。
   浏览器壳下页面本身就是服务发出来的，加载完即就绪。 */
function _isReady() {
  if (_HTTP) return true;
  return !!(window.pywebview && window.pywebview.api &&
    typeof window.pywebview.api.bootstrap === 'function');
}

(function () {
  if (_isReady()) { _fire(); return; }
  window.addEventListener('pywebviewready', function () {
    if (_isReady()) _fire();
  });
  let n = 0;
  const timer = setInterval(() => {
    if (_isReady()) { clearInterval(timer); _fire(); }
    else if (++n > 240) {
      clearInterval(timer);
      document.body.insertAdjacentHTML('afterbegin',
        '<div style="padding:16px;background:#FCEBEB;color:#A32D2D;font-size:13px">' +
        '界面未能连接到程序内核。请关闭后重新打开；若反复出现，把这条信息反馈给开发者。</div>');
    }
  }, 50);
})();

function _apiFn(name) {
  const api = window.pywebview && window.pywebview.api;
  if (!api) return undefined;
  const fn = api[name];
  return typeof fn === 'function' ? fn : undefined;
}

async function call(name, ...args) {
  /* 同一接口、同一参数如果还在路上，就复用同一个 Promise。
     手快连点两下「导出」，过去会真跑两遍，单进程里互相拖，看起来就是卡住。 */
  const key = _callKey(name, args);
  if (key && _inflight.has(key)) return _inflight.get(key);
  const token = _busyBegin(name);
  const p = _invoke(name, args);
  if (key) {
    _inflight.set(key, p);
    const drop = () => { if (_inflight.get(key) === p) _inflight.delete(key); };
    p.then(drop, drop);
  }
  try {
    return await p;
  } finally {
    _busyEnd(token);
  }
}

async function _invoke(name, args) {
  if (_HTTP) return _callHttp(name, args);
  let fn = _apiFn(name);
  for (let i = 0; !fn && i < 80; i++) {   // 最多等 4 秒，覆盖注入延迟
    await new Promise(r => setTimeout(r, 50));
    fn = _apiFn(name);
  }
  if (!fn) throw new Error('接口不可用：' + name);
  let r = await fn(...args);
  if (typeof r === 'string') { try { r = JSON.parse(r); } catch (e) { /* 原样返回 */ } }
  return r;
}

/* ---------------------------------------------------------------- 处理中提示
   有几个动作确实要占几秒（导出 Word、生成图表、导入解析），期间界面一动不动，
   用户会以为程序卡死了，再点几下反而更慢。这里给一个「不挡操作」的浮层：
   · 超过 250 毫秒才出现，快的接口完全不闪；
   · 显示正在做什么 + 已经用了多少秒，久等时有心理预期；
   · pointer-events: none，浮层不吃点击，用户可以继续操作或换页。
   选文件、上传这类要等用户在系统对话框里操作的接口不算「处理中」，不显示。 */
const _BUSY_TEXT = {
  /* 页面启动链路：以前不在表里，会退化成光秃秃的「正在处理」，
     用户根本看不出是在等设置、还是等环境检测。 */
  bootstrap: '正在加载界面设置',
  workbench: '正在统计工作台数据',
  license_info: '正在核对授权状态',
  activate_license: '正在校验授权码',
  history_index: '正在统计历史数据',
  export_docx: '正在生成 Word 报告',
  export_xlsx: '正在生成 Excel 报表',
  export_template: '正在生成导入模板',
  history_export: '正在导出历史回顾',
  history_chart: '正在生成质控图',
  history_analyze: '正在汇总历史数据',
  recalc_report: '正在按当前规则重算报告',
  import_table: '正在读取并导入数据',
  import_tables: '正在读取并导入数据',
  import_demo: '正在生成演示数据',
  probe_file: '正在读取文件结构',
  probe_files: '正在读取文件结构',
  sigma_scan: '正在计算 σ 值',
  dataset: '正在载入数据集',
  update_targets: '正在保存靶值',
  set_target_lots: '正在按批号分段',
  save_lot: '正在保存批号',
  save_profile: '正在保存映射方案',
  apply_profile: '正在套用映射方案',
  open_path: '正在打开文件夹',
  import_logs: '正在读取导入记录',
};

const _NO_BUSY = /^(pick_|submit_upload|ping|set_current|import_progress)/;

/* 导入这类多阶段动作：光报「已用 3 秒」还是不知道在干嘛，
   所以额外轮询服务端进度，把「读取第几份 → 解析了多少行 → 写入数据库」
   直接写在浮层标题上。 */
const _PROG_POLL = { import_tables: 1 };

function _progText(p) {
  if (!p || !p.stage) return '';
  const rows = p.rows || p.parsed || 0;
  if (p.stage === '读取文件') {
    const nth = p.total > 1 ? '（' + p.idx + '/' + p.total + '）' : '';
    const got = p.parsed ? '，已解析 ' + p.parsed + ' 行' : '';
    return '正在读取 ' + (p.file || '数据文件') + nth + got;
  }
  if (p.stage === '解析数据') {
    const nth = p.total > 1 ? '（' + p.idx + '/' + p.total + '）' : '';
    return '正在解析 ' + (p.raw || 0) + ' 行原始数据' + nth;
  }
  if (p.stage === '解析完成') {
    const nth = p.total > 1 ? '（' + p.idx + '/' + p.total + '）' : '';
    return '已解析 ' + (p.rows || 0) + ' 行' + nth + '，准备写入';
  }
  if (p.stage === '写入数据库') return '正在写入数据库（' + rows + ' 行）';
  if (p.stage === '整理汇总') return '正在整理汇总（' + rows + ' 行）';
  return '';
}

let _busyN = 0, _busyDelay = null, _busyTick = null, _busyStart = 0;
let _busyPollTimer = null, _busyPollName = '';
const _inflight = new Map();

function _callKey(name, args) {
  try { return name + '\u0000' + JSON.stringify(args); }
  catch (e) { return ''; }
}

function _busyEl() {
  let el = document.getElementById('qcBusy');
  if (el) return el;
  if (!document.body) return null;      // 页面还在解析 <head>，下一轮再说
  el = document.createElement('div');
  el.id = 'qcBusy';
  el.className = 'qc-busy';
  el.innerHTML = '<div class="qc-busy-card"><span class="qc-busy-spin"></span>' +
    '<span class="qc-busy-t">正在处理</span><span class="qc-busy-s"></span></div>';
  document.body.appendChild(el);
  return el;
}

function _busyBegin(name) {
  if (_NO_BUSY.test(name || '')) return null;
  _busyN++;
  if (_busyN > 1) return name;            // 已经有一个在显示，不重启动画
  const label = _BUSY_TEXT[name] || '正在处理';
  _busyDelay = setTimeout(() => {
    _busyDelay = null;
    const el = _busyEl();
    if (!el) return;
    el.querySelector('.qc-busy-t').textContent = label;
    el.classList.add('in');
    _busyStart = Date.now();
    _busyTick = setInterval(_busyPaint, 200);
    if (_PROG_POLL[name]) _busyPollStart(name);
  }, 250);
  return name;
}

/* 每 400ms 取一次服务端阶段。请求本身不进浮层（_NO_BUSY 里排除了），
   也不会被 in-flight 去重挡住 —— 它就是要反复取最新值。 */
function _busyPollStart(name) {
  _busyPollStop();
  _busyPollName = name;
  const tick = () => {
    if (!_busyPollTimer) return;
    _invoke('import_progress', []).then(p => {
      if (!_busyPollTimer) return;
      const txt = _progText(p);
      const el = document.getElementById('qcBusy');
      if (txt && el) el.querySelector('.qc-busy-t').textContent = txt;
    }).catch(() => { /* 取不到就继续显示原本文案 */ });
  };
  _busyPollTimer = setInterval(tick, 400);
  setTimeout(tick, 120);
}

function _busyPollStop() {
  if (_busyPollTimer) { clearInterval(_busyPollTimer); _busyPollTimer = null; }
  _busyPollName = '';
}

function _busyPaint() {
  const el = document.getElementById('qcBusy');
  if (!el) return;
  const s = (Date.now() - _busyStart) / 1000;
  el.querySelector('.qc-busy-s').textContent = s < 1 ? '' : '已用 ' + s.toFixed(1) + ' 秒';
}

function _busyEnd(token) {
  /* 只有真的计过数才递减。以前不看 token，ping / 选文件这类被排除的调用结束时
     也会把计数减掉，长任务跑到一半浮层就提前消失。 */
  if (!token) return;
  if (_busyN > 0) _busyN--;
  if (_busyN > 0) return;
  if (_busyDelay) { clearTimeout(_busyDelay); _busyDelay = null; }
  if (_busyTick) { clearInterval(_busyTick); _busyTick = null; }
  _busyPollStop();
  const el = document.getElementById('qcBusy');
  if (el) {
    el.classList.remove('in');
    el.querySelector('.qc-busy-s').textContent = '';
    // 标题改回通用文案，别让下一次调用顶着「正在写入数据库」出现
    el.querySelector('.qc-busy-t').textContent = '正在处理';
  }
}

/* ---------------------------------------------------------------- 浏览器壳调用
   接口语义与 pywebview 完全一致：POST /api/<方法名>，body 是 {"args":[...]}，
   返回同样是 api.py 那个 dict。所以各页面不需要知道自己跑在哪种壳里。 */
async function _callHttp(name, args) {
  // 选文件在浏览器里拿不到本机路径，改走 input[type=file] + 上传，详见 _pickViaHttp
  if (name === 'pick_file' || name === 'pick_files' || name === 'pick_logo') {
    return _pickViaHttp(name, name === 'pick_logo' ? 'logo' : (args[0] || 'table'));
  }
  let r;
  try {
    r = await fetch('/api/' + encodeURIComponent(name), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ args: args })
    });
  } catch (e) {
    throw new Error('与本地服务断开，请关闭窗口后重新打开程序');
  }
  const txt = await r.text();
  let d;
  try { d = JSON.parse(txt); }
  catch (e) { throw new Error('服务返回异常：' + String(txt).slice(0, 120)); }
  if (!r.ok && d && d.error) throw new Error(d.error);
  return d;
}

const _PICK_ACCEPT = {
  table: '.xlsx,.xls,.csv,.txt,.tsv',
  db: '.dat,.bak',
  logo: '.png,.jpg,.jpeg,.bmp,.gif'
};

function _chooseFiles(kind, multiple) {
  return new Promise(resolve => {
    const inp = document.createElement('input');
    inp.type = 'file';
    inp.accept = _PICK_ACCEPT[kind] || '';
    inp.multiple = !!multiple;
    inp.style.cssText = 'position:fixed;left:-9999px;top:0;width:1px;height:1px';
    document.body.appendChild(inp);
    let done = false;
    const finish = files => {
      if (done) return;
      done = true;
      try { inp.remove(); } catch (e) { /* 忽略 */ }
      resolve(files);
    };
    inp.addEventListener('change', () => finish(Array.from(inp.files || [])));
    // 取消选择不触发 change，靠窗口重新获得焦点判断（600ms 后仍无文件就算取消）
    window.addEventListener('focus', () => setTimeout(() => {
      if (!done && !(inp.files && inp.files.length)) finish([]);
    }, 600), { once: true });
    inp.click();
  });
}

async function _uploadOne(file) {
  const r = await fetch('/upload?name=' + encodeURIComponent(file.name || 'upload.bin'), {
    method: 'POST',
    body: file
  });
  let d;
  try { d = await r.json(); } catch (e) { throw new Error('上传失败'); }
  if (!d.ok) throw new Error(d.error || '上传失败');
  return d.path;
}

async function _pickViaHttp(name, kind) {
  const many = name === 'pick_files';
  const files = await _chooseFiles(kind, many);
  if (!files.length) {
    return many ? { ok: false, paths: [], n: 0, cancelled: true }
                : { ok: false, path: '', cancelled: true };
  }
  const paths = [];
  for (const f of files) paths.push(await _uploadOne(f));
  if (name === 'pick_logo') {
    // 院徽要由 Python 端复制进 data/ 并回传 base64，交给 api 的同一个后续处理
    const r = await _callHttp('submit_upload', ['logo', paths[0]]);
    if (!r.ok) return { ok: false, cancelled: false, path: '', error: r.error || '' };
    return r;
  }
  if (many) return { ok: true, paths: paths, n: paths.length, cancelled: false };
  return { ok: true, path: paths[0], cancelled: false };
}

/* 关窗口时通知服务退出。页面之间跳转也会触发 beforeunload，
   服务端把它当「疑似关闭」：之后任何请求都会撤销标记，宽限期到了还要
   确认浏览器进程是否还在，所以正常跳转不会把服务带走。

   V1.01 修正：随包 Chromium 109 在 --app 窗口关闭时 beforeunload 偶发不触发，
   补 pagehide 覆盖这条路径；beacon 带非空 body，避免个别版本把空请求丢掉。
   这条通知只是「快速通道」，服务端另有浏览器进程探测兜底，不依赖它一定送达。 */
if (_HTTP) {
  const _bye = () => {
    try { navigator.sendBeacon('/api/bye', '1'); } catch (e) { /* 忽略 */ }
  };
  window.addEventListener('beforeunload', _bye);
  window.addEventListener('pagehide', _bye);
  /* 从 bfcache 恢复的页面一个网络请求都不会发，补一次保活把标记清掉 */
  window.addEventListener('pageshow', (e) => {
    if (!e.persisted) return;
    try { fetch('/api/ping', { cache: 'no-store' }); } catch (err) { /* 忽略 */ }
  });
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* 复制文本。file:// 下 navigator.clipboard 多数情况不可用，退回 execCommand。 */
async function copyText(t) {
  const txt = String(t == null ? '' : t);
  if (!txt) return false;
  try {
    await navigator.clipboard.writeText(txt);
    return true;
  } catch (e) {
    try {
      const ta = document.createElement('textarea');
      ta.value = txt;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (e2) {
      return false;
    }
  }
}

function fmt(v, n) {
  if (v === null || v === undefined || v === '') return '—';
  const x = Number(v);
  if (!isFinite(x)) return esc(v);
  return x.toFixed(n == null ? 2 : n);
}

/* 表格里的仪器列通常只有 90~110px，直接写全称「贝克曼 UniCel DxI 600/800」
   会被截成「贝克曼 UniCel DxI…」，三台机器看起来一模一样。
   去掉厂家与机型通用词，只留能区分的型号，全称仍放在 title 里。 */
function instShort(s) {
  if (!s) return '—';
  const t = String(s)
    .replace(/^(贝克曼|Beckman\s*Coulter|Beckman)/i, '')
    .replace(/UniCel\s*/ig, '')
    .replace(/\s*(全自动)?(生化|化学发光|免疫)分析仪/g, '')
    .replace(/^\s*[-—·]\s*/, '')
    .trim();
  return t || s;
}

/* file:// 协议下 WebView2 不认查询串（会把 ?ds=2 当成文件名的一部分），
   所以页面间传参走 hash，并用 sessionStorage 兜底，避免页内锚点覆盖参数后丢失。 */
function q(name) {
  const m = new RegExp('[#&]' + name + '=([^&]*)').exec(location.hash || '');
  if (m) {
    const v = decodeURIComponent(m[1]);
    try { sessionStorage.setItem('__p_' + name, v); } catch (e) { /* 隐私模式忽略 */ }
    return v;
  }
  try { return sessionStorage.getItem('__p_' + name) || ''; } catch (e) { return ''; }
}

function go(page, params) {
  let url = page;
  if (params) {
    const s = Object.keys(params).filter(k => params[k] !== '' && params[k] != null)
      .map(k => k + '=' + encodeURIComponent(params[k])).join('&');
    if (s) url += '#' + s;
  }
  location.href = url;
}

let _toastTimer = null;
function toast(msg, type) {
  let box = document.getElementById('toastBox');
  if (!box) {
    box = document.createElement('div');
    box.id = 'toastBox';
    box.className = 'toast-box';
    document.body.appendChild(box);
  }
  const item = document.createElement('div');
  item.className = 'toast ' + (type || 'info');
  item.textContent = msg;
  box.appendChild(item);
  requestAnimationFrame(() => item.classList.add('in'));
  setTimeout(() => {
    item.classList.remove('in');
    setTimeout(() => item.remove(), 260);
  }, type === 'error' ? 4600 : 2600);
}

function fail(r, fallback) {
  const msg = (r && (r.error || r.msg)) || fallback || '操作失败';
  if (r && r.need_license) {
    licenseWall(msg);
    return null;
  }
  toast(msg, 'error');
  return null;
}

/* 试用额度用完 / 授权过期时的拦截弹窗：说清原因，并给一条直达激活页的路。
   用弹窗而不是 toast，是因为这几句要用户真的读进去，而且下一步就该去激活。 */
function licenseWall(msg) {
  const mask = document.createElement('div');
  mask.className = 'mask';
  mask.innerHTML = '<div class="modal" style="max-width:430px;text-align:left">' +
    '<div class="modal-t" style="text-align:left;margin-bottom:8px">需要激活后才能继续</div>' +
    '<div style="font-size:13px;color:var(--ink-2);line-height:1.85;margin-bottom:16px">' +
    esc(msg) + '<br>已导入的数据和已生成的报告都保留，激活后照常使用。</div>' +
    '<div class="modal-a"><button class="btn" data-x="0">知道了</button>' +
    '<button class="btn primary" data-x="1">输入激活码</button></div></div>';
  document.body.appendChild(mask);
  mask.addEventListener('click', e => {
    const v = e.target.dataset ? e.target.dataset.x : undefined;
    if (v === undefined) return;
    mask.remove();
    if (v === '1') {
      const here = (location.pathname.split('/').pop() || 'index.html');
      go('activate.html', {back: here});
    }
  });
}

function busy(btn, on, label) {
  if (!btn) return;
  if (on) {
    btn.dataset.old = btn.textContent;
    btn.disabled = true;
    btn.textContent = label || '处理中…';
  } else {
    btn.disabled = false;
    if (btn.dataset.old) btn.textContent = btn.dataset.old;
  }
}

function applyTheme(cfg) {
  const p = (cfg && cfg.theme && cfg.theme.primary) || '#185FA5';
  const root = document.documentElement.style;
  root.setProperty('--blue', p);
  root.setProperty('--blue-bg', 'color-mix(in srgb, ' + p + ' 9%, #fff)');
  root.setProperty('--blue-line', 'color-mix(in srgb, ' + p + ' 28%, #fff)');
  root.setProperty('--blue-deep', 'color-mix(in srgb, ' + p + ' 78%, #000)');
}

function brandName(cfg) {
  const h = (cfg && cfg.hospital) || {};
  const host = document.getElementById('brandName');
  const sub = document.getElementById('brandSub');
  // 试用期院名固定是 demo，直接显示会像出错，这里换成人话
  const nm = (h.name || '').trim();
  if (host) host.textContent = (!nm || nm.toLowerCase() === 'demo')
    ? '演示版' : nm;
  if (sub) {
    const bits = [h.dept, h.campus].filter(Boolean);
    sub.textContent = bits.length ? bits.join(' · ') : '离线版';
  }
  const logo = document.getElementById('brandLogo');
  if (logo && window.__logoSrc) {
    logo.src = window.__logoSrc;
    logo.style.display = '';
  }
}

function renderTopbar(active) {
  const host = document.getElementById('topbar');
  if (!host) return;
  // need 字段说明这个入口依赖「当前数据集 / 当前报告」，没准备好就先置灰
  const items = [
    ['index', 'index.html', '工作台', ''],
    ['import', 'import.html', '导入数据', ''],
    ['dataset', '#', '当前数据', 'ds'],
    ['report_edit', '#', '当前月报', 'rep'],
    ['history', 'history.html', '历史回顾', ''],
    ['settings', 'settings.html', '设置', ''],
  ];
  host.innerHTML =
    '<div class="topbar"><div class="topbar-in">' +
    '<div class="brand"><img id="brandLogo" alt="">' +
    '<span id="brandName">检验科室内质控月报</span>' +
    '<span class="sub" id="brandSub"></span><span class="ver" id="verTag"></span>' +
    '<span class="lic" id="licTag" title="授权状态"></span></div>' +
    '<div class="nav">' +
    items.map(x => '<a href="' + x[1] + '" data-need="' + x[3] + '"' +
      (x[4] ? ' data-pro-only' : '') +
      (x[0] === active ? ' class="on"' : '') + '>' + x[2] + '</a>').join('') +
    '</div></div></div>';
  // 页面滚动后才加投影：静止时抬头与正文同色，滚起来有阴影才看得出是浮层
  const onScroll = () => host.classList.toggle('stuck', (window.scrollY || 0) > 4);
  window.addEventListener('scroll', onScroll, {passive: true});
  onScroll();
  host.addEventListener('click', e => {
    const a = e.target.closest('a[data-need]');
    if (!a || !a.dataset.need) return;
    const cur = window.__cur || {};
    if (a.dataset.need === 'ds' && !cur.dsid) {
      e.preventDefault();
      toast('还没有导入数据，先在「导入数据」里导入一份质控数据', 'error');
    } else if (a.dataset.need === 'rep' && !cur.rid) {
      e.preventDefault();
      toast('还没有生成月报，先到「当前数据」页点「生成月报」', 'error');
    }
  });
}

/* bootstrap 回来后再补导航链接：进来时还不知道当前是哪个数据集/报告 */
function applyCurrent(cur) {
  window.__cur = cur || {};
  document.querySelectorAll('.nav a[data-need]').forEach(a => {
    const need = a.dataset.need;
    if (need === 'ds') {
      a.href = cur.dsid ? 'dataset.html#ds=' + cur.dsid : '#';
      a.classList.toggle('dim', !cur.dsid);
      a.title = cur.dsid ? (cur.ds_name || '当前数据集') : '还没有导入数据';
    } else if (need === 'rep') {
      a.href = cur.rid ? 'report_edit.html#id=' + cur.rid : '#';
      a.classList.toggle('dim', !cur.rid);
      a.title = cur.rid ? ((cur.rep_title || '当前月报') + (cur.rep_month ? ' · ' + cur.rep_month : ''))
                        : '还没有生成月报';
    }
  });
}

/* 抬头右侧的授权状态：已激活只显示到期日，试用期显示剩余天数并在最后一个月变黄，
   未激活/过期变红。鼠标悬停能看到授权号或具体原因。 */
function renderLic(st) {
  const el = document.getElementById('licTag');
  if (!el) return;
  if (window.__openSource) {
    el.className = 'lic';
    el.textContent = '开源版';
    el.title = '普通版无需授权，全部功能开放';
    return;
  }
  st = st || {};
  const mode = st.mode || 'trial';
  el.className = 'lic';
  if (mode === 'activated') {
    el.textContent = '授权至 ' + (st.expires || '');
    if (st.days_left != null && st.days_left <= 30) {
      el.classList.add('warn');
      el.textContent += '（剩 ' + st.days_left + ' 天）';
    }
    el.title = (st.hospital || '') + (st.lic_id ? '　授权号 ' + st.lic_id : '');
  } else if (mode === 'trial') {
    el.classList.add('warn');
    el.textContent = '试用 剩 ' + (st.trial_days_left || 0) + ' 天';
    el.title = '试用期还能导入 ' + (st.imports_left || 0) + ' 次真实数据，演示数据不限';
  } else {
    el.classList.add('bad');
    el.textContent = '未激活';
    el.title = st.reason || '授权不可用';
  }
}

function bootPage(active, handler) {  renderTopbar(active);
  onReady(async () => {
    let b = {};
    try { b = await call('bootstrap'); } catch (e) { console.error(e); }
    applyEdition((b || {}).features);
    if (b && b.ok) {
      window.__cfg = b.config;
      window.__logoSrc = b.logo_src || '';
      applyTheme(b.config);
      brandName(b.config);
      applyCurrent(b.current);
      const v = document.getElementById('verTag');
      if (v) v.textContent = 'V' + b.version;
      renderLic(b.license);
    }
    try { await handler(b || {}); } catch (e) {
      console.error(e);
      window.__err = (e && e.message) || String(e);
      toast('页面加载失败：' + e.message, 'error');
    }
  });
}

function confirmBox(message, okText) {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'mask';
    mask.innerHTML = '<div class="modal"><div class="modal-t">' + esc(message) + '</div>' +
      '<div class="modal-a"><button class="btn" data-x="0">取消</button>' +
      '<button class="btn primary" data-x="1">' + esc(okText || '确定') + '</button></div></div>';
    document.body.appendChild(mask);
    mask.addEventListener('click', e => {
      const v = e.target.dataset ? e.target.dataset.x : undefined;
      if (v === undefined) return;
      mask.remove();
      resolve(v === '1');
    });
  });
}

/* 单行输入弹窗。confirmBox 只能回答是/否，登记自建项目、改批号这类要一个值，
   又不能指望 window.prompt（pywebview 下不弹），所以自己做一个。 */
function promptBox(title, defaultValue, opts) {
  opts = opts || {};
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'mask';
    mask.innerHTML = '<div class="modal" style="max-width:460px;text-align:left">' +
      '<div class="modal-t" style="text-align:left;margin-bottom:10px">' + esc(title) + '</div>' +
      '<input type="text" id="pbInput" style="width:100%" value="' + esc(defaultValue || '') + '"' +
      (opts.placeholder ? ' placeholder="' + esc(opts.placeholder) + '"' : '') + '>' +
      (opts.hint ? '<div class="muted" style="font-size:12px;margin-top:8px;line-height:1.7">' +
        esc(opts.hint) + '</div>' : '') +
      '<div class="modal-a"><button class="btn" data-x="0">取消</button>' +
      '<button class="btn primary" data-x="1">' + esc(opts.okText || '确定') + '</button></div></div>';
    document.body.appendChild(mask);
    const inp = mask.querySelector('#pbInput');
    setTimeout(() => { inp.focus(); inp.select(); }, 30);
    const done = v => { mask.remove(); resolve(v); };
    mask.addEventListener('click', e => {
      const v = e.target.dataset ? e.target.dataset.x : undefined;
      if (v === undefined) return;
      done(v === '1' ? inp.value.trim() : null);
    });
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); done(inp.value.trim()); }
      else if (e.key === 'Escape') { e.preventDefault(); done(null); }
    });
  });
}

async function exportDocx(rid, btn) {  busy(btn, true, '导出中…');
  try {
    const r = await call('export_docx', rid);
    if (!r.ok) return fail(r, '导出失败');
    toast('已导出：' + r.name + '（' + r.size + ' KB）', 'ok');
    showExport(r.path, r.name, '已导出 Word 文档');
  } catch (e) {
    toast('导出失败：' + e.message, 'error');
  } finally {
    busy(btn, false);
  }
}

async function exportXlsx(rid, btn) { busy(btn, true, '导出中…');
  try {
    const r = await call('export_xlsx', rid);
    if (!r.ok) return fail(r, '导出失败');
    toast('已导出：' + r.name + '（' + r.size + ' KB）', 'ok');
    showExport(r.path, r.name, '已导出 Excel 工作簿');
  } catch (e) {
    toast('导出失败：' + e.message, 'error');
  } finally {
    busy(btn, false);
  }
}

function showExport(path, name, title) {
  const old = document.getElementById('exportBox');
  if (old) old.remove();
  const box = document.createElement('div');
  box.id = 'exportBox';
  box.className = 'export-box';
  box.innerHTML =
    '<div class="eh">' + esc(title || '已导出文件') + '</div>' +
    '<div class="ep" title="' + esc(path) + '">' + esc(name) + '</div>' +
    '<div class="ea">' +
    '<button class="btn sm primary" data-a="open">打开</button>' +
    '<button class="btn sm" data-a="folder">所在文件夹</button>' +
    '<button class="btn sm ghost" data-a="close">关闭</button></div>';
  document.body.appendChild(box);
  box.addEventListener('click', async e => {
    const a = e.target.dataset ? e.target.dataset.a : '';
    if (a === 'close') { box.remove(); return; }
    const r = await call('open_path', path, a === 'folder');
    if (!r.ok) fail(r, '打开失败');
    if (a !== 'folder') box.remove();
  });
}

function emptyState(title, desc, btnText, onClick) {
  const d = document.createElement('div');
  d.className = 'empty';
  d.innerHTML = '<div class="big">' + esc(title) + '</div>' +
    '<div class="muted" style="margin-bottom:14px">' + esc(desc) + '</div>';
  if (btnText) {
    const b = document.createElement('button');
    b.className = 'btn primary';
    b.textContent = btnText;
    b.onclick = onClick;
    d.appendChild(b);
  }
  return d;
}

/* ---------------------------------------------------------------- 可搜索下拉
   给一个输入框挂上「下拉候选 + 输入即模糊过滤」：
     - 聚焦：按当前内容筛，空则列常用项
     - 输入：多词 contain、英文代码支持子序列（cra → CREA）
     - ↑↓ 选择、Enter 确认、Esc 关闭、点空白处关闭
     - 选中后填进输入框，并回调 onPick(row) 供联动别的字段
   下拉挂在 body 上、fixed 定位，避免被表格的 overflow 裁掉。 */
const _comboPops = [];

function _normTxt(s) {
  return String(s == null ? '' : s).toLowerCase()
    .replace(/[\uFF01-\uFF5E]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0))  // 全角转半角
    .replace(/\s+/g, ' ').trim();
}

/* 返回 {score, pos, cont} 或 null。score 越大越靠前，pos 为首个命中位置（用于高亮），
   cont 表示连续命中——子序列命中（cra → CREA）位置不连续，不做高亮。 */
function _fuzzy(q, text) {
  if (!q) return { score: 0, pos: -1, cont: false };
  const t = _normTxt(text);
  if (!t) return null;
  const at = t.indexOf(q);
  if (at === 0) return { score: 100, pos: 0, cont: true };
  if (at > 0) return { score: 80 - Math.min(at, 20), pos: at, cont: true };
  // 多关键词：空格分隔，全部出现即可
  const parts = q.split(' ').filter(Boolean);
  if (parts.length > 1 && parts.every(p => t.indexOf(p) >= 0)) {
    return { score: 60, pos: t.indexOf(parts[0]), cont: true };
  }
  // 子序列：rab → RG-AB，适合英文/数字代码
  let i = 0, first = -1, gaps = 0;
  for (let j = 0; j < t.length && i < q.length; j++) {
    if (t[j] === q[i]) {
      if (i === 0) first = j;
      i++;
    } else if (i > 0) gaps++;
  }
  if (i === q.length) return { score: Math.max(12, 50 - gaps), pos: first, cont: false };
  return null;
}

function _markHit(text, pos, len) {
  const s = String(text == null ? '' : text);
  if (pos < 0 || len <= 0 || pos >= s.length) return esc(s);
  return esc(s.slice(0, pos)) + '<span class="hit">' + esc(s.slice(pos, pos + len)) +
    '</span>' + esc(s.slice(pos + len));
}

function closeCombos(except) {
  _comboPops.forEach(p => { if (p !== except) p.hide(); });
}

function attachCombo(input, opts) {
  if (!input || input.dataset.combo) return null;
  input.dataset.combo = '1';
  opts = opts || {};

  const pop = document.createElement('div');
  pop.className = 'combo-pop';
  document.body.appendChild(pop);

  const state = { rows: [], shown: [], active: -1, open: false };
  const getRows = typeof opts.rows === 'function' ? opts.rows : () => (opts.rows || []);
  const valOf = opts.value || (r => r);
  const titleOf = opts.title || (r => r);
  const subOf = opts.sub || (() => '');
  // 默认沿用子序列匹配（适合代码检索）；项目匹配页传入 containsOnly 的匹配函数，
  // 严格按「名称包含关键词」筛选，避免把不相干项目混进候选。
  const matchOf = opts.match || _fuzzy;

  function hide() {
    if (!state.open) return;
    state.open = false;
    pop.classList.remove('on');
    state.active = -1;
  }

  function place() {
    const r = input.getBoundingClientRect();
    const w = Math.max(r.width, opts.minWidth || 240);
    pop.style.minWidth = w + 'px';
    pop.style.width = Math.max(w, opts.width || 0) + 'px';
    let left = r.left;
    if (left + w > window.innerWidth - 8) left = Math.max(8, window.innerWidth - w - 8);
    pop.style.left = left + 'px';
    // 下方空间不够就翻到输入框上方
    const below = window.innerHeight - r.bottom - 8;
    const h = Math.min(opts.maxHeight || 260, pop.scrollHeight || 260);
    if (below < Math.min(h, 140) && r.top > below) {
      pop.style.top = '';
      pop.style.bottom = (window.innerHeight - r.top + 4) + 'px';
      pop.style.maxHeight = Math.min(h, r.top - 12) + 'px';
    } else {
      pop.style.bottom = '';
      pop.style.top = (r.bottom + 4) + 'px';
      pop.style.maxHeight = Math.min(h, below) + 'px';
    }
  }

  function paint() {
    if (!state.shown.length) {
      pop.innerHTML = '<div class="combo-empty">' + esc(opts.empty || '没有匹配项，可直接输入') + '</div>';
      return;
    }
    pop.innerHTML = state.shown.map((it, i) => {
      const title = titleOf(it.row);
      const hl = _markHit(title, it.pos, Math.max(1, it.len));
      const sub = subOf(it.row);
      // 输入的是代码时，右侧副标题里的代码也要跟着高亮，否则看不出为什么命中
      const subHtml = sub ? (it.subPos >= 0 ? _markHit(sub, it.subPos, it.len) : esc(sub)) : '';
      return '<div class="combo-item' + (i === state.active ? ' active' : '') + '" data-i="' + i + '">' +
        '<span class="ci-t">' + hl + '</span>' +
        (subHtml ? '<span class="ci-s">' + subHtml + '</span>' : '') + '</div>';
    }).join('');
    const act = pop.querySelector('.combo-item.active');
    if (act) act.scrollIntoView({ block: 'nearest' });
  }

  function filter(query) {
    // query 为 null/undefined 时按输入框当前文字筛选；focusAll 传空串可在聚焦时展示全量候选。
    const q = _normTxt(query == null ? input.value : query);
    const max = opts.max || 80;
    const scored = [];
    state.rows.forEach((row, idx) => {
      const title = String(titleOf(row) || '');
      const value = String(valOf(row) || '');
      const sub = String(subOf(row) || '');
      // 名称和代码都可能被搜到，取分数高的那个
      const a = matchOf(q, value);
      const b = matchOf(q, title);
      const c = matchOf(q, sub);
      const best =       [a, b, c].filter(Boolean).sort((x, y) => y.score - x.score)[0];
      if (!q || best) {
        scored.push({
          row, idx,
          score: best ? best.score : 0,
          // 高亮只按「名称」这一列的命中位置算，命中代码时名称里没有可标的地方
          pos: b && b.cont ? b.pos : -1,
          subPos: c && c.cont ? c.pos : -1,
          len: q.length,
        });
      }
    });
    scored.sort((x, y) => (y.score - x.score) || (x.idx - y.idx));
    state.shown = scored.slice(0, max);
    state.active = state.shown.length ? 0 : -1;
  }

  function show(query) {
    closeCombos(pop);
    state.rows = [].concat(getRows() || []);
    filter(query);
    state.open = true;
    pop.classList.add('on');
    paint();
    place();
  }

  function pick(i) {
    const it = state.shown[i];
    if (!it) return;
    input.value = valOf(it.row);
    hide();
    if (typeof opts.onPick === 'function') opts.onPick(it.row, it);
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }

  pop.addEventListener('mousedown', e => {
    const item = e.target.closest ? e.target.closest('.combo-item') : null;
    if (!item) return;
    e.preventDefault();          // 防止输入框先失焦把下拉关掉
    pick(Number(item.dataset.i));
  });

  const focusQuery = opts.focusAll ? '' : undefined;
  input.addEventListener('focus', () => { if (!opts.disabled) show(focusQuery); });
  input.addEventListener('click', () => { if (!state.open) show(focusQuery); });
  input.addEventListener('input', () => {
    show();
    // 输满一个已有的代码，顺手把联动字段带出来
    const q = _normTxt(input.value);
    if (q && opts.autofill !== false) {
      const hit = state.rows.find(r => _normTxt(valOf(r)) === q);
      if (hit && typeof opts.onPick === 'function') opts.onPick(hit, null);
    }
  });
  input.addEventListener('blur', () => setTimeout(hide, 130));
  input.addEventListener('keydown', e => {
    if (!state.open) {
      if (e.key === 'ArrowDown' && !opts.disabled) { show(focusQuery); e.preventDefault(); }
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const n = state.shown.length;
      if (!n) return;
      state.active = (state.active + (e.key === 'ArrowDown' ? 1 : -1) + n) % n;
      paint();
    } else if (e.key === 'Enter') {
      if (state.active >= 0) { e.preventDefault(); pick(state.active); }
      else hide();
    } else if (e.key === 'Escape' || e.key === 'Tab') {
      hide();
    }
  });

  const api = { hide, show, place, pop, input, isOpen: () => state.open };
  _comboPops.push(api);
  return api;
}

document.addEventListener('mousedown', e => {
  const t = e.target;
  if (t.closest && t.closest('.combo-pop')) return;
  // 点自己的输入框不关自己的下拉（否则每点一次都要重开、闪一下）
  const owner = _comboPops.find(p => p.input === t);
  closeCombos(owner ? owner.pop : undefined);
}, true);

/* 滚动时：焦点还在这个输入框上（多半是浏览器为了把它带进视口而自己滚的），
   就让下拉跟着重定位；焦点已经走了，才关掉。直接关会把「点输入框自动滚动到
   可视区」误判成用户翻页面。 */
window.addEventListener('scroll', () => {
  _comboPops.forEach(p => {
    if (!p.isOpen()) return;
    if (document.activeElement === p.input) p.place();
    else p.hide();
  });
}, true);
window.addEventListener('resize', () => closeCombos());

