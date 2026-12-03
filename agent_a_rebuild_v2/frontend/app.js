/* 前端逻辑：调用后端 REST API，玻璃拟态界面交互 */
'use strict';

/* API 基地址：本地同源用相对路径；云端部署时自动指向本机后端。
   可用 ?api=http://... 或点击 ⚙ 后端 覆盖（存于 localStorage）。 */
function resolveApiBase() {
  const h = location.hostname;
  // 本地访问：强制同源，忽略 ?api= 与 localStorage 残留，避免连错后端
  if (h === 'localhost' || h === '127.0.0.1' || h === '::1') return '';
  const q = new URLSearchParams(location.search).get('api');
  if (q) return q;
  const ls = localStorage.getItem('api_base');
  if (ls) return ls;
  return 'http://localhost:8000';
}
const API = resolveApiBase();

const state = {
  basket: [],       // 素材篮
  generated: [],    // 生成结果（含 original_summary 供反馈对比）
  exportSel: new Set(),
  exPage: 1,
  memoryItems: [],  // 近一周记忆
};

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

/* type: 'error'/'warn' 视为重要提示，停留更久并支持手动关闭；成功类保持短暂提示 */
function toast(msg, opts = {}) {
  const t = $('#toast');
  const important = opts.type === 'error' || opts.type === 'warn' || opts.important;
  t.innerHTML = '';
  const span = document.createElement('span');
  span.textContent = msg;
  t.appendChild(span);
  if (important) {
    const x = document.createElement('button');
    x.className = 'toast-close';
    x.textContent = '✕';
    x.setAttribute('aria-label', '关闭提示');
    x.addEventListener('click', () => t.classList.remove('show'));
    t.appendChild(x);
  }
  t.classList.add('show');
  t.classList.toggle('important', !!important);
  clearTimeout(toast._timer);
  const dur = opts.duration || (important ? 5500 : 2200);
  toast._timer = setTimeout(() => t.classList.remove('show'), dur);
}

async function api(path, method = 'GET', body = null) {
  const opt = { method, headers: {} };
  if (body) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(API + path, opt);
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json()).detail || ''; } catch (e) {}
    throw new Error(detail || ('HTTP ' + r.status));
  }
  return r.json();
}

/* ===== 标签切换 ===== */
$$('.tab').forEach(btn => btn.addEventListener('click', () => {
  $$('.tab').forEach(b => b.classList.remove('active'));
  $$('.panel').forEach(p => p.classList.remove('active'));
  btn.classList.add('active');
  $('#' + btn.dataset.tab).classList.add('active');
  if (btn.dataset.tab === 'overview') loadOverview();
  if (btn.dataset.tab === 'examples') loadExamples(1);
  if (btn.dataset.tab === 'feedback') loadFeedback();
  if (btn.dataset.tab === 'memory') loadMemory();
}));

/* ===== 总览 ===== */
async function loadOverview() {
  try {
    const ov = await api('/api/overview');
    const cards = [
      { num: ov.examples_total || 0, lbl: '范文条目', tab: 'examples' },
      { num: ov.report_count || 0, lbl: '报道类', tab: 'examples' },
      { num: ov.comment_count || 0, lbl: '评述类', tab: 'examples' },
      { num: ov.style_report_ready && ov.style_comment_ready ? '已建' : '未建', lbl: '风格档案', tab: 'examples' },
      { num: ov.qwen_available ? '已配置' : '模板模式', lbl: '通义千问', tab: 'overview' },
    ];
    $('#stat-cards').innerHTML = cards.map(c =>
      `<div class="stat-card" data-tab="${c.tab}"><div class="num">${c.num}</div><div class="lbl">${c.lbl}</div></div>`
    ).join('');
    $$('#stat-cards .stat-card').forEach(c => c.addEventListener('click', () => {
      const tab = c.dataset.tab;
      if (tab !== 'overview') { $('.tab[data-tab="' + tab + '"]').click(); }
    }));
    let note = ov.qwen_available
      ? '通义千问已配置，生成由 AI 完成。'
      : '未配置 DASHSCOPE_API_KEY，当前为「模板模式」：仍可产出规范简报，配置 Key 后升级为 AI 生成。';
    note += ` 范文目录：${ov.examples_dir}`;
    $('#overview-note').textContent = note;
  } catch (e) { $('#overview-note').textContent = '加载总览失败：' + e.message; }
}

/* ===== 范文库 ===== */
async function loadExamples(page) {
  state.exPage = page;
  const f = $('#ex-filter').value;
  try {
    const d = await api(`/api/examples?type=${encodeURIComponent(f)}&page=${page}&page_size=20`);
    $('#ex-meta').textContent = `共 ${d.total} 条（报道类 ${d.report_count} / 评述类 ${d.comment_count}），第 ${page} 页`;
    $('#ex-list').innerHTML = d.items.length ? d.items.map(it => `
      <div class="card">
        <div class="title">${esc(it.title)}</div>
        <div class="body">${esc(it.summary.slice(0, 160))}${it.summary.length > 160 ? '…' : ''}</div>
        <div class="meta">来源：${esc(it.source || '—')} · 类型：<span class="tag ${tagCls(it.article_type)}">${it.article_type}</span></div>
      </div>`).join('') : '<div class="note">暂无范文，请点击「加载 / 重建风格档案」。</div>';
    const pages = Math.ceil(d.total / d.page_size) || 1;
    $('#ex-pager').innerHTML = (page > 1 ? `<button class="btn small" onclick="loadExamples(${page-1})">上一页</button>` : '') +
      `<span class="note">${page} / ${pages}</span>` +
      (page < pages ? `<button class="btn small" onclick="loadExamples(${page+1})">下一页</button>` : '');
  } catch (e) { $('#ex-list').innerHTML = '<div class="note">加载失败：' + e.message + '</div>'; }
}
$('#ex-filter').addEventListener('change', () => loadExamples(1));
$('#ex-load').addEventListener('click', async () => {
  $('#ex-load').disabled = true; $('#ex-load').textContent = '处理中…';
  try {
    const d = await api('/api/examples/load', 'POST', { force: false });
    toast(`提取 ${d.extract.total} 条，报道 ${d.extract.report} / 评述 ${d.extract.comment}`);
    loadExamples(1);
  } catch (e) { toast('加载失败：' + e.message); }
  finally { $('#ex-load').disabled = false; $('#ex-load').textContent = '加载 / 重建风格档案'; }
});

