import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { confirmDialog } from '../components/confirm.js';
import { openModal } from '../components/modal.js';
import { toast } from '../components/toast.js';
import { spinnerHtml } from '../components/spinner.js';
import { icon } from '../components/icons.js';
import { navigate } from '../router.js';
import {
  ensureSession, getState, appendMessage, createSession, deleteSession,
  getSession, getVisitorId, isSessionIdle, markSessionSeen, setActiveSession, setSessionLive,
  setSessionTitle, updateMessage,
} from '../store.js';
import { escapeHtml, formatClock, truncate } from '../utils.js';

let sending = false;
let documentClickBound = false;
// 每个会话一条长轮询循环：sessionId -> { version, stopped, timer }
const watchers = new Map();

const QUICK_QUESTIONS = [
  '我的订单',
  '我的购物车',
  '怎么申请退货？',
  '物流多久能到？',
  '如何开发票？',
  '转人工',
];

const EMOJIS = ['😊', '👍', '🙏', '😅', '🎉', '🤝', '💡', '✅'];

const productCache = new Map();
const orderCache = new Map();
let catalogCache = [];
let catalogFetchedAt = 0;
const CATALOG_TTL_MS = 5 * 60 * 1000;
const PROACTIVE_KEY = 'kb-customer-service:proactive';
const PROACTIVE_COOLDOWN_MS = 24 * 60 * 60 * 1000;
let proactiveTimer = null;

function priceText(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '';
  return number.toFixed(2).replace(/\.00$/, '');
}

function productCardHtml(product) {
  if (!product || !product.id) return '';
  productCache.set(product.id, product);
  const stock = Number(product.stock) || 0;
  const stateText = product.on_shelf ? (stock > 0 ? `库存 ${stock} 件` : '暂时缺货') : '已下架';
  return `
    <div class="cs-product-card">
      <img class="cs-product-thumb" src="${escapeHtml(product.image || '')}" alt="${escapeHtml(product.name)}" loading="lazy">
      <div class="cs-product-main">
        <div class="cs-product-title">
          <strong>${escapeHtml(product.name)}</strong>
          <span class="cs-product-price">¥${priceText(product.price)}</span>
        </div>
        <div class="cs-product-sub">
          <span>${escapeHtml(product.category || '商品')}</span>
          <span class="${product.on_shelf && stock > 0 ? 'is-ok' : 'is-muted'}">${stateText}</span>
        </div>
        <p>${escapeHtml(truncate(product.description || '', 54))}</p>
      </div>
      <div class="cs-product-actions">
        <button class="cs-product-add" type="button" data-add-product="${escapeHtml(product.id)}"
                ${product.on_shelf && stock > 0 ? '' : 'disabled'}>加入购物车</button>
        <button class="cs-product-detail" type="button" data-product-detail="${escapeHtml(product.id)}">查看</button>
      </div>
    </div>
  `;
}

function orderStatusClass(order) {
  const status = order.display_status || order.status;
  if (['待付款', '待发货'].includes(status)) return 'is-pending';
  if (['待收货'].includes(status)) return 'is-shipping';
  if (['已完成'].includes(status)) return 'is-done';
  if (['退款中', '已退款'].includes(status)) return 'is-refund';
  return 'is-closed';
}

function orderCardHtml(order) {
  if (!order || !order.id) return '';
  orderCache.set(order.id, order);
  const status = order.display_status || order.status || '—';
  const names = (order.items || []).slice(0, 2)
    .map((item) => `${item.name} ×${item.quantity}`).join('、');
  const more = (order.items || []).length > 2 ? ' 等' : '';
  return `
    <div class="cs-order-card is-inline">
      <div class="cs-order-thumb" aria-hidden="true">单</div>
      <div class="cs-order-info">
        <strong>订单 ${escapeHtml(order.id)}</strong>
        <span>${escapeHtml(names)}${more}</span>
        <span>¥${priceText(order.amount)} · ${escapeHtml(order.legacy ? '示例订单' : '实付金额')}</span>
      </div>
      <span class="cs-order-badge ${orderStatusClass(order)}">${escapeHtml(status)}</span>
      <button class="cs-order-link" type="button" data-order-detail="${escapeHtml(order.id)}">查看</button>
    </div>
  `;
}

function orderCardsHtml(orders) {
  const rows = Array.isArray(orders) ? orders.slice(0, 3) : [];
  if (!rows.length) return '';
  return `<div class="cs-order-list">${rows.map(orderCardHtml).join('')}</div>`;
}

