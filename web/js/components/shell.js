import { getState, subscribe } from '../store.js';
import { currentPath } from '../router.js';
import { sidebarHtml, renderNav, updateActiveNav } from './sidebar.js';
import {
  topbarHtml, topbarRightHtml, bindTopbar, bindTopbarRight, updateHealth,
} from './topbar.js';

const ADMIN_TITLES = {
  '/chat': ['对话工作台', '基于知识库回答问题，未命中时自动兜底'],
  '/catalog': ['商品橱窗', '本店在售商品与价格、库存一览'],
  '/cart': ['购物车', '确认数量、填写收货信息并结算下单'],
  '/orders': ['订单管理', '查看全部用户订单、物流与售后状态'],
  '/live': ['人工坐席', '接入排队会话，与访客实时对话'],
  '/knowledge': ['知识库管理', '维护标准问法、别名与回答内容'],
  '/products': ['商品管理', '查看模拟店铺商品、库存与上下架状态'],
  '/dashboard': ['数据概览', '查看问答命中、满意度、人工会话与知识盲区'],
  '/settings': ['系统设置', '调整匹配阈值与回复话术'],
};

const USER_TITLES = {
  '/chat': ['在线客服', '智能客服 7×24 在线 · 人工 09:00–21:00'],
  '/catalog': ['商品橱窗', '浏览本店在售商品，直接咨询客服'],
  '/cart': ['购物车', '确认数量、填写收货信息并结算下单'],
  '/orders': ['我的订单', '查看订单进度、物流与售后服务'],
};

let root = null;
let roleHandlers = {};

function titleFor(path, role) {
  if (role === 'admin') return ADMIN_TITLES[path] || ADMIN_TITLES['/chat'];
  return USER_TITLES[path] || USER_TITLES['/chat'];
}

function closeMenu() {
  root?.querySelector('#sidebar')?.classList.remove('is-open');
  root?.querySelector('#sidebar-overlay')?.classList.remove('is-visible');
}

export function renderShell(handlers = {}) {
  const app = document.getElementById('app');
  roleHandlers = handlers;
  const path = currentPath();
  const role = getState().role;
  const [title, subtitle] = titleFor(path, role);
  app.innerHTML = `
    <div class="app-shell" data-role="${role === 'admin' ? 'admin' : 'user'}">
      ${sidebarHtml(path, role === 'admin')}
      <div class="main">
        ${topbarHtml(title, subtitle)}
        <main class="page" id="page" tabindex="-1"></main>
      </div>
    </div>
    <div class="sidebar-overlay" id="sidebar-overlay"></div>
  `;
  root = app;

  bindSidebarLinks();
  bindTopbar(root, {
    ...roleHandlers,
    onToggleMenu: () => {
      root.querySelector('#sidebar')?.classList.toggle('is-open');
      root.querySelector('#sidebar-overlay')?.classList.toggle('is-visible');
    },
  });
  root.querySelector('#sidebar-overlay')?.addEventListener('click', closeMenu);

  updateHealth(root, getState().health);

  subscribe((state) => {
    updateHealth(root, state.health);
  });
  return root;
}

function bindSidebarLinks() {
  root?.querySelectorAll('[data-path]').forEach((button) => {
    button.addEventListener('click', closeMenu);
  });
}

/** 角色变化后刷新导航、顶栏按钮与页面标题，不重建页面内容。 */
export function updateRoleUI(handlers = roleHandlers) {
  if (!root) return;
  roleHandlers = handlers;
  const role = getState().role;
  const isAdmin = role === 'admin';
  const path = currentPath();
  const shell = root.querySelector('.app-shell');
  if (shell) shell.dataset.role = role;
  renderNav(root, path, isAdmin);
  bindSidebarLinks();
  const right = root.querySelector('#topbar-right');
  if (right) {
    right.innerHTML = topbarRightHtml(role);
    bindTopbarRight(root, roleHandlers);
  }
  setHeader(path);
}

export function getPageRoot() {
  return document.getElementById('page');
}

export function setHeader(path) {
  if (!root) return;
  const [title, subtitle] = titleFor(path, getState().role);
  const titleEl = root.querySelector('.topbar-title');
  const subtitleEl = root.querySelector('.topbar-subtitle');
  if (titleEl) titleEl.textContent = title;
  if (subtitleEl) subtitleEl.textContent = subtitle;
  updateActiveNav(root, path);
}
