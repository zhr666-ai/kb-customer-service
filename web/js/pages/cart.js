import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { openModal } from '../components/modal.js';
import { confirmDialog } from '../components/confirm.js';
import { toast } from '../components/toast.js';
import { icon } from '../components/icons.js';
import { navigate } from '../router.js';
import { escapeHtml } from '../utils.js';

const ADDRESS_KEY = 'kb-customer-service:address';

let cart = { items: [], total_quantity: 0, total_amount: 0, count: 0 };
let loading = true;
let error = '';
let busy = false;

function priceText(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return `¥${number.toFixed(2)}`;
}

function readSavedAddress() {
  try {
    const raw = localStorage.getItem(ADDRESS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch (_) {
    return {};
  }
}

function saveAddress(receiver) {
  try {
    localStorage.setItem(ADDRESS_KEY, JSON.stringify(receiver));
  } catch (_) {
    // 隐私模式无法写入时忽略
  }
}

function rowHtml(item) {
  const stock = Number(item.stock) || 0;
  const warn = !item.available
    ? `<span class="cart-warn">${item.on_shelf ? '库存不足' : '已下架'}</span>`
    : (stock <= 10 ? `<span class="cart-warn">仅剩 ${stock} 件</span>` : '');
  return `
    <div class="cart-row" data-row="${escapeHtml(item.product_id)}">
      <img class="cart-thumb" src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" loading="lazy" />
      <div class="cart-main">
        <strong>${escapeHtml(item.name)}</strong>
        <span class="cart-sub">${escapeHtml(item.product_id)} · 单价 ${escapeHtml(priceText(item.price))}</span>
        ${warn}
      </div>
      <div class="cart-qty" aria-label="调整数量">
        <button type="button" data-dec="${escapeHtml(item.product_id)}" aria-label="减少数量">−</button>
        <span>${item.quantity}</span>
        <button type="button" data-inc="${escapeHtml(item.product_id)}" aria-label="增加数量">＋</button>
      </div>
      <strong class="cart-subtotal">${escapeHtml(priceText(item.subtotal))}</strong>
      <button class="icon-btn cart-remove" type="button" data-remove="${escapeHtml(item.product_id)}"
              aria-label="移除 ${escapeHtml(item.name)}">${icon('trash')}</button>
    </div>
  `;
}

function renderBody(root) {
  const target = root.querySelector('#cart-body');
  if (!target) return;
  if (loading) {
    target.innerHTML = [1, 2].map(() => `
      <div class="cart-row is-skeleton">
        <div class="cart-thumb"></div>
        <div class="cart-main"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div>
      </div>
    `).join('');
    return;
  }
  if (error) {
    target.innerHTML = `
      <div class="empty-state">
        <strong>购物车加载失败</strong>
        <span>${escapeHtml(error)}</span>
        <button class="btn btn-sm" type="button" data-cart-retry>重试</button>
      </div>
    `;
    return;
  }
  if (!cart.items.length) {
    target.innerHTML = `
      <div class="empty-state cart-empty">
        <strong>购物车还是空的</strong>
        <span>去商品橱窗看看，把喜欢的商品加入购物车。</span>
        <button class="btn btn-primary btn-sm" type="button" data-go-catalog>去逛逛</button>
      </div>
    `;
    return;
  }
  target.innerHTML = `
    <div class="cart-list">${cart.items.map(rowHtml).join('')}</div>
    <div class="cart-summary">
      <div class="cart-total">
        <span>共 ${cart.total_quantity} 件商品</span>
        <strong>${escapeHtml(priceText(cart.total_amount))}</strong>
      </div>
      <div class="cart-summary-actions">
        <button class="btn" type="button" data-clear-cart>清空购物车</button>
        <button class="btn btn-primary" type="button" data-checkout ${busy ? 'disabled' : ''}>去结算</button>
      </div>
    </div>
  `;
}

async function load(root) {
  loading = true;
  error = '';
  renderBody(root);
  try {
    cart = await api.cart();
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderBody(root);
  }
}

async function changeQuantity(root, productId, delta) {
  if (busy) return;
  const item = cart.items.find((entry) => entry.product_id === productId);
  if (!item) return;
  const target = item.quantity + delta;
  if (target < 1) return;
  if (target > item.stock) {
    toast(`库存仅剩 ${item.stock} 件`, 'error');
    return;
  }
  busy = true;
  try {
    cart = await api.updateCartItem(productId, target);
    renderBody(root);
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    busy = false;
  }
}

async function removeItem(root, productId) {
  const item = cart.items.find((entry) => entry.product_id === productId);
  if (!item) return;
  const ok = await confirmDialog({
    title: '移除商品',
    message: `确定把「${item.name}」从购物车移除吗？`,
    confirmText: '移除',
    danger: true,
  });
  if (!ok) return;
  try {
    cart = await api.removeCartItem(productId);
    renderBody(root);
    toast('已移除', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function clearCart(root) {
  const ok = await confirmDialog({
    title: '清空购物车',
    message: '确定移除购物车里的全部商品吗？',
    confirmText: '清空',
    danger: true,
  });
  if (!ok) return;
  try {
    cart = await api.clearCart();
    renderBody(root);
    toast('购物车已清空', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

function openCheckout(root) {
  if (busy) return;
  const unavailable = cart.items.filter((item) => !item.available);
  if (unavailable.length) {
    toast(`「${unavailable[0].name}」库存不足或已下架，请先调整数量`, 'error');
    return;
  }
  if (!cart.items.length) return;
  const saved = readSavedAddress();
  openModal({
    title: '确认订单',
    bodyHtml: `
      <form class="checkout-form" id="checkout-form" novalidate>
        <div class="checkout-grid">
          <label class="field">
            <span class="field-label">收货人 <span class="required">*</span></span>
            <input class="input" name="name" maxlength="30" value="${escapeHtml(saved.name || '')}"
                   placeholder="请输入收货人姓名" />
          </label>
          <label class="field">
            <span class="field-label">联系电话 <span class="required">*</span></span>
            <input class="input" name="phone" maxlength="20" value="${escapeHtml(saved.phone || '')}"
                   placeholder="例如 13800138000" />
          </label>
        </div>
        <label class="field">
          <span class="field-label">收货地址 <span class="required">*</span></span>
          <textarea class="textarea" name="address" maxlength="200" rows="2"
                    placeholder="省 / 市 / 区 / 街道门牌号">${escapeHtml(saved.address || '')}</textarea>
        </label>
        <div class="checkout-grid">
          <label class="field">
            <span class="field-label">支付方式</span>
            <select class="select" name="payment_method">
              <option value="在线支付">在线支付</option>
              <option value="货到付款">货到付款</option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">订单备注</span>
            <input class="input" name="remark" maxlength="200" placeholder="选填，例如工作日送货" />
          </label>
        </div>
        <div class="checkout-items">
          <h4>商品清单</h4>
          ${cart.items.map((item) => `
            <div class="checkout-item">
              <span>${escapeHtml(item.name)} ×${item.quantity}</span>
              <strong>${escapeHtml(priceText(item.subtotal))}</strong>
            </div>
          `).join('')}
          <div class="checkout-total">
            <span>合计</span>
            <strong>${escapeHtml(priceText(cart.total_amount))}</strong>
          </div>
        </div>
        <div class="field-error" id="checkout-error" role="alert"></div>
      </form>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-primary" type="button" data-submit-order>提交订单</button>
    `,
    onMount(backdrop, close) {
      const form = backdrop.querySelector('#checkout-form');
      const errorBox = backdrop.querySelector('#checkout-error');
      const submitButton = backdrop.querySelector('[data-submit-order]');
      const fail = (message) => {
        errorBox.textContent = message;
      };
      const submit = async () => {
        fail('');
        const data = new FormData(form);
        const receiver = {
          name: String(data.get('name') || '').trim(),
          phone: String(data.get('phone') || '').trim(),
          address: String(data.get('address') || '').trim(),
        };
        const paymentMethod = String(data.get('payment_method') || '在线支付');
        const remark = String(data.get('remark') || '').trim();
        if (!receiver.name) return fail('请填写收货人姓名');
        if (!/^[0-9+\-\s]{6,20}$/.test(receiver.phone)) return fail('请填写正确的联系电话');
        if (receiver.address.length < 5) return fail('收货地址至少填写 5 个字符');
        submitButton.disabled = true;
        submitButton.innerHTML = '<span class="spinner"></span><span>提交中</span>';
        try {
          const order = await api.createOrder({
            receiver, payment_method: paymentMethod, remark,
          });
          saveAddress(receiver);
          close();
          toast(`下单成功，订单号 ${order.id}`, 'success');
          try {
            sessionStorage.setItem('kb:order-highlight', order.id);
          } catch (_) {
            // 忽略存储失败
          }
          navigate('/orders');
        } catch (err) {
          fail(err.message);
          submitButton.disabled = false;
          submitButton.textContent = '提交订单';
        }
      };
      form?.addEventListener('submit', (event) => {
        event.preventDefault();
        submit();
      });
      submitButton?.addEventListener('click', submit);
    },
  });
}

function bind(root) {
  root.querySelector('#cart-body')?.addEventListener('click', (event) => {
    if (event.target.closest('[data-cart-retry]')) {
      load(root);
      return;
    }
    if (event.target.closest('[data-go-catalog]')) {
      navigate('/catalog');
      return;
    }
    const dec = event.target.closest('[data-dec]');
    if (dec) {
      changeQuantity(root, dec.dataset.dec, -1);
      return;
    }
    const inc = event.target.closest('[data-inc]');
    if (inc) {
      changeQuantity(root, inc.dataset.inc, 1);
      return;
    }
    const remove = event.target.closest('[data-remove]');
    if (remove) {
      removeItem(root, remove.dataset.remove);
      return;
    }
    if (event.target.closest('[data-clear-cart]')) {
      clearCart(root);
      return;
    }
    if (event.target.closest('[data-checkout]')) {
      openCheckout(root);
    }
  });

  root.querySelector('#cart-continue')?.addEventListener('click', () => navigate('/catalog'));
  root.querySelector('#cart-orders')?.addEventListener('click', () => navigate('/orders'));
}

export function render() {
  const root = getPageRoot();
  loading = true;
  error = '';
  busy = false;
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>购物车</h1>
        <p>确认商品数量后填写收货信息，提交订单即可。下单后可在「我的订单」查看物流和售后进度。</p>
      </div>
      <div class="page-header-actions">
        <button class="btn btn-sm" type="button" id="cart-continue">继续购物</button>
        <button class="btn btn-sm" type="button" id="cart-orders">我的订单</button>
      </div>
    </div>
    <div class="card">
      <div class="card-body" id="cart-body"></div>
    </div>
  `;
  bind(root);
  load(root);
}
