
let chart = null;
let currentData = null;
let sim = null;
let filterMode = 'standard';
let pendingStart = '';   // 跨页面带过来的起点买点日期

// ---------------- 跨页面状态（URL参数优先，localStorage兜底）
function readState() {
  const u = new URLSearchParams(location.search);
  let s = {};
  try { s = JSON.parse(localStorage.getItem('saState') || '{}'); } catch (e) {}
  return {
    symbol: u.get('symbol') || s.symbol || '',
    filter: u.get('filter') || s.filter || 'standard',
    amount: u.get('amount') || s.amount || '10000',
    stop: u.get('stop') !== null ? u.get('stop') : (s.stop !== undefined ? s.stop : '8'),
    addMode: u.get('addMode') || s.addMode || 'all',
    start: u.get('start') !== null ? u.get('start') : (s.start || '')
  };
}

function saveState() {
  const st = {
    symbol: document.getElementById('code').value.trim(),
    filter: filterMode,
    amount: document.getElementById('buyAmount').value,
    stop: document.getElementById('stopPct').value,
    addMode: getAddMode(),
    start: (sim && sim.startDate) ? sim.startDate : ''
  };
  localStorage.setItem('saState', JSON.stringify(st));
  const link = document.querySelector('.statsLink');
  if (link) link.href = '/stats.html?' + new URLSearchParams(st).toString();
}

function r2(v) { return Math.round(v * 100) / 100; }

// 买点质量分档（基于趋势背景）：
// A 超级建议：金叉在60日线上方 + MA20>=MA60多头排列 + RSI<65 未超买
// B 比较建议：站在60日线上方 或 RSI<50 低位启动
// C 一般建议：60日线下方反弹金叉 或 超买追高
function buyGrade(d, s) {
  const i = s.index;
  const close = d.kline[i][1];
  const ma20 = d.ma20[i], ma60 = d.ma60[i], rsi = d.rsi[i];
  if (ma20 === null || ma60 === null || rsi === null) {
    return { g: 'C', label: '一般建议', color: '#9aa4b2' };
  }
  if (close > ma60 && ma20 >= ma60 && rsi < 65) {
    return { g: 'A', label: '超级建议', color: '#f5d06e' };
  }
  if (close > ma60 || rsi < 50) {
    return { g: 'B', label: '比较建议', color: '#f5a623' };
  }
  return { g: 'C', label: '一般建议', color: '#9aa4b2' };
}

// 每笔买卖金额：由用户在输入框控制，默认10000
function getAmount() {
  const v = parseFloat(document.getElementById('buyAmount').value);
  return (isNaN(v) || v < 100) ? 10000 : v;
}

// 止损比例：0 表示关闭
function getStopPct() {
  const v = parseFloat(document.getElementById('stopPct').value);
  return (isNaN(v) || v <= 0) ? 0 : Math.min(v, 50) / 100;
}

// 加仓模式：all=每个B点一律加仓(默认) low=仅成交价低于含费持仓均价时加仓 hold=持仓中忽略B点
function getAddMode() {
  const v = document.getElementById('addMode').value;
  return (v === 'low' || v === 'hold') ? v : 'all';
}

function quickPick(code) {
  document.getElementById('code').value = code;
  load();
}

function setFilter(mode) {
  filterMode = mode;
  ['off', 'loose', 'standard'].forEach(m => {
    const el = document.getElementById('seg' + m[0].toUpperCase() + m.slice(1));
    if (el) el.classList.toggle('active', m === mode);
  });
  // 切换过滤档位时保留用户已选的模拟起点：render按该日期恢复（信号日→信号起点，
  // 原信号被过滤掉→同日自定义起点），不会被新档位的首个信号顶掉
  if (sim && sim.startDate) pendingStart = sim.startDate;
  saveState();
  const code = document.getElementById('code').value.trim();
  if (/^\d{6}$/.test(code)) load();
}

function load() {
  const code = document.getElementById('code').value.trim();
  const status = document.getElementById('status');
  if (!/^\d{6}$/.test(code)) { status.textContent = '请输入6位数字股票代码'; return; }
  saveState();
  const btn = document.getElementById('btn');
  btn.disabled = true; status.textContent = '加载中...';
  fetch('/api/stock/' + code + '?filter=' + filterMode)
    .then(r => r.json().then(j => ({ ok: r.ok, j })))
    .then(({ ok, j }) => {
      btn.disabled = false;
      if (!ok) { status.textContent = j.error || '查询失败'; return; }
      status.textContent = '';
      render(j, code);
    })
    .catch(e => { btn.disabled = false; status.textContent = '请求异常: ' + e; });
}

// ---------------- 最近查询历史（localStorage持久化，应用重启不丢）
function getHistory() {
  try { return JSON.parse(localStorage.getItem('saHistory') || '[]'); } catch (e) { return []; }
}

function pushHistory(code, name) {
  if (!/^\d{6}$/.test(code)) return;
  let h = getHistory().filter(x => x.code !== code);
  h.unshift({ code: code, name: name || '' });
  h = h.slice(0, 10);
  localStorage.setItem('saHistory', JSON.stringify(h));
}

function showHistory() {
  const box = document.getElementById('historyBox');
  const h = getHistory();
  if (!h.length) return;
  box.innerHTML = '<div class="hTitle">最近查询</div>' + h.map(x =>
    '<div class="hItem" onmousedown="pickHistory(\'' + x.code + '\')">' +
    '<span class="hCode">' + x.code + '</span><span class="hName">' + (x.name || '') + '</span></div>').join('');
  box.style.display = 'block';
}

function hideHistory() {
  document.getElementById('historyBox').style.display = 'none';
}

function pickHistory(code) {
  hideHistory();
  document.getElementById('code').value = code;
  document.getElementById('code').blur();
  load();
}

// ---------------- 买点扫描：手动触发 + 状态轮询 + 定时静默刷新
let scanPollTimer = null;

function setScanText(text) {
  const sel = document.getElementById('scanSel');
  sel.innerHTML = '<option value="">' + text + '</option>';
}

