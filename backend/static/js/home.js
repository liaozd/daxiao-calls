// 首页脚本（unify-django-app task 5.6）。
// 移植自 index.astro + IndexChart.astro + ExtraCharts.astro：
// 时间线（筛选/分组/加载更多）、分享图 canvas、详情弹窗、ECharts 三张图。
// 数据一律来自模板内嵌的 JSON 载荷；ECharts 由 window.echarts 提供按需包。

const UP = '#f5222d';
const DOWN = '#16a34a';
const NEUTRAL = '#8b98a5';
const GOLD = '#d4a017';
const LINE = '#f2c14e';
const AXIS = '#8b98a5';
const GRID_LINE = '#1f2833';

function esc(value) {
  const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, (char) => entities[char]);
}

function readPayload(id) {
  const el = document.getElementById(id);
  return el ? JSON.parse(el.textContent) : null;
}

const chartData = readPayload('chart-data') || { bars: [], markers: [] };
// points 与 Astro 同形：合并进 chart-data 载荷（{bars, markers, points}）
const points = chartData.points || [];
const sentiment = readPayload('sentiment-data') || [];
const cadence = readPayload('cadence-data') || [];
const scatter = readPayload('scatter-data') || [];
const calls = readPayload('calls-slim') || [];
const statusLabels = readPayload('status-labels') || {};

// ---- 徽标：卡片经 innerHTML 渲染，必须是真实类名（pill* 在 app.css 里） ----
function dirPill(dir) {
  return dir === '看多' ? 'pill pill-up' : dir === '看空' ? 'pill pill-down' : 'pill pill-muted';
}

function statusPill(status) {
  return status === 'confirmed' ? 'pill pill-accent' : 'pill pill-muted';
}

const list = document.getElementById('timeline-list');
const moreBtn = document.getElementById('timeline-more');
const emptyEl = document.getElementById('timeline-empty');
const resultCount = document.getElementById('result-count');
const searchInput = document.getElementById('filter-search');
const yearSelect = document.getElementById('filter-year');
const directionSelect = document.getElementById('filter-direction');
const statusSelect = document.getElementById('filter-status');
const typeSelect = document.getElementById('filter-type');
const PAGE = 20;
const state = { search: '', year: '全部', direction: '全部', status: '全部', type: '全部', shown: PAGE };

function cardHTML(call) {
  const bvUrl = `https://www.bilibili.com/video/${encodeURIComponent(call.bv)}`;
  const details = [
    call.sub && call.sub !== '未知' ? `标的：${esc(call.sub)}` : '',
    call.hor && call.hor !== '未声明' ? `周期：${esc(call.hor)}` : '',
    call.cert && call.cert !== '未知' ? `确定性：${esc(call.cert)}` : '',
    call.lvl != null ? `宣称点位：${esc(call.lvl)} 点` : '',
    call.corr ? `纠正：“${esc(call.corr)}”` : '',
    call.hs === 'heuristic' && call.hd !== '中性' ? `启发式态度：${esc(call.hd)}` : '',
  ].filter(Boolean);
  return `
    <article class="rounded-xl border border-border bg-bg/50 p-4 transition hover:border-accent/30">
      <div class="flex flex-wrap items-center gap-2 text-[11px]">
        <span class="${statusPill(call.status)}">${esc(statusLabels[call.status] ?? '')}</span>
        <span class="pill pill-muted">${esc(call.t)}</span>
        <span class="${dirPill(call.dir)}">${esc(call.dir)}</span>
        <span class="ml-auto tabular-nums text-muted">${esc(call.d)}</span>
      </div>
      <blockquote class="mt-3 line-clamp-4 font-serif-quote text-[15px] leading-7 text-text/95">“${esc(call.q)}”</blockquote>
      ${call.cond ? `<p class="mt-3 rounded-lg border border-accent/15 bg-accent/5 p-2 text-xs leading-5 text-accent/90">触发条件：${esc(call.cond)}</p>` : ''}
      ${details.length ? `<div class="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">${details.map((item) => `<span>${item}</span>`).join('')}</div>` : ''}
      <div class="mt-3 flex flex-wrap items-center gap-3 border-t border-border/70 pt-3 text-[11px]">
        <span class="text-muted/70">${esc(call.bv)}${call.dur ? ` · ${esc(call.dur)}` : ''}</span>
        <button type="button" class="share-btn rounded-lg border border-border px-2 py-1 text-[11px] text-muted transition hover:border-accent/40 hover:text-accent" data-id="${esc(call.i)}">分享图</button>
        <a class="ml-auto text-accent hover:underline" href="${bvUrl}" target="_blank" rel="noopener noreferrer">原视频 ↗</a>
        ${call.pub ? `<a class="text-accent hover:underline" href="/cards/${encodeURIComponent(call.i)}/">观点卡 →</a>` : ''}
      </div>
    </article>`;
}

