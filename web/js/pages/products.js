import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { openModal } from '../components/modal.js';
import { confirmDialog } from '../components/confirm.js';
import { toast } from '../components/toast.js';
import { skeletonRows } from '../components/spinner.js';
import { icon } from '../components/icons.js';
import { escapeHtml, formatTime, debounce } from '../utils.js';

let items = [];
let categories = [];
let keyword = '';
let category = '';
let shelf = '';
let loading = true;
let error = '';

function formatPrice(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `¥${number.toFixed(2)}` : '—';
}

function formatFullTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  });
}

function filtered() {
  const needle = keyword.trim().toLowerCase();
  return items.filter((item) => {
    if (category && item.category !== category) return false;
    if (shelf === 'on' && !item.on_shelf) return false;
    if (shelf === 'off' && item.on_shelf) return false;
    if (!needle) return true;
    const text = `${item.id} ${item.name} ${item.category} ${item.description}`.toLowerCase();
    return text.includes(needle);
  });
}

function stockBadge(stock) {
  if (stock === 0) return '<span class="badge badge-danger">缺货</span>';
  if (stock <= 10) return '<span class="badge badge-warning">库存紧张</span>';
  return '<span class="badge badge-success">库存充足</span>';
}

function statusBadge(onShelf) {
  return onShelf
    ? '<span class="badge badge-success">上架中</span>'
    : '<span class="badge">已下架</span>';
}

function statCard(label, value, foot) {
  return `
    <div class="stat-card">
      <div class="stat-label">${escapeHtml(label)}</div>
      <div class="stat-value">${escapeHtml(String(value))}</div>
      <div class="stat-foot">${escapeHtml(foot)}</div>
    </div>
  `;
}

function renderStats(root) {
  const target = root.querySelector('#product-stats');
  if (!target) return;
  if (loading) {
    target.innerHTML = [1, 2, 3, 4].map(() => `
      <div class="stat-card"><div class="stat-label">加载中</div><div class="stat-value">—</div></div>
    `).join('');
    return;
  }
  const onShelf = items.filter((item) => item.on_shelf).length;
  const offShelf = items.length - onShelf;
  const lowStock = items.filter((item) => item.stock <= 10).length;
  target.innerHTML = [
    statCard('商品总数', items.length, `覆盖 ${categories.length} 个分类`),
    statCard('上架中', onShelf, '可被顾客浏览与购买'),
    statCard('已下架', offShelf, '暂不对顾客展示'),
    statCard('库存预警', lowStock, '库存 ≤ 10 件或已缺货'),
  ].join('');
}

function rowHtml(item) {
  return `
    <tr>
      <td data-label="商品">
        <div class="product-cell">
          <img class="product-thumb" src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}"
               loading="lazy" width="44" height="44" />
          <div>
            <strong>${escapeHtml(item.name)}</strong>
            <div class="field-hint">${escapeHtml(item.id)}</div>
          </div>
        </div>
      </td>
      <td data-label="分类"><span class="badge">${escapeHtml(item.category)}</span></td>
      <td data-label="价格"><span class="product-price">${escapeHtml(formatPrice(item.price))}</span></td>
      <td data-label="库存">
        <div class="product-stock">
          <strong>${escapeHtml(String(item.stock))}</strong><span>件</span>
          ${stockBadge(item.stock)}
        </div>
      </td>
      <td data-label="状态">${statusBadge(item.on_shelf)}</td>
      <td data-label="创建时间">${escapeHtml(formatTime(item.created_at))}</td>
      <td data-label="操作">
        <div class="product-row-actions">
          <button class="btn btn-sm" type="button" data-view="${escapeHtml(item.id)}">
            ${icon('info')}<span>详情</span>
          </button>
          <button class="btn btn-sm" type="button" data-edit="${escapeHtml(item.id)}">编辑</button>
          <button class="btn btn-sm btn-danger" type="button" data-remove="${escapeHtml(item.id)}">删除</button>
        </div>
      </td>
    </tr>
  `;
}

