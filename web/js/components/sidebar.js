import { escapeHtml } from '../utils.js';
import { navigate } from '../router.js';
import { icon } from './icons.js';

const items = [
  { path: '/chat', label: '对话工作台', iconName: 'chat' },
  { path: '/catalog', label: '商品橱窗', iconName: 'box' },
  { path: '/cart', label: '购物车', iconName: 'cart' },
  { path: '/orders', label: '我的订单', iconName: 'receipt' },
  { path: '/live', label: '人工坐席', iconName: 'inbox', adminOnly: true },
  { path: '/knowledge', label: '知识库管理', iconName: 'book', adminOnly: true },
  { path: '/products', label: '商品管理', iconName: 'box', adminOnly: true },
  { path: '/dashboard', label: '数据概览', iconName: 'chart', adminOnly: true },
  { path: '/settings', label: '系统设置', iconName: 'settings', adminOnly: true },
];

export function navListHtml(activePath = '/chat', isAdmin = false) {
  return items
    .filter((item) => !item.adminOnly || isAdmin)
    .map((item) => {
      let label = item.path === '/chat' && !isAdmin ? '在线客服' : item.label;
      if (item.path === '/orders' && isAdmin) label = '订单管理';
      return `
      <li>
        <button class="nav-item${item.path === activePath ? ' is-active' : ''}"
                type="button" data-path="${item.path}"
                ${item.path === activePath ? 'aria-current="page"' : ''}>
          ${icon(item.iconName)}
          <span>${escapeHtml(label)}</span>
        </button>
      </li>
    `;
    })
    .join('');
}

export function sidebarHtml(activePath = '/chat', isAdmin = false) {
  return `
    <aside class="sidebar" id="sidebar">
      <div class="brand">
        <div class="brand-mark">客</div>
        <div class="brand-text">
          <strong>智能客服</strong>
          <span>知识库问答工作台</span>
        </div>
      </div>
      <nav aria-label="主导航">
        <ul class="nav-list" id="nav-list">${navListHtml(activePath, isAdmin)}</ul>
      </nav>
      <div class="sidebar-footer">本地运行 · 数据仅存于本机</div>
    </aside>
  `;
}

export function renderNav(root, activePath, isAdmin) {
  const list = root.querySelector('#nav-list');
  if (!list) return;
  list.innerHTML = navListHtml(activePath, isAdmin);
  bindSidebar(root);
}

export function bindSidebar(root) {
  root.querySelectorAll('[data-path]').forEach((button) => {
    button.addEventListener('click', () => navigate(button.dataset.path));
  });
}

export function updateActiveNav(root, path) {
  root.querySelectorAll('[data-path]').forEach((button) => {
    const active = button.dataset.path === path;
    button.classList.toggle('is-active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
}
