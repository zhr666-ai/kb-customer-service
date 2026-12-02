import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { navigate } from '../router.js';
import { icon } from '../components/icons.js';
import { spinnerHtml } from '../components/spinner.js';
import { toast } from '../components/toast.js';
import { getState } from '../store.js';
import { escapeHtml, formatTime, truncate } from '../utils.js';

let knowledge = [];
let tickets = [];
let analytics = null;
let gaps = [];
let ticketsError = '';
let loading = true;
let error = '';

function statCard(label, value, foot) {
  return `
    <div class="stat-card">
      <div class="stat-label">${escapeHtml(label)}</div>
      <div class="stat-value">${escapeHtml(String(value))}</div>
      <div class="stat-foot">${escapeHtml(foot)}</div>
    </div>
  `;
}

function percent(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function categoryRows() {
  const counts = new Map();
  knowledge.filter((item) => item.enabled).forEach((item) => {
    counts.set(item.category, (counts.get(item.category) || 0) + 1);
  });
  const entries = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6);
  if (!entries.length) return '<div class="empty-state"><span>暂无已启用的知识条目</span></div>';
  const max = Math.max(...entries.map((entry) => entry[1]));
  return `<div class="bar-list">${entries.map(([name, count]) => `
    <div class="bar-row">
      <span title="${escapeHtml(name)}">${escapeHtml(truncate(name, 10))}</span>
      <span class="bar-track"><span class="bar-fill" style="width:${(count / max) * 100}%"></span></span>
      <span>${count}</span>
    </div>
  `).join('')}</div>`;
}

function recentRows() {
  const sessions = [...getState().sessions].sort((a, b) =>
    new Date(b.updatedAt) - new Date(a.updatedAt)
  ).slice(0, 5);
  if (!sessions.length) {
    return '<div class="empty-state"><span>还没有会话记录</span><span>去对话工作台开始一次咨询吧。</span></div>';
  }
  return `<ul class="recent-list">${sessions.map((session) => {
    const last = session.messages[session.messages.length - 1];
    return `
      <li class="recent-item">
        <div>
          <strong>${escapeHtml(session.title)}</strong>
          <small>${escapeHtml(last ? truncate(last.content, 42) : '暂无消息')}</small>
        </div>
        <span class="field-hint">${escapeHtml(formatTime(session.updatedAt))}</span>
      </li>
    `;
  }).join('')}</ul>`;
}

function ticketRows() {
  if (ticketsError) {
    return `<div class="empty-state"><span>工单加载失败</span><span>${escapeHtml(ticketsError)}</span></div>`;
  }
  if (!tickets.length) {
    return '<div class="empty-state"><span>暂无人工工单</span><span>用户输入“转人工”或“投诉”后会在这里出现。</span></div>';
  }
  return `<ul class="recent-list">${tickets.slice(0, 5).map((ticket) => `
    <li class="recent-item">
      <div>
        <strong>${escapeHtml(ticket.id)}</strong>
        <small>${escapeHtml(truncate(ticket.reason || '', 42))}</small>
      </div>
      <div style="text-align:right">
        <span class="badge ${ticket.priority === 'high' ? 'badge-danger' : 'badge-info'}">${ticket.priority === 'high' ? '高优先级' : '普通'}</span>
        <div class="field-hint">${escapeHtml(formatTime(ticket.created_at))}</div>
      </div>
    </li>
  `).join('')}</ul>`;
}

function gapRows() {
  if (!gaps.length) {
    return '<div class="empty-state"><span>暂无未命中问句</span><span>智能客服兜底时会自动记录，用于反哺知识库。</span></div>';
  }
  return `<ul class="gap-list">${gaps.slice(0, 6).map((item) => `
    <li class="gap-item">
      <div class="gap-main">
        <strong>${escapeHtml(truncate(item.query, 30))}</strong>
        <small>${escapeHtml(String(item.count))} 次 · 最近 ${escapeHtml(formatTime(item.last_seen))}</small>
      </div>
      <button class="btn btn-sm" type="button" data-gap="${escapeHtml(item.query)}">补进知识库</button>
    </li>
  `).join('')}</ul>`;
}

function qualityRows() {
  const snap = analytics;
  if (!snap) return '<div class="empty-state"><span>暂无指标</span></div>';
  const csat = snap.csat || {};
  const rows = [
    ['问答总量', String(snap.queries ?? 0), '本次服务运行累计'],
    ['命中率', percent(snap.hit_rate), `${snap.matched ?? 0} 次命中知识库`],
    ['满意度', percent(csat.rate), `${csat.up ?? 0} 好评 · ${csat.down ?? 0} 差评`],
    ['转人工率', percent(snap.handoff_rate), `${snap.handoff ?? 0} 次转接`],
  ];
  return `<div class="quality-grid">${rows.map(([label, value, foot]) => `
    <div class="quality-item">
      <span class="field-hint">${escapeHtml(label)}</span>
      <strong>${escapeHtml(value)}</strong>
      <small>${escapeHtml(foot)}</small>
    </div>
  `).join('')}</div>`;
}