function renderTable(root) {
  const body = root.querySelector('#product-body');
  if (!body) return;
  if (loading) {
    body.innerHTML = skeletonRows(6, 7);
    return;
  }
  if (error) {
    body.innerHTML = `
      <tr><td colspan="7">
        <div class="alert alert-error">
          <span>${escapeHtml(error)}</span>
          <button class="btn btn-sm" type="button" id="product-retry">重试</button>
        </div>
      </td></tr>
    `;
    return;
  }
  const rows = filtered();
  if (!rows.length) {
    body.innerHTML = `
      <tr><td colspan="7">
        <div class="empty-state">
          <strong>没有符合条件的商品</strong>
          <span>可以调整搜索关键词、分类或上下架状态。</span>
        </div>
      </td></tr>
    `;
    return;
  }
  body.innerHTML = rows.map(rowHtml).join('');
}

function renderFilters(root) {
  const select = root.querySelector('#product-category');
  if (select) {
    const current = category;
    select.innerHTML = `<option value="">全部分类</option>${categories
      .map((name) => `<option value="${escapeHtml(name)}"${name === current ? ' selected' : ''}>${escapeHtml(name)}</option>`)
      .join('')}`;
    select.value = current;
  }
  const count = root.querySelector('#product-count');
  if (count) count.textContent = `${filtered().length} / ${items.length} 件`;
  renderStats(root);
}

function openDetail(item) {
  openModal({
    title: '商品详情',
    bodyHtml: `
      <div class="product-detail">
        <img class="product-detail-image" src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" />
        <div class="product-detail-main">
          <div class="product-detail-head">
            <h3>${escapeHtml(item.name)}</h3>
            ${statusBadge(item.on_shelf)}
          </div>
          <div class="product-detail-tags">
            <span class="badge">${escapeHtml(item.id)}</span>
            <span class="badge badge-primary">${escapeHtml(item.category)}</span>
          </div>
          <dl class="product-facts">
            <div><dt>销售价格</dt><dd class="product-price">${escapeHtml(formatPrice(item.price))}</dd></div>
            <div><dt>当前库存</dt><dd>${escapeHtml(String(item.stock))} 件 ${stockBadge(item.stock)}</dd></div>
            <div><dt>上架状态</dt><dd>${item.on_shelf ? '上架中' : '已下架'}</dd></div>
            <div><dt>创建时间</dt><dd>${escapeHtml(formatFullTime(item.created_at))}</dd></div>
          </dl>
          <div class="product-desc">
            <h4>商品描述</h4>
            <p>${escapeHtml(item.description)}</p>
          </div>
        </div>
      </div>
    `,
    footerHtml: '<button class="btn" type="button" data-close-modal>关闭</button>',
  });
}

async function showDetail(id) {
  try {
    const item = await api.getProduct(id);
    openDetail(item);
  } catch (err) {
    toast(err.message, 'error');
  }
}