// ---------------- 扫描下拉：单框两级（一级=选档位，二级=该档位股票列表）
const SCAN_ORDER = [['standard', '标准'], ['loose', '宽松'], ['off', '关闭']];
let scanResultsCache = null;   // 最近一次扫描的三档结果
let scanModeSel = null;        // null=档位选择级；'standard'/'loose'/'off'=个股级

// ---------------- 板块筛选（元数据只读缓存：后台常驻任务每2小时刷新，接口不触发外联）
let metaCache = {};            // symbol -> {market, industry, totalCapYi, amountYi, pe, pb, ...}
let metaIndustryRestore = '';  // 初始化时恢复的行业筛选（下拉重建前暂存）
let metaPollTimer = null;

function metaFilterState() {
  return {
    market: document.getElementById('fltMarket').value,
    industry: document.getElementById('fltIndustry').value,
    cap: document.getElementById('fltCap').value,
    amount: document.getElementById('fltAmount').value
  };
}

function metaFilterActive() {
  const f = metaFilterState();
  return !!(f.market || f.industry || f.cap || f.amount);
}

/** 单标的是否通过板块筛选（任一条件激活时，无元数据的ETF/指数一律不通过） */
function matchMetaFilter(symbol) {
  if (!metaFilterActive()) return true;
  const m = metaCache[symbol];
  if (!m) return false;
  const f = metaFilterState();
  if (f.market && m.market !== f.market) return false;
  if (f.industry && m.industry !== f.industry) return false;
  if (f.cap && m.totalCapYi < Number(f.cap)) return false;
  if (f.amount && m.amountYi < Number(f.amount)) return false;
  return true;
}

function applyMetaFilter() {
  try { localStorage.setItem('metaFilters', JSON.stringify(metaFilterState())); } catch (e) {}
  renderScanDropdown(false);
  if (screenerOpen) renderScreener();
}

// ---------------- 筛选结果表：从本地元数据快照过滤，列出全部符合的股票
let screenerOpen = false;
let screenerSortKey = 'totalCapYi';
let screenerSortDesc = true;
let screenerRows = [];

function toggleScreener() {
  screenerOpen = !screenerOpen;
  document.getElementById('screenerPanel').style.display = screenerOpen ? 'block' : 'none';
  if (screenerOpen) renderScreener();
}

/** 最新买点：join扫描结果（三档任一命中，取最近日期） */
function latestHitFor(symbol) {
  const r = scanResultsCache || {};
  let best = null;
  for (const mode of SCAN_ORDER) {
    const hits = (r[mode[0]] && r[mode[0]].hits) ? r[mode[0]].hits : [];
    for (const h of hits) {
      if (h.symbol === symbol && (!best || h.date > best.date)) {
        best = { date: h.date, mode: mode[1] };
      }
    }
  }
  return best;
}

function renderScreener() {
  if (!screenerOpen) return;
  const signalOnly = document.getElementById('screenerSignalOnly').checked;
  const rows = [];
  for (const m of Object.values(metaCache)) {
    if (!matchMetaFilter(m.symbol)) continue;
    const hit = latestHitFor(m.symbol);
    if (signalOnly && !hit) continue;
    rows.push({ m: m, hit: hit });
  }
  const key = screenerSortKey;
  rows.sort((a, b) => {
    const va = a.m[key] || 0, vb = b.m[key] || 0;
    return (screenerSortDesc ? vb - va : va - vb);
  });
  screenerRows = rows;
  document.getElementById('screenerInfo').textContent =
    rows.length + ' 只（共 ' + Object.keys(metaCache).length + ' 只快照）· 点代码查看分析';
  const body = document.getElementById('screenerBody');
  let html = '';
  for (const r of rows) {
    const m = r.m;
    const fmt = v => (v == null ? '-' : Number(v).toFixed(2));
    const hit = r.hit ? (r.hit.date + ' ' + r.hit.mode + '档买点') : '-';
    html += '<tr style="cursor:pointer" onclick="quickPick(\'' + m.symbol + '\')">' +
      '<td class="hCode">' + m.symbol + '</td>' +
      '<td>' + (m.name || '') + '</td>' +
      '<td>' + (m.market || '') + '</td>' +
      '<td>' + (m.industry || '') + '</td>' +
      '<td>' + fmt(m.totalCapYi) + '</td>' +
      '<td>' + fmt(m.floatCapYi) + '</td>' +
      '<td>' + fmt(m.pe) + '</td>' +
      '<td>' + fmt(m.pb) + '</td>' +
      '<td>' + fmt(m.turnover) + '</td>' +
      '<td>' + fmt(m.amountYi) + '</td>' +
      '<td style="color:' + (r.hit ? '#f5d06e' : '#6a6f78') + '">' + hit + '</td>' +
      '</tr>';
  }
  body.innerHTML = html || '<tr><td colspan="11" style="text-align:center;color:#6a6f78">无符合条件的股票</td></tr>';
}

function sortScreener(key) {
  if (screenerSortKey === key) {
    screenerSortDesc = !screenerSortDesc;
  } else {
    screenerSortKey = key;
    screenerSortDesc = true;
  }
  renderScreener();
}