async function showOrderDetail(order) {
  if (!order || !order.id) return;
  let full = order;
  try {
    full = await api.getOrder(order.id);
    orderCache.set(full.id, full);
  } catch (err) {
    toast(err.message, 'error');
    return;
  }
  const timeline = Array.isArray(full.timeline) ? full.timeline : [];
  const receiver = full.receiver || {};
  const logistics = full.logistics;
  const refund = full.refund || {};
  const invoice = full.invoice || {};
  const refundLabel = { none: '未申请', processing: '处理中', completed: '已完成', rejected: '已拒绝' }[refund.state] || '未申请';
  const invoiceLabel = { not_available: '不可开', available: '可申请', issued: '已开具' }[invoice.state] || '不可开';
  openModal({
    title: `订单 ${full.id}`,
    bodyHtml: `
      <div class="cs-order-modal">
        <div class="cs-order-modal-head">
          <span class="badge ${orderStatusClass(full) === 'is-done' ? 'badge-success' : orderStatusClass(full) === 'is-refund' ? 'badge-danger' : 'badge-primary'}">
            ${escapeHtml(full.display_status || full.status)}
          </span>
          <span>${escapeHtml(full.created_at ? new Date(full.created_at).toLocaleString('zh-CN') : '')}</span>
        </div>
        <div class="cs-order-modal-items">
          ${(full.items || []).map((item) => `
            <div class="cs-order-modal-item">
              <span>${escapeHtml(item.name)} ×${item.quantity}</span>
              <strong>¥${priceText(item.subtotal)}</strong>
            </div>
          `).join('')}
        </div>
        <dl class="cs-order-modal-facts">
          <div><dt>订单金额</dt><dd>¥${priceText(full.amount)}</dd></div>
          <div><dt>收货人</dt><dd>${escapeHtml(receiver.name || '—')} ${escapeHtml(receiver.phone || '')}</dd></div>
          <div class="is-wide"><dt>收货地址</dt><dd>${escapeHtml(receiver.address || '—')}</dd></div>
          <div><dt>物流</dt><dd>${logistics ? `${escapeHtml(logistics.carrier || '快递')} ${escapeHtml(logistics.tracking_no || '')}` : '暂无'}</dd></div>
          <div><dt>退款</dt><dd>${escapeHtml(refundLabel)}</dd></div>
          <div><dt>发票</dt><dd>${escapeHtml(invoiceLabel)}${invoice.state === 'issued' ? ` · ${escapeHtml(invoice.title || '个人')}` : ''}</dd></div>
        </dl>
        ${logistics?.latest ? `<p class="cs-order-modal-note">最新物流：${escapeHtml(logistics.latest)}</p>` : ''}
        ${refund.reason ? `<p class="cs-order-modal-note">退款原因：${escapeHtml(refund.reason)}</p>` : ''}
        <ol class="cs-order-modal-timeline">
          ${timeline.length
            ? timeline.map((event) => `
              <li><strong>${escapeHtml(event.label || event.action)}</strong>
              <span>${escapeHtml(event.created_at ? new Date(event.created_at).toLocaleString('zh-CN') : '')}${event.detail ? ` · ${escapeHtml(event.detail)}` : ''}</span></li>
            `).join('')
            : '<li class="is-empty">暂无进度记录</li>'}
        </ol>
      </div>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>关闭</button>
      <button class="btn btn-primary" type="button" data-go-orders-from-chat>去我的订单</button>
    `,
    onMount(backdrop, close) {
      backdrop.querySelector('[data-go-orders-from-chat]')?.addEventListener('click', () => {
        close();
        navigate('/orders');
      });
    },
  });
}

async function addProductToCart(root, productId, button) {
  const product = productCache.get(productId);
  if (!product || button?.disabled) return;
  if (button) {
    button.disabled = true;
    button.textContent = '加入中…';
  }
  try {
    await api.addCartItem(product.id, 1);
    toast(`已将「${product.name}」加入购物车`, 'success');
    if (button) button.textContent = '已加入';
    setTimeout(() => {
      if (button?.isConnected) {
        button.disabled = false;
        button.textContent = '加入购物车';
      }
    }, 900);
  } catch (err) {
    toast(err.message, 'error');
    if (button) {
      button.disabled = false;
      button.textContent = '加入购物车';
    }
  }
}

function showProductDetail(product) {
  if (!product) return;
  const stock = Number(product.stock) || 0;
  openModal({
    title: product.name,
    bodyHtml: `
      <div class="cs-product-modal">
        <img src="${escapeHtml(product.image || '')}" alt="${escapeHtml(product.name)}">
        <div class="cs-product-modal-info">
          <p><strong>价格</strong><span>¥${priceText(product.price)}</span></p>
          <p><strong>分类</strong><span>${escapeHtml(product.category || '')}</span></p>
          <p><strong>库存</strong><span>${stock} 件${product.on_shelf ? '' : '（已下架）'}</span></p>
          <p class="cs-product-desc">${escapeHtml(product.description || '')}</p>
        </div>
      </div>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>关闭</button>
      <button class="btn btn-primary" type="button" data-detail-add-cart="${escapeHtml(product.id)}"
              ${product.on_shelf && stock > 0 ? '' : 'disabled'}>加入购物车</button>
    `,
    onMount(backdrop) {
      backdrop.querySelector('[data-detail-add-cart]')?.addEventListener('click', (event) => {
        addProductToCart(getPageRoot(), product.id, event.currentTarget);
      });
    },
  });
}