/* ===== 素材采集 ===== */
$('#search-btn').addEventListener('click', async () => {
  const kw = $('#search-kw').value.trim();
  if (!kw) return toast('请输入关键词');
  $('#search-btn').disabled = true;
  try {
    const d = await api('/api/search', 'POST', { keywords: kw, num_results: 15 });
    if (!d.results.length) { toast(d.note); return; }
    d.results.forEach(r => addToBasket({ title: r.title, content: r.snippet || r.title, source: r.source, url: r.url, article_type: r.article_type, confidence: r.confidence }));
    let msg = `搜索到 ${d.results.length} 条并加入素材篮`;
    if (d.stale) { msg += '；⚠️ 含头条限流期间复用的缓存结果，可能非最新，请核对时间'; }
    toast(msg, d.stale ? { type: 'warn' } : undefined);
    scrollToBasket();
  } catch (e) { toast('搜索失败：' + e.message, { type: 'error' }); }
  finally { $('#search-btn').disabled = false; }
});

$('#url-btn').addEventListener('click', async () => {
  const raw = $('#url-input').value.trim();
  if (!raw) return toast('请输入至少一个 URL（每行一个）');
  // 从任意文本中拆出所有 http(s) 链接
  const urls = raw.split(/[\s,，;；]+/).map(s => s.trim())
                  .filter(s => /^https?:\/\//i.test(s));
  if (!urls.length) return toast('未识别到有效链接（需以 http:// 或 https:// 开头）');
  if (urls.length > 50) return toast('单次最多 50 条，请分批');
  $('#url-btn').disabled = true;
  $('#url-result').textContent = `正在批量抓取 ${urls.length} 条…`;
  try {
    const d = await api('/api/collect/urls', 'POST', { urls });
    d.articles.forEach(a => addToBasket(a));
    if (d.fail_count) {
      // 展示 stage（卡在哪一级），不再只给原因让人去翻日志
      const stageName = {
        url_invalid: '链接格式', toutiao_api: '头条接口', toutiao_ssr: '头条移动端',
        direct_request: '直连抓取', playwright: '浏览器渲染', snapshot: '网页快照',
        parse: '正文解析', empty_content: '正文为空'
      };
      $('#url-result').innerHTML =
        `成功 <b>${d.ok_count}</b>/${d.total} 条已加入素材篮；失败 ${d.fail_count} 条：<br>` +
        d.failed.map(f => {
          const st = f.stage ? (stageName[f.stage] || f.stage) : '未知环节';
          return `· ${esc(f.url)} — <b>[${esc(st)}]</b> ${esc(f.reason || '')}`;
        }).join('<br>');
    } else {
      $('#url-result').innerHTML = `成功 <b>${d.ok_count}</b>/${d.total} 条，已全部加入素材篮`;
    }
    toast(`成功 ${d.ok_count}/${d.total} 条，已加入素材篮`);
    scrollToBasket();
  } catch (e) {
    $('#url-result').textContent = '批量抓取失败：' + e.message;
  }
  finally { $('#url-btn').disabled = false; }
});

$('#paste-btn').addEventListener('click', async () => {
  const content = $('#paste-content').value.trim();
  if (content.length < 20) return toast('正文过短（至少 20 字）', { type: 'error' });
  const source = $('#paste-source').value.trim() || '手动粘贴';
  const title = $('#paste-title').value.trim();
  const url = $('#paste-url').value.trim();
  try {
    const d = await api('/api/collect/paste', 'POST', { title, content, source, url });
    addToBasket(d.article); toast('已加入素材篮');
    $('#paste-content').value = ''; $('#paste-title').value = ''; $('#paste-url').value = '';
  } catch (e) { toast('失败：' + e.message, { type: 'error' }); }
});

function addToBasket(art) {
  state.basket.push({
    title: art.title || '', content: art.content || '', source: art.source || '未知来源',
    url: art.url || '', article_type: art.article_type || '报道类', confidence: art.confidence || 0,
  });
  renderBasket();
}
function renderBasket() {
  $('#basket-count').textContent = state.basket.length;
  $('#basket').innerHTML = state.basket.length ? state.basket.map((b, i) => {
    const titleHtml = b.url
      ? `<a class="bk-title" href="${esc(b.url)}" target="_blank" rel="noopener">${esc(b.title || b.content.slice(0, 40))}</a>`
      : esc(b.title || b.content.slice(0, 40));
    const srcLink = b.url
      ? `<a class="btn small ghost" href="${esc(b.url)}" target="_blank" rel="noopener">查看原文 ↗</a>`
      : '';
    return `
    <div class="card">
      <div class="title">${titleHtml}</div>
      <div class="body">${esc(b.content.slice(0, 140))}${b.content.length > 140 ? '…' : ''}</div>
      <div class="meta">来源：${esc(b.source)} · <span class="tag ${tagCls(b.article_type)}">${b.article_type}</span> · 置信度 ${b.confidence}${b.confidence < 0.6 ? '（分类存疑）' : ''}</div>
      <div class="basket-type">
        ${srcLink}
        <label class="mini" for="btype-${i}">分类</label>
        <select id="btype-${i}" class="input mini-select" onchange="updateBasketType(${i}, this.value)">
          <option value="报道类" ${b.article_type === '报道类' ? 'selected' : ''}>报道类</option>
          <option value="评述类" ${b.article_type === '评述类' ? 'selected' : ''}>评述类</option>
        </select>
        <button class="btn small" onclick="rmBasket(${i})">移除</button>
      </div>
    </div>`;
  }).join('') : '<div class="note">素材篮为空，使用上方三种方式采集素材。</div>';
}
function updateBasketType(i, val) {
  if (!state.basket[i]) return;
  state.basket[i].article_type = val;   // 就地单条纠正，同步内存
  renderBasket();
}
function rmBasket(i) { state.basket.splice(i, 1); renderBasket(); }
/* 抓取/搜索成功后自动滚动到素材篮，让用户看到结果已入篮 */
function scrollToBasket() {
  const el = $('#basket');
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

/* ===== 生成 ===== */
$('#gen-btn').addEventListener('click', async () => {
  if (!state.basket.length) return toast('素材篮为空');
  $('#gen-btn').disabled = true; $('#gen-btn').textContent = '生成中…';
  try {
    const d = await api('/api/generate', 'POST', {
      articles: state.basket, topic: '高校毕业生就业', force_type: $('#gen-force').value || null,
    });
    state.generated = d.results.map(r => ({
      title: r.title, summary: r.summary, original_summary: r.summary,
      source: r.source, url: r.url, article_type: r.article_type, confidence: r.confidence,
      insufficient: r.insufficient,
      // 闸门字段：此前遗漏导致告警区永远不显示，现补齐并加入软拦截状态
      format_warning: r.format_warning || '', format_fixed: r.format_fixed || '',
      format_ok: r.format_ok !== false,
      fact_warnings: Array.isArray(r.fact_warnings) ? r.fact_warnings : [],
      fact_findings: Array.isArray(r.fact_findings) ? r.fact_findings : [],
      gate_blocked: !!r.gate_blocked, gate_level: r.gate_level || 'ok',
      gate_released: false, fetch_warning: r.fetch_warning || '',
      content_warning: r.content_warning || '',
      // 入料体检（2026-12-03）：只提示，不影响出稿
      // inflow_issue: '' 正常 / 'shell_page' 壳页付费墙 / 'merge_partial' 合并稿只抓到第一篇
      inflow_issue: r.inflow_issue || '',
      inflow_detail: r.inflow_detail || '',
      inflow_incomplete: !!r.inflow_incomplete,
      inflow_missing: Array.isArray(r.inflow_missing) ? r.inflow_missing : [],
      // 入料不全 → 后端已短路、没调 LLM（2026-12-03）：卡片要显示成「已跳过」，不是空摘要
      skipped: !!r.skipped,
      skip_reason: r.skip_reason || '',
    }));
    // 被闸门拦截的条目默认不选中导出，必须人工点「确认放行」才进入导出清单
    // 入料不全被跳过的条目（2026-12-03）默认不进导出清单：没有摘要，导出也没意义
    state.exportSel = new Set(state.generated.map((g, i) => (g.gate_blocked || g.skipped) ? -1 : i));
    state.exportSel.delete(-1);
    if (d.template_mode) toast('模板模式生成完成（未配置 Key）');
    else toast(`AI 生成完成 ${d.count} 条`);
    // 入料不全被跳过（2026-12-03）：这批根本没调 LLM，必须让人看见，
    // 否则用户会以为"系统漏生成了一条"。与降级提示并列、性质区分开。
    if (d.skipped_count) {
      const _sr = Object.entries(d.skipped_reasons || {}).map(([k, v]) => `${k === 'shell_page' ? '付费墙/壳页' : k === 'merge_partial' ? '合并稿只抓到第一篇' : k}（${v} 条）`).join('；');
      toast(`⚠️ 有 ${d.skipped_count}/${d.count} 条素材不全，已跳过生成（未调用 AI）：${_sr}`,
            { type: 'error', duration: 12000 });
      console.warn('[入料不全-已跳过]', d.skipped_count, d.skipped_reasons);
    }
    // 降级提示：LLM 调用失败会逐条降级为模板模式，必须让人看见（否则会误以为是真 AI）
    if (d.degraded_count) {
      const _rs = Object.entries(d.degrade_reasons || {}).map(([k, v]) => `${k}（${v} 条）`).slice(0, 2).join('；');
      toast(`⚠️ 有 ${d.degraded_count}/${d.count} 条因 AI 调用失败降级为模板模式（内容为原文截取，非 AI 撰写）：${_rs}`,
            { type: 'error', duration: 12000 });
      console.warn('[生成降级]', d.degraded_count, d.degrade_reasons);
    }
    $('.tab[data-tab="generate"]').click();
    renderGenerated();
  } catch (e) { toast('生成失败：' + e.message, { type: 'error' }); }
  finally { $('#gen-btn').disabled = false; $('#gen-btn').textContent = '使用素材篮生成摘要 →'; }
});

function renderGenerated() {
  if (!state.generated.length) { $('#gen-output').innerHTML = '<div class="note">暂无生成结果，请先采集素材并生成。</div>'; return; }
  const toolbar = `<div class="gen-toolbar">
      <button class="btn small primary" onclick="copyAll()">一键复制全部</button>
      <span class="note" style="margin:0">复制格式：报道【地区/主体：事件】／评述【媒体名评述：事件】 + 据来源… + 链接（与正文不空行）</span>
    </div>`;
  $('#gen-output').innerHTML = toolbar + state.generated.map((g, i) => `
    <div class="card gen-item ${g.insufficient ? 'warn' : ''}">
      <div class="title-line">
        <div class="title" contenteditable="true" data-ti="${i}" spellcheck="false"
             title="标题可直接点击编辑；改完记得点「提交反馈」让系统学到">${esc(g.title)}</div>
        <span class="tag ${tagCls(g.article_type)}">${g.article_type}</span><span class="conf">置信度 ${g.confidence}${g.confidence < 0.6 ? '（分类存疑）' : ''}</span>
        ${g.title_warning ? `<span class="twarn" title="${esc(g.title_warning)}">⚠️ 标题偏抽象/散，点标题改写</span>` : ''}
      </div>
      <textarea data-i="${i}" placeholder="${g.skipped ? '素材不全，已跳过生成（未调用 AI）——请回原链接补抓/补录，或手动粘贴完整正文' : ''}">${esc(g.summary)}</textarea>
      <div class="meta">来源：${esc(g.source || '—')}${g.url ? ` · 来源链接：<a href="${esc(g.url)}" target="_blank" rel="noopener">${esc(g.url)}</a>` : ''}</div>
      ${genWarnBlock(g, i)}
      <div class="actions">
        <button class="btn small primary" onclick="submitFeedback(${i})">提交反馈（学此修改）</button>
        <button class="btn small" onclick="exportOne(${i})">导出本条 docx</button>
        <button class="btn small" onclick="copyItem(${i})">一键复制</button>
        <button class="btn small" onclick="toggleExport(${i})" id="exp-${i}">${state.exportSel.has(i) ? '✓ 已选导出' : '选入导出'}</button>
        <button class="btn small" onclick="rmGenerated(${i})">移除</button>
      </div>
    </div>`).join('');
}

/* 生成结果卡片的「闸门告警」展示：按级别分色，数字硬伤拦截并给出放行入口 */
function genWarnBlock(g, i) {
  // 入料不全被跳过（2026-12-03）：本条没调 LLM、没有摘要，必须一眼看出是"跳过"而非"写空"，
  // 并给出补救路径（回原链接补抓/补录或手动粘贴）。
  if (g.skipped) {
    const _why = g.skip_reason === 'shell_page' ? '正文是付费墙/壳页，不是文章'
      : g.skip_reason === 'merge_partial' ? '标题含多条新闻，正文只抓到第一条'
      : (g.inflow_detail || '素材不全');
    return '<div style="font-size:12px;margin:6px 0;padding:8px 10px;border-radius:6px;'
         + 'border:1px solid #e0c080;background:#fff8e8;color:#8a6d1f;">'
         + '<b>⚠️ 素材不全，已跳过（未调用 AI，未产生费用）</b>：' + esc(_why) + '。'
         + (g.inflow_detail ? '<div style="margin-top:4px;color:#7a5f18;">' + esc(g.inflow_detail) + '</div>' : '')
         + '<div style="margin-top:4px;color:#7a5f18;">处理方式：回原链接重抓/补录，或改用「手动粘贴」贴入完整正文后重新生成。</div>'
         + '</div>';
  }
  // 降级输出优先提示（2026-12-01）：LLM 调用失败时后端会退回模板模式，
  // 正文是「原文前 N 字」的截取拼接（因原文第一行就是标题，看起来像"标题+碎片"），
  // 不是撰写结果。必须在卡片上直接标明——否则会被误判成「AI 写得越来越差」。
  // 教训：当天账户欠费，4/4 条全降级，卡片上一片空白，只有一个 12 秒 toast，白生气一场。
  if (g.degraded) {
    return '<div style="font-size:12px;margin:6px 0;padding:8px 10px;border-radius:6px;'
         + 'border:1px solid #e0a0a0;background:#fdecea;color:#a62525;">'
         + '<b>⚠️ 本条不是 AI 写的</b>：调用失败后已退回模板模式，正文为原文截取拼接，'
         + '请勿据此判断写作质量。'
         + (g.degrade_reason
             ? '<div style="margin-top:4px;color:#8a3b3b;">失败原因：' + esc(g.degrade_reason) + '</div>'
             : '')
         + '</div>';
  }
  const critical = [];
  const warning = [];
  // 数字要素对不上原文 = 硬伤，必须人工放行
  (g.fact_findings || []).forEach(f => {
    if (f.level === 'critical') critical.push('溯源：' + f.message);
    else warning.push('溯源：' + f.message);
  });
  // 兼容旧数据：只有字符串数组、没有结构化分级时按 warning 处理
  if (!(g.fact_findings || []).length && (g.fact_warnings || []).length)
    warning.push('溯源：' + g.fact_warnings.join('；'));
  if (g.format_warning) warning.push('格式：' + g.format_warning);
  if (g.fetch_warning) warning.push('素材：' + g.fetch_warning);
  // 入料问题（2026-12-03）：壳页/付费墙，或标题多条但正文只抓到第一条 —— 写作层补不出来，只能补录
  if (g.inflow_issue === 'shell_page') {
    warning.push('入料：' + (g.inflow_detail || '正文是付费墙/壳页，不是文章，请回原链接重抓'));
  } else if (g.inflow_incomplete) {
    const _miss = (g.inflow_missing || []).slice(0, 2).map(s => s.length > 28 ? s.slice(0, 28) + '…' : s);
    warning.push('入料：标题含多条新闻，正文只抓到第一条，请回原链接补抓/补录'
      + (_miss.length ? '（缺：' + _miss.join('；') + '）' : ''));
  }
  // 内容类提示（核心概念可能漏 / 观点过于靠后）——只给人工核对，不自动改
  if (g.content_warning) warning.push('内容：' + g.content_warning);
  if (!critical.length && !warning.length && !g.format_fixed) return '';

  let html = '<div style="font-size:12px;margin:6px 0;padding:6px 8px;border-radius:6px;'
           + 'border:1px solid #f0c0c0;background:#fff3f3;color:#c0392b;">';
  if (critical.length) {
    html += '<div><b>已拦截：数字要素在原文中找不到依据，导出前须人工核对。</b></div>'
          + critical.map(esc).join('<br>')
          + `<div style="margin-top:6px;"><button class="btn small primary" `
          + `onclick="releaseGate(${i})">${g.gate_released ? '✓ 已放行（点击撤销）' : '确认放行'}</button></div>`;
  }
  if (warning.length) {
    html += (critical.length ? '<div style="margin-top:6px;"><b>以下为提示，不拦截：</b></div>' : '')
          + '<div style="' + (critical.length ? '' : '') + '">' + warning.map(esc).join('<br>') + '</div>';
  }
  if (g.format_fixed && !warning.length && !critical.length) {
    html = '<div style="font-size:12px;margin:6px 0;padding:6px 8px;border-radius:6px;'
         + 'border:1px solid #d0e6d0;background:#f4faf4;color:#2f7a3d;">已自动修复：'
         + esc(g.format_fixed) + '</div>';
  }
  return html + '</div>';
}

/* 一键复制：标准格式（对齐真实舆情日报单条版式）
    报道类：【地区/主体：事件】据来源报道，正文（换行）链接
    评述类：【媒体名评述/刊文：事件】据来源发表评论性文章称，正文（换行）链接
    链接与正文之间不空行；来源名去「头条号」前缀；标题去重复的「媒体名评述：」前缀 */
function _copyTextOf(g, i) {
  const ta = $(`textarea[data-i="${i}"]`);
  const summary = (ta ? ta.value : g.summary) || '';   // 读取 textarea 实时值（手动润色后）
  const isComment = g.article_type === '评述类';
  const type = isComment ? '评述' : '报道';
  const src = g.source || '';
  const rawTitle = _editedTitle(g, i);                  // 人工编辑后的标题
  const title = _cleanTitle(rawTitle, src, type);
  // 括号：评述类带媒体名+类别，报道类只包纯标题；报纸/电子报类用「刊文」
  let head;
  if (isComment) {
    const name = _cleanSourceName(src);
    // 类别词以后端 title_kind 为准（后端已算定），前端不再重复判媒体表，
    // 彻底避免「前后端各维护一份、改一处忘另一处」的不一致（2026-11-30 元规则3）
    const kind = g.title_kind || _pickKind(name, rawTitle, src);
    head = title ? `【${name}${kind}：${title}】` : `【${name}${kind}】`;
  } else {
    head = title ? `【${title}】` : '【新闻】';
  }
  // 正文：摘要本身已含「据XX报道/评述」，不重复加前缀
  const body = summary;
  const url = _cleanUrl(g.url || '');
  const tail = url ? `\n${url}` : '';   // 文字与链接之间不空行
  return `${head}${body}${tail}`;
}
/* 来源名清洗：去掉「头条号」前缀及其包裹的引号，仅保留媒体名（头条号"九派教育" → 九派教育） */
function _cleanSourceName(src) {
  let s = (src || '').trim();
  s = s.replace(/^头条号/, '').trim();            // 去「头条号」
  s = s.replace(/^[“"']|[”"']$/g, '').trim();      // 去包裹引号
  // 防御：若清洗后仍是裸平台名"今日头条"，说明未识别到具体媒体，
  // 回退为"头条号"（明确表达"来源是头条平台聚合、未识别具体账号"），不伪造具体媒体名。
  if (s === '今日头条') {
    return '头条号';
  }
  return s || (src || '');
}
/* 媒体名 → 标题类别词（刊文/评述）。
   ⚠️ 2026-11-30：这张表**只用于历史数据的兜底渲染**——新生成的结果一律带
   `title_kind`（后端已算定），前端优先用它。因此这张表**不再需要与后端同步**，
   后端改判断逻辑时不必再动这里（消除了原先"改一处须改另一处"的脆弱点）。 */
const _MEDIA_CATEGORY = {
  '经济日报': '刊文', '工人日报': '刊文', '中国青年报': '刊文', '中国教育报': '刊文',
  '人民日报': '刊文', '光明日报': '刊文',
  '中国经济网': '评述', '中国劳动保障报': '评述', '光明网': '评述', '红网': '评述',
  '新华社': '评述', '中工网': '评述', '人民网': '评述', '中国教育新闻网': '评述',
  '东南网': '评述', '四川在线': '评述', '第一财经': '评述', '瞭望': '评述',
  '央广网': '评述', '新京报': '评述',
};
/* 类别词判定：① 发布平台是社交平台→评述 → ② 标题已有类别词 → ③ 语料映射表 → ④ 通用正则兜底
   2026-11-30：平台优先于媒体名，修「头条号"宁波晚报"→刊文」与正文社媒口径打架的问题 */
function _pickKind(name, title, rawSrc) {
  const SOCIAL = ['头条号','公众号','微信','微博','网易号','百家号','搜狐号','企鹅号',
                  '自媒体','客户端','抖音','快手','知乎','小红书','澎湃号','大风号','一点号'];
  if (SOCIAL.some(k => (rawSrc || '').includes(k))) return '评述';
  const m = (title || '').match(/^[^：]{2,12}?(刊文|评述|评论|网评|人民时评|谈)：/);
  if (m) return m[1];
  if (name && _MEDIA_CATEGORY[name]) return _MEDIA_CATEGORY[name];
  return /日报|报$|刊|电子报/.test(name || '') ? '刊文' : '评述';
}
/* 标题清洗：去掉 AI 可能加在标题前的「(头条号)媒体名评述：/评述：/报道：」等来源-类别前缀，仅留纯标题 */
/* 栏目前缀固定清单（标题中常见的「栏目/署名」前缀，须剥除以还原真实标题）。
   与 backend/generator.py 的 _COLUMN_PREFIXES 保持一致；用固定清单避免误伤正常含「：」的标题。 */
const _COLUMN_PREFIXES = [
  '专家观点：', '专家解读：', '专家视点：', '专家谈：',
  '人民时评：', '人民论坛：', '人民观点：', '人民网评：',
  '评论员：', '评论员文章：', '本报评论员：',
  '时评：', '锐评：', '快评：', '漫评：', '短评：', '社评：',
  '来论：', '随笔：', '观察：', '观察家：', '焦点：', '聚焦：',
  '透视：', '调查：', '调查手记：', '解读：', '分析：', '思考：',
  '笔谈：', '漫谈：', '纵横：', '视点：', '连线：', '深读：',
  '大家谈：', '钟声：', '和音：', '望海楼：', '新华时评：',
  '新华视点：', '三论：',
];

function _cleanTitle(title, src, type) {
  let t = (title || '').trim();
  // 剥外层【】：后端标题通常不带（由本层统一包裹），但模板模式/手工编辑可能带，防出现双括号
  if (t.startsWith('【') && t.endsWith('】') && t.indexOf('】') === t.length - 1) {
    t = t.slice(1, -1).trim();
  }
  t = t.replace(/^头条号/, '').trim();   // 去 AI 偶尔写进标题开头的「头条号」字样
  // 栏目前缀固定清单（专家观点/时评/评论员等栏目署名，须还原真实标题）
  for (const p of _COLUMN_PREFIXES) {
    if (t.startsWith(p)) { t = t.slice(p.length).trim(); break; }
  }
  const name = _cleanSourceName(src);
  const cand = [];
  if (name) cand.push(name + type + '：', name + '：');
  cand.push(type + '：', '报道：', '评述：', '评论：');
  for (const p of cand) {
    if (p && t.startsWith(p)) { t = t.slice(p.length).trim(); break; }
  }
  // 兜底：剥任意「≤15字非冒号串 + 评述/报道/刊文/评论 + ：」前缀，防 AI 标题塞多余来源
  t = t.replace(/^[^：]{1,15}(评述|报道|刊文|评论)：/, '').trim();
  return t;
}
/* 标题可编辑：粘贴时只取纯文本，避免把网页样式带进来 */
document.addEventListener('paste', function (e) {
  const el = e.target;
  if (!el || !el.classList || !el.classList.contains('title')) return;
  const t = (e.clipboardData || window.clipboardData);
  if (!t) return;
  e.preventDefault();
  const text = (t.getData('text/plain') || '').replace(/\s+/g, ' ').trim();
  document.execCommand('insertText', false, text);
});
/* 读取人工编辑后的标题（标题可编辑，复制/导出/反馈都要用编辑后的值） */
function _editedTitle(g, i) {
  const el = document.querySelector(`.title[data-ti="${i}"]`);
  const t = el ? (el.textContent || '').trim() : '';
  return t || (g.title || '');
}
/* 头条链接剥掉 app/tt_from/utm_* 等分享追踪参数，保留干净短链 */
function _cleanUrl(u) {
  if (!u) return u;
  try {
    const p = new URL(u);
    if (p.hostname.includes('toutiao.com') && p.search) p.search = '';
    return p.toString();
  } catch (e) { return u; }
}
function copyItem(i) {
  const g = state.generated[i];
  if (!g) return;
  if (g.insufficient) return toast('该条内容不足，无法复制，请先补充素材', { type: 'error' });
  if (g.gate_blocked && !g.gate_released)
    return toast('该条数字溯源未通过，请先点「确认放行」再复制', { type: 'error' });
  copyText(_copyTextOf(g, i));
}
function copyAll() {
  if (!state.generated.length) return toast('暂无生成结果');
  const blocked = state.generated.filter(g => !g.insufficient && g.gate_blocked && !g.gate_released).length;
  if (blocked) return toast(`有 ${blocked} 条数字溯源未通过且未放行，请先确认放行或改用单条复制`, { type: 'error' });
  const text = state.generated.filter(g => !g.insufficient)
    .map((g, i) => _copyTextOf(g, i)).join('\n\n');
  if (!text.trim()) return toast('没有可复制的有效条目（均为内容不足）', { type: 'error' });
  copyText(text);
}
function copyText(text) {
  const done = () => toast('已复制到剪贴板');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text));
  } else fallbackCopy(text);
}
function fallbackCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); toast('已复制到剪贴板'); }
  catch (e) { toast('复制失败，请手动选择文本', { type: 'error' }); }
  document.body.removeChild(ta);
}
function rmGenerated(i) { state.generated.splice(i, 1); renderGenerated(); }
function toggleExport(i) {
  const g = state.generated[i];
  // 闸门：未放行的拦截条目不能直接选中导出
  if (g && g.gate_blocked && !g.gate_released)
    return toast('该条数字溯源未通过，请先点「确认放行」', { type: 'error' });
  if (state.exportSel.has(i)) state.exportSel.delete(i); else state.exportSel.add(i);
  const b = $('#exp-' + i); if (b) b.textContent = state.exportSel.has(i) ? '✓ 已选导出' : '选入导出';
}
/* 人工放行：确认后该条才进入可导出清单；撤销时同步移出 */
function releaseGate(i) {
  const g = state.generated[i];
  if (!g) return;
  g.gate_released = !g.gate_released;
  if (g.gate_released) state.exportSel.add(i);
  else state.exportSel.delete(i);
  renderGenerated();
  toast(g.gate_released ? '已放行，可导出（审核记录会随文档带出）' : '已撤销放行');
}
async function submitFeedback(i) {
  const g = state.generated[i];
  const edited = $(`textarea[data-i="${i}"]`).value;
  const editedTitle = _editedTitle(g, i);
  const titleChanged = editedTitle !== (g.original_title || g.title);
  if (edited === g.original_summary && !titleChanged) return toast('未检测到修改');
  try {
    const d = await api('/api/feedback', 'POST', {
      original_title: g.original_title || g.title, original_summary: g.original_summary,
      revised_title: editedTitle, revised_summary: edited,
      article_type: g.article_type, source: g.source, topic: '高校毕业生就业',
    });
    toast(d.success ? `已学习 ${d.rules.length} 条规则（${g.article_type}）` : d.message);
    g.original_summary = edited; g.summary = edited;
    g.original_title = editedTitle; g.title = editedTitle;
  } catch (e) { toast('反馈失败：' + e.message, { type: 'error' }); }
}