function exportScreenerCsv() {
  if (!screenerRows.length) return;
  const cols = ['symbol', 'name', 'market', 'industry', 'totalCapYi', 'floatCapYi',
    'pe', 'pb', 'turnover', 'amountYi'];
  const lines = [cols.join(',')];
  for (const r of screenerRows) {
    lines.push(cols.map(c => {
      const v = r.m[c];
      return (typeof v === 'number' ? v.toFixed(2) : ('"' + String(v == null ? '' : v).replace(/"/g, '""') + '"'));
    }).join(','));
  }
  const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'screener-' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}

function loadMeta() {
  fetch('/api/meta')
    .then(r => r.json())
    .then(j => {
      if (!j || !j.stocks) return;
      metaCache = {};
      for (const s of j.stocks) metaCache[s.symbol] = s;
      // 行业下拉重建（保留当前选择/初始化恢复值）
      const sel = document.getElementById('fltIndustry');
      const cur = sel.value || metaIndustryRestore;
      metaIndustryRestore = '';
      const inds = j.industries || {};
      let html = '<option value="">全部行业</option>';
      for (const name of Object.keys(inds)) {
        html += '<option value="' + name + '">' + name + ' (' + inds[name] + ')</option>';
      }
      sel.innerHTML = html;
      if (cur && inds[cur]) sel.value = cur;
      document.getElementById('metaInfo').textContent =
        j.count + '只 · ' + Object.keys(inds).length + '行业' +
        (j.date ? ' · 快照' + j.date : '') + (j.refreshing ? ' · 刷新中…' : '');
      renderScanDropdown(false);
      updateCurMeta();
      if (screenerOpen) renderScreener();
    })
    .catch(() => {});
}

function refreshMeta() {
  document.getElementById('metaInfo').textContent = '元数据刷新中…';
  fetch('/api/meta/refresh', { method: 'POST' })
    .then(r => r.json())
    .then(j => {
      if (!j || !j.started) { loadMeta(); return; } // 已在刷新中
      if (metaPollTimer) return;
      metaPollTimer = setInterval(() => {
        fetch('/api/meta')
          .then(r => r.json())
          .then(j2 => {
            if (j2 && !j2.refreshing) {
              clearInterval(metaPollTimer);
              metaPollTimer = null;
              loadMeta();
            }
          })
          .catch(() => {});
      }, 10000);
    })
    .catch(() => { document.getElementById('metaInfo').textContent = '刷新失败'; });
}

/** 当前股票的板块/市值信息（搜索框旁展示） */
function updateCurMeta() {
  const el = document.getElementById('curMeta');
  if (!el) return;
  const sym = (currentData && currentData.symbol) || document.getElementById('code').value.trim();
  const m = metaCache[sym];
  if (m) {
    const cap = m.totalCapYi >= 100 ? Math.round(m.totalCapYi) : Math.round(m.totalCapYi * 10) / 10;
    el.textContent = m.market + ' · ' + m.industry + ' · 市值' + cap + '亿';
  } else {
    el.textContent = '';
  }
}

function applyScanResult(results, running) {
  scanResultsCache = results || {};
  const btn = document.getElementById('scanBtn');
  btn.disabled = false;
  renderScanDropdown(running);
  if (screenerOpen) renderScreener(); // 买点结果更新后刷新"最新买点"列
}

/** 按当前层级渲染下拉选项（同一框内两级切换） */
function renderScanDropdown(running) {
  const sel = document.getElementById('scanSel');
  const r = scanResultsCache || {};
  let html = '';
  if (!scanModeSel) {
    // 一级：三个档位
    html += '<option value="">买点扫描' + (running ? ' · 更新中…' : '…') + '</option>';
    for (const [key, label] of SCAN_ORDER) {
      const hits = (r[key] && r[key].hits) ? r[key].hits.length : 0;
      html += '<option value="mode:' + key + '">' + label + '档 (' + hits + ' 只)</option>';
    }
  } else {
    // 二级：所选档位的股票列表（先过板块筛选，再展示）
    const label = (SCAN_ORDER.find(x => x[0] === scanModeSel) || ['', ''])[1];
    const allHits = (r[scanModeSel] && r[scanModeSel].hits) ? r[scanModeSel].hits : [];
    const hits = allHits.filter(h => matchMetaFilter(h.symbol));
    const filteredOut = allHits.length - hits.length;
    html += '<option value="mode:back">← ' + label + '档 (' + hits.length + ' 只' +
        (filteredOut > 0 ? '，已筛掉' + filteredOut + '只' : '') + ') · 返回档位选择</option>';
    for (const h of hits) {
      const m = metaCache[h.symbol];
      html += '<option value="' + h.symbol + '">' + h.symbol + ' ' +
        (h.name || '') + (m ? ' · ' + m.industry : '') + ' · ' + h.date +
        (h.barsSince > 0 ? ' (' + h.barsSince + '日前)' : '') + ' 买点</option>';
    }
  }
  sel.innerHTML = html;
}

function onScanSelChange() {
  const sel = document.getElementById('scanSel');
  const v = sel.value;
  if (!v) return;
  if (v.startsWith('mode:')) {
    const m = v.substring(5);
    scanModeSel = (m === 'back') ? null : m;
    renderScanDropdown(false);
    sel.selectedIndex = 0;
    return;
  }
  // 选中股票：切到该档位过滤（保证B点在图上可见）再分析
  document.getElementById('code').value = v;
  sel.selectedIndex = 0;
  if (scanModeSel && scanModeSel !== filterMode) setFilter(scanModeSel);
  else load();
}

function loadScanHits(autoTriggerIfEmpty) {
  fetch('/api/scan')
    .then(r => r.json())
    .then(j => {
      if (j && j.running) {
        setScanText('扫描中…');
        startScanPolling();
        return;
      }
      if (j && j.results && Object.keys(j.results).length) {
        applyScanResult(j.results, j.running);
      } else if (autoTriggerIfEmpty) {
        refreshScan(); // 重启后首次访问：立即补一轮扫描
      } else {
        setScanText('暂无结果');
      }
    })
    .catch(() => {});
}

function refreshScan() {
  const btn = document.getElementById('scanBtn');
  btn.disabled = true;
  setScanText('扫描中…');
  fetch('/api/scan/refresh', { method: 'POST' })
    .then(r => r.json())
    .then(j => {
      if (!j.started) { // 已在扫描中
        startScanPolling();
        return;
      }
      startScanPolling();
    })
    .catch(() => { btn.disabled = false; setScanText('触发失败'); });
}

function startScanPolling() {
  if (scanPollTimer) return;
  scanPollTimer = setInterval(() => {
    fetch('/api/scan')
      .then(r => r.json())
      .then(j => {
        if (j && !j.running) {
          clearInterval(scanPollTimer);
          scanPollTimer = null;
          applyScanResult(j.results, false);
        }
      })
      .catch(() => {});
  }, 2000);
  // 兜底：超长扫描（如5000标的）也在60分钟后停止轮询
  setTimeout(() => {
    if (scanPollTimer) { clearInterval(scanPollTimer); scanPollTimer = null; loadScanHits(false); }
  }, 3600000);
}

function render(d, code) {
  currentData = d;
  sim = null;
  pushHistory(d.symbol, d.name);
  document.getElementById('curName').textContent = d.name ? d.name : '';
  updateCurMeta();
  document.title = d.symbol + (d.name ? ' ' + d.name : '') + ' - Stock Advisor';
  document.getElementById('simPanel').style.display = 'none';
  document.getElementById('panel').style.display = 'block';
  document.getElementById('sigSection').style.display = 'block';

  const a = d.advice;
  document.getElementById('vClose').textContent = a.close;
  document.getElementById('vDate').textContent = '数据截至 ' + a.date +
      (d.name ? ' · ' + d.name : '');
  document.getElementById('vRsi').textContent = a.rsi;
  document.getElementById('vRsiState').textContent = '状态: ' + a.rsiState;

  const last = a.lastSignal;
  const vSig = document.getElementById('vSignal');
  if (last) {
    vSig.textContent = (last.type === 'BUY' ? '买入 ' : '卖出 ') + last.date;
    vSig.className = 'value ' + (last.type === 'BUY' ? 'buy' : 'sell');
    document.getElementById('vSignalSub').textContent = '触发价 ' + last.price + ' | ' + last.reason;
  } else {
    vSig.textContent = '无信号';
    vSig.className = 'value';
    document.getElementById('vSignalSub').textContent = '近段未触发买卖规则';
  }
  document.getElementById('vAdvice').textContent = a.suggestion;

  document.getElementById('sigBody').innerHTML = d.signals.slice().reverse().map(s => {
    const grade = s.type === 'BUY' ? buyGrade(d, s) : null;
    return '<tr><td>' + s.date + '</td>' +
    '<td class="' + (s.type === 'BUY' ? 'buy' : 'sell') + '">' + (s.type === 'BUY' ? '买入' : '卖出') + '</td>' +
    '<td>' + (grade ? '<span style="color:' + grade.color + '; font-weight:600">' + grade.label + '</span>' : '-') + '</td>' +
    '<td>' + s.price + '</td><td>' + s.reason + '</td>' +
    '<td>' + (s.type === 'BUY'
      ? '<button class="simBtn" onclick="startSim(' + s.index + ')">从此买入</button>'
      : '-') + '</td></tr>';
  }).join('');

  renderChart(d, code);

  // 自动模拟起点：跨页面带过来的买点优先（信号日或自定义日均可），否则首个信号
  let startIdx = d.signals.length ? d.signals[0].index : -1;
  let customStart = false;
  if (pendingStart) {
    const found = d.signals.find(s => s.date === pendingStart);
    if (found) {
      startIdx = found.index;
    } else {
      const di = d.dates.indexOf(pendingStart);
      if (di >= 0) { startIdx = di; customStart = true; }
    }
    pendingStart = '';
  }
  if (startIdx >= 0) customStart ? startCustomSim(startIdx) : startSim(startIdx);
}

// ------------------------------------------------------------- 交易模拟
function startSim(signalIndex) {
  const d = currentData;
  if (!d) return;
  const startSignal = d.signals.find(s => s.index === signalIndex);
  if (!startSignal) return;
  sim = simulate(startSignal);
  saveState();
  renderSimPanel();
  renderChart(d, d.symbol);
}

// 参数变化后重跑当前模拟：自定义起点与信号起点都支持
function rerunSim() {
  if (!sim) return;
  if (sim.custom) startCustomSim(sim.startIndex);
  else startSim(sim.startIndex);
}

// 自定义起点：点击K线任意一天，从该日次日开盘买入开始模拟（此后照常跟随信号）
function startCustomSim(idx) {
  const d = currentData;
  if (!d || idx == null || idx < 0 || idx >= d.dates.length) return;
  sim = simulate({ index: idx, date: d.dates[idx], custom: true });
  saveState();
  renderSimPanel();
  renderChart(d, d.symbol);
}

function clearSim() {
  sim = null;
  saveState();
  document.getElementById('simPanel').style.display = 'none';
  if (currentData) renderChart(currentData, currentData.symbol);
}

function simulate(fromSignal) {
  const d = currentData;
  const AMOUNT = getAmount();
  const STOP = getStopPct();
  const ADD = getAddMode();
  const symbol = d.symbol;
  const isEtf = /^[15]/.test(symbol);          // 5/1开头为场内基金，卖出免印花税
  const limitRate = /^(300|688)/.test(symbol) ? 0.20 : 0.10;  // 创业板/科创板20%，其余10%
  const COMM_RATE = 0.00025;   // 佣金 万2.5
  const COMM_MIN = 5;          // 单笔最低佣金
  const STAMP_RATE = 0.0005;   // 印花税 卖出0.05%（ETF免）
  const SLIP = 0.001;          // 滑点 开盘价±0.1%

  const signalByIndex = {};
  d.signals.forEach(s => { signalByIndex[s.index] = s; });

  let shares = 0;        // 当前持仓份额
  let baseShares = 0;    // 首笔买入份额：此后每笔买/卖均按此份额（等份额交易，金额随价格浮动）
  let cost = 0;          // 当前持仓累计成本（含佣金）
  let maxCost = 0;       // 本周期持仓成本历史峰值（最大资金占用）
  let totalIn = 0;       // 累计买入本金
  let totalOut = 0;      // 累计卖出回款（扣费后）
  let realized = 0;      // 已实现盈亏
  let totalFee = 0;      // 累计费用（佣金+印花税）
  let limitSkipped = 0;  // 涨跌停跳过次数
  let addSkipped = 0;    // 加仓模式跳过的B点次数
  let buyCount = 0, sellCount = 0, stopCount = 0, winCount = 0;
  const trades = [];
  const pairs = [];      // 买卖连线（最近买入成交到卖出成交）
  let openIdx = null, openPrice = 0;

  // 卖出执行：按次日开盘(含滑点)全卖，返回是否成交
  const sellAll = (sigDayIdx) => {
    const ni = sigDayIdx + 1;
    if (ni >= d.kline.length) return false;
    const open = d.kline[ni][0];
    const prevClose = d.kline[sigDayIdx][1];
    if (open / prevClose - 1 <= -(limitRate - 1e-4)) { limitSkipped++; return false; }
    const execPrice = open * (1 - SLIP);
    const gross = shares * execPrice;
    const fee = Math.max(gross * COMM_RATE, COMM_MIN);
    const stamp = isEtf ? 0 : gross * STAMP_RATE;
    const proceeds = gross - fee - stamp;
    const profit = proceeds - cost;
    return { ni, execPrice, fee, stamp, proceeds, profit };
  };

  // 自定义起点：起点次日开盘先买入一笔（与信号成交同口径），起点当日信号不重复处理
  if (fromSignal.custom) {
    const ni = fromSignal.index + 1;
    if (ni < d.kline.length) {
      const open = d.kline[ni][0];
      const prevClose = d.kline[fromSignal.index][1];
      if (open / prevClose - 1 < limitRate - 1e-4) {
        const execPrice = open * (1 + SLIP);
        const fee = Math.max(AMOUNT * COMM_RATE, COMM_MIN);
        const sh = AMOUNT / execPrice;
        baseShares = sh; // 首笔份额：此后每笔买/卖均按此份额
        shares += sh;
        cost += AMOUNT + fee;
        totalIn += AMOUNT;
        totalFee += fee;
        buyCount++;
        trades.push({ type: 'BUY', index: ni, sigIndex: fromSignal.index,
                      date: d.dates[ni], price: r2(execPrice),
                      amount: r2(AMOUNT), shares: r2(sh), fee: r2(fee),
                      curCost: r2(cost),
                      totalProfit: r2(realized + shares * execPrice - cost) });
        maxCost = Math.max(maxCost, cost);
        openIdx = ni;
        openPrice = execPrice;
      } else { limitSkipped++; }
    }
  }

  // 逐日循环：先查止损（当日收盘价），再处理当日信号（次日开盘成交）
  for (let i = fromSignal.custom ? fromSignal.index + 1 : fromSignal.index; i < d.kline.length; i++) {
    const sig = signalByIndex[i];

    // 1. 止损检查：收盘价跌破含费持仓均价的 (1-STOP) 即触发，次日开盘全仓认赔
    if (STOP > 0 && shares > 1e-9) {
      const close = d.kline[i][1];
      if (close <= (cost / shares) * (1 - STOP)) {
        const r = sellAll(i);
        if (r) {
          totalOut += r.proceeds;
          realized += r.profit;
          totalFee += r.fee + r.stamp;
          sellCount++; stopCount++;
          trades.push({ type: 'STOP', index: r.ni, sigIndex: i,
                        date: d.dates[r.ni], price: r2(r.execPrice),
                        amount: r2(r.proceeds), profit: r2(r.profit),
                        fee: r2(r.fee), stamp: r2(r.stamp),
                        curCost: 0,
                        totalProfit: r2(realized) });
          if (openIdx !== null) {
            pairs.push({ fromIdx: openIdx, fromPrice: openPrice,
                         toIdx: r.ni, toPrice: r.execPrice, profit: r2(r.profit) });
            openIdx = null;
          }
          shares = 0;
          cost = 0;
        }
      }
    }

    // 2. 当日信号，次日开盘撮合（含滑点、涨跌停、费用）
    if (sig && sig.type === 'BUY') {
      const ni = i + 1;
      if (ni >= d.kline.length) continue;
      const open = d.kline[ni][0];
      const prevClose = d.kline[i][1];
      if (open / prevClose - 1 >= limitRate - 1e-4) { limitSkipped++; continue; }
      const execPrice = open * (1 + SLIP);
      // 持仓中是否允许加仓（仅约束加仓；空仓时B点照常建仓）
      if (shares > 1e-9) {
        if (ADD === 'hold') { addSkipped++; continue; }
        if (ADD === 'low' && execPrice >= cost / shares) { addSkipped++; continue; }
      }
      // 等份额交易：首笔按设定金额算份额，此后每笔买入同一份额（金额随价格浮动）
      if (baseShares <= 0) baseShares = AMOUNT / execPrice;
      const sh = baseShares;
      const buyCost = sh * execPrice;
      const fee = Math.max(buyCost * COMM_RATE, COMM_MIN);
      shares += sh;
      cost += buyCost + fee;
      totalIn += buyCost;
      totalFee += fee;
      buyCount++;
      trades.push({ type: 'BUY', index: ni, sigIndex: i,
                    date: d.dates[ni], price: r2(execPrice),
                    amount: r2(buyCost), shares: r2(sh), fee: r2(fee),
                    curCost: r2(cost),
                    totalProfit: r2(realized + shares * execPrice - cost) });
      maxCost = Math.max(maxCost, cost);
      openIdx = ni;
      openPrice = execPrice;
    } else if (sig && sig.type === 'SELL' && shares > 1e-9) {
      const ni = i + 1;
      if (ni >= d.kline.length) continue;
      const open = d.kline[ni][0];
      const prevClose = d.kline[i][1];
      if (open / prevClose - 1 <= -(limitRate - 1e-4)) { limitSkipped++; continue; }
      const execPrice = open * (1 - SLIP);
      // 等份额交易：每笔卖出首笔份额；持仓不足一份额时清仓卖出剩余
      const soldShares = Math.min(shares, baseShares > 0 ? baseShares : shares);
      const gross = soldShares * execPrice;
      const fee = Math.max(gross * COMM_RATE, COMM_MIN);
      const stamp = isEtf ? 0 : gross * STAMP_RATE;
      const proceeds = gross - fee - stamp;
      const soldCost = cost * (soldShares / shares);
      const profit = proceeds - soldCost;
      shares -= soldShares;
      cost -= soldCost;
      totalOut += proceeds;
      realized += profit;
      totalFee += fee + stamp;
      sellCount++;
      if (profit > 0) winCount++;
      trades.push({ type: 'SELL', index: ni, sigIndex: i,
                    date: d.dates[ni], price: r2(execPrice),
                    amount: r2(proceeds), profit: r2(profit),
                    fee: r2(fee), stamp: r2(stamp),
                    pct: (soldCost > 1e-9 ? (profit / soldCost * 100).toFixed(2) : '0.00'),
                    curCost: r2(cost),
                    totalProfit: r2(realized + shares * execPrice - cost) });
      if (openIdx !== null) {
        pairs.push({ fromIdx: openIdx, fromPrice: openPrice,
                     toIdx: ni, toPrice: execPrice, profit: r2(profit) });
        openIdx = null;
      }
    }
    // 无持仓的卖点跳过；卖出按首笔份额（不足一份额时清仓剩余）
  }

  // 未平仓部分按最新收盘价估值（扣除卖出费用）
  const lastClose = d.advice.close;
  const marketValue = shares > 1e-9 ? shares * lastClose : 0;
  const floating = marketValue - cost;
  const profit = realized + floating;

  return {
    startDate: fromSignal.date, startIndex: fromSignal.index,
    custom: !!fromSignal.custom,
    trades, pairs,
    maxCost: r2(maxCost),
    totalIn: r2(totalIn), totalOut: r2(totalOut),
    realized: r2(realized), floating: r2(floating),
    totalFee: r2(totalFee), limitSkipped, stopCount,
    marketValue: r2(marketValue), shares: r2(shares), cost: r2(cost),
    profit: r2(profit), addSkipped, addMode: ADD,
    pct: maxCost > 0 ? (profit / maxCost * 100).toFixed(2) : '0.00',
    buyCount, sellCount, winCount
  };
}

function renderSimPanel() {
  document.getElementById('simPanel').style.display = 'block';
  const s = sim;
  document.getElementById('sStart').textContent = s.startDate + (s.custom ? '（自定义起点）' : '');
  document.getElementById('sStartSub').textContent = s.buyCount === 0
      ? '信号次日尚未出现，暂无可成交交易'
      : '买入 ' + s.buyCount + ' 次，卖出 ' + s.sellCount + ' 次' +
        (s.stopCount > 0 ? '（含止损 ' + s.stopCount + ' 次）' : '') + '，胜率 ' +
        (s.sellCount > 0 ? Math.round(s.winCount / s.sellCount * 100) : 0) + '% · 次日开盘撮合' +
        (s.limitSkipped > 0 ? ' · 涨跌停跳过 ' + s.limitSkipped + ' 次' : '') +
        (s.addMode !== 'all' ? ' · ' + (s.addMode === 'low' ? '仅低价加仓' : '持仓不加仓') +
          (s.addSkipped > 0 ? '（跳过B点 ' + s.addSkipped + ' 次）' : '') : '');
  document.getElementById('sIn').textContent = s.maxCost.toLocaleString() + ' 元';
  document.getElementById('sInSub').textContent = '持仓成本峰值 · 已回款 ' + s.totalOut.toLocaleString() + ' 元';
  const sp = document.getElementById('sProfit');
  sp.textContent = (s.profit >= 0 ? '+' : '') + s.profit.toLocaleString() + ' 元';
  sp.className = 'value ' + (s.profit >= 0 ? 'buy' : 'sell');
  document.getElementById('sProfitSub').innerHTML =
      '已卖出收益 ' + (s.realized >= 0 ? '+' : '') + s.realized.toLocaleString() +
      '<br>剩余市值 ' + s.marketValue.toLocaleString() + ' · ' +
      (s.floating >= 0 ? '浮盈 +' : '浮亏 ') + Math.abs(s.floating).toLocaleString() +
      '<br>含费用 ' + s.totalFee.toLocaleString() + '（佣金+印花税）';
  const spc = document.getElementById('sPct');
  spc.textContent = (s.profit >= 0 ? '+' : '') + s.pct + '%';
  spc.className = 'value ' + (s.profit >= 0 ? 'buy' : 'sell');
  document.getElementById('sPctSub').textContent = s.shares > 0
      ? '持仓 ' + s.shares + ' 份，现值 ' + s.marketValue.toLocaleString() + ' 元'
      : '当前空仓';

  // 交易明细：与汇总卡同风格，直接排在四张总卡后面
  const cards = document.getElementById('simCards');
  cards.querySelectorAll('.trade-card').forEach(el => el.remove());
  const fmtC = v => '<span class="' + (v >= 0 ? 'buy' : 'sell') + '">' +
      (v >= 0 ? '+' : '') + v.toLocaleString() + '</span>';
  s.trades.forEach(t => {
    const cls = t.type === 'BUY' ? 'buy' : (t.type === 'STOP' ? 'stop' : 'sell');
    const name = t.type === 'BUY' ? '买入' : (t.type === 'STOP' ? '止损' : '卖出');
    const div = document.createElement('div');
    div.className = 'card trade-card';
    div.style.minWidth = '175px';
    if (t.type === 'STOP') div.style.borderColor = '#f5a623';
    div.innerHTML =
      '<div class="label"><span class="' + cls + '">' + name + '</span> ' + t.date + '</div>' +
      '<div class="value" style="font-size:15px">' + t.amount.toLocaleString() + ' 元</div>' +
      '<div class="sub">价 ' + t.price + '（次日开盘，含滑点）· 佣金 ' + t.fee +
        (t.type === 'SELL' && t.stamp > 0 ? ' + 印花税 ' + t.stamp : '') +
        (t.type === 'SELL' ? ' · 本笔 ' + fmtC(t.profit) : '') +
        '<br>当前投入 ' + t.curCost.toLocaleString() + ' · 总收益 ' + fmtC(t.totalProfit) + '</div>';
    cards.appendChild(div);
  });

  // 末尾追加“至今”卡：按最新收盘价估值，与顶部总卡口径一致
  const nowDiv = document.createElement('div');
  nowDiv.className = 'card trade-card';
  nowDiv.style.minWidth = '175px';
  nowDiv.style.border = '1px dashed #6a6f78';
  nowDiv.innerHTML =
    '<div class="label">至今 ' + currentData.advice.date + '</div>' +
    '<div class="value" style="font-size:15px">' + s.marketValue.toLocaleString() + ' 元</div>' +
    '<div class="sub">持仓现值 · 最新收盘 ' + currentData.advice.close +
      '<br>当前投入 ' + s.cost.toLocaleString() + ' · 总收益 ' + fmtC(s.profit) + '</div>';
  cards.appendChild(nowDiv);
}

// ------------------------------------------------------------- 时间轴快捷导航
function renderZoomNav(d) {
  const nav = document.getElementById('zoomNav');
  const years = [];
  d.dates.forEach(dt => {
    const y = dt.slice(0, 4);
    if (years[years.length - 1] !== y) years.push(y);
  });
  let html = '';
  years.forEach(y => { html += '<button class="zn" onclick="zoomYear(\'' + y + '\')">' + y + '</button>'; });
  if (d.dates.length > 250) {
    html += '<span class="zn-sep">|</span>' +
            '<button class="zn" onclick="zoomBars(250)">近1年</button>' +
            '<button class="zn" onclick="zoomBars(120)">近6月</button>';
  }
  html += '<span class="zn-sep">|</span><button class="zn" onclick="zoomBars(0)">全部</button>';
  nav.innerHTML = html;
  nav.style.display = 'flex';
}

function zoomYear(y) {
  const dates = currentData.dates;
  const n = dates.length;
  let s = -1, e = -1;
  for (let i = 0; i < n; i++) {
    if (dates[i].slice(0, 4) === y) { if (s < 0) s = i; e = i; }
  }
  if (e < 0) return;
  s = Math.max(0, s - 5);          // 前后各留几根做边距
  e = Math.min(n - 1, e + 5);
  chart.dispatchAction({ type: 'dataZoom', start: s / n * 100, end: (e + 1) / n * 100 });
}

function zoomBars(bars) {
  const n = currentData.dates.length;
  if (bars <= 0 || bars >= n) {
    chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
    return;
  }
  chart.dispatchAction({ type: 'dataZoom', start: (n - bars) / n * 100, end: 100 });
}

// ------------------------------------------------------------- 图表
// 滚轮缩放开关：默认禁用，点击图表选中后激活（蓝色描边提示），点击图表外取消
let zoomArmed = false;
function setZoomArmed(armed) {
  if (armed === zoomArmed) return;
  zoomArmed = armed;
  const node = document.getElementById('chart');
  if (node) node.style.outline = armed ? '1px solid #4a90d9' : 'none';
  if (chart) chart.setOption({ dataZoom: [{ type: 'inside', disabled: !armed }] });
}

function renderChart(d, code) {
  if (!chart) {
    chart = echarts.init(document.getElementById('chart'));
    window.addEventListener('resize', () => chart.resize());
    // 点击图表外（页面其他区域）自动取消滚轮缩放
    document.addEventListener('click', e => {
      const node = document.getElementById('chart');
      if (node && !node.contains(e.target)) setZoomArmed(false);
    });
    // 点击图上 B 旗标=从信号起点模拟；点击主图区域任意位置(该日整条竖列)=从该日自定义起点模拟
    let markClicked = false;
    chart.on('click', params => {
      if (params.componentType === 'markPoint' && params.value === 'B' && currentData) {
        markClicked = true;
        setZoomArmed(true);
        startSim(params.data.coord[0]);
      }
    });
    // zr 层点击：把像素 x 坐标换算为数据下标，主图整条竖列任意位置均可选中
    chart.getZr().on('click', e => {
      setZoomArmed(true); // 点击图表=选中，激活滚轮缩放
      if (!currentData) return;
      if (markClicked) { markClicked = false; return; } // 刚点过 B 旗标，避免重复触发
      if (!chart.containPixel({ gridIndex: 0 }, [e.offsetX, e.offsetY])) return;
      const idx = Math.round(chart.convertFromPixel({ gridIndex: 0 }, [e.offsetX, e.offsetY])[0]);
      if (idx >= 0 && idx < currentData.dates.length) startCustomSim(idx);
    });
  }

  // B点标在最低价下方，S点标在最高价上方
  // 模拟区间内的卖点旗标直接显示该笔盈亏数字（红正绿负）
  const sellProfit = {};
  if (sim) {
    sim.trades.filter(t => t.type !== 'BUY').forEach(t => { sellProfit[t.sigIndex] = t.profit; });
  }
  // B旗标按质量档位着色：A金色 B橙色 C红色
  const buyMarks = d.signals.filter(s => s.type === 'BUY')
    .map(s => ({ coord: [s.index, d.kline[s.index][2]], value: 'B',
                 itemStyle: { color: buyGrade(d, s).color } }));
  const sellMarks = d.signals.filter(s => s.type === 'SELL')
    .map(s => {
      const p = sellProfit[s.index];
      if (p !== undefined) {
        return { coord: [s.index, d.kline[s.index][3]], symbolOffset: [0, -16],
                 value: (p >= 0 ? '+' : '') + Math.round(p),
                 symbolSize: 46,
                 label: { fontSize: 10, fontWeight: 'bold' },
                 itemStyle: { color: p >= 0 ? '#ef232a' : '#14b143' } };
      }
      return { coord: [s.index, d.kline[s.index][3]], value: 'S', symbolOffset: [0, -16],
               itemStyle: { color: '#14b143' } };
    });

  // 模拟区高亮 + 买卖连线
  const markArea = sim ? {
    silent: true,
    itemStyle: { color: 'rgba(245,208,110,0.10)' },
    data: [[{ xAxis: d.dates[sim.startIndex] }, { xAxis: d.dates[d.dates.length - 1] }]]
  } : undefined;

  const markLine = sim && sim.pairs.length ? {
    silent: true,
    animation: false,
    lineStyle: { color: '#f5d06e', type: 'dashed', width: 1 },
    data: sim.pairs.map(p => [
      { coord: [p.fromIdx, p.fromPrice], symbol: 'circle', symbolSize: 5 },
      { coord: [p.toIdx, p.toPrice], symbol: 'none' }
    ])
  } : undefined;

  const line = (name, data, color) => ({
    name: name, type: 'line', data: data, xAxisIndex: 0, yAxisIndex: 0,
    showSymbol: false, lineStyle: { width: 1, color: color }, itemStyle: { color: color }
  });

  chart.setOption({
    backgroundColor: '#141518',
    legend: { top: 8, textStyle: { color: '#8a8f98' } },
    tooltip: { trigger: 'axis', axisPointer: { type: 'cross' },
               backgroundColor: '#1e2024', borderColor: '#33363c',
               textStyle: { color: '#d0d3d8' } },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 70, right: 30, top: 40, height: 300 },
      { left: 70, right: 30, top: 375, height: 90 },
      { left: 70, right: 30, top: 495, height: 90 }
    ],
    xAxis: [
      { type: 'category', data: d.dates, gridIndex: 0, boundaryGap: true,
        axisLabel: { show: false }, axisLine: { lineStyle: { color: '#33363c' } } },
      { type: 'category', data: d.dates, gridIndex: 1,
        axisLabel: { color: '#8a8f98' }, axisLine: { lineStyle: { color: '#33363c' } } },
      { type: 'category', data: d.dates, gridIndex: 2, boundaryGap: true,
        axisLabel: { show: false }, axisLine: { lineStyle: { color: '#33363c' } } }
    ],
    yAxis: [
      { scale: true, gridIndex: 0, axisLabel: { color: '#8a8f98' },
        splitLine: { lineStyle: { color: '#232529' } } },
      { gridIndex: 1, min: 0, max: 100, axisLabel: { color: '#8a8f98' },
        splitLine: { lineStyle: { color: '#232529' } } },
      { gridIndex: 2, scale: true, axisLabel: { color: '#8a8f98' },
        splitLine: { lineStyle: { color: '#232529' } } }
    ],
    dataZoom: [
      // 滚轮缩放默认禁用：点击图表后激活（见setZoomArmed），点击图表外自动取消
      { type: 'inside', xAxisIndex: [0, 1, 2], start: 75, end: 100, disabled: !zoomArmed },
      { type: 'slider', xAxisIndex: [0, 1, 2], bottom: 5, height: 26,
        borderColor: '#33363c', textStyle: { color: '#8a8f98' } }
    ],
    series: [
      {
        name: code + (d.name ? ' ' + d.name : ''), type: 'candlestick', data: d.kline, xAxisIndex: 0, yAxisIndex: 0,
        itemStyle: { color: '#ef232a', color0: '#14b143',
                     borderColor: '#ef232a', borderColor0: '#14b143' },
        markPoint: {
          symbol: 'pin', symbolSize: 38, symbolOffset: [0, 16],
          animation: false,
          itemStyle: { color: '#ef232a' },
          label: { color: '#fff', fontSize: 12, fontWeight: 'bold' },
          data: [...buyMarks,
                 ...sellMarks.map(m => ({ ...m,
                    itemStyle: { color: '#14b143' } }))]
        },
        markArea: markArea,
        markLine: markLine
      },
      line('MA5', d.ma5, '#f5d06e'),
      line('MA10', d.ma10, '#5db3ff'),
      line('MA20', d.ma20, '#e17ce8'),
      line('MA60', d.ma60, '#9aa4b2'),
      {
        name: 'RSI(14)', type: 'line', data: d.rsi, xAxisIndex: 1, yAxisIndex: 1,
        showSymbol: false, lineStyle: { width: 1, color: '#f5a623' },
        itemStyle: { color: '#f5a623' },
        markLine: {
          silent: true, symbol: 'none',
          lineStyle: { type: 'dashed', color: '#555a63' },
          label: { color: '#8a8f98', formatter: '{c}' },
          data: [{ yAxis: 70, label: { formatter: '70 超买' } },
                 { yAxis: 30, label: { formatter: '30 超卖' } }]
        }
      },
      {
        name: 'MACD', type: 'bar', xAxisIndex: 2, yAxisIndex: 2,
        data: d.hist.map(v => v === null ? null
          : { value: v, itemStyle: { color: v >= 0 ? '#ef232a' : '#14b143' } })
      },
      {
        name: 'DIF', type: 'line', data: d.dif, xAxisIndex: 2, yAxisIndex: 2,
        showSymbol: false, lineStyle: { width: 1, color: '#f5d06e' },
        itemStyle: { color: '#f5d06e' }
      },
      {
        name: 'DEA', type: 'line', data: d.dea, xAxisIndex: 2, yAxisIndex: 2,
        showSymbol: false, lineStyle: { width: 1, color: '#5db3ff' },
        itemStyle: { color: '#5db3ff' }
      }
    ]
  }, true);
  renderZoomNav(d);
}

// ---------------- 初始化：恢复跨页面状态（URL参数优先，localStorage兜底）
(function initFromState() {
  const st = readState();
  if (['off', 'loose', 'standard'].includes(st.filter)) filterMode = st.filter;
  ['off', 'loose', 'standard'].forEach(m => {
    const el = document.getElementById('seg' + m[0].toUpperCase() + m.slice(1));
    if (el) el.classList.toggle('active', m === filterMode);
  });
  document.getElementById('code').value = st.symbol || '';
  document.getElementById('buyAmount').value = st.amount || '10000';
  document.getElementById('stopPct').value = st.stop;
  document.getElementById('addMode').value = st.addMode || 'all';
  pendingStart = st.start || '';
  saveState();
  if (/^\d{6}$/.test(st.symbol)) load();
  loadScanHits(false); // 只读已有结果，不自动触发扫描（更新走定时任务，手动走扫描按钮）
  setInterval(() => loadScanHits(false), 300000); // 静默刷新（不自动触发扫描）
  // 板块筛选：恢复上次选择 + 拉取元数据快照（只读缓存，更新由后台常驻任务负责）
  try {
    const mf = JSON.parse(localStorage.getItem('metaFilters') || '{}');
    if (mf.market) document.getElementById('fltMarket').value = mf.market;
    if (mf.cap) document.getElementById('fltCap').value = mf.cap;
    if (mf.amount) document.getElementById('fltAmount').value = mf.amount;
    if (mf.industry) metaIndustryRestore = mf.industry;
  } catch (e) {}
  loadMeta();
  setInterval(() => loadMeta(), 1800000); // 元数据半小时静默拉一次（读缓存，无压力）
})();
