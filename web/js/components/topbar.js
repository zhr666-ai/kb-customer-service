import { escapeHtml } from '../utils.js';
import { getState } from '../store.js';
import { icon } from './icons.js';

export function topbarRightHtml(role = getState().role) {
  const { health, username } = getState();
  const healthLabel = health === 'ok' ? '服务正常' : health === 'error' ? '服务异常' : '状态检查中';
  const healthClass = health === 'ok' ? 'is-ok' : health === 'error' ? 'is-error' : '';
  let accountBlock = '';
  if (role === 'admin') {
    accountBlock = `
      <span class="badge badge-primary" id="role-badge">管理员</span>
      <span class="topbar-user" title="${escapeHtml(username || 'admin')}">${escapeHtml(username || 'admin')}</span>
      <button class="btn btn-sm" type="button" id="auth-logout">退出登录</button>
    `;
  } else if (role === 'user' && username) {
    accountBlock = `
      <span class="topbar-user" title="${escapeHtml(username)}">${escapeHtml(username)}</span>
      <button class="btn btn-sm" type="button" id="auth-logout">退出登录</button>
    `;
  }
  return `
    <span class="badge" id="health-pill">
      <span class="status-dot ${healthClass}" id="health-dot"></span>
      <span id="health-text">${healthLabel}</span>
    </span>
    ${accountBlock}
  `;
}

export function topbarHtml(title, subtitle = '') {
  const { role } = getState();
  return `
    <header class="topbar">
      <div class="topbar-left">
        <button class="icon-btn menu-toggle" id="menu-toggle" type="button" aria-label="打开导航菜单">
          ${icon('menu')}
        </button>
        <div>
          <div class="topbar-title">${escapeHtml(title)}</div>
          <div class="topbar-subtitle">${escapeHtml(subtitle)}</div>
        </div>
      </div>
      <div class="topbar-right" id="topbar-right">${topbarRightHtml(role)}</div>
    </header>
  `;
}

export function bindTopbar(root, { onToggleMenu, onLogout } = {}) {
  root.querySelector('#menu-toggle')?.addEventListener('click', onToggleMenu);
  bindTopbarRight(root, { onLogout });
}

export function bindTopbarRight(root, { onLogout } = {}) {
  root.querySelector('#auth-logout')?.addEventListener('click', () => {
    if (typeof onLogout === 'function') onLogout();
  });
}

export function updateHealth(root, health) {
  const dot = root.querySelector('#health-dot');
  const text = root.querySelector('#health-text');
  if (!dot || !text) return;
  dot.className = `status-dot ${health === 'ok' ? 'is-ok' : health === 'error' ? 'is-error' : ''}`;
  text.textContent = health === 'ok' ? '服务正常' : health === 'error' ? '服务异常' : '状态检查中';
}