/* ===== 反馈历史 ===== */
async function loadFeedback() {
  try {
    const d = await api('/api/feedback?limit=50');
    $('#fb-history').innerHTML = d.history.length ? d.history.map(h => `
      <div class="card">
        <div class="meta"><span class="tag ${tagCls(h._type)}">${h._type}</span> · ${h.timestamp}</div>
        <div class="body">${esc((h.rules || []).join('；'))}</div>
      </div>`).join('') : '<div class="note">暂无反馈记录。在「生成结果」中编辑摘要并提交即可学习。</div>';
  } catch (e) { $('#fb-history').innerHTML = '<div class="note">加载失败：' + e.message + '</div>'; }
}

/* ===== 导出 ===== */
$('#exp-btn').addEventListener('click', async () => {
  // 只取勾选条目，并读取 textarea 实时值（手动润色后）
  const selIdx = state.generated.map((_, i) => i).filter(i => state.exportSel.has(i));
  if (!selIdx.length) return toast('请先在生成结果中勾选导出条目', { type: 'error' });
  // 闸门复查：即使选中状态被意外写入，未放行的拦截条目也不得导出
  const blocked = selIdx.filter(i => state.generated[i].gate_blocked && !state.generated[i].gate_released);
  if (blocked.length) return toast(`有 ${blocked.length} 条数字溯源未通过且未放行，请先在结果卡片中确认`, { type: 'error' });
  const items = selIdx.map(i => {
    const g = state.generated[i];
    const ta = $(`textarea[data-i="${i}"]`);
    const summary = ta ? ta.value : g.summary;
    const title = _editedTitle(g, i);      // 标题也可编辑，取编辑后的值
    g.summary = summary; g.title = title;   // 同步内存，保证导出/反馈一致
    return {
      title: title, summary, source: g.source, url: g.url, article_type: g.article_type,
      fact_warnings: g.fact_warnings, format_warning: g.format_warning,
      format_fixed: g.format_fixed, gate_blocked: g.gate_blocked,
      gate_released: g.gate_released,
    };
  });
  $('#exp-btn').disabled = true;
  try {
    const d = await api('/api/export/docx', 'POST', {
      items,
      issue_no: $('#exp-issue').value || undefined,
      date: $('#exp-date').value || undefined,
      keywords: $('#exp-keywords').value || undefined,
      abstract: $('#exp-abstract').value || undefined,
    });
    $('#exp-result').innerHTML = `已生成：<a href="${d.url}" target="_blank">${d.filename}</a>（点击下载）`;
    toast('整期简报导出成功');
  } catch (e) { $('#exp-result').textContent = '导出失败：' + e.message; toast('导出失败：' + e.message, { type: 'error' }); }
  finally { $('#exp-btn').disabled = false; }
});

