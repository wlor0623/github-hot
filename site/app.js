/* GitHub 7天爆款与热门监控站：数据（index/快照/日报）全部加密存放于 data/enc/，
   需输入访问密码（PBKDF2 派生密钥 + AES-GCM）解锁后解密渲染。 */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const state = {
  index: null,          // {dates, latest, tracked, repo_url, site_url}
  snaps: {},            // date -> snapshot（内存缓存）
  currentDate: null,
  tab: 'radar',   // 默认打开 7日新星（每天看最新发布的仓库）
  // 爆款榜筛选状态
  bView: 'potential',   // potential | pure7d | new30d | sleeper | accel
  bSize: 'all',         // all | lt2k | 2k_10k | 10k_30k | gt30k
  bLang: '',
  bQuery: '',
  // Trending 状态
  trendingSince: null,
  trendingLang: null,
  // 历史趋势
  chart: null,
  historyRepos: [],
};

const SOURCE_LABELS = {
  snapshot_7d: '7天快照',
  new_repo: '新建实测',
  stargazers_api: '星标实测',
  trending_weekly: '周榜实测',
};

const LANG_LABELS = {
  '': '全部', python: 'Python', typescript: 'TypeScript', rust: 'Rust', go: 'Go',
  javascript: 'JavaScript', java: 'Java', 'c++': 'C++', c: 'C', 'c#': 'C#',
  'jupyter-notebook': 'Jupyter', html: 'HTML', css: 'CSS', vue: 'Vue', swift: 'Swift', kotlin: 'Kotlin', zig: 'Zig',
};
const langLabel = slug => LANG_LABELS[slug] || (slug ? slug.charAt(0).toUpperCase() + slug.slice(1) : '全部');

/* ---------- 工具 ---------- */

function esc(s) {
  return (s ?? '').toString().replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function fmtStars(n) {
  if (n == null) return '-';
  if (n >= 1000) {
    const v = n / 1000;
    return (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + 'k';
  }
  return String(n);
}

function fmtNum(n) {
  if (n == null) return '-';
  return Number(n).toLocaleString('en-US');
}

function fmtPct(rate) {
  if (rate == null) return '-';
  const pct = Math.round(rate * 100);
  if (pct >= 1000) return `+${Math.round(rate)}x`;
  return `+${pct}%`;
}

function fmtAge(ageDaysVal, createdAt) {
  let d = ageDaysVal;
  if (d == null && createdAt) {
    const t = Date.parse(createdAt);
    if (t) d = Math.max(0, (Date.now() - t) / 86400000);
  }
  if (d == null) return '创建未知';
  if (d < 1) return '<1天前创建';
  if (d < 60) return `${Math.round(d)}天前创建`;
  return `${Math.round(d / 30)}个月前创建`;
}

function cut(s, n) {
  s = (s ?? '').trim();
  return s.length > n ? s.slice(0, n) + '…' : s;
}

/* 描述展示：优先中文翻译（description_zh），悬停 title 可看英文原文 */
function descHtml(it, n) {
  const zh = (it.description_zh || '').trim();
  const orig = (it.description || '').trim();
  const shown = zh || orig;
  if (!shown) return '';
  const title = zh && orig ? ` title="${esc(orig)}"` : '';
  return `<div class="repo-desc"${title}>${esc(cut(shown, n))}</div>`;
}

async function fetchJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url} -> HTTP ${r.status}`);
  return r.json();
}

async function loadSnap(date) {
  if (!state.snaps[date]) state.snaps[date] = await gateDecryptJSON(`snapshots/${date}.json`);
  return state.snaps[date];
}

const emptyHint = (msg, extraHtml = '') => `<div class="empty-hint">${esc(msg)}${extraHtml}</div>`;

/* ---------- SVG Sparkline ---------- */

function renderSparkline(points) {
  if (!Array.isArray(points) || points.length < 2) {
    return `<svg class="spark-svg" width="124" height="30" viewBox="0 0 124 30" aria-hidden="true">
      <line x1="2" y1="22" x2="122" y2="8" stroke="#30363d" stroke-width="1.5" stroke-dasharray="3 3"/>
    </svg>`;
  }
  const w = 124, h = 30, pad = 3;
  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = Math.max(1, max - min);
  const coords = points.map((v, idx) => {
    const x = pad + (idx / (points.length - 1)) * (w - pad * 2);
    const y = h - pad - ((v - min) / span) * (h - pad * 2);
    return [Number(x.toFixed(1)), Number(y.toFixed(1))];
  });
  const lineD = coords.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0]},${p[1]}`).join(' ');
  const areaD = `${lineD} L${coords[coords.length - 1][0]},${h} L${coords[0][0]},${h} Z`;
  const last = coords[coords.length - 1];
  return `<svg class="spark-svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" title="近7天 Star 走势">
    <path d="${areaD}" fill="rgba(63,185,80,0.16)"/>
    <path d="${lineD}" fill="none" stroke="#3fb950" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="${last[0]}" cy="${last[1]}" r="2.5" fill="#3fb950"/>
  </svg>`;
}