/** 对话页顶部的在售商品横条：先让用户看到“店里有什么”。 */
function catalogTeaserHtml(items) {
  return `
    <div class="cs-catalog-head">
      <strong>在售商品</strong>
      <span>${items.length} 件</span>
      <button class="cs-catalog-all" type="button" data-catalog-all>查看全部</button>
    </div>
    <div class="cs-catalog-strip">
      ${items.slice(0, 4).map((item) => `
        <button class="cs-catalog-item" type="button" data-catalog-item="${escapeHtml(item.id)}">
          <img src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" loading="lazy">
          <span>${escapeHtml(truncate(item.name, 12))}</span>
          <strong>¥${priceText(item.price)}</strong>
        </button>
      `).join('')}
    </div>
  `;
}

async function loadCatalogTeaser(root) {
  const target = root.querySelector('#cs-catalog');
  if (!target) return;
  const fresh = catalogCache.length && Date.now() - catalogFetchedAt < CATALOG_TTL_MS;
  if (fresh) {
    target.innerHTML = catalogTeaserHtml(catalogCache);
    target.hidden = false;
    return;
  }
  try {
    const data = await api.catalog();
    catalogCache = Array.isArray(data?.items) ? data.items : [];
    catalogFetchedAt = Date.now();
    if (!catalogCache.length) return;
    const latest = root.querySelector('#cs-catalog');
    if (!latest) return;
    latest.innerHTML = catalogTeaserHtml(catalogCache);
    latest.hidden = false;
  } catch (_) {
    // 商品目录失败不能影响聊天主流程
  }
}

const TOOL_LABELS = { order: '订单查询', refund: '退款进度', invoice: '发票状态' };
const SLOT_LABELS = { order_id: '订单号' };
const LIVE_LABELS = { waiting: '排队中', active: '人工服务中', closed: '已结束' };

function isoTime(ts) {
  if (!ts) return new Date().toISOString();
  return new Date(Number(ts) * 1000).toISOString();
}

// 本地已渲染过的访客消息，避免长轮询把自己刚发的消息再追加一遍
function hasLocalEcho(sessionId, text) {
  const session = getSession(sessionId);
  if (!session) return false;
  const recent = session.messages.slice(-6);
  const echo = recent.find((item) =>
    item.role === 'user' && !item.meta?.fromServer && item.content === text
  );
  return Boolean(echo);
}

function feedbackHtml(message) {
  const meta = message.meta || {};
  if (meta.rated) {
    return `<span class="cs-rated">✓ ${meta.rated === 'up' ? '已标记有帮助' : '已记录待改进'}</span>`;
  }
  return `
    <span class="cs-feedback" data-msg="${escapeHtml(message.id)}">
      <button type="button" data-feedback="up" data-msg="${escapeHtml(message.id)}" aria-label="这个回答有帮助">👍 有用</button>
      <button type="button" data-feedback="down" data-msg="${escapeHtml(message.id)}" aria-label="这个回答没帮助">👎 没用</button>
    </span>
  `;
}

function messageHtml(message, isAdmin) {
  if (message.role === 'system') {
    return `<div class="cs-system">${escapeHtml(message.content)}</div>`;
  }
  const isUser = message.role === 'user';
  const isAgent = message.role === 'agent';
  const meta = message.meta || {};
  const badges = [];

  if (!isUser && isAdmin && meta.matched) {
    badges.push(`<span class="badge badge-primary">命中：${escapeHtml(meta.question || '')}</span>`);
    if (meta.category) badges.push(`<span class="badge">${escapeHtml(meta.category)}</span>`);
    if (typeof meta.confidence === 'number') {
      badges.push(`<span class="badge badge-info">置信度 ${meta.confidence.toFixed(2)}</span>`);
    }
  }
  if (!isUser && isAdmin && meta.needs_human) {
    badges.push('<span class="badge badge-warning">建议转人工</span>');
  }
  if (!isUser && meta.ticket_id) {
    badges.push(`<span class="badge badge-warning">工单 ${escapeHtml(meta.ticket_id)}</span>`);
  } else if (!isUser && !isAdmin && meta.needs_human) {
    badges.push('<span class="cs-handoff-tag">建议转人工</span>');
  }
  if (!isUser && isAdmin && meta.tool) {
    const suffix = meta.tool_ok === false ? '（失败）' : '';
    const label = TOOL_LABELS[meta.tool] || meta.tool;
    badges.push(`<span class="badge badge-info">工具：${escapeHtml(label)}${suffix}</span>`);
  }
  if (!isUser && isAdmin && meta.pending_slot) {
    const label = SLOT_LABELS[meta.pending_slot] || meta.pending_slot;
    badges.push(`<span class="badge">等待${escapeHtml(label)}</span>`);
  }
  if (!isUser && isAdmin && meta.llm_used) {
    badges.push('<span class="badge badge-info">AI 润色</span>');
  }
  if (meta.error) badges.push('<span class="badge badge-danger">请求失败</span>');
  if (isUser && meta.status === 'pending') badges.push('<span class="msg-status">发送中…</span>');
  if (isUser && meta.status === 'failed') {
    badges.push('<span class="msg-status is-error">发送失败</span>');
    badges.push(`<button class="msg-retry" type="button" data-retry="${escapeHtml(message.id)}">重试</button>`);
  }

  const suggestions = (meta.suggestions || []).map((text) =>
    `<button class="suggestion-chip" type="button" data-suggest="${escapeHtml(text)}">${escapeHtml(text)}</button>`
  ).join('');

  const showFeedback = !isUser && !isAgent && !meta.error && Boolean(message.content);
  const avatar = isUser ? '我' : (isAgent ? '人' : '客');
  const holderClass = isUser ? 'message-user' : (isAgent ? 'message-agent' : 'message-bot');
  const bubbleClass = meta.error ? 'bubble is-error' : (isAgent ? 'bubble is-agent' : 'bubble');

  return `
    <div class="message ${holderClass}">
      <div class="message-avatar" aria-hidden="true">${avatar}</div>
      <div class="message-content">
        <div class="${bubbleClass}">${escapeHtml(message.content)}</div>
        ${!isUser && meta.image && !meta.product
          ? `<img class="cs-answer-image" src="${escapeHtml(meta.image)}" alt="回答配图" loading="lazy">`
          : ''}
        ${!isUser ? productCardHtml(meta.product) : ''}
        ${!isUser && meta.order ? orderCardHtml(meta.order) : ''}
        ${!isUser && Array.isArray(meta.orders) && meta.orders.length ? orderCardsHtml(meta.orders) : ''}
        <div class="message-meta">
          ${isAgent ? '<span class="cs-agent-tag">人工客服</span>' : ''}
          <span>${escapeHtml(formatClock(message.time))}</span>
          ${badges.join('')}
        </div>
        ${showFeedback ? `<div class="cs-feedback-row">${feedbackHtml(message)}</div>` : ''}
        ${suggestions ? `<div class="suggestion-list">${suggestions}</div>` : ''}
      </div>
    </div>
  `;
}