async function exportOne(i) {
  const g = state.generated[i];
  if (!g) return;
  if (g.gate_blocked && !g.gate_released)
    return toast('该条数字溯源未通过，请先点「确认放行」再导出', { type: 'error' });
  const ta = $(`textarea[data-i="${i}"]`);
  const summary = ta ? ta.value : g.summary;   // 读取 textarea 实时值（手动润色后）
  const title = _editedTitle(g, i);             // 标题也已可编辑，取编辑后的值
  g.summary = summary; g.title = title;
  try {
    const d = await api('/api/export/item', 'POST', {
      title: title, summary: summary, source: g.source, url: g.url, article_type: g.article_type,
      fact_warnings: g.fact_warnings, format_warning: g.format_warning,
      format_fixed: g.format_fixed, gate_blocked: g.gate_blocked,
      gate_released: g.gate_released,
    });
    toast('已导出：' + d.filename);
    window.open(d.url, '_blank');
  } catch (e) { toast('单条导出失败：' + e.message, { type: 'error' }); }
}

/* ===== 记忆（近一周）===== */
async function loadMemory() {
  const f = $('#mem-filter').value;
  const kw = $('#mem-search').value.trim();
  try {
    const d = await api(`/api/memory?days=7&type=${encodeURIComponent(f)}&keyword=${encodeURIComponent(kw)}`);
    state.memoryItems = d.items;
    $('#mem-count').textContent = d.stats.total;
    const s = d.stats;
    const srcs = (s.top_sources || []).map(x => `${x.source} ${x.count}`).join('、');
    $('#mem-summary').textContent = `近一周共 ${s.total} 条（报道 ${s.report} / 评述 ${s.comment}）`
      + (srcs ? `；主要来源：${srcs}` : '；暂无来源统计');
    $('#mem-list').innerHTML = d.items.length ? d.items.map(it => `
      <div class="card">
        <div class="meta"><span class="tag ${tagCls(it.article_type)}">${it.article_type || '—'}</span> · ${it.kind === 'generate' ? 'AI 生成' : '采集'} · ${it.ts}</div>
        <div class="title">${esc(it.title || it.summary.slice(0, 40))}</div>
        <div class="body">${esc(it.summary.slice(0, 200))}${it.summary.length > 200 ? '…' : ''}</div>
        <div class="meta">来源：${esc(it.source || '—')}${it.url ? (' · ' + esc(it.url)) : ''}</div>
        <div class="actions">
          <button class="btn small" onclick="restoreMemory('${it.id}')">恢复到素材篮</button>
          ${it.url ? `<a class="btn small" href="${esc(it.url)}" target="_blank">打开原文</a>` : ''}
        </div>
      </div>`).join('') : '<div class="note">近一周还没有记忆。去「素材采集」或「生成结果」处理内容，系统会自动记忆（仅保留近 7 天）。</div>';
  } catch (e) { $('#mem-list').innerHTML = '<div class="note">加载失败：' + e.message + '</div>'; }
}

