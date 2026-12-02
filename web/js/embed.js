import { render as renderChat } from './pages/chat.js';
import { initToast } from './components/toast.js';
import { setState } from './store.js';

const params = new URLSearchParams(location.search);
const hostOrigin = safeOrigin(params.get('host'));

function safeOrigin(value) {
  try {
    const parsed = new URL(value || '');
    return parsed.origin;
  } catch (_) {
    return '*';
  }
}

function notify(type, payload = {}) {
  if (!window.parent || window.parent === window) return;
  try {
    window.parent.postMessage({ type, ...payload }, hostOrigin);
  } catch (_) {
    // 宿主页面可能已卸载，忽略
  }
}

function bootstrap() {
  document.body.dataset.embed = '1';

  const title = params.get('title');
  if (title) document.title = title;

  // 嵌入页永远以访客身份渲染，不暴露管理员入口与调试信息
  setState({ role: 'user' });
  initToast();
  renderChat();

  notify('kbcs:ready', { url: location.href });

  // 宿主主动展开时把焦点交回输入框
  window.addEventListener('message', (event) => {
    if (hostOrigin !== '*' && event.origin !== hostOrigin) return;
    if (event.data?.type === 'kbcs:host' && event.data.open) {
      document.querySelector('#chat-input')?.focus({ preventScroll: true });
    }
  });

  window.addEventListener('beforeunload', () => notify('kbcs:close'));
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrap, { once: true });
} else {
  bootstrap();
}
