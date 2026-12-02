import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { getState } from '../store.js';
import { openModal } from '../components/modal.js';
import { confirmDialog } from '../components/confirm.js';
import { toast } from '../components/toast.js';
import { icon } from '../components/icons.js';
import { navigate } from '../router.js';
import { escapeHtml, formatTime } from '../utils.js';

const STATUS_TABS = ['全部', '待付款', '待发货', '待收货', '已完成', '退款/售后', '已取消'];
const HIGHLIGHT_KEY = 'kb:order-highlight';

let orders = [];
let filter = '全部';
let loading = true;
let error = '';
let adminAll = false;
let highlightId = '';

function priceText(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return `¥${number.toFixed(2)}`;
}

function fullTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  });
}

function statusBadge(order) {
  const status = order.display_status || order.status;
  const cls = {
    待付款: 'badge-warning',
    待发货: 'badge-info',
    待收货: 'badge-primary',
    已完成: 'badge-success',
    已取消: '',
    已退款: 'badge-danger',
    退款中: 'badge-danger',
  }[status] || '';
  return `<span class="badge ${cls}">${escapeHtml(status)}</span>`;
}

function isAfterSale(order) {
  return order.status === '已退款'
    || (order.refund && order.refund.state && order.refund.state !== 'none');
}

function filtered() {
  if (filter === '全部') return orders;
  if (filter === '退款/售后') return orders.filter(isAfterSale);
  return orders.filter((order) => order.status === filter);
}

function itemLine(item) {
  return `
    <div class="order-item">
      <img class="order-thumb" src="${escapeHtml(item.image || 'assets/products/placeholder.svg')}"
           alt="${escapeHtml(item.name)}" loading="lazy" />
      <div class="order-item-main">
        <strong>${escapeHtml(item.name)}</strong>
        <span>${escapeHtml(item.product_id || '商品')} · ×${item.quantity}</span>
      </div>
      <span class="order-item-price">${escapeHtml(priceText(item.price))}</span>
    </div>
  `;
}

function noteHtml(order) {
  const notes = [];
  if (order.legacy) notes.push('演示订单，仅支持查询');
  if (order.deleted_at) notes.push('用户已删除，仅管理员可见');
  if (order.logistics && order.logistics.latest) {
    notes.push(`${order.logistics.carrier || '快递'}：${order.logistics.latest}`);
  }
  if (order.refund && order.refund.state === 'processing') {
    notes.push('退款申请审核中');
  } else if (order.refund && order.refund.state === 'rejected') {
    notes.push(`退款被拒绝${order.refund.reason ? `：${order.refund.reason}` : ''}`);
  } else if (order.refund && order.refund.state === 'completed') {
    notes.push('退款已完成，款项已原路退回');
  }
  if (order.invoice && order.invoice.state === 'issued') {
    notes.push(`发票已开具：${order.invoice.title || '个人'}（${order.invoice.type || '电子发票'}）`);
  }
  return notes.length
    ? `<div class="order-notes">${notes.map((text) => `<span>${escapeHtml(text)}</span>`).join('')}</div>`
    : '';
}

function actionButtons(order, isAdmin) {
  const actions = order.actions || {};
  const id = escapeHtml(order.id);
  const buttons = [];
  if (isAdmin && adminAll) {
    if (order.legacy) return '';
    if (order.status === '待发货') {
      buttons.push(`<button class="btn btn-sm btn-primary" type="button" data-ship="${id}">发货</button>`);
    }
    if (order.refund && order.refund.state === 'processing') {
      buttons.push(`<button class="btn btn-sm" type="button" data-review="${id}">审核退款</button>`);
    }
    return buttons.join('');
  }
  if (actions.can_pay) buttons.push(`<button class="btn btn-sm btn-primary" type="button" data-pay="${id}">立即支付</button>`);
  if (actions.can_cancel) buttons.push(`<button class="btn btn-sm" type="button" data-cancel="${id}">取消订单</button>`);
  if (actions.can_confirm) buttons.push(`<button class="btn btn-sm btn-primary" type="button" data-confirm="${id}">确认收货</button>`);
  if (actions.can_refund) buttons.push(`<button class="btn btn-sm" type="button" data-refund="${id}">申请退款</button>`);
  if (actions.can_invoice) buttons.push(`<button class="btn btn-sm" type="button" data-invoice="${id}">申请开票</button>`);
  if (actions.can_delete) buttons.push(`<button class="btn btn-sm btn-danger" type="button" data-delete="${id}">删除订单</button>`);
  return buttons.join('');
}

