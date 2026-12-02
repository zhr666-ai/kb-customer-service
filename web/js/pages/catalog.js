import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { openModal } from '../components/modal.js';
import { toast } from '../components/toast.js';
import { navigate } from '../router.js';
import { escapeHtml, debounce } from '../utils.js';

let items = [];
let categories = [];
let keyword = '';
let category = '';
let loading = true;
let error = '';
let cartCount = 0;

function priceText(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return `¥${number.toFixed(2).replace(/\.00$/, '')}`;
}

function stockText(item) {
  if (item.stock <= 0) return '暂时缺货';
  if (item.stock <= 10) return `仅剩 ${item.stock} 件`;
  return `库存 ${item.stock} 件`;
}

function filtered() {
  const needle = keyword.trim().toLowerCase();
  return items.filter((item) => {
    if (category && item.category !== category) return false;
    if (!needle) return true;
    const text = `${item.id} ${item.name} ${item.category} ${item.description}`.toLowerCase();
    return text.includes(needle);
  });
}

function askProduct(item) {
  try {
    sessionStorage.setItem('kb:chat-prefill', `${item.name}怎么样？`);
  } catch (_) {
    // 隐私模式下仍允许打开对话页
  }
  navigate('/chat');
}

function updateCartButton(root) {
  const button = root.querySelector('#catalog-cart');
  if (button) button.textContent = cartCount ? `购物车 (${cartCount})` : '购物车';
}

async function loadCartCount(root) {
  try {
    const data = await api.cart();
    cartCount = Number(data?.total_quantity) || 0;
  } catch (_) {
    cartCount = 0;
  }
  updateCartButton(root);
}

