import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { confirmDialog } from '../components/confirm.js';
import { toast } from '../components/toast.js';
import { spinnerHtml } from '../components/spinner.js';
import { icon } from '../components/icons.js';
import { escapeHtml, formatClock, truncate } from '../utils.js';

const AGENT_KEY = 'kb-customer-service:agent-name';
const STATUS_LABELS = { waiting: '排队中', active: '服务中', closed: '已结束' };
const FILTERS = [
  { key: 'waiting', label: '排队' },
  { key: 'active', label: '服务中' },
  { key: 'closed', label: '已结束' },
  { key: '', label: '全部' },
];

let sessions = [];
let stats = { waiting: 0, active: 0, closed: 0, unread: 0 };
let activeId = null;
let filter = 'waiting';
let loading = true;
let error = '';
let feed = { version: 0, stopped: true, timer: null };
let listTimer = null;

function agentName() {
  try {
    return localStorage.getItem(AGENT_KEY) || '坐席';
  } catch (_) {
    return '坐席';
  }
}

function setAgentName(name) {
  try {
    localStorage.setItem(AGENT_KEY, name);
  } catch (_) {
    // 忽略存储失败
  }
}

function isoTime(ts) {
  return new Date(Number(ts || 0) * 1000).toISOString();
}

function activeSession() {
  return sessions.find((item) => item.session_id === activeId) || null;
}

function renderStats(root) {
  const target = root.querySelector('#live-stats');
  if (!target) return;
  target.innerHTML = `
    <span class="live-stat is-waiting">排队 ${stats.waiting}</span>
    <span class="live-stat is-active">服务中 ${stats.active}</span>
    <span class="live-stat">未读 ${stats.unread}</span>
  `;
}

function renderFilters(root) {
  const target = root.querySelector('#live-filters');
  if (!target) return;
  target.innerHTML = FILTERS.map((item) => `
    <button type="button" data-filter="${item.key}"
            class="chip${filter === item.key ? ' is-active' : ''}">${item.label}</button>
  `).join('');
}

function renderList(root) {
  const target = root.querySelector('#live-list');
  if (!target) return;
  if (loading) {
    target.innerHTML = `<div class="loading-row">${spinnerHtml('正在加载会话…')}</div>`;
    return;
  }
  if (error) {
    target.innerHTML = `<div class="empty-state"><span>加载失败</span><span>${escapeHtml(error)}</span></div>`;
    return;
  }
  const items = sessions.filter((item) => !filter || item.status === filter);
  if (!items.length) {
    target.innerHTML = `<div class="empty-state"><span>暂无${filter ? STATUS_LABELS[filter] : ''}会话</span><span>访客点击「转人工」后会出现在这里。</span></div>`;
    return;
  }
  target.innerHTML = items.map((item) => `
    <button type="button" class="live-item${item.session_id === activeId ? ' is-active' : ''}"
            data-session="${escapeHtml(item.session_id)}">
      <span class="live-item-top">
        <strong>${escapeHtml(truncate(item.session_id.replace(/^session-/, ''), 12))}</strong>
        <span class="live-badge is-${item.status}">${STATUS_LABELS[item.status] || item.status}</span>
        ${item.unread ? `<span class="live-unread">${item.unread}</span>` : ''}
      </span>
      <span class="live-item-body">${escapeHtml(truncate(item.last_text || item.reason || '暂无消息', 34))}</span>
      <span class="live-item-foot">
        <span>${escapeHtml(item.agent || '未接入')}</span>
        <span>${item.status === 'waiting' ? `等待 ${item.waited_seconds}s` : formatClock(item.updated_at)}</span>
      </span>
    </button>
  `).join('');
}

function messageHtml(item) {
  if (item.role === 'system') {
    return `<div class="live-system">${escapeHtml(item.text)}</div>`;
  }
  const mine = item.role === 'agent';
  return `
    <div class="live-msg${mine ? ' is-agent' : ''}">
      <span class="live-msg-avatar">${mine ? '席' : '客'}</span>
      <span class="live-msg-body">
        <span class="live-msg-bubble">${escapeHtml(item.text)}</span>
        <span class="live-msg-time">${escapeHtml(formatClock(item.ts ? isoTime(item.ts) : ''))}</span>
      </span>
    </div>
  `;
}