function orderCardHtml(order, index) {
  const isAdmin = getState().role === 'admin';
  const highlight = order.id === highlightId ? ' is-highlight' : '';
  return `
    <article class="order-card${highlight}" data-order-card="${escapeHtml(order.id)}" style="--i:${index}">
      <header class="order-head">
        <div class="order-head-main">
          <span class="order-id">订单号 ${escapeHtml(order.id)}</span>
          <span class="order-time">${escapeHtml(fullTime(order.created_at))}</span>
          ${isAdmin && adminAll ? `<span class="badge">${escapeHtml(order.username || '演示')}</span>` : ''}
          ${order.legacy ? '<span class="badge">示例</span>' : ''}
        </div>
        <div class="order-head-side">${statusBadge(order)}</div>
      </header>
      <div class="order-body">
        <div class="order-items">${order.items.map(itemLine).join('')}</div>
        <div class="order-total">
          <span>共 ${order.item_count} 件</span>
          <span>合计</span>
          <strong>${escapeHtml(priceText(order.amount))}</strong>
        </div>
      </div>
      ${noteHtml(order)}
      <footer class="order-actions">
        <button class="btn btn-sm" type="button" data-detail="${escapeHtml(order.id)}">查看详情</button>
        ${actionButtons(order, isAdmin)}
      </footer>
    </article>
  `;
}

function renderTabs(root) {
  const target = root.querySelector('#order-tabs');
  if (!target) return;
  target.innerHTML = STATUS_TABS.map((name) => `
    <button class="order-tab${name === filter ? ' is-active' : ''}" type="button"
            data-filter="${escapeHtml(name)}" role="tab" aria-selected="${name === filter}">${escapeHtml(name)}</button>
  `).join('');
  const count = root.querySelector('#order-count');
  if (count) count.textContent = `${filtered().length} 笔`;
}

function renderList(root) {
  const target = root.querySelector('#order-list');
  if (!target) return;
  if (loading) {
    target.innerHTML = [1, 2].map(() => `
      <div class="order-card is-skeleton">
        <div class="skeleton-line"></div>
        <div class="skeleton-line short"></div>
        <div class="skeleton-line"></div>
      </div>
    `).join('');
    return;
  }
  if (error) {
    target.innerHTML = `
      <div class="empty-state">
        <strong>订单加载失败</strong>
        <span>${escapeHtml(error)}</span>
        <button class="btn btn-sm" type="button" data-order-retry>重试</button>
      </div>
    `;
    return;
  }
  const rows = filtered();
  if (!rows.length) {
    target.innerHTML = `
      <div class="empty-state">
        <strong>${filter === '全部' ? '还没有订单' : '没有该状态的订单'}</strong>
        <span>${filter === '全部' ? '去商品橱窗挑一件喜欢的商品吧。' : '切换状态筛选看看其他订单。'}</span>
        ${filter === '全部' ? '<button class="btn btn-primary btn-sm" type="button" data-go-catalog>去逛商品</button>' : ''}
      </div>
    `;
    return;
  }
  target.innerHTML = rows.map(orderCardHtml).join('');
}

function renderSummary(root) {
  const target = root.querySelector('#order-summary');
  if (!target) return;
  if (loading) {
    target.innerHTML = '';
    return;
  }
  const total = orders.length;
  const pending = orders.filter((order) => ['待付款', '待发货', '待收货'].includes(order.status)).length;
  const afterSale = orders.filter(isAfterSale).length;
  target.innerHTML = `
    <span class="order-summary-item"><strong>${total}</strong> 笔订单</span>
    <span class="order-summary-item"><strong>${pending}</strong> 笔进行中</span>
    <span class="order-summary-item"><strong>${afterSale}</strong> 笔售后</span>
  `;
}

function renderAll(root) {
  renderTabs(root);
  renderSummary(root);
  renderList(root);
}