function groupHTML(rows) {
  const groups = new Map();
  for (const call of rows) {
    const group = groups.get(call.bv) ?? [];
    group.push(call);
    groups.set(call.bv, group);
  }
  return [...groups.values()].map((group) => {
    const first = group[0];
    const bvUrl = `https://www.bilibili.com/video/${encodeURIComponent(first.bv)}`;
    return `
      <section class="overflow-hidden rounded-2xl border border-border bg-surface">
        <header class="flex flex-wrap items-start gap-3 border-b border-border bg-surface-2/40 p-4">
          <div class="min-w-0 flex-1">
            <a href="${bvUrl}" target="_blank" rel="noopener noreferrer" class="line-clamp-2 text-sm font-semibold leading-6 text-text hover:text-accent">${esc(first.title)}</a>
            <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
              <span>${esc(first.d)}</span>
              ${first.dur ? `<span>时长 ${esc(first.dur)}</span>` : ''}
              <span>${group.length} 条提取结果</span>
              <span class="font-mono">${esc(first.bv)}</span>
            </div>
          </div>
          <a href="${bvUrl}" target="_blank" rel="noopener noreferrer" class="rounded-lg border border-border px-3 py-1.5 text-xs text-muted hover:border-accent/40 hover:text-accent">查看视频 ↗</a>
        </header>
        <div class="grid gap-3 p-3 lg:grid-cols-2">${group.map(cardHTML).join('')}</div>
      </section>`;
  }).join('');
}

function render() {
  if (!list) return;
  const query = state.search.trim().toLowerCase();
  // slim 按日期升序传入，这里倒序成「最新在前」
  const rows = calls.filter((call) =>
    (!query || `${call.title} ${call.q} ${call.bv}`.toLowerCase().includes(query)) &&
    (state.year === '全部' || call.d.startsWith(state.year)) &&
    (state.direction === '全部' || call.dir === state.direction) &&
    (state.status === '全部' || call.status === state.status) &&
    (state.type === '全部' || call.t === state.type),
  ).reverse();
  const pageRows = rows.slice(0, state.shown);
  list.innerHTML = groupHTML(pageRows);
  if (resultCount) resultCount.textContent = `显示 ${pageRows.length.toLocaleString()} / ${rows.length.toLocaleString()} 条`;
  emptyEl?.classList.toggle('hidden', rows.length > 0);
  moreBtn?.classList.toggle('hidden', rows.length <= state.shown);
}