function badgeClass(label) {
  if (label === '加速爆发') return 'stage-accel';
  if (label === '7日新星' || label === '30日新星') return 'stage-new';
  if (label === '沉寂起飞') return 'stage-sleeper';
  if (label === '热度趋缓') return 'stage-cool';
  return 'stage-hot';
}

function badgeIcon(label) {
  if (label === '加速爆发') return '🚀 ';
  if (label === '7日新星' || label === '30日新星') return '🆕 ';
  if (label === '沉寂起飞') return '🐎 ';
  if (label === '热度趋缓') return '📉 ';
  return '🔥 ';
}

/* ---------- 渲染：7 天爆款榜 ---------- */

function matchSize(stars, bucket) {
  if (bucket === 'lt2k') return stars < 2000;
  if (bucket === '2k_10k') return stars >= 2000 && stars < 10000;
  if (bucket === '10k_30k') return stars >= 10000 && stars <= 30000;
  if (bucket === 'gt30k') return stars > 30000;
  return true;
}

function renderBreakout(snap) {
  const list = snap.breakout;
  const filtered = snap.breakout_filtered || [];
  const stats = snap.breakout_stats || {};

  // 旧历史快照兼容（升级前没有 breakout 字段）
  if (!Array.isArray(list)) {
    $('#breakout-summary').innerHTML = '';
    $('#b-count-label').textContent = '';
    $('#spam-details').hidden = true;
    $('#breakout-list').innerHTML = emptyHint(
      `${snap.date} 为升级前的历史快照，尚未包含「7天爆款榜」指标。`,
      '<div><button id="jump-trending-btn">查看当日 Trending 与 7日新星</button></div>'
    );
    const btn = $('#jump-trending-btn');
    if (btn) btn.addEventListener('click', () => switchTab('trending'));
    return;
  }

  // 1) 顶部 4 格 KPI 概览
  const topFast = list.slice().sort((a, b) => (b.delta_7d || 0) - (a.delta_7d || 0))[0];
  const accelCount = list.filter(it => (it.badges || []).includes('加速爆发')).length;
  const spamTotal = stats.filtered_count ?? filtered.length;
  $('#breakout-summary').innerHTML = `
    <div class="stat-card">
      <div class="stat-label">近 7 天入围潜力库</div>
      <div class="stat-value">${list.length}</div>
      <div class="stat-sub">全站候选 ${stats.candidates_total ?? '-'} 个 · 实测反推 ${stats.probed_count ?? 0} 个</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">7 天最高新增 Star</div>
      <div class="stat-value delta-up">${topFast ? '+' + fmtNum(topFast.delta_7d) : '-'}</div>
      <div class="stat-sub">${topFast ? esc(topFast.full_name) : '暂无'}</div>
    </div>
    <div class="stat-card clickable" id="kpi-accel-card" title="点击筛选正在加速爆发的仓库">
      <div class="stat-label">🚀 正在加速爆发</div>
      <div class="stat-value" style="color:var(--orange)">${accelCount}</div>
      <div class="stat-sub">近 24h 增速高于 7 天均值 1.25x+</div>
    </div>
    <div class="stat-card clickable" id="kpi-spam-card" title="点击展开核查已过滤的疑似刷星库">
      <div class="stat-label">🛡️ 自动拦截疑似刷星</div>
      <div class="stat-value" style="color:var(--muted)">${spamTotal}</div>
      <div class="stat-sub">点击展开查看过滤明细</div>
    </div>`;

  $('#kpi-accel-card')?.addEventListener('click', () => {
    state.bView = 'accel';
    syncViewPills();
    renderBreakoutList(list);
  });
  $('#kpi-spam-card')?.addEventListener('click', () => {
    const det = $('#spam-details');
    if (det && !det.hidden) {
      det.open = true;
      det.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  });

  // 2) 动态填充全站语言下拉（按出现频次降序）
  const langCounts = {};
  for (const it of list) {
    const l = it.language || 'Unknown';
    langCounts[l] = (langCounts[l] || 0) + 1;
  }
  const sortedLangs = Object.entries(langCounts).sort((a, b) => b[1] - a[1]);
  const langSel = $('#b-lang-select');
  langSel.innerHTML = `<option value="">全部语言 (${list.length})</option>` +
    sortedLangs.map(([l, c]) =>
      `<option value="${esc(l)}" ${state.bLang === l ? 'selected' : ''}>${esc(l)} (${c})</option>`
    ).join('');
  if (state.bLang && !langCounts[state.bLang]) {
    state.bLang = '';
    langSel.value = '';
  }

  // 3) 渲染列表与透明反刷星审计
  renderBreakoutList(list);
  renderSpamAudit(filtered, spamTotal);
}

function syncViewPills() {
  $$('#view-pills .pill').forEach(p => p.classList.toggle('active', p.dataset.view === state.bView));
}

function renderBreakoutList(list) {
  let rows = list.slice();

  // 视角筛选与排序
  if (state.bView === 'potential') {
    rows.sort((a, b) => (b.breakout_score - a.breakout_score) || (b.delta_7d - a.delta_7d));
  } else if (state.bView === 'pure7d') {
    rows.sort((a, b) => (b.delta_7d - a.delta_7d) || (b.breakout_score - a.breakout_score));
  } else if (state.bView === 'new30d') {
    rows = rows.filter(it => it.age_days != null && it.age_days <= 30.5);
    rows.sort((a, b) => (b.velocity_7d - a.velocity_7d) || (b.delta_7d - a.delta_7d));
  } else if (state.bView === 'sleeper') {
    rows = rows.filter(it => it.age_days != null && it.age_days > 30.5);
    rows.sort((a, b) => (b.breakout_score - a.breakout_score) || (b.delta_7d - a.delta_7d));
  } else if (state.bView === 'accel') {
    rows = rows.filter(it => (it.badges || []).includes('加速爆发') || (it.acceleration != null && it.acceleration >= 1.15));
    rows.sort((a, b) => ((b.acceleration || 0) - (a.acceleration || 0)) || (b.delta_7d - a.delta_7d));
  }

  // 体量、语言、关键词过滤
  if (state.bSize !== 'all') {
    rows = rows.filter(it => matchSize(it.stars || 0, state.bSize));
  }
  if (state.bLang) {
    rows = rows.filter(it => (it.language || 'Unknown') === state.bLang);
  }
  const q = state.bQuery.trim().toLowerCase();
  if (q) {
    rows = rows.filter(it =>
      (it.full_name || '').toLowerCase().includes(q) ||
      (it.description || '').toLowerCase().includes(q) ||
      (it.topics || []).some(t => t.toLowerCase().includes(q))
    );
  }

  $('#b-count-label').textContent = `显示 ${rows.length} / ${list.length} 个`;

  if (!rows.length) {
    $('#breakout-list').innerHTML = emptyHint('当前筛选条件下没有匹配的仓库，试试放宽体量/语言或切换视角。');
    return;
  }

  $('#breakout-list').innerHTML = rows.map((it, idx) => {
    const scoreCls = it.breakout_score >= 70 ? '' : 'mid';
    const badgesHtml = (it.badges || []).map(b =>
      `<span class="stage-badge ${badgeClass(b)}">${badgeIcon(b)}${esc(b)}</span>`
    ).join('');
    const topicsHtml = (it.topics || []).length
      ? `<div class="topic-row">${it.topics.slice(0, 4).map(t => `<span class="topic-tag">${esc(t)}</span>`).join('')}</div>`
      : '';
    const forkText = it.forks != null
      ? `🍴 ${fmtStars(it.forks)}${it.fork_ratio != null ? ` (${(it.fork_ratio * 100).toFixed(1)}%)` : ''}`
      : '';
    const issueText = it.open_issues != null ? `💬 ${fmtNum(it.open_issues)} issues` : '';
    const srcLabel = SOURCE_LABELS[it.delta_7d_source] || it.delta_7d_source || '';
    const accelHtml = it.acceleration != null && it.acceleration >= 1.15
      ? `<span class="accel-up">↑${it.acceleration}x</span>` : '';
    const d24Html = it.delta_24h != null
      ? `<span>24h <strong>+${fmtNum(it.delta_24h)}</strong> ${accelHtml}</span>` : '';

    return `<div class="repo-card breakout-card">
      <div class="breakout-left">
        ${it.avatar ? `<img class="avatar" src="${esc(it.avatar)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">` : '<div class="avatar"></div>'}
        <div class="repo-main">
          <div class="repo-head">
            <span class="rank">#${idx + 1}</span>
            <span class="score-pill ${scoreCls}" title="爆款潜力综合分（满分100）">${it.breakout_score}分</span>
            <a class="repo-name" href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.full_name)}</a>
            ${it.language ? `<span class="lang-badge">${esc(it.language)}</span>` : ''}
            ${badgesHtml}
          </div>
          ${descHtml(it, 150)}
          ${topicsHtml}
          <div class="repo-meta">
            <span>⭐ ${fmtStars(it.stars)}</span>
            ${forkText ? `<span>${forkText}</span>` : ''}
            ${issueText ? `<span>${issueText}</span>` : ''}
            <span>⏱ ${fmtAge(it.age_days, it.created_at)}</span>
            ${srcLabel ? `<span class="source-tag">${esc(srcLabel)}</span>` : ''}
            <button class="compare-btn" data-compare="${esc(it.full_name)}">+ 对比曲线</button>
          </div>
        </div>
      </div>
      <div class="breakout-right">
        <div class="kpi-7d">
          <span class="kpi-7d-num">+${fmtNum(it.delta_7d)}</span>
          <span class="kpi-7d-unit">/ 7天</span>
        </div>
        <div class="kpi-sub">
          <span>日均 <strong>+${fmtNum(Math.round(it.velocity_7d || 0))}</strong></span>
          <span>增幅 <strong>${fmtPct(it.growth_rate_7d)}</strong></span>
        </div>
        ${d24Html ? `<div class="kpi-sub">${d24Html}</div>` : ''}
        ${renderSparkline(it.sparkline)}
      </div>
    </div>`;
  }).join('');

  $$('#breakout-list .compare-btn').forEach(btn => btn.addEventListener('click', () => {
    const repo = btn.dataset.compare;
    if (repo && !state.historyRepos.includes(repo)) {
      state.historyRepos.unshift(repo);
    }
    switchTab('history');
  }));
}

function renderSpamAudit(filtered, spamTotal) {
  const det = $('#spam-details');
  if (!filtered.length) {
    det.hidden = true;
    return;
  }
  det.hidden = false;
  $('#spam-summary').textContent = `🛡️ 已自动过滤 ${spamTotal} 个疑似刷星 / 异常仓库（点击核查明细）`;
  const rows = filtered.map(it => {
    const ratio = (it.forks != null && it.stars > 0) ? `${(it.forks / it.stars * 100).toFixed(2)}%` : '-';
    return `<tr>
      <td><a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.full_name)}</a></td>
      <td>⭐ ${fmtStars(it.stars)}</td>
      <td>${it.forks ?? '-'} (${ratio})</td>
      <td>${it.open_issues ?? '-'}</td>
      <td class="muted">${esc((it.reasons || []).join('；'))}</td>
    </tr>`;
  }).join('');
  $('#spam-table-wrap').innerHTML = `
    <table class="data-table">
      <thead><tr><th>仓库</th><th>Star</th><th>Fork (比)</th><th>Issues</th><th>拦截原因</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
}

/* ---------- 渲染：其他 Tab ---------- */

function repoCard(it, metaHtml) {
  return `<div class="repo-card">
    ${it.avatar ? `<img class="avatar" src="${esc(it.avatar)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">` : '<div class="avatar"></div>'}
    <div class="repo-main">
      <div class="repo-head">
        ${it.rank != null ? `<span class="rank">#${it.rank}</span>` : ''}
        <a class="repo-name" href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.full_name)}</a>
        ${it.language ? `<span class="lang-badge">${esc(it.language)}</span>` : ''}
      </div>
      ${descHtml(it, 130)}
      <div class="repo-meta">${metaHtml}</div>
    </div>
  </div>`;
}

function renderTrending(snap) {
  const board = snap.trending || {};
  const sinces = Object.keys(board);
  if (!sinces.length) { $('#trending-list').innerHTML = emptyHint('本次未采集到 Trending 数据'); return; }
  const since = sinces.includes(state.trendingSince) ? state.trendingSince : sinces[0];
  state.trendingSince = since;
  const langs = board[since] || {};
  const slugs = Object.keys(langs);
  const slug = slugs.includes(state.trendingLang) ? state.trendingLang : slugs[0];
  state.trendingLang = slug;

  $('#since-select').innerHTML = sinces.map(s =>
    `<option value="${esc(s)}" ${s === since ? 'selected' : ''}>${s === 'daily' ? '日榜' : s === 'weekly' ? '周榜' : esc(s)}</option>`).join('');
  $('#lang-select').innerHTML = slugs.map(s =>
    `<option value="${esc(s)}" ${s === slug ? 'selected' : ''}>${esc(langLabel(s))}</option>`).join('');

  const items = langs[slug] || [];
  const periodWord = since === 'weekly' ? '本周' : '今日';
  $('#trending-list').innerHTML = items.length
    ? items.map(it => repoCard(it, `<span>⭐ ${fmtStars(it.stars)}</span><span>${periodWord} <span class="delta-up">+${fmtNum(it.period_stars ?? 0)}</span></span>`)).join('')
    : emptyHint('暂无数据');
}

function renderRadar(snap) {
  // 按创建时间倒序：最新发布的仓库排最前（每天更新内容时先看新库）
  const items = (snap.radar || [])
    .slice()
    .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
  $('#radar-list').innerHTML = items.length
    ? items.map(it => {
        const fk = it.forks != null ? `<span>🍴 ${fmtStars(it.forks)}</span>` : '';
        return repoCard(it, `<span>⭐ ${fmtStars(it.stars)}</span>${fk}<span>📅 ${fmtAge(null, it.created_at)}</span>`);
      }).join('')
    : emptyHint('暂无数据');
}

function renderGainers(snap) {
  const rows = snap.gainers || [];
  if (!rows.length) {
    $('#gainers-wrap').innerHTML = emptyHint('暂无涨幅数据 —— 需要至少两次采样（6 小时），跑满一天后完整。');
    return;
  }
  const surgeSet = new Set((snap.surges || []).map(g => g.full_name));
  const body = rows.map(g => {
    const rate = g.rate_24h ?? g.delta_24h;
    const winTxt = g.window_hours != null ? `+${fmtNum(g.delta_24h)} (${g.window_hours}h)` : '-';
    return `
    <tr class="${surgeSet.has(g.full_name) ? 'surge' : ''}">
      <td><a href="${esc(g.url)}" target="_blank" rel="noopener">${esc(g.full_name)}</a></td>
      <td>${esc(g.language || '-')}</td>
      <td>⭐ ${fmtStars(g.stars)}</td>
      <td class="delta-up">+${fmtNum(rate)}</td>
      <td class="muted">${esc(winTxt)}</td>
      <td>${g.delta_6h == null ? '-' : `<span class="delta-up">+${fmtNum(g.delta_6h)}</span>`}</td>
      <td class="muted">${esc(cut(g.description_zh || g.description, 55))}</td>
    </tr>`;
  }).join('');
  $('#gainers-wrap').innerHTML = `
    <table class="data-table">
      <thead><tr><th>仓库</th><th>语言</th><th>Star</th><th>24h 日速</th><th>实测窗口</th><th>6h</th><th>描述</th></tr></thead>
      <tbody>${body}</tbody>
    </table>`;
}

function renderChips() {
  $('#history-chips').innerHTML = state.historyRepos.map(name =>
    `<span class="chip">${esc(name)}<span class="x" data-repo="${esc(name)}" title="移除">✕</span></span>`).join('');
  $$('#history-chips .x').forEach(x => x.addEventListener('click', () => {
    state.historyRepos = state.historyRepos.filter(n => n !== x.dataset.repo);
    renderChips();
    drawHistory();
  }));
}

async function renderHistory(snap) {
  const tracked = state.index.tracked || [];
  $('#repo-datalist').innerHTML = tracked.map(n => `<option value="${esc(n)}">`).join('');
  if (!state.historyRepos.length) {
    const topB = (snap.breakout || []).slice(0, 6).map(b => b.full_name);
    const topG = (snap.gainers || []).slice(0, 6).map(g => g.full_name);
    state.historyRepos = topB.length ? topB : (topG.length ? topG : Object.keys(snap.stars_sample || {}).slice(0, 6));
  }
  renderChips();
  drawHistory();
}

async function drawHistory() {
  const el = $('#history-chart');
  if (!state.historyRepos.length) {
    el.innerHTML = emptyHint('先添加要对比的仓库');
    return;
  }
  if (typeof echarts === 'undefined') {
    el.innerHTML = emptyHint('echarts.min.js 未加载（本地查看时请先把该文件放入 site/）');
    return;
  }
  const dates = state.index.dates || [];
  const snaps = [];
  for (const d of dates) snaps.push(await loadSnap(d));
  const series = state.historyRepos.map(name => ({
    name,
    type: 'line',
    smooth: true,
    showSymbol: true,
    symbolSize: 5,
    connectNulls: true,
    data: snaps.map(s => (s.stars_sample || {})[name] ?? null),
  }));
  if (!state.chart) {
    state.chart = echarts.init(el);
    window.addEventListener('resize', () => state.chart && state.chart.resize());
  }
  state.chart.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    legend: { type: 'scroll', textStyle: { color: '#8b949e' } },
    grid: { left: 60, right: 24, top: 40, bottom: 40 },
    xAxis: { type: 'category', data: dates, axisLabel: { color: '#8b949e' } },
    yAxis: { type: 'value', scale: true, axisLabel: { color: '#8b949e' }, splitLine: { lineStyle: { color: '#21262d' } } },
    series,
  }, true);
}

function renderReport(snap) {
  $('#digest-text').textContent = snap.digest || '（无摘要）';
  $('#snap-warnings').textContent = (snap.warnings || []).length ? '⚠ ' + snap.warnings.join('；') : '';
  const dates = (state.index.dates || []).slice().reverse();
  $('#report-links').innerHTML = dates.map(d =>
    `<a href="#" data-report="${esc(d)}">📄 ${d} 日报</a>`).join('')
    || '<span class="muted">暂无存档</span>';
  $$('#report-links a[data-report]').forEach(a => a.addEventListener('click', async e => {
    e.preventDefault();
    const holder = $('#report-view');
    holder.hidden = false;
    holder.textContent = '解密中…';
    try {
      holder.textContent = await gateDecryptText(`reports/${a.dataset.report}.json`);
    } catch (err) {
      holder.textContent = '解密失败：' + err.message;
    }
    holder.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }));
}

/* ---------- 编排 ---------- */

function switchTab(tabName) {
  state.tab = tabName;
  $$('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tabName));
  $$('.tab-panel').forEach(p => { p.hidden = p.id !== `panel-${tabName}`; });
  renderCurrent();
}

async function renderCurrent() {
  const snap = await loadSnap(state.currentDate);
  const bCnt = Array.isArray(snap.breakout) ? `爆款 ${snap.breakout.length} 个 · ` : '';
  $('#header-meta').textContent =
    `${bCnt}跟踪 ${(snap.tracked || []).length} 个仓库 · ${snap.generated_at}` +
    ((snap.surges || []).length ? ` · ⚡告警 ${snap.surges.length} 条` : '');
  $('#repo-link').href = state.index.repo_url;

  if (state.tab === 'breakout') renderBreakout(snap);
  if (state.tab === 'gainers') renderGainers(snap);
  if (state.tab === 'trending') renderTrending(snap);
  if (state.tab === 'radar') renderRadar(snap);
  if (state.tab === 'history') await renderHistory(snap);
  if (state.tab === 'report') renderReport(snap);
}

/* ---------- 访问密码解锁层 ---------- */

const gate = {
  meta: null,   // data/enc/meta.json：salt + iterations + 校验密文
  key: null,    // 解锁后的 AES-GCM CryptoKey（仅存内存）
};

const GATE_PW_KEY = 'gate-pw';

function b64ToBuf(b64) {
  const bin = atob(b64);
  const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  return buf;
}

async function gateDeriveKey(password) {
  const keyMaterial = await crypto.subtle.importKey(
    'raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey(
    { name: 'PBKDF2', salt: b64ToBuf(gate.meta.salt), iterations: gate.meta.iterations, hash: 'SHA-256' },
    keyMaterial, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
}

async function gateDecryptBytes(payload) {
  return crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: b64ToBuf(payload.iv) }, gate.key, b64ToBuf(payload.ct));
}

async function gateDecryptJSON(relPath) {
  const payload = await fetchJSON(`data/enc/${relPath}`);
  const buf = await gateDecryptBytes(payload);
  return JSON.parse(new TextDecoder().decode(buf));
}

async function gateDecryptText(relPath) {
  const payload = await fetchJSON(`data/enc/${relPath}`);
  return new TextDecoder().decode(await gateDecryptBytes(payload));
}

async function gateVerify() {
  try {
    const plain = await gateDecryptBytes(gate.meta); // meta 的 iv/ct 即校验密文
    return new TextDecoder().decode(plain) === 'github-hot-gate-ok';
  } catch (e) {
    return false;
  }
}

async function tryUnlock(password, { silent = false } = {}) {
  const errEl = $('#gate-err');
  const showErr = msg => { if (!silent) { errEl.textContent = msg; errEl.hidden = false; } };
  if (!password) { showErr('请输入访问密码'); return false; }
  try {
    gate.key = await gateDeriveKey(password);
    if (!await gateVerify()) {
      showErr('密码不正确，请重试');
      return false;
    }
    // 校验通过后再解密索引，避免错误密码触发后续请求
    state.index = await gateDecryptJSON('index.json');
  } catch (e) {
    showErr('解锁失败：' + (e.message || e));
    return false;
  }
  gate.unlocked = true;
  sessionStorage.setItem(GATE_PW_KEY, password); // 刷新免重输，关掉标签页即失效
  $('#gate').hidden = true;
  await startApp();
  return true;
}

async function init() {
  try {
    gate.meta = await fetchJSON('data/enc/meta.json');
  } catch (e) {
    $('#empty').hidden = false;
    return;
  }
  const pwInput = $('#gate-pw');
  $('#gate-btn').addEventListener('click', () => tryUnlock(pwInput.value));
  pwInput.addEventListener('keydown', e => { if (e.key === 'Enter') tryUnlock(pwInput.value); });
  $('#gate').hidden = false;
  pwInput.focus();
  // 本会话已输过密码则静默自动解锁
  const saved = sessionStorage.getItem(GATE_PW_KEY);
  if (saved) tryUnlock(saved, { silent: true });
}

async function startApp() {
  $$('.tab-btn').forEach(btn => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));

  // 爆款榜筛选事件
  $$('#view-pills .pill').forEach(pill => pill.addEventListener('click', async () => {
    state.bView = pill.dataset.view;
    syncViewPills();
    const snap = await loadSnap(state.currentDate);
    if (Array.isArray(snap.breakout)) renderBreakoutList(snap.breakout);
  }));
  $('#b-size-select').addEventListener('change', async e => {
    state.bSize = e.target.value;
    const snap = await loadSnap(state.currentDate);
    if (Array.isArray(snap.breakout)) renderBreakoutList(snap.breakout);
  });
  $('#b-lang-select').addEventListener('change', async e => {
    state.bLang = e.target.value;
    const snap = await loadSnap(state.currentDate);
    if (Array.isArray(snap.breakout)) renderBreakoutList(snap.breakout);
  });
  $('#b-search-input').addEventListener('input', async e => {
    state.bQuery = e.target.value;
    const snap = await loadSnap(state.currentDate);
    if (Array.isArray(snap.breakout)) renderBreakoutList(snap.breakout);
  });

  // Trending & 历史趋势事件
  $('#since-select').addEventListener('change', e => { state.trendingSince = e.target.value; renderCurrent(); });
  $('#lang-select').addEventListener('change', e => { state.trendingLang = e.target.value; renderCurrent(); });
  $('#repo-add').addEventListener('click', () => {
    const name = $('#repo-input').value.trim();
    if (name && !state.historyRepos.includes(name)) {
      state.historyRepos.push(name);
      renderChips();
      drawHistory();
    }
    $('#repo-input').value = '';
  });

  if (!state.index.latest || !(state.index.dates || []).length) {
    $('#empty').hidden = false;
    return;
  }
  const sel = $('#date-select');
  sel.innerHTML = state.index.dates.slice().reverse().map(d => `<option value="${d}">${d}</option>`).join('');
  sel.value = state.index.latest;
  sel.addEventListener('change', () => { state.currentDate = sel.value; renderCurrent(); });
  state.currentDate = state.index.latest;
  await renderCurrent();
}

init();