function renderConversations(root) {
  const container = root.querySelector('#cs-session-list');
  if (!container) return;
  if (!getState().activeSessionId) ensureSession();
  const state = getState();
  container.innerHTML = state.sessions.map((session) => {
    const last = session.messages[session.messages.length - 1];
    const liveTag = session.live && session.live.status !== 'closed'
      ? `<span class="cs-live-tag">${LIVE_LABELS[session.live.status] || '人工'}</span>`
      : '';
    const newTag = session.isNew ? '<span class="cs-new-tag">新</span>' : '';
    return `
      <div class="conversation-item${session.id === state.activeSessionId ? ' is-active' : ''}${session.isNew ? ' is-new' : ''}"
           data-session="${escapeHtml(session.id)}" role="button" tabindex="0">
        <span class="conversation-icon">聊</span>
        <span class="conversation-main">
          <span class="conversation-title">${escapeHtml(session.title)}${newTag}${liveTag}</span>
          <span class="conversation-preview">${escapeHtml(last ? truncate(last.content, 26) : '暂无消息')}</span>
        </span>
        <button class="icon-btn conversation-delete" type="button" data-delete="${escapeHtml(session.id)}" aria-label="删除会话">
          ${icon('trash')}
        </button>
      </div>
    `;
  }).join('');
}