function renderBody(root) {
  const target = root.querySelector('#dashboard-body');
  if (!target) return;
  if (loading) {
    target.innerHTML = `
      <div class="loading-row">${spinnerHtml('正在加载统计数据…')}</div>
      <div class="dashboard-grid">${statCard('知识条目', '…', '加载中')}${statCard('注册用户', '…', '加载中')}${statCard('商品', '…', '加载中')}${statCard('命中率', '…', '加载中')}${statCard('满意度', '…', '加载中')}${statCard('人工会话', '…', '加载中')}</div>
    `;
    return;
  }
  if (error) {
    target.innerHTML = `
      <div class="alert alert-error">
        <span>${escapeHtml(error)}</span>
        <button class="btn btn-sm" type="button" id="dashboard-retry">重试</button>
      </div>
    `;
    return;
  }
  const enabled = knowledge.filter((item) => item.enabled).length;
  const live = analytics?.live || { waiting: 0, active: 0, unread: 0 };
  const csat = analytics?.csat || { rate: 0, up: 0, down: 0 };
  const db = analytics?.database || {};
  target.innerHTML = `
    <div class="dashboard-grid">
      ${statCard('知识条目', knowledge.length, `已启用 ${enabled} 条`)}
      ${statCard('注册用户', db.users ?? 0, 'SQLite users 表')}
      ${statCard('商品', db.products ?? 0, '支持增删改查')}
      ${statCard('命中率', percent(analytics?.hit_rate), `问答 ${analytics?.queries ?? 0} 次`)}
      ${statCard('满意度', percent(csat.rate), `${csat.up ?? 0} 好评 / ${csat.down ?? 0} 差评`)}
      ${statCard('人工会话', (live.waiting || 0) + (live.active || 0), `排队 ${live.waiting || 0} · 服务中 ${live.active || 0}`)}
    </div>
    <div class="dashboard-columns">
      <section class="card">
        <div class="card-header"><strong>知识盲区</strong><span class="badge">未命中问句</span></div>
        <div class="card-body">${gapRows()}</div>
      </section>
      <section class="card">
        <div class="card-header"><strong>服务质量</strong><span class="badge">本次运行</span></div>
        <div class="card-body">${qualityRows()}</div>
      </section>
    </div>
    <div class="dashboard-columns" style="margin-top:16px">
      <section class="card">
        <div class="card-header"><strong>各分类知识分布</strong><span class="badge">已启用</span></div>
        <div class="card-body">${categoryRows()}</div>
      </section>
      <section class="card">
        <div class="card-header"><strong>最近会话</strong><span class="badge">最近 5 条</span></div>
        <div class="card-body">${recentRows()}</div>
      </section>
    </div>
    <section class="card" style="margin-top:16px">
      <div class="card-header"><strong>最近人工工单</strong><span class="badge">最近 5 条</span></div>
      <div class="card-body">${ticketRows()}</div>
    </section>
  `;
}

async function load(root) {
  loading = true;
  error = '';
  ticketsError = '';
  renderBody(root);
  try {
    knowledge = await api.listKnowledge();
  } catch (err) {
    error = err.message;
  }
  const [ticketResult, analyticsResult, gapResult] = await Promise.allSettled([
    api.listTickets(), api.analytics(), api.listGaps(8),
  ]);
  if (ticketResult.status === 'fulfilled') {
    const data = ticketResult.value;
    tickets = Array.isArray(data.items) ? data.items : [];
  } else {
    tickets = [];
    ticketsError = ticketResult.reason?.message || '工单加载失败';
  }
  analytics = analyticsResult.status === 'fulfilled' ? analyticsResult.value : null;
  gaps = gapResult.status === 'fulfilled' && Array.isArray(gapResult.value.items)
    ? gapResult.value.items
    : [];
  loading = false;
  renderBody(root);
}

async function copyGap(question) {
  try {
    sessionStorage.setItem('kb:prefill-gap', question);
  } catch (_) {
    toast(`请手动复制问句：${question}`, 'info');
    return;
  }
  navigate('/knowledge');
}

export function render() {
  const root = getPageRoot();
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>数据概览</h1>
        <p>查看问答命中、满意度、人工会话与知识盲区，定位知识库需要补的内容。</p>
      </div>
      <button class="btn" type="button" id="dashboard-refresh">${icon('refresh')}<span>刷新</span></button>
    </div>
    <div id="dashboard-body"></div>
  `;
  root.querySelector('#dashboard-refresh')?.addEventListener('click', () => load(root));
  if (!root.dataset.dashboardBound) {
    root.dataset.dashboardBound = '1';
    root.addEventListener('click', (event) => {
      if (event.target.closest('#dashboard-retry')) {
        load(root);
        return;
      }
      const gapButton = event.target.closest('[data-gap]');
      if (gapButton) copyGap(gapButton.dataset.gap);
    });
  }
  load(root);
}