async function addToCart(root, item, button) {
  if (!item || button?.disabled) return;
  if (button) {
    button.disabled = true;
    button.textContent = '加入中…';
  }
  try {
    const data = await api.addCartItem(item.id, 1);
    cartCount = Number(data?.total_quantity) || 0;
    updateCartButton(root);
    toast(`已将「${item.name}」加入购物车`, 'success');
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

function cardHtml(item) {
  return `
    <article class="catalog-card">
      <button class="catalog-image" type="button" data-view="${escapeHtml(item.id)}"
              aria-label="查看 ${escapeHtml(item.name)} 详情">
        <img src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" loading="lazy" />
        <span class="catalog-category">${escapeHtml(item.category)}</span>
      </button>
      <div class="catalog-card-body">
        <div class="catalog-card-head">
          <h3>${escapeHtml(item.name)}</h3>
          <span class="catalog-id">${escapeHtml(item.id)}</span>
        </div>
        <p class="catalog-desc">${escapeHtml(item.description)}</p>
        <div class="catalog-meta">
          <strong class="catalog-price">${escapeHtml(priceText(item.price))}</strong>
          <span class="catalog-stock${item.stock <= 10 ? ' is-low' : ''}">${escapeHtml(stockText(item))}</span>
        </div>
        <div class="catalog-actions">
          <button class="btn btn-primary btn-sm" type="button" data-add-cart="${escapeHtml(item.id)}"
                  ${item.stock <= 0 ? 'disabled' : ''}>${item.stock <= 0 ? '暂时缺货' : '加入购物车'}</button>
          <button class="btn btn-sm" type="button" data-ask="${escapeHtml(item.id)}">问问客服</button>
          <button class="btn btn-sm" type="button" data-view="${escapeHtml(item.id)}">详情</button>
        </div>
      </div>
    </article>
  `;
}

function openDetail(item) {
  openModal({
    title: item.name,
    bodyHtml: `
      <div class="catalog-detail">
        <img class="catalog-detail-image" src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" />
        <div class="catalog-detail-main">
          <div class="catalog-detail-head">
            <span class="badge badge-primary">${escapeHtml(item.category)}</span>
            <span class="badge">${escapeHtml(item.id)}</span>
          </div>
          <div class="catalog-price-row">
            <strong>${escapeHtml(priceText(item.price))}</strong>
            <span>${escapeHtml(stockText(item))}</span>
          </div>
          <p>${escapeHtml(item.description)}</p>
        </div>
      </div>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>关闭</button>
      <button class="btn" type="button" data-detail-ask="${escapeHtml(item.id)}">问问客服</button>
      <button class="btn btn-primary" type="button" data-detail-cart="${escapeHtml(item.id)}"
              ${item.stock <= 0 ? 'disabled' : ''}>加入购物车</button>
    `,
    onMount: (backdrop, close) => {
      backdrop.querySelector('[data-detail-ask]')?.addEventListener('click', () => {
        close();
        askProduct(item);
      });
      backdrop.querySelector('[data-detail-cart]')?.addEventListener('click', (event) => {
        addToCart(getPageRoot(), item, event.currentTarget);
      });
    },
  });
}

function renderGrid(root) {
  const target = root.querySelector('#catalog-grid');
  if (!target) return;
  if (loading) {
    target.innerHTML = [1, 2, 3, 4].map(() => `
      <div class="catalog-card is-skeleton">
        <div class="catalog-image"></div>
        <div class="catalog-card-body">
          <div class="skeleton-line"></div>
          <div class="skeleton-line short"></div>
        </div>
      </div>
    `).join('');
    return;
  }
  if (error) {
    target.innerHTML = `
      <div class="empty-state">
        <strong>商品加载失败</strong>
        <span>${escapeHtml(error)}</span>
        <button class="btn btn-sm" type="button" id="catalog-retry">重试</button>
      </div>
    `;
    return;
  }
  const rows = filtered();
  if (!rows.length) {
    target.innerHTML = `
      <div class="empty-state">
        <strong>没有符合条件的商品</strong>
        <span>可以换个关键词，或清空分类筛选。</span>
      </div>
    `;
    return;
  }
  target.innerHTML = rows.map(cardHtml).join('');
}

function renderFilters(root) {
  const select = root.querySelector('#catalog-category');
  if (select) {
    const current = category;
    select.innerHTML = `<option value="">全部分类</option>${categories
      .map((name) => `<option value="${escapeHtml(name)}"${name === current ? ' selected' : ''}>${escapeHtml(name)}</option>`)
      .join('')}`;
    select.value = current;
  }
  const count = root.querySelector('#catalog-count');
  if (count) count.textContent = `${filtered().length} 件在售`;
}

function bind(root) {
  root.querySelector('#catalog-back')?.addEventListener('click', () => navigate('/chat'));
  root.querySelector('#catalog-orders')?.addEventListener('click', () => navigate('/orders'));
  root.querySelector('#catalog-cart')?.addEventListener('click', () => navigate('/cart'));

  root.querySelector('#catalog-search')?.addEventListener('input', debounce((event) => {
    keyword = event.target.value.trim();
    renderGrid(root);
    renderFilters(root);
  }, 160));

  root.querySelector('#catalog-category')?.addEventListener('change', (event) => {
    category = event.target.value;
    renderGrid(root);
    renderFilters(root);
  });

  root.querySelector('#catalog-grid')?.addEventListener('click', (event) => {
    const cartId = event.target.closest('[data-add-cart]')?.dataset.addCart;
    if (cartId) {
      const item = items.find((entry) => entry.id === cartId);
      if (item) addToCart(root, item, event.target.closest('[data-add-cart]'));
      return;
    }
    const askId = event.target.closest('[data-ask]')?.dataset.ask;
    if (askId) {
      const item = items.find((entry) => entry.id === askId);
      if (item) askProduct(item);
      return;
    }
    const viewId = event.target.closest('[data-view]')?.dataset.view;
    if (viewId) {
      const item = items.find((entry) => entry.id === viewId);
      if (item) openDetail(item);
    }
    if (event.target.closest('#catalog-retry')) load(root);
  });
}

async function load(root) {
  loading = true;
  error = '';
  renderGrid(root);
  try {
    const data = await api.catalog();
    items = Array.isArray(data?.items) ? data.items : [];
    categories = Array.isArray(data?.categories) ? data.categories : [];
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderGrid(root);
    renderFilters(root);
  }
}

export function render() {
  const root = getPageRoot();
  keyword = '';
  category = '';
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>商品橱窗</h1>
        <p>浏览本店正在销售的商品，点开可以看价格、库存和详细说明，也可以直接问客服。</p>
      </div>
      <div class="page-header-actions">
        <button class="btn btn-sm" type="button" id="catalog-back">返回对话</button>
        <button class="btn btn-sm" type="button" id="catalog-orders">我的订单</button>
        <button class="btn btn-sm" type="button" id="catalog-cart">购物车</button>
        <span class="badge badge-info" id="catalog-count">加载中…</span>
      </div>
    </div>
    <div class="card">
      <div class="card-body">
        <div class="toolbar">
          <input class="input" id="catalog-search" placeholder="搜索商品名称、编号或分类"
                 aria-label="搜索商品" />
          <select class="select" id="catalog-category" aria-label="按分类筛选">
            <option value="">全部分类</option>
          </select>
          <span class="toolbar-spacer"></span>
          <span class="field-hint">只展示当前上架商品</span>
        </div>
        <div class="catalog-grid" id="catalog-grid"></div>
      </div>
    </div>
  `;
  bind(root);
  load(root);
  loadCartCount(root);
}