function renderMessages(root) {
  const target = root.querySelector('#live-messages');
  if (!target) return;
  const session = activeSession();
  if (!session) {
    target.innerHTML = '<div class="empty-state"><span>选择左侧会话开始服务</span></div>';
    return;
  }
  const messages = session.messages || [];
  if (!messages.length) {
    target.innerHTML = `<div class="loading-row">${spinnerHtml('正在拉取会话消息…')}</div>`;
    return;
  }
  target.innerHTML = messages.map(messageHtml).join('');
  target.scrollTop = target.scrollHeight;
}

function renderPanel(root) {
  const session = activeSession();
  const head = root.querySelector('#live-panel-head');
  const form = root.querySelector('#live-form');
  const input = root.querySelector('#live-input');
  if (!head) return;
  if (!session) {
    head.innerHTML = '<div><strong>人工坐席工作台</strong><span class="field-hint">从左侧选择一条会话</span></div>';
    if (form) form.hidden = true;
    return;
  }
  head.innerHTML = `
    <div>
      <strong>会话 ${escapeHtml(truncate(session.session_id.replace(/^session-/, ''), 16))}</strong>
      <span class="field-hint">
        <span class="live-badge is-${session.status}">${STATUS_LABELS[session.status] || session.status}</span>
        ${session.reason ? ` · ${escapeHtml(session.reason)}` : ''}
        ${session.agent ? ` · ${escapeHtml(session.agent)}` : ''}
      </span>
    </div>
    <div class="live-panel-actions">
      ${session.status === 'waiting' ? `<button class="btn btn-sm btn-primary" type="button" id="live-claim">${icon('check')}接入会话</button>` : ''}
      ${session.status !== 'closed' ? `<button class="btn btn-sm" type="button" id="live-close">结束会话</button>` : ''}
    </div>
  `;
  if (form) {
    form.hidden = session.status !== 'active';
  }
  if (input && session.status === 'active') input.placeholder = '输入回复内容，Enter 发送，Shift+Enter 换行';
  renderMessages(root);
}

function renderAll(root) {
  renderStats(root);
  renderFilters(root);
  renderList(root);
  renderPanel(root);
}

// ---- 数据 --------------------------------------------------------
async function loadSessions(root) {
  try {
    const data = await api.liveSessions();
    sessions = Array.isArray(data.items) ? data.items : [];
    stats = data.stats || stats;
    error = '';
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    if (root.isConnected) renderAll(root);
  }
}

function stopFeed() {
  feed.stopped = true;
  clearTimeout(feed.timer);
  feed.timer = null;
}

function startFeed(root, sessionId) {
  stopFeed();
  feed = { version: 0, stopped: false, timer: null };
  const loop = async () => {
    if (feed.stopped) return;
    try {
      const data = await api.liveFeed(sessionId, feed.version);
      if (feed.stopped) return;
      const target = sessions.find((item) => item.session_id === sessionId);
      if (target) {
        target.status = data.status;
        target.agent = data.agent;
        target.version = data.version;
        target.unread = 0;
        if (!target.messages) target.messages = [];
        (data.messages || []).forEach((item) => target.messages.push(item));
        if (!target.last_text && data.messages?.length) {
          target.last_text = data.messages[data.messages.length - 1].text;
        }
      }
      feed.version = Math.max(feed.version, Number(data.version) || 0);
      if (root.isConnected && activeId === sessionId) renderPanel(root);
      if (data.status === 'closed') {
        stopFeed();
        loadSessions(root);
        return;
      }
    } catch (err) {
      if ([400, 403, 404].includes(err.status)) {
        stopFeed();
        return;
      }
    }
    feed.timer = setTimeout(loop, 400);
  };
  loop();
}

function selectSession(root, sessionId) {
  if (activeId === sessionId) return;
  activeId = sessionId;
  const target = sessions.find((item) => item.session_id === sessionId);
  if (target) {
    target.messages = [];
    target.unread = 0;
  }
  renderAll(root);
  if (target) startFeed(root, sessionId);
}