function restoreMemory(id) {
  const it = state.memoryItems.find(x => x.id === id);
  if (!it) return;
  addToBasket({ title: it.title, content: it.summary, source: it.source, url: it.url,
                article_type: it.article_type || '报道类', confidence: 1 });
  toast('已恢复到素材篮');
  $('.tab[data-tab="collect"]').click();
}

let _memTimer;
$('#mem-filter').addEventListener('change', loadMemory);
$('#mem-search').addEventListener('input', () => { clearTimeout(_memTimer); _memTimer = setTimeout(loadMemory, 300); });
$('#mem-clean').addEventListener('click', async () => {
  try {
    const d = await api('/api/memory/cleanup', 'POST', { days: 7 });
    toast(`已清理 ${d.removed} 条更早内容，保留近一周 ${d.remaining} 条`);
    loadMemory();
  } catch (e) { toast('清理失败：' + e.message, { type: 'error' }); }
});

$('#set-api').addEventListener('click', () => {
  const cur = localStorage.getItem('api_base') || 'http://localhost:8000';
  const v = prompt('后端地址（本地部署留空，云端部署可填 http://localhost:8000）：', cur);
  if (v !== null) { localStorage.setItem('api_base', v.trim()); location.reload(); }
});

/* ===== 一键清除填写栏 ===== */
const CLEAR_GROUPS = {
  url: ['#url-input'],
  search: ['#search-kw'],
  paste: ['#paste-title', '#paste-url', '#paste-content', '#paste-source'],
  export: ['#exp-issue', '#exp-date', '#exp-keywords', '#exp-abstract'],
  'mem-search': ['#mem-search'],
};
const CLEAR_LABEL = { url: '网址栏', search: '搜索栏', paste: '手动粘贴栏', export: '导出字段', 'mem-search': '记忆搜索框' };
$$('.clear-btn').forEach(btn => btn.addEventListener('click', () => {
  const group = btn.dataset.clear;
  const ids = CLEAR_GROUPS[group] || [];
  let n = 0;
  ids.forEach(sel => {
    const el = $(sel);
    if (el && el.value !== '') { el.value = ''; n++; }
  });
  if (group === 'url') { const r = $('#url-result'); if (r) r.textContent = ''; }  // 同时清掉上次的抓取结果提示
  if (n > 0) toast('已清空' + (CLEAR_LABEL[group] || '填写栏'));
}));