if (list) {
  function resetFilters() {
    state.search = '';
    state.year = '全部';
    state.direction = '全部';
    state.status = '全部';
    state.type = '全部';
    state.shown = PAGE;
    if (searchInput) searchInput.value = '';
    if (yearSelect) yearSelect.value = '全部';
    if (directionSelect) directionSelect.value = '全部';
    if (statusSelect) statusSelect.value = '全部';
    if (typeSelect) typeSelect.value = '全部';
    render();
  }

  searchInput?.addEventListener('input', () => { state.search = searchInput.value; state.shown = PAGE; render(); });
  yearSelect?.addEventListener('change', () => { state.year = yearSelect.value; state.shown = PAGE; render(); });
  directionSelect?.addEventListener('change', () => { state.direction = directionSelect.value; state.shown = PAGE; render(); });
  statusSelect?.addEventListener('change', () => { state.status = statusSelect.value; state.shown = PAGE; render(); });
  typeSelect?.addEventListener('change', () => { state.type = typeSelect.value; state.shown = PAGE; render(); });
  document.getElementById('filter-reset')?.addEventListener('click', resetFilters);
  moreBtn?.addEventListener('click', () => { state.shown += PAGE; render(); });

  // ---- 分享图：客户端 canvas 生成，零外部请求 ----
  function loadImg(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = reject;
      img.src = src;
    });
  }

  function wrapText(ctx, text, x, y, maxWidth, lineHeight, maxLines) {
    let line = '';
    let lines = 0;
    for (const char of text) {
      const next = line + char;
      if (ctx.measureText(next).width > maxWidth && line) {
        lines += 1;
        if (lines === maxLines) {
          ctx.fillText(`${line}…`, x, y);
          return y + lineHeight;
        }
        ctx.fillText(line, x, y);
        y += lineHeight;
        line = char;
      } else {
        line = next;
      }
    }
    if (line) {
      ctx.fillText(line, x, y);
      y += lineHeight;
    }
    return y;
  }

  async function makeShareImage(call) {
    const W = 750;
    const H = 1000;
    const canvas = document.createElement('canvas');
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext('2d');
    ctx.imageSmoothingEnabled = false;
    ctx.fillStyle = '#0b0f14';
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = 'rgba(212,160,23,0.35)';
    ctx.lineWidth = 2;
    ctx.strokeRect(24, 24, W - 48, H - 48);
    try {
      const avatar = await loadImg('/static/avatar/web/pix-128.png');
      ctx.drawImage(avatar, 48, 48, 128, 128);
    } catch {
      // 头像缺失时仅文字版式
    }
    ctx.fillStyle = '#d4a017';
    ctx.font = '600 30px "PingFang SC", sans-serif';
    ctx.fillText('大霄市场预测追踪', 200, 100);
    ctx.fillStyle = '#8b98a5';
    ctx.font = '20px "PingFang SC", sans-serif';
    ctx.fillText(`${call.d} · ${call.title}`, 200, 134);
    ctx.fillStyle = '#e6edf3';
    ctx.font = '28px "Songti SC", serif';
    const quoteBottom = wrapText(ctx, `“${call.q}”`, 48, 230, W - 96, 42, 10);
    const chipY = Math.max(quoteBottom + 30, 700);
    ctx.font = '24px "PingFang SC", sans-serif';
    ctx.fillStyle = call.hd === '看多' ? '#f5222d' : call.hd === '看空' ? '#16a34a' : '#8b98a5';
    const dirText = `态度 ${call.hd}${call.hs === 'heuristic' ? '（启发式）' : '（已确认）'}`;
    ctx.fillText(dirText, 48, chipY);
    if (call.lvl != null) {
      const width = ctx.measureText(dirText).width;
      ctx.fillStyle = '#d4a017';
      ctx.fillText(`宣称点位 ${call.lvl}`, 48 + width + 32, chipY);
    }
    ctx.fillStyle = '#8b98a5';
    ctx.font = '18px "PingFang SC", sans-serif';
    wrapText(
      ctx,
      'AI 抽取可能有误，请以视频为准。本站仅为公开言论的信息整理，不构成投资建议。',
      48,
      H - 128,
      W - 96,
      28,
      3,
    );
    ctx.fillStyle = '#5b6773';
    ctx.font = '16px "PingFang SC", sans-serif';
    ctx.fillText(`${call.bv} · daxiao-calls`, 48, H - 60);
    const link = document.createElement('a');
    link.download = `daxiao-call-${call.d}-${call.bv}.png`;
    link.href = canvas.toDataURL('image/png');
    link.click();
  }

  list.addEventListener('click', (event) => {
    const btn = event.target.closest('.share-btn');
    if (!btn) return;
    const call = calls.find((c) => c.i === btn.getAttribute('data-id'));
    if (call) void makeShareImage(call);
  });

  render();
}

