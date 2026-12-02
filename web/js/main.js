import { api } from './api.js';
import { registerRoute, startRouter, currentPath, navigate } from './router.js';
import { getState, setState, clearAuthSession } from './store.js';
import { initToast, toast } from './components/toast.js';
import { renderShell, updateRoleUI, setHeader } from './components/shell.js';
import { renderAuthScreen } from './components/authScreen.js';
import { render as renderChat } from './pages/chat.js';
import { render as renderCatalog } from './pages/catalog.js';
import { render as renderCart } from './pages/cart.js';
import { render as renderOrders } from './pages/orders.js';
import { render as renderLive } from './pages/live.js';
import { render as renderKnowledge } from './pages/knowledge.js';
import { render as renderProducts } from './pages/products.js';
import { render as renderDashboard } from './pages/dashboard.js';
import { render as renderSettings } from './pages/settings.js';

const ADMIN_PATHS = new Set(['/live', '/knowledge', '/products', '/dashboard', '/settings']);

let started = false;

function showAuth() {
  renderAuthScreen(() => {
    // 登录后整页重载：确保按新账号加载会话、路由与页面状态
    location.reload();
  });
}

function route(path, handler) {
  registerRoute(path, () => {
    if (!getState().authToken) {
      showAuth();
      return;
    }
    if (ADMIN_PATHS.has(path) && getState().role !== 'admin') {
      toast('该页面仅管理员可访问', 'error');
      navigate('/chat');
      return;
    }
    const pageTitles = {
      '/chat': '在线客服', '/catalog': '商品橱窗', '/cart': '购物车', '/orders': '我的订单',
    };
    document.title = `智能客服 · ${pageTitles[path] || '工作台'}`;
    setHeader(path);
    handler();
  });
}

async function checkHealth(silent = true) {
  try {
    await api.health();
    setState({ health: 'ok' });
  } catch (error) {
    setState({ health: 'error' });
    if (!silent) toast(error.message, 'error');
  }
}

function buildHandlers() {
  return {
    onLogout: async () => {
      try {
        await api.authLogout();
      } catch (_) {
        // 令牌可能已过期，本地仍按退出处理
      }
      clearAuthSession();
      location.reload();
    },
  };
}

function startApp() {
  if (started) return;
  started = true;
  const handlers = buildHandlers();
  renderShell(handlers);

  route('/chat', renderChat);
  route('/catalog', renderCatalog);
  route('/cart', renderCart);
  route('/orders', renderOrders);
  route('/live', renderLive);
  route('/knowledge', renderKnowledge);
  route('/products', renderProducts);
  route('/dashboard', renderDashboard);
  route('/settings', renderSettings);

  updateRoleUI(handlers);
  startRouter();
  checkHealth();
  setInterval(() => checkHealth(true), 30000);
  if (!location.hash) location.hash = '#/chat';
  document.title = `智能客服 · ${currentPath() === '/chat' ? '在线客服' : '工作台'}`;
}

function bootstrap() {
  initToast();

  // 令牌失效时（例如服务重启后过期）回到登录页
  window.addEventListener('kb:unauthorized', () => {
    if (getState().authToken) {
      clearAuthSession();
      toast('登录状态已过期，请重新登录', 'error');
    }
    showAuth();
  });

  if (!getState().authToken) {
    showAuth();
    return;
  }

  api.authSession()
    .then((result) => {
      if (!result.authenticated) {
        clearAuthSession();
        showAuth();
        return;
      }
      setState({
        role: result.role === 'admin' ? 'admin' : 'user',
        username: result.username || '',
      });
      startApp();
    })
    .catch(() => {
      showAuth();
      toast('无法连接到服务，请确认后端已启动', 'error');
    });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrap, { once: true });
} else {
  bootstrap();
}