function openProductForm(root, item = null) {
  const isEdit = Boolean(item);
  const value = {
    id: item?.id || '',
    name: item?.name || '',
    category: item?.category || '',
    price: item?.price ?? '',
    stock: item?.stock ?? '',
    image: item?.image || 'assets/products/placeholder.svg',
    description: item?.description || '',
    on_shelf: item ? item.on_shelf : true,
  };
  openModal({
    title: isEdit ? `编辑商品 ${item.id}` : '新增商品',
    bodyHtml: `
      <form class="product-form" id="product-form" novalidate>
        <div class="product-form-grid">
          <label class="field">
            <span class="field-label">商品编号</span>
            <input class="input" name="id" value="${escapeHtml(value.id)}"
                   placeholder="留空自动生成，如 P1009" ${isEdit ? 'readonly' : ''} />
            <small class="field-hint">${isEdit ? '编辑时编号不可修改' : '留空由系统按 P1001 顺序生成'}</small>
          </label>
          <label class="field">
            <span class="field-label">商品名称 <span class="required">*</span></span>
            <input class="input" name="name" value="${escapeHtml(value.name)}" maxlength="80" placeholder="例如：轻薄防晒外套" />
          </label>
          <label class="field">
            <span class="field-label">分类 <span class="required">*</span></span>
            <input class="input" name="category" value="${escapeHtml(value.category)}" maxlength="24"
                   list="product-category-options" placeholder="例如：女装" />
            <datalist id="product-category-options">
              ${categories.map((name) => `<option value="${escapeHtml(name)}"></option>`).join('')}
            </datalist>
          </label>
          <label class="field">
            <span class="field-label">价格（元） <span class="required">*</span></span>
            <input class="input" name="price" type="number" min="0" step="0.01" value="${escapeHtml(String(value.price))}" />
          </label>
          <label class="field">
            <span class="field-label">库存（件） <span class="required">*</span></span>
            <input class="input" name="stock" type="number" min="0" step="1" value="${escapeHtml(String(value.stock))}" />
          </label>
          <label class="field">
            <span class="field-label">图片路径</span>
            <input class="input" name="image" value="${escapeHtml(value.image)}" maxlength="300"
                   placeholder="assets/products/p1009.jpg" />
            <small class="field-hint">本地图片放在 web/assets/products/ 下</small>
          </label>
        </div>
        <label class="field">
          <span class="field-label">商品描述</span>
          <textarea class="textarea" name="description" maxlength="1000"
                    placeholder="面料、规格、适用场景等">${escapeHtml(value.description)}</textarea>
        </label>
        <label class="checkbox-row">
          <input type="checkbox" name="on_shelf" ${value.on_shelf ? 'checked' : ''} />
          <span>上架销售（取消勾选表示下架，仍保留商品资料）</span>
        </label>
        <div class="field-error" id="product-form-error" role="alert"></div>
      </form>
    `,
    footerHtml: `
      <button class="btn" type="button" data-close-modal>取消</button>
      <button class="btn btn-primary" type="button" data-save-product>${isEdit ? '保存修改' : '创建商品'}</button>
    `,
    onMount(backdrop, close) {
      const form = backdrop.querySelector('#product-form');
      const errorBox = backdrop.querySelector('#product-form-error');
      const saveButton = backdrop.querySelector('[data-save-product]');
      const fail = (message) => {
        errorBox.textContent = message;
      };
      const submit = async () => {
        fail('');
        const data = new FormData(form);
        const payload = {
          name: String(data.get('name') || '').trim(),
          category: String(data.get('category') || '').trim(),
          price: Number(data.get('price')),
          stock: Number(data.get('stock')),
          image: String(data.get('image') || '').trim() || 'assets/products/placeholder.svg',
          description: String(data.get('description') || '').trim(),
          on_shelf: data.get('on_shelf') === 'on',
        };
        const id = String(data.get('id') || '').trim();
        if (id) payload.id = id;
        if (!payload.name) return fail('请填写商品名称');
        if (!payload.category) return fail('请填写商品分类');
        if (!Number.isFinite(payload.price) || payload.price < 0) return fail('价格必须是非负数字');
        if (!Number.isInteger(payload.stock) || payload.stock < 0) return fail('库存必须是非负整数');
        saveButton.disabled = true;
        saveButton.innerHTML = '<span class="spinner"></span><span>保存中</span>';
        try {
          if (isEdit) await api.updateProduct(item.id, payload);
          else await api.createProduct(payload);
          close();
          await load(root);
          toast(isEdit ? '商品已更新' : '商品已创建', 'success');
        } catch (err) {
          fail(err.message);
          saveButton.disabled = false;
          saveButton.textContent = isEdit ? '保存修改' : '创建商品';
        }
      };
      saveButton?.addEventListener('click', submit);
      form?.addEventListener('submit', (event) => {
        event.preventDefault();
        submit();
      });
    },
  });
}