// ---- 详情弹窗：图表标注点点击后打开 ----
const dlg = document.getElementById('call-dialog');
const markers = chartData.markers ?? [];
function pctHTML(value) {
  if (value == null) return '<span class="text-muted">尚未到期</span>';
  const cls = value >= 0 ? 'text-up' : 'text-down';
  return `<span class="${cls}">${value > 0 ? '+' : ''}${value}%</span>`;
}
document.addEventListener('call-open', (event) => {
  if (!dlg) return;
  const marker = event.detail;
  document.getElementById('cd-date').textContent = marker.date;
  document.getElementById('cd-title').textContent = marker.videoTitle;
  document.getElementById('cd-bv').textContent = marker.bv;
  const dirEl = document.getElementById('cd-dir');
  dirEl.textContent = marker.direction;
  dirEl.className = `ml-auto ${dirPill(marker.direction)}`;
  document.getElementById('cd-quote').textContent = `“${marker.quote}”`;
  document.getElementById('cd-close').textContent = marker.closeAtCall?.toFixed(2) ?? '—';
  document.getElementById('cd-d30').innerHTML = pctHTML(marker.d30);
  document.getElementById('cd-d90').innerHTML = pctHTML(marker.d90);
  const resultEl = document.getElementById('cd-direction-result');
  if (marker.directionCorrect30 == null) {
    resultEl.textContent = '30 日方向判断：不可判定';
    resultEl.className = 'mt-3 text-center text-xs text-muted';
  } else {
    resultEl.textContent = `30 日方向判断：${marker.directionCorrect30 ? '正确' : '错误'}`;
    resultEl.className = `mt-3 text-center text-xs ${marker.directionCorrect30 ? 'text-up' : 'text-down'}`;
  }
  document.getElementById('cd-link').href = `https://www.bilibili.com/video/${encodeURIComponent(marker.bv)}`;
  dlg.showModal();
});
document.getElementById('cd-close-btn')?.addEventListener('click', () => dlg.close());

// ---- ECharts（按需包：window.echarts） ----
const echarts = window.echarts ?? null;
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