/* ===== 工具 ===== */
function esc(s) { return (s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function tagCls(t) { return t === '评述类' ? 'comment' : (t === '报道类' ? 'report' : 'mixed'); }
/* 导出处期数/日期默认预填今天，减少遗漏（仅当用户未手动填写时） */
function prefillExportDate() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  if (!$('#exp-issue').value) $('#exp-issue').value = `${y}${m}${day}`;
  if (!$('#exp-date').value) $('#exp-date').value = `${y}年${Number(d.getMonth() + 1)}月${d.getDate()}日`;
}

/* ===== 启动 ===== */
(async function init() {
  try {
    const h = await api('/api/health');
    const pill = $('#status-pill');
    if (h.qwen_available) { pill.textContent = '● 通义千问已连接'; pill.classList.add('ok'); }
    else { pill.textContent = '● 模板模式（未配置 Key）'; pill.classList.add('warn'); }
  } catch (e) {
    $('#status-pill').textContent = '● 后端未连接'; $('#status-pill').classList.add('warn');
  }
  loadOverview();
  loadMemory();  // 预载近一周记忆徽标
  prefillExportDate();  // 导出期数/日期预填今天

  // 深度链接：?url=xxx 打开即填入链接，?autostart=1 自动开始抓取（实现「双击网址直接弹开」）
  const params = new URLSearchParams(location.search);
  const du = params.get('url');
  if (du) {
    $('#url-input').value = decodeURIComponent(du);
    if (params.get('autostart')) {
      setTimeout(() => { const b = $('#url-btn'); if (b) b.click(); }, 400);
    }
  }
})();