// ---- 动作 --------------------------------------------------------
async function claim(root) {
  const session = activeSession();
  if (!session) return;
  try {
    const name = agentName();
    const data = await api.liveClaim(session.session_id, name);
    Object.assign(session, { status: data.status, agent: data.agent });
    toast(`已接入会话，当前坐席：${data.agent}`, 'success');
    renderAll(root);
    startFeed(root, session.session_id);
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function reply(root, text) {
  const session = activeSession();
  const content = String(text || '').trim();
  if (!session || !content) return;
  const input = root.querySelector('#live-input');
  if (input) input.value = '';
  try {
    const data = await api.liveReply(session.session_id, content, agentName());
    session.status = data.status;
    session.agent = data.agent;
    session.messages = data.messages || session.messages;
    feed.version = Math.max(feed.version, Number(data.version) || 0);
    renderPanel(root);
    renderList(root);
  } catch (err) {
    toast(err.message, 'error');
    if (input) input.value = content;
  }
}

async function closeSession(root) {
  const session = activeSession();
  if (!session) return;
  const ok = await confirmDialog({
    title: '结束会话',
    message: '结束后会话将归档，访客可重新发起人工服务。确定结束吗？',
    confirmText: '结束会话',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.liveClose(session.session_id, '坐席结束');
    toast('会话已结束');
    session.status = 'closed';
    stopFeed();
    renderAll(root);
    loadSessions(root);
  } catch (err) {
    toast(err.message, 'error');
  }
}

export function render() {
  const root = getPageRoot();
  stopFeed();
  activeId = null;
  sessions = [];
  loading = true;
  error = '';
  filter = 'waiting';

  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>人工坐席</h1>
        <p>接入访客的人工会话，实时双向对话；访客在对话页点击「转人工」后进入排队。</p>
      </div>
      <div class="live-agent-name">
        <label class="field-label" for="live-agent">坐席昵称</label>
        <input class="input" id="live-agent" maxlength="16" value="${escapeHtml(agentName())}" />
      </div>
    </div>
    <div class="live-console">
      <aside class="live-queue card">
        <div class="live-queue-head">
          <strong>会话队列</strong>
          <div id="live-stats" class="live-stats"></div>
        </div>
        <div class="live-filters" id="live-filters"></div>
        <div class="live-list" id="live-list"></div>
      </aside>
      <section class="live-panel card">
        <header class="live-panel-head" id="live-panel-head"></header>
        <div class="live-messages" id="live-messages"></div>
        <form class="live-form" id="live-form" hidden>
          <textarea class="input" id="live-input" rows="2" maxlength="500"
                    placeholder="输入回复内容，Enter 发送，Shift+Enter 换行"></textarea>
          <button class="btn btn-primary" type="submit">${icon('send')}发送</button>
        </form>
      </section>
    </div>
  `;

  root.querySelector('#live-agent')?.addEventListener('change', (event) => {
    const value = String(event.target.value || '').trim().slice(0, 16) || '坐席';
    setAgentName(value);
    event.target.value = value;
    toast(`坐席昵称已设为 ${value}`);
  });

  root.querySelector('#live-filters')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-filter]');
    if (!button) return;
    filter = button.dataset.filter;
    renderFilters(root);
    renderList(root);
  });

  root.querySelector('#live-list')?.addEventListener('click', (event) => {
    const item = event.target.closest('[data-session]');
    if (item) selectSession(root, item.dataset.session);
  });

  root.querySelector('#live-panel-head')?.addEventListener('click', (event) => {
    if (event.target.closest('#live-claim')) claim(root);
    if (event.target.closest('#live-close')) closeSession(root);
  });

  root.querySelector('#live-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    reply(root, root.querySelector('#live-input')?.value || '');
  });

  root.querySelector('#live-input')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      root.querySelector('#live-form')?.requestSubmit();
    }
  });

  renderAll(root);
  loadSessions(root);
  listTimer = setInterval(() => {
    if (root.isConnected) loadSessions(root);
  }, 5000);
  // 路由切换后页面被替换，定时器自行退出
  const guard = setInterval(() => {
    if (!root.isConnected) {
      clearInterval(guard);
      clearInterval(listTimer);
      stopFeed();
    }
  }, 2000);
}