if (echarts) {
  const dirColor = (d) => (d === '看多' ? UP : d === '看空' ? DOWN : NEUTRAL);
  const DRAW_MS = 1800;
  const ENTER = reduceMotion
    ? {}
    : {
        animationDelay: () => DRAW_MS,
        animationDuration: 400,
      };

  const heroEl = document.getElementById('hero-chart');
  if (heroEl) {
    const hero = echarts.init(heroEl);
    hero.setOption({
      backgroundColor: 'transparent',
      animation: !reduceMotion,
      animationDuration: DRAW_MS,
      animationEasing: 'cubicOut',
      animationDurationUpdate: 0,
      grid: { left: 56, right: 16, top: 16, bottom: 48 },
      tooltip: {
        trigger: 'item',
        backgroundColor: '#11161d',
        borderColor: GRID_LINE,
        textStyle: { color: '#e6edf3' },
        formatter: (p) => {
          if (p.seriesName === 'LLM 点位宣称') {
            const pt = points[p.dataIndex];
            if (!pt) return '';
            const touchLabel = (v) => (v == null ? '尚未到期' : v ? '已触及' : '未触及');
            return `<div style="max-width:320px;font-size:12px;line-height:1.7">
              <div style="color:${GOLD};font-weight:600">${esc(pt.date)} · 宣称点位 ${esc(pt.level)}</div>
              <div style="margin-top:4px">“${esc(pt.quote)}”</div>
              ${pt.corrected && pt.corrected !== pt.quote ? `<div style="margin-top:2px;color:${AXIS}">纠正：“${esc(pt.corrected)}”</div>` : ''}
              <div style="margin-top:6px;color:${AXIS}">态度 ${esc(pt.hd)}${pt.hs === 'heuristic' ? '（启发式）' : '（已确认）'} · 复核 ${pt.claimStatus === 'confirmed' ? '已确认' : '待复核'} · 30 交易日 ${touchLabel(pt.touched30)} · 90 交易日 ${touchLabel(pt.touched90)} · 365 交易日 ${touchLabel(pt.touched365)}</div>
              ${pt.touchDate ? `<div style="color:${AXIS}">首次触及 ${esc(pt.touchDate)}（第 ${esc(pt.touchTradingDays)} 个交易日）</div>` : ''}
              <div style="margin-top:4px;color:${AXIS}">${esc(pt.videoTitle)}</div>
            </div>`;
          }
          if (p.seriesName === '市场预测') {
            const m = markers[p.dataIndex];
            if (!m) return '';
            return `<div style="max-width:320px;font-size:12px;line-height:1.7">
              <div style="color:${dirColor(m.direction)};font-weight:600">${esc(m.date)} · ${esc(m.direction)}</div>
              <div style="margin-top:4px">“${esc(m.quote)}”</div>
              <div style="margin-top:4px;color:${AXIS}">${esc(m.videoTitle)}</div>
            </div>`;
          }
          const value = p.value;
          return value ? `${esc(value[0])} · ${esc(value[1])}` : '';
        },
      },
      xAxis: {
        type: 'time',
        axisLine: { lineStyle: { color: GRID_LINE } },
        axisLabel: { color: AXIS },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: AXIS },
        splitLine: { lineStyle: { color: '#161d26' } },
      },
      dataZoom: [
        { type: 'inside' },
        {
          type: 'slider',
          height: 16,
          bottom: 8,
          backgroundColor: '#11161d',
          borderColor: GRID_LINE,
          fillerColor: 'rgba(242,193,78,0.14)',
          dataBackground: {
            lineStyle: { color: '#39434f', width: 1 },
            areaStyle: { color: 'rgba(57,67,79,0.35)' },
          },
          selectedDataBackground: {
            lineStyle: { color: LINE, width: 1 },
            areaStyle: { color: 'rgba(242,193,78,0.22)' },
          },
          handleStyle: { color: GOLD, borderColor: GOLD },
          moveHandleStyle: { color: 'rgba(212,160,23,0.5)' },
          emphasis: {
            moveHandleStyle: { color: GOLD },
            handleStyle: { color: LINE, borderColor: LINE },
          },
          textStyle: { color: AXIS, fontSize: 10 },
        },
      ],
      series: [
        {
          type: 'line',
          data: chartData.bars.map((b) => [b.date, b.close]),
          symbol: 'none',
          smooth: 0.2,
          lineStyle: { color: LINE, width: 1.5 },
          itemStyle: { color: LINE },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: 'rgba(242,193,78,0.28)' },
              { offset: 1, color: 'rgba(242,193,78,0)' },
            ]),
          },
        },
        {
          type: 'scatter',
          name: '市场预测',
          data: markers.map((m) => ({ value: [m.date, m.close], id: m.id })),
          symbolSize: 7,
          itemStyle: { color: (p) => dirColor(markers[p.dataIndex].direction) },
          z: 5,
          ...ENTER,
        },
        {
          type: 'scatter',
          name: 'LLM 点位宣称',
          data: points.map((p) => ({ value: [p.date, p.level], id: p.id })),
          symbol: 'diamond',
          symbolSize: 6,
          itemStyle: { color: 'rgba(242,193,78,0.6)', borderColor: '#0b0f14', borderWidth: 0.5 },
          z: 4,
          ...ENTER,
        },
      ],
    });

    hero.on('click', (p) => {
      if (p.seriesName !== '市场预测') return;
      const m = markers[p.dataIndex];
      if (!m) return;
      document.dispatchEvent(new CustomEvent('call-open', { detail: m }));
    });

    window.addEventListener('resize', () => hero.resize());
  }

  // ---- ExtraCharts：情绪条 / 节奏 / 散点 ----
  const tooltipBase = {
    backgroundColor: '#11161d',
    borderColor: GRID_LINE,
    textStyle: { color: '#e6edf3', fontSize: 12 },
  };
  const axisStyle = {
    axisLine: { lineStyle: { color: GRID_LINE } },
    axisLabel: { color: '#8b98a5', fontSize: 10 },
  };
  const barRadius = [3, 3, 0, 0];
  const valueAxis = {
    splitLine: { lineStyle: { color: '#161d26' } },
    axisLabel: { color: '#8b98a5', fontSize: 10 },
  };
  const countAxis = { ...valueAxis, minInterval: 1 };
  const charts = [];

  const sentimentEl = document.getElementById('sentiment-chart');
  if (sentimentEl) {
    const sentimentChart = echarts.init(sentimentEl);
    charts.push(sentimentChart);
    sentimentChart.setOption({
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 36, right: 8, top: 26, bottom: 26 },
      legend: { top: 0, right: 0, textStyle: { color: '#8b98a5', fontSize: 10 }, itemWidth: 10, itemHeight: 10 },
      tooltip: {
        ...tooltipBase,
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (ps) => {
          const row = sentiment[ps[0].dataIndex];
          if (!row) return '';
          return `${esc(row.month)}<br/>看多 ${row.bull} · 看空 ${row.bear} · 中性 ${row.neutral}<br/>样本 ${row.total}（启发式口径）`;
        },
      },
      xAxis: { type: 'category', data: sentiment.map((r) => r.month.slice(2)), ...axisStyle },
      yAxis: { type: 'value', ...countAxis },
      series: [
        { name: '看多', type: 'bar', stack: 's', barMaxWidth: 14, itemStyle: { color: UP, borderRadius: barRadius }, data: sentiment.map((r) => r.bull) },
        { name: '看空', type: 'bar', stack: 's', barMaxWidth: 14, itemStyle: { color: DOWN, borderRadius: barRadius }, data: sentiment.map((r) => r.bear) },
        { name: '中性', type: 'bar', stack: 's', barMaxWidth: 14, itemStyle: { color: '#39434f', borderRadius: barRadius }, data: sentiment.map((r) => r.neutral) },
      ],
    });
  }

  const cadenceEl = document.getElementById('cadence-chart');
  if (cadenceEl) {
    const cadenceChart = echarts.init(cadenceEl);
    charts.push(cadenceChart);
    cadenceChart.setOption({
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 36, right: 8, top: 26, bottom: 26 },
      tooltip: {
        ...tooltipBase,
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (ps) => {
          const row = cadence[ps[0].dataIndex];
          return row ? `${esc(row.month)} · ${row.videos} 条视频` : '';
        },
      },
      xAxis: { type: 'category', data: cadence.map((r) => r.month.slice(2)), ...axisStyle },
      yAxis: { type: 'value', ...countAxis },
      series: [
        {
          name: '视频数',
          type: 'bar',
          barMaxWidth: 14,
          itemStyle: { color: 'rgba(242,193,78,0.8)', borderRadius: barRadius },
          data: cadence.map((r) => r.videos),
        },
      ],
    });
  }

  const scatterEl = document.getElementById('scatter-chart');
  if (scatterEl) {
    const groups = { 看多: [], 看空: [], 中性: [] };
    for (const point of scatter) (groups[point.direction] ??= []).push(point);
    const scatterChart = echarts.init(scatterEl);
    charts.push(scatterChart);
    scatterChart.setOption({
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 48, right: 16, top: 26, bottom: 34 },
      legend: { top: 0, right: 0, textStyle: { color: '#8b98a5', fontSize: 10 }, itemWidth: 10, itemHeight: 10 },
      tooltip: {
        ...tooltipBase,
        trigger: 'item',
        formatter: (p) => {
          const d = groups[p.seriesName]?.[p.dataIndex];
          if (!d) return '';
          return `<div style="max-width:300px;line-height:1.7">
            <div style="font-weight:600;color:${p.color}">${esc(d.date)} · ${esc(d.direction)}${d.source === 'heuristic' ? '（启发式）' : '（已确认）'}</div>
            <div style="margin-top:4px">“${esc(d.quote)}”</div>
            <div style="margin-top:4px;color:#8b98a5">预测日收盘 ${esc(d.close.toFixed(2))} · 90 日收益 ${d.ret90 > 0 ? '+' : ''}${esc(d.ret90)}%</div>
            <div style="color:#8b98a5">${esc(d.videoTitle)}</div>
          </div>`;
        },
      },
      xAxis: { type: 'value', scale: true, name: '预测日收盘', nameTextStyle: { color: '#8b98a5', fontSize: 10 }, ...axisStyle, splitLine: { lineStyle: { color: '#161d26' } } },
      yAxis: { type: 'value', scale: true, name: '90 日收益 %', nameTextStyle: { color: '#8b98a5', fontSize: 10 }, axisLabel: { color: '#8b98a5', fontSize: 10 }, splitLine: { lineStyle: { color: '#161d26' } } },
      series: [
        {
          name: '看多',
          type: 'scatter',
          symbolSize: 7,
          itemStyle: { color: UP, opacity: 0.8 },
          data: groups['看多'].map((d) => [d.close, d.ret90]),
          markLine: { symbol: 'none', label: { show: false }, lineStyle: { color: GRID_LINE }, data: [{ yAxis: 0 }] },
        },
        { name: '看空', type: 'scatter', symbolSize: 7, itemStyle: { color: DOWN, opacity: 0.8 }, data: groups['看空'].map((d) => [d.close, d.ret90]) },
        { name: '中性', type: 'scatter', symbolSize: 5, itemStyle: { color: 'rgba(139,152,165,0.5)' }, data: groups['中性'].map((d) => [d.close, d.ret90]) },
      ],
    });
  }

  window.addEventListener('resize', () => charts.forEach((chart) => chart.resize()));
}