async function removeProduct(root, id) {
  const item = items.find((entry) => entry.id === id);
  if (!item) return;
  const ok = await confirmDialog({
    title: '删除商品',
    message: `确定删除「${item.name}」吗？删除后商品资料和关联商品卡会立即消失，且无法恢复。`,
    confirmText: '删除',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteProduct(id);
    toast('商品已删除', 'success');
    await load(root);
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function load(root) {
  loading = true;
  error = '';
  renderStats(root);
  renderTable(root);
  try {
    const data = await api.listProducts();
    items = Array.isArray(data?.items) ? data.items : [];
    categories = Array.isArray(data?.categories) ? data.categories : [];
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderFilters(root);
    renderTable(root);
  }
}

function bind(root) {
  root.querySelector('#product-search')?.addEventListener('input', debounce((event) => {
    keyword = event.target.value.trim();
    renderTable(root);
    renderFilters(root);
  }, 180));

  root.querySelector('#product-category')?.addEventListener('change', (event) => {
    category = event.target.value;
    renderTable(root);
    renderFilters(root);
  });

  root.querySelector('#product-shelf')?.addEventListener('change', (event) => {
    shelf = event.target.value;
    renderTable(root);
    renderFilters(root);
  });

  root.querySelector('#product-refresh')?.addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span><span>刷新中</span>';
    try {
      await load(root);
      toast('商品数据已刷新', 'success');
    } finally {
      button.disabled = false;
      button.innerHTML = `${icon('refresh')}<span>刷新</span>`;
    }
  });

  root.querySelector('#product-body')?.addEventListener('click', async (event) => {
    if (event.target.closest('#product-retry')) {
      await load(root);
      return;
    }
    const viewId = event.target.closest('[data-view]')?.dataset.view;
    if (viewId) await showDetail(viewId);
    const editId = event.target.closest('[data-edit]')?.dataset.edit;
    if (editId) {
      const item = items.find((entry) => entry.id === editId);
      if (item) openProductForm(root, item);
    }
    const removeId = event.target.closest('[data-remove]')?.dataset.remove;
    if (removeId) await removeProduct(root, removeId);
  });

  root.querySelector('#product-add')?.addEventListener('click', () => openProductForm(root));
}

export function render() {
  const root = getPageRoot();
  keyword = '';
  category = '';
  shelf = '';
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>商品管理</h1>
        <p>模拟店铺商品一览，可按名称、编号、分类与上下架状态快速查找。</p>
      </div>
      <div class="product-header-actions">
        <span class="badge badge-info">SQLite 持久化</span>
        <button class="btn" type="button" id="product-refresh">${icon('refresh')}<span>刷新</span></button>
        <button class="btn btn-primary" type="button" id="product-add">${icon('plus')}<span>新增商品</span></button>
      </div>
    </div>
    <div class="dashboard-grid product-stats" id="product-stats"></div>
    <div class="card">
      <div class="card-header">
        <strong>商品列表</strong>
        <span class="badge" id="product-count">加载中…</span>
      </div>
      <div class="card-body">
        <div class="toolbar">
          <input class="input" id="product-search" placeholder="搜索商品名称、编号或描述" aria-label="搜索商品" />
          <select class="select" id="product-category" aria-label="按分类筛选"><option value="">全部分类</option></select>
          <select class="select" id="product-shelf" aria-label="按上下架状态筛选">
            <option value="">全部状态</option>
            <option value="on">上架中</option>
            <option value="off">已下架</option>
          </select>
          <span class="toolbar-spacer"></span>
          <span class="field-hint">库存 ≤ 10 件会标记预警</span>
        </div>
        <div class="table-wrap">
          <table class="table product-table">
            <thead>
              <tr>
                <th>商品</th><th>分类</th><th>价格</th><th>库存</th><th>状态</th><th>创建时间</th><th>操作</th>
              </tr>
            </thead>
            <tbody id="product-body"></tbody>
          </table>
        </div>
      </div>
    </div>
  `;
  bind(root);
  load(root);
}