async function load(root) {
  loading = true;
  error = '';
  renderAll(root);
  try {
    const data = adminAll && getState().role === 'admin'
      ? await api.listAllOrders()
      : await api.listOrders();
    orders = Array.isArray(data?.items) ? data.items : [];
    if (highlightId && orders.some((order) => order.id === highlightId)) {
      const target = root.querySelector(`[data-order-card="${highlightId}"]`);
      target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderAll(root);
  }
}

function actionButtonHtml(order) {
  if (getState().role === 'admin' && adminAll) return '';
  const actions = order.actions || {};
  const buttons = [];
  if (actions.can_pay) buttons.push(`<button class="btn btn-sm btn-primary" type="button" data-pay="${escapeHtml(order.id)}">立即支付</button>`);
  if (actions.can_cancel) buttons.push(`<button class="btn btn-sm" type="button" data-cancel="${escapeHtml(order.id)}">取消订单</button>`);
  if (actions.can_confirm) buttons.push(`<button class="btn btn-sm btn-primary" type="button" data-confirm="${escapeHtml(order.id)}">确认收货</button>`);
  if (actions.can_refund) buttons.push(`<button class="btn btn-sm" type="button" data-refund="${escapeHtml(order.id)}">申请退款</button>`);
  if (actions.can_invoice) buttons.push(`<button class="btn btn-sm" type="button" data-invoice="${escapeHtml(order.id)}">申请开票</button>`);
  if (actions.can_delete) buttons.push(`<button class="btn btn-sm btn-danger" type="button" data-delete="${escapeHtml(order.id)}">删除订单</button>`);
  return buttons.join('');
}

async function openDetail(id) {
  let order;
  try {
    order = await api.getOrder(id);
  } catch (err) {
    toast(err.message, 'error');
    return;
  }
  const timeline = Array.isArray(order.timeline) ? order.timeline : [];
  const receiver = order.receiver || {};
  const logistics = order.logistics;
  const refund = order.refund || {};
  const invoice = order.invoice || {};
  openModal({
    title: `订单 ${order.id}`,
    bodyHtml: `
      <div class="order-detail">
        <div class="order-detail-head">
          <div>${statusBadge(order)} ${order.legacy ? '<span class="badge">示例订单</span>' : ''}</div>
          <span class="order-time">下单时间：${escapeHtml(fullTime(order.created_at))}</span>
        </div>
        <dl class="order-facts">
          <div><dt>订单金额</dt><dd class="order-amount">${escapeHtml(priceText(order.amount))}</dd></div>
          <div><dt>支付方式</dt><dd>${escapeHtml(order.payment_method || '—')}</dd></div>
          <div><dt>支付时间</dt><dd>${escapeHtml(fullTime(order.paid_at))}</dd></div>
          <div><dt>收货人</dt><dd>${escapeHtml(receiver.name || '—')} ${escapeHtml(receiver.phone || '')}</dd></div>
          <div class="is-wide"><dt>收货地址</dt><dd>${escapeHtml(receiver.address || '—')}</dd></div>
          ${order.remark ? `<div class="is-wide"><dt>订单备注</dt><dd>${escapeHtml(order.remark)}</dd></div>` : ''}
        </dl>
        <h4>商品明细</h4>
        <div class="order-detail-items">
          ${order.items.map((item) => `
            <div class="order-detail-item">
              <span>${escapeHtml(item.name)} ×${item.quantity}</span>
              <strong>${escapeHtml(priceText(item.subtotal))}</strong>
            </div>
          `).join('')}
        </div>
        <h4>物流信息</h4>
        <p class="field-hint">${logistics
          ? `${escapeHtml(logistics.carrier || '快递')} ${escapeHtml(logistics.tracking_no || '')} · ${escapeHtml(logistics.latest || '')}`
          : '暂无物流信息'}</p>
        <h4>售后与发票</h4>
        <div class="order-detail-tags">
          <span class="badge ${refund.state === 'processing' ? 'badge-warning' : refund.state === 'completed' ? 'badge-danger' : ''}">
            退款：${escapeHtml({ none: '未申请', processing: '处理中', completed: '已完成', rejected: '已拒绝' }[refund.state] || refund.state || '未申请')}
          </span>
          <span class="badge ${invoice.state === 'issued' ? 'badge-success' : ''}">
            发票：${escapeHtml({ not_available: '不可开', available: '可申请', issued: '已开具' }[invoice.state] || invoice.state || '不可开')}
          </span>
        </div>
        ${refund.reason ? `<p class="field-hint">退款原因：${escapeHtml(refund.reason)}</p>` : ''}
        ${invoice.state === 'issued' ? `<p class="field-hint">发票抬头：${escapeHtml(invoice.title || '个人')} · ${escapeHtml(invoice.type || '电子发票')}</p>` : ''}
        <h4>订单进度</h4>
        <ol class="order-timeline">
          ${timeline.length
            ? timeline.map((event) => `
              <li>
                <span class="order-timeline-dot"></span>
                <div><strong>${escapeHtml(event.label || event.action)}</strong>
                <small>${escapeHtml(fullTime(event.created_at))}${event.detail ? ` · ${escapeHtml(event.detail)}` : ''}</small></div>
              </li>
            `).join('')
            : '<li class="is-empty">暂无进度记录</li>'}
        </ol>
      </div>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>关闭</button>
      ${actionButtonHtml(order)}
    `,
    onMount(backdrop, close) {
      backdrop.addEventListener('click', (event) => {
        const button = event.target.closest('[data-pay],[data-cancel],[data-confirm],[data-refund],[data-invoice],[data-delete]');
        if (!button) return;
        close();
        handleAction(button);
      });
    },
  });
}

function openRefundForm(order) {
  openModal({
    title: `申请退款 · ${order.id}`,
    bodyHtml: `
      <form class="checkout-form" id="refund-form">
        <p class="field-hint">退款金额：${escapeHtml(priceText(order.amount))}，提交后需要商家审核。</p>
        <label class="field">
          <span class="field-label">退款原因 <span class="required">*</span></span>
          <textarea class="textarea" name="reason" maxlength="200" rows="3"
                    placeholder="例如：尺码不合适 / 商品有瑕疵 / 不想要了"></textarea>
        </label>
        <div class="field-error" id="refund-error" role="alert"></div>
      </form>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-primary" type="button" data-submit-refund>提交申请</button>
    `,
    onMount(backdrop, close) {
      const errorBox = backdrop.querySelector('#refund-error');
      backdrop.querySelector('[data-submit-refund]')?.addEventListener('click', async (event) => {
        const reason = String(backdrop.querySelector('[name="reason"]')?.value || '').trim();
        if (reason.length < 2) {
          errorBox.textContent = '请至少填写 2 个字的退款原因';
          return;
        }
        event.target.disabled = true;
        try {
          await api.requestRefund(order.id, reason);
          close();
          toast('退款申请已提交，等待商家审核', 'success');
          await load(getPageRoot());
        } catch (err) {
          errorBox.textContent = err.message;
          event.target.disabled = false;
        }
      });
    },
  });
}

function openInvoiceForm(order) {
  openModal({
    title: `申请开票 · ${order.id}`,
    bodyHtml: `
      <form class="checkout-form" id="invoice-form">
        <label class="field">
          <span class="field-label">发票抬头</span>
          <input class="input" name="title" maxlength="100" value="个人" placeholder="个人或公司名称" />
        </label>
        <label class="field">
          <span class="field-label">发票类型</span>
          <select class="select" name="type">
            <option value="电子普通发票">电子普通发票</option>
            <option value="增值税专用发票">增值税专用发票</option>
          </select>
        </label>
        <div class="field-error" id="invoice-error" role="alert"></div>
      </form>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-primary" type="button" data-submit-invoice>确认开票</button>
    `,
    onMount(backdrop, close) {
      const errorBox = backdrop.querySelector('#invoice-error');
      backdrop.querySelector('[data-submit-invoice]')?.addEventListener('click', async (event) => {
        const title = String(backdrop.querySelector('[name="title"]')?.value || '').trim();
        const type = String(backdrop.querySelector('[name="type"]')?.value || '电子普通发票');
        if (!title) {
          errorBox.textContent = '请填写发票抬头';
          return;
        }
        event.target.disabled = true;
        try {
          await api.requestInvoice(order.id, title, type);
          close();
          toast('发票已开具', 'success');
          await load(getPageRoot());
        } catch (err) {
          errorBox.textContent = err.message;
          event.target.disabled = false;
        }
      });
    },
  });
}

function openShipForm(order) {
  openModal({
    title: `订单发货 · ${order.id}`,
    bodyHtml: `
      <form class="checkout-form" id="ship-form">
        <label class="field">
          <span class="field-label">快递公司</span>
          <input class="input" name="carrier" maxlength="20" value="顺丰速运" />
        </label>
        <label class="field">
          <span class="field-label">物流单号 <span class="required">*</span></span>
          <input class="input" name="tracking_no" maxlength="40" placeholder="例如 SF1234567890" />
        </label>
        <label class="field">
          <span class="field-label">最新物流进度</span>
          <input class="input" name="latest" maxlength="100" placeholder="选填，例如 已到达上海转运中心" />
        </label>
        <div class="field-error" id="ship-error" role="alert"></div>
      </form>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-primary" type="button" data-submit-ship>确认发货</button>
    `,
    onMount(backdrop, close) {
      const errorBox = backdrop.querySelector('#ship-error');
      backdrop.querySelector('[data-submit-ship]')?.addEventListener('click', async (event) => {
        const carrier = String(backdrop.querySelector('[name="carrier"]')?.value || '').trim();
        const trackingNo = String(backdrop.querySelector('[name="tracking_no"]')?.value || '').trim();
        const latest = String(backdrop.querySelector('[name="latest"]')?.value || '').trim();
        if (!trackingNo) {
          errorBox.textContent = '请填写物流单号';
          return;
        }
        event.target.disabled = true;
        try {
          await api.shipOrder(order.id, carrier || '顺丰速运', trackingNo, latest);
          close();
          toast('订单已发货', 'success');
          await load(getPageRoot());
        } catch (err) {
          errorBox.textContent = err.message;
          event.target.disabled = false;
        }
      });
    },
  });
}

function openReviewRefund(order) {
  openModal({
    title: `审核退款 · ${order.id}`,
    bodyHtml: `
      <p class="field-hint">退款金额：${escapeHtml(priceText(order.refund?.amount ?? order.amount))}；原因：${escapeHtml(order.refund?.reason || '未填写')}</p>
      <label class="field">
        <span class="field-label">审核说明（选填）</span>
        <textarea class="textarea" name="note" maxlength="200" rows="2" placeholder="例如：符合退款条件"></textarea>
      </label>
      <div class="field-error" id="review-error" role="alert"></div>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-danger" type="button" data-review-reject>拒绝退款</button>
      <button class="btn btn-primary" type="button" data-review-approve>同意退款</button>
    `,
    onMount(backdrop, close) {
      const errorBox = backdrop.querySelector('#review-error');
      const submit = async (approve, button) => {
        const note = String(backdrop.querySelector('[name="note"]')?.value || '').trim();
        button.disabled = true;
        try {
          await api.reviewRefund(order.id, approve, note);
          close();
          toast(approve ? '已同意退款' : '已拒绝退款', 'success');
          await load(getPageRoot());
        } catch (err) {
          errorBox.textContent = err.message;
          button.disabled = false;
        }
      };
      backdrop.querySelector('[data-review-approve]')?.addEventListener('click', (event) => submit(true, event.target));
      backdrop.querySelector('[data-review-reject]')?.addEventListener('click', (event) => submit(false, event.target));
    },
  });
}

async function handleAction(button) {
  const id = button.dataset.pay || button.dataset.cancel || button.dataset.confirm
    || button.dataset.refund || button.dataset.invoice || button.dataset.delete
    || button.dataset.ship || button.dataset.review;
  const order = orders.find((entry) => entry.id === id);
  if (!order) return;
  if (button.dataset.pay) {
    const ok = await confirmDialog({
      title: '支付订单',
      message: `当前是演示环境，确认后订单 ${order.id} 将直接标记为已支付（¥${Number(order.amount).toFixed(2)}）。`,
      confirmText: '确认支付',
    });
    if (!ok) return;
    try {
      await api.payOrder(order.id);
      toast('支付成功', 'success');
      await load(getPageRoot());
    } catch (err) {
      toast(err.message, 'error');
    }
    return;
  }
  if (button.dataset.cancel) {
    const ok = await confirmDialog({
      title: '取消订单',
      message: `确定取消订单 ${order.id} 吗？取消后库存会释放，已支付金额将原路退回。`,
      confirmText: '取消订单',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.cancelOrder(order.id, '用户取消');
      toast('订单已取消', 'success');
      await load(getPageRoot());
    } catch (err) {
      toast(err.message, 'error');
    }
    return;
  }
  if (button.dataset.confirm) {
    const ok = await confirmDialog({
      title: '确认收货',
      message: `确认已经收到订单 ${order.id} 的商品了吗？确认后交易完成。`,
      confirmText: '确认收货',
    });
    if (!ok) return;
    try {
      await api.confirmOrder(order.id);
      toast('已确认收货', 'success');
      await load(getPageRoot());
    } catch (err) {
      toast(err.message, 'error');
    }
    return;
  }
  if (button.dataset.refund) {
    openRefundForm(order);
    return;
  }
  if (button.dataset.invoice) {
    openInvoiceForm(order);
    return;
  }
  if (button.dataset.delete) {
    const ok = await confirmDialog({
      title: '删除订单',
      message: `确定删除订单 ${order.id} 吗？删除后订单会从列表隐藏，但记录仍保留用于售后核实。`,
      confirmText: '删除',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteOrder(order.id);
      toast('订单已删除', 'success');
      await load(getPageRoot());
    } catch (err) {
      toast(err.message, 'error');
    }
    return;
  }
  if (button.dataset.ship) {
    openShipForm(order);
    return;
  }
  if (button.dataset.review) {
    openReviewRefund(order);
  }
}

function bind(root) {
  root.querySelector('#order-tabs')?.addEventListener('click', (event) => {
    const tab = event.target.closest('[data-filter]');
    if (!tab) return;
    filter = tab.dataset.filter;
    renderAll(root);
  });

  root.querySelector('#order-list')?.addEventListener('click', (event) => {
    if (event.target.closest('[data-order-retry]')) {
      load(root);
      return;
    }
    if (event.target.closest('[data-go-catalog]')) {
      navigate('/catalog');
      return;
    }
    const detail = event.target.closest('[data-detail]');
    if (detail) {
      openDetail(detail.dataset.detail);
      return;
    }
    const action = event.target.closest(
      '[data-pay],[data-cancel],[data-confirm],[data-refund],[data-invoice],[data-delete],[data-ship],[data-review]'
    );
    if (action) handleAction(action);
  });

  root.querySelector('#order-admin-all')?.addEventListener('change', (event) => {
    adminAll = event.target.checked;
    load(root);
  });

  root.querySelector('#order-go-catalog')?.addEventListener('click', () => navigate('/catalog'));
  root.querySelector('#order-go-cart')?.addEventListener('click', () => navigate('/cart'));
}

export function render() {
  const root = getPageRoot();
  const isAdmin = getState().role === 'admin';
  highlightId = '';
  try {
    highlightId = sessionStorage.getItem(HIGHLIGHT_KEY) || '';
    if (highlightId) sessionStorage.removeItem(HIGHLIGHT_KEY);
  } catch (_) {
    highlightId = '';
  }
  loading = true;
  error = '';
  if (!isAdmin) adminAll = false;
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>${isAdmin ? '订单管理' : '我的订单'}</h1>
        <p>${isAdmin ? '查看全部用户订单，处理发货与退款审核。' : '查看订单进度、物流与售后状态；待付款订单可继续支付。'}</p>
      </div>
      <div class="page-header-actions">
        ${isAdmin ? `
          <label class="checkbox-row order-admin-toggle">
            <input type="checkbox" id="order-admin-all" ${adminAll ? 'checked' : ''} />
            <span>全部用户订单</span>
          </label>` : ''}
        <button class="btn btn-sm" type="button" id="order-go-catalog">继续购物</button>
        <button class="btn btn-sm" type="button" id="order-go-cart">购物车</button>
      </div>
    </div>
    <div class="order-overview" id="order-summary"></div>
    <div class="card">
      <div class="card-body">
        <div class="order-toolbar">
          <div class="order-tabs" id="order-tabs" role="tablist"></div>
          <span class="badge" id="order-count">0 笔</span>
        </div>
        <div class="order-list" id="order-list"></div>
      </div>
    </div>
  `;
  bind(root);
  load(root);
}