function renderMessages(root) {
  const container = root.querySelector('#message-list');
  if (!container) return;
  const session = ensureSession();
  const isAdmin = getState().role === 'admin';
  if (!session.messages.length) {
    container.innerHTML = `
      <div class="cs-welcome">
        <div class="cs-welcome-avatar" aria-hidden="true">客</div>
        <div class="cs-welcome-bubble">
          您好，我是惠购优选智能客服。关于订单、退换货、物流、发票等问题都可以直接问我。
          <img class="cs-welcome-image" src="assets/brand/service-hero.jpg" alt="智能客服工作场景插画" loading="lazy">
          <div class="cs-welcome-chips">
            ${QUICK_QUESTIONS.map((text) => `<button type="button" data-suggest="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join('')}
          </div>
        </div>
      </div>
    `;
    return;
  }
  container.innerHTML = session.messages.map((message) => messageHtml(message, isAdmin)).join('');
  container.scrollTop = container.scrollHeight;
}

function renderLiveBar(root) {
  const bar = root.querySelector('#cs-live-bar');
  if (!bar) return;
  const session = ensureSession();
  const live = session.live;
  if (!live) {
    bar.hidden = true;
    bar.innerHTML = '';
    return;
  }
  const text = live.status === 'waiting'
    ? '已转接人工，正在排队，客服接入后可直接对话'
    : live.status === 'active'
      ? `${live.agent ? `客服 ${live.agent}` : '人工客服'} 已接入，输入的内容将直接发送给人工客服`
      : '本次人工服务已结束，您可以继续向智能客服提问';
  bar.hidden = false;
  bar.className = `cs-live-bar is-${live.status}`;
  bar.innerHTML = `
    <span class="cs-live-dot" aria-hidden="true"></span>
    <span>${escapeHtml(text)}</span>
    ${live.status === 'closed'
      ? '<button class="cs-live-action" type="button" data-live-restart>重新转人工</button>'
      : `<button class="cs-live-action" type="button" data-live-close>${live.status === 'waiting' ? '取消排队' : '结束人工'}</button>`}
  `;
}

function renderAll(root) {
  renderConversations(root);
  renderMessages(root);
  renderLiveBar(root);
}

const PROACTIVE_QUESTIONS = ['怎么申请退货？', '物流多久能到？', '蓝牙耳机续航怎么样？'];

function proactiveKey() {
  return `${PROACTIVE_KEY}:${getState().username || 'guest'}`;
}

function proactiveVisibleRecently() {
  try {
    const stamp = Number(localStorage.getItem(proactiveKey()) || 0);
    return Number.isFinite(stamp) && Date.now() - stamp < PROACTIVE_COOLDOWN_MS;
  } catch (_) {
    return false;
  }
}

function hideProactive(root) {
  const popup = root.querySelector('#cs-proactive');
  if (popup) popup.hidden = true;
}

function showProactive(root) {
  if (!root.isConnected || document.visibilityState !== 'visible') return;
  const session = getSession(getState().activeSessionId);
  if (session && session.messages.length > 0) return;
  const popup = root.querySelector('#cs-proactive');
  if (!popup || !popup.hidden) return;
  popup.hidden = false;
  try {
    localStorage.setItem(proactiveKey(), String(Date.now()));
  } catch (_) {
    // 隐私模式下无法写入时，仅本次展示
  }
}

function scheduleProactive(root) {
  clearTimeout(proactiveTimer);
  if (proactiveVisibleRecently()) return;
  const session = getSession(getState().activeSessionId);
  if (session && session.messages.length > 0) return;
  proactiveTimer = setTimeout(() => showProactive(root), 9000);
}

function bindProactive(root) {
  root.querySelector('#cs-proactive-close')?.addEventListener('click', () => hideProactive(root));
  root.querySelector('#cs-proactive')?.addEventListener('click', (event) => {
    const chip = event.target.closest('[data-proactive-ask]');
    if (!chip) return;
    hideProactive(root);
    send(root, chip.dataset.proactiveAsk);
  });
}

function setSending(root, value) {
  sending = value;
  const button = root.querySelector('#chat-send');
  const input = root.querySelector('#chat-input');
  if (button) {
    button.disabled = value;
    button.innerHTML = value ? '<span class="spinner"></span><span>发送中</span>' : '发送';
  }
  if (input) input.readOnly = value;
}

// ---- 实时人工 ----------------------------------------------------
function stopWatchers() {
  watchers.forEach((state) => {
    state.stopped = true;
    clearTimeout(state.timer);
  });
  watchers.clear();
}

function startWatcher(root, sessionId) {
  if (watchers.has(sessionId)) return;
  const session = getSession(sessionId);
  // 游标必须持久化：刷新页面后从上次位置继续，否则会把历史消息重复追加一遍
  const state = { version: Number(session?.live?.version) || 0, stopped: false, timer: null };
  watchers.set(sessionId, state);

  const loop = async () => {
    if (state.stopped) return;
    const session = getSession(sessionId);
    const live = session?.live;
    if (!live || live.status === 'closed') {
      watchers.delete(sessionId);
      return;
    }
    try {
      const data = await api.livePoll(live.id, getVisitorId(), state.version);
      if (state.stopped) return;
      const incoming = Array.isArray(data.messages) ? data.messages : [];
      state.version = Math.max(state.version, Number(data.version) || 0);
      incoming.forEach((item) => {
        if (item.role === 'system') {
          appendMessage(sessionId, { role: 'system', content: item.text, time: isoTime(item.ts) });
          return;
        }
        if (item.role === 'visitor' && hasLocalEcho(sessionId, item.text)) {
          return;
        }
        appendMessage(sessionId, {
          role: item.role === 'agent' ? 'agent' : 'user',
          content: item.text,
          time: isoTime(item.ts),
          meta: { fromServer: true },
        });
      });
      const current = getSession(sessionId)?.live || live;
      if (current.status !== data.status || current.agent !== data.agent
          || Number(current.version) !== state.version) {
        setSessionLive(sessionId, {
          ...current, status: data.status, agent: data.agent, version: state.version,
        });
      }
      if (root.isConnected && (incoming.length || current.status !== data.status)) {
        renderAll(root);
      }
      if (data.status === 'closed') {
        watchers.delete(sessionId);
        return;
      }
    } catch (error) {
      if ([400, 403, 404].includes(error.status)) {
        const current = getSession(sessionId)?.live;
        if (current) setSessionLive(sessionId, { ...current, status: 'closed' });
        watchers.delete(sessionId);
        if (root.isConnected) renderLiveBar(root);
        return;
      }
    }
    state.timer = setTimeout(loop, 300);
  };
  loop();
}

async function startLive(root, reason) {
  const session = ensureSession();
  if (session.live && session.live.status !== 'closed') return;
  setSending(root, true);
  try {
    const data = await api.liveStart(session.id, getVisitorId(), reason || '用户请求转人工');
    setSessionLive(session.id, {
      id: data.session_id, status: data.status, agent: data.agent, version: 0,
    });
    if (!session.title || session.title === '新会话' || session.title === '转人工') {
      setSessionTitle(session.id, '人工咨询');
    }
    // 服务端已写入「正在排队」系统消息，这里不再重复插入，交给轮询拉取
    renderAll(root);
    startWatcher(root, session.id);
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    setSending(root, false);
  }
}

async function sendLive(root, session, query) {
  const message = appendMessage(session.id, {
    role: 'user', content: query, meta: { status: 'pending' },
  });
  markSessionSeen(session.id);
  renderConversations(root);
  renderMessages(root);
  setSending(root, true);
  try {
    const data = await api.liveSend(session.live.id, getVisitorId(), query);
    updateMessage(session.id, message.id, { meta: { status: 'sent' } });
    // 把轮询游标推进到本次发送之后，避免服务端回显造成重复气泡
    const version = Number(data.version) || 0;
    const watcher = watchers.get(session.id);
    if (watcher) watcher.version = Math.max(watcher.version, version);
    const live = getSession(session.id)?.live;
    if (live) {
      setSessionLive(session.id, { ...live, version: Math.max(Number(live.version) || 0, version) });
    }
  } catch (error) {
    updateMessage(session.id, message.id, { meta: { status: 'failed' } });
    toast(error.message, 'error');
  } finally {
    setSending(root, false);
    renderMessages(root);
    if (!watchers.has(session.id)) startWatcher(root, session.id);
  }
}

async function retryMessage(root, messageId) {
  const session = ensureSession();
  const message = session.messages.find((item) => item.id === messageId);
  if (!message) return;
  updateMessage(session.id, messageId, { meta: { ...(message.meta || {}), status: 'pending' } });
  renderMessages(root);
  try {
    if (session.live && session.live.status !== 'closed') {
      await api.liveSend(session.live.id, getVisitorId(), message.content);
    } else {
      const response = await api.chat(message.content, session.id);
      appendMessage(session.id, { role: 'assistant', content: response.answer, meta: response });
    }
    updateMessage(session.id, messageId, { meta: { status: 'sent' } });
  } catch (error) {
    updateMessage(session.id, messageId, { meta: { ...(message.meta || {}), status: 'failed' } });
    toast(error.message, 'error');
  } finally {
    renderMessages(root);
  }
}

async function submitFeedback(root, button) {
  const session = ensureSession();
  const messageId = button.dataset.msg;
  const rating = button.dataset.feedback;
  const message = session.messages.find((item) => item.id === messageId);
  if (!message || message.meta?.rated) return;
  const meta = message.meta || {};
  try {
    await api.feedback({
      rating,
      session_id: session.id,
      message_id: messageId,
      item_id: meta.item_id || '',
      source: meta.source || '',
    });
    updateMessage(session.id, messageId, { meta: { ...meta, rated: rating } });
    renderMessages(root);
    toast('感谢反馈，我们会持续改进', 'success');
  } catch (error) {
    toast(error.message, 'error');
  }
}

// ---- 发送 --------------------------------------------------------
async function send(root, text) {
  const query = String(text || '').trim();
  if (!query || sending) return;
  hideProactive(root);
  clearTimeout(proactiveTimer);
  let session = ensureSession();
  if (session.live && session.live.status !== 'closed') {
    if (session.title === '新会话') setSessionTitle(session.id, truncate(query, 18));
    const input = root.querySelector('#chat-input');
    if (input) input.value = '';
    closeEmojiPanel(root);
    return sendLive(root, session, query);
  }
  if (session.messages.length > 0 && (isSessionIdle(session) || session.live?.status === 'closed')) {
    const reason = session.live?.status === 'closed' ? '人工服务已结束，' : '会话空闲超过 30 分钟，';
    session = createSession();
    toast(`${reason}已为您开启新会话`, 'info');
  }
  if (session.title === '新会话') setSessionTitle(session.id, truncate(query, 18));
  if (query === '转人工') {
    return startLive(root, '用户请求转人工');
  }
  const sessionId = session.id;
  appendMessage(sessionId, { role: 'user', content: query });
  markSessionSeen(sessionId);

  const input = root.querySelector('#chat-input');
  if (input) input.value = '';
  closeEmojiPanel(root);
  renderConversations(root);
  renderMessages(root);
  setSending(root, true);

  const list = root.querySelector('#message-list');
  const loading = document.createElement('div');
  loading.innerHTML = `
    <div class="message message-bot" id="chat-loading">
      <div class="message-avatar" aria-hidden="true">客</div>
      <div class="message-content"><div class="bubble">${spinnerHtml('正在为您查询…')}</div></div>
    </div>
  `;
  list?.appendChild(loading.firstElementChild);
  if (list) list.scrollTop = list.scrollHeight;

  try {
    const response = await api.chat(query, sessionId);
    loading.remove();
    appendMessage(sessionId, { role: 'assistant', content: response.answer, meta: response });
    if (response.source === 'handoff') {
      // 已建单，同时开通实时人工通道，用户不用再点一次
      renderAll(root);
      await startLive(root, '智能客服转接人工');
    }
  } catch (error) {
    loading.remove();
    appendMessage(sessionId, {
      role: 'assistant',
      content: `网络开小差了：${error.message}。请稍后重试或联系人工客服。`,
      meta: { error: true },
    });
    toast(error.message, 'error');
  } finally {
    setSending(root, false);
    renderConversations(root);
    renderMessages(root);
  }
}

function setEmojiPanel(root, open) {
  const panel = root.querySelector('#cs-emoji-panel');
  if (!panel) return;
  if (open) panel.removeAttribute('hidden');
  else panel.setAttribute('hidden', '');
  const trigger = root.querySelector('#cs-emoji');
  trigger?.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function closeEmojiPanel(root) {
  setEmojiPanel(root, false);
}

function bind(root) {
  root.querySelector('#cs-session-list')?.addEventListener('click', async (event) => {
    const deleteButton = event.target.closest('[data-delete]');
    if (deleteButton) {
      event.stopPropagation();
      const id = deleteButton.dataset.delete;
      const ok = await confirmDialog({
        title: '删除会话', message: '删除后该会话的本地记录将无法恢复，确定继续吗？',
        confirmText: '删除', danger: true,
      });
      if (ok) {
        deleteSession(id);
        ensureSession();
        renderAll(root);
      }
      return;
    }
    const item = event.target.closest('[data-session]');
    if (item) {
      setActiveSession(item.dataset.session);
      renderAll(root);
      const session = getSession(item.dataset.session);
      if (session?.live && session.live.status !== 'closed') {
        startWatcher(root, session.id);
      }
    }
  });

  root.querySelector('#cs-session-list')?.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const item = event.target.closest('[data-session]');
    if (item) {
      event.preventDefault();
      setActiveSession(item.dataset.session);
      renderAll(root);
    }
  });

  root.querySelector('#message-list')?.addEventListener('click', (event) => {
    const detail = event.target.closest('[data-product-detail]');
    if (detail) {
      showProductDetail(productCache.get(detail.dataset.productDetail));
      return;
    }
    const addProduct = event.target.closest('[data-add-product]');
    if (addProduct) {
      addProductToCart(root, addProduct.dataset.addProduct, addProduct);
      return;
    }
    const orderDetail = event.target.closest('[data-order-detail]');
    if (orderDetail) {
      showOrderDetail(orderCache.get(orderDetail.dataset.orderDetail));
      return;
    }
    const chip = event.target.closest('[data-suggest]');
    if (chip) {
      send(root, chip.dataset.suggest);
      return;
    }
    const feedback = event.target.closest('[data-feedback]');
    if (feedback) {
      submitFeedback(root, feedback);
      return;
    }
    const retry = event.target.closest('[data-retry]');
    if (retry) retryMessage(root, retry.dataset.retry);
  });

  root.querySelector('#cs-quick')?.addEventListener('click', (event) => {
    const chip = event.target.closest('[data-quick]');
    if (chip) send(root, chip.dataset.quick);
  });

  root.querySelector('#cs-catalog')?.addEventListener('click', (event) => {
    if (event.target.closest('[data-catalog-all]')) {
      navigate('/catalog');
      return;
    }
    const itemId = event.target.closest('[data-catalog-item]')?.dataset.catalogItem;
    if (itemId) {
      const product = catalogCache.find((entry) => entry.id === itemId);
      if (product) {
        productCache.set(product.id, product);
        showProductDetail(product);
      }
    }
  });

  root.querySelector('#cs-live-bar')?.addEventListener('click', async (event) => {
    if (event.target.closest('[data-live-restart]')) {
      startLive(root, '用户重新发起人工服务');
      return;
    }
    if (!event.target.closest('[data-live-close]')) return;
    const session = ensureSession();
    if (!session.live) return;
    const ok = await confirmDialog({
      title: '结束人工服务',
      message: '结束后本次人工会话将归档，之后仍可继续向智能客服提问。确定结束吗？',
      confirmText: '结束服务',
      danger: true,
    });
    if (!ok) return;
    setSessionLive(session.id, { ...session.live, status: 'closed' });
    appendMessage(session.id, { role: 'system', content: '本次人工服务已结束，感谢您的咨询。' });
    renderAll(root);
  });

  root.querySelector('#cs-orders')?.addEventListener('click', () => navigate('/orders'));
  root.querySelector('#cs-handoff')?.addEventListener('click', () => send(root, '转人工'));

  root.querySelector('#cs-emoji')?.addEventListener('click', (event) => {
    event.stopPropagation();
    const panel = root.querySelector('#cs-emoji-panel');
    if (!panel) return;
    setEmojiPanel(root, panel.hasAttribute('hidden'));
  });

  root.querySelector('#cs-emoji-panel')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-emoji]');
    if (!button) return;
    const input = root.querySelector('#chat-input');
    if (input) {
      input.value += button.dataset.emoji;
      input.focus();
    }
    closeEmojiPanel(root);
  });

  if (!documentClickBound) {
    documentClickBound = true;
    document.addEventListener('click', (event) => {
      if (!event.target.closest('#cs-emoji') && !event.target.closest('#cs-emoji-panel')) {
        document.querySelectorAll('#cs-emoji-panel').forEach((panel) => {
          panel.setAttribute('hidden', '');
          panel.closest('.cs-emoji-wrap')?.querySelector('#cs-emoji')
            ?.setAttribute('aria-expanded', 'false');
        });
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      document.querySelectorAll('#cs-emoji-panel').forEach((panel) => {
        if (!panel.hasAttribute('hidden')) {
          panel.setAttribute('hidden', '');
          panel.closest('.cs-emoji-wrap')?.querySelector('#cs-emoji')
            ?.setAttribute('aria-expanded', 'false');
        }
      });
    });
  }

  root.querySelector('#chat-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const input = root.querySelector('#chat-input');
    send(root, input?.value || '');
  });

  root.querySelector('#chat-input')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      root.querySelector('#chat-form')?.requestSubmit();
    }
  });

  bindProactive(root);
}

export function render() {
  const root = getPageRoot();
  stopWatchers();
  clearTimeout(proactiveTimer);
  let session = ensureSession();
  // 打开页面时就检查：空闲超 30 分钟或人工已结束，自动新建会话排在列表顶部，
  // 不要求用户先发一条消息才触发。
  if (session.messages.length > 0 && (isSessionIdle(session) || session.live?.status === 'closed')) {
    const reason = session.live?.status === 'closed' ? '人工服务已结束，已新建会话' : '会话已空闲较久，已新建会话';
    session = createSession();
    toast(reason, 'info');
  }
  const isAdmin = getState().role === 'admin';
  root.innerHTML = `
    <div class="cs-chat">
      <section class="cs-window" aria-label="在线客服对话">
        <header class="cs-shop-head">
          <div class="cs-shop-avatar" aria-hidden="true">惠</div>
          <div class="cs-shop-info">
            <strong>惠购优选官方客服</strong>
            <span><i class="cs-online-dot" aria-hidden="true"></i>智能客服 7×24 在线 · 人工 09:00–21:00</span>
          </div>
          <div class="cs-shop-actions">
            <button class="cs-text-btn" type="button" id="cs-orders">我的订单</button>
            <button class="cs-text-btn" type="button" id="cs-handoff">转人工</button>
          </div>
        </header>

        <div class="cs-live-bar" id="cs-live-bar" hidden></div>

        <div class="cs-catalog-block" id="cs-catalog" hidden></div>

        <div class="cs-quick" id="cs-quick" aria-label="快捷问题">
          ${QUICK_QUESTIONS.map((text) => `<button type="button" data-quick="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join('')}
        </div>

        <div class="message-list cs-message-list" id="message-list" aria-live="polite"></div>

        <form class="cs-composer" id="chat-form">
          <div class="cs-emoji-wrap">
            <button class="cs-icon-btn" id="cs-emoji" type="button" aria-label="选择表情" aria-expanded="false">☺</button>
            <div class="cs-emoji-panel" id="cs-emoji-panel" hidden>
              ${EMOJIS.map((emoji) => `<button type="button" data-emoji="${emoji}">${emoji}</button>`).join('')}
            </div>
          </div>
          <textarea id="chat-input" class="input" rows="1" maxlength="500"
                    placeholder="请输入问题，Enter 发送"
                    title="Enter 发送，Shift+Enter 换行"></textarea>
          <button class="cs-send" type="submit" id="chat-send">发送</button>
        </form>
        <div class="cs-footnote">智能客服由知识库自动应答 · 人工服务时间 09:00–21:00</div>

        <div class="cs-proactive" id="cs-proactive" hidden>
          <button class="cs-proactive-close" type="button" id="cs-proactive-close" aria-label="关闭">×</button>
          <div class="cs-proactive-head">
            <span class="cs-proactive-avatar" aria-hidden="true">客</span>
            <div>
              <strong>需要帮忙吗？</strong>
              <span>我可以帮您查退换、物流和商品信息</span>
            </div>
          </div>
          <div class="cs-proactive-chips">
            ${PROACTIVE_QUESTIONS.map((text) => `<button type="button" data-proactive-ask="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join('')}
          </div>
        </div>
      </section>

      <aside class="cs-sessions card" id="cs-sessions" aria-label="会话列表">
        <div class="conversation-head">
          <strong>会话列表</strong>
          <span class="cs-session-hint">自动创建</span>
        </div>
        <div class="conversation-list" id="cs-session-list"></div>
      </aside>
    </div>
  `;
  renderAll(root);
  bind(root);
  scheduleProactive(root);
  loadCatalogTeaser(root);
  let prefill = '';
  try {
    prefill = sessionStorage.getItem('kb:chat-prefill') || '';
    if (prefill) sessionStorage.removeItem('kb:chat-prefill');
  } catch (_) {
    prefill = '';
  }
  if (prefill) setTimeout(() => send(root, prefill), 0);

  const active = ensureSession();
  if (active.live && active.live.status !== 'closed') {
    startWatcher(root, active.id);
  }
}
