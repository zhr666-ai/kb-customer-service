const routes = new Map();

export function registerRoute(path, handler) {
  routes.set(path, handler);
}

export function navigate(path) {
  const target = path.startsWith('#') ? path : `#${path}`;
  if (location.hash === target) {
    renderRoute();
    return;
  }
  location.hash = target;
}

export function currentPath() {
  const raw = location.hash.replace(/^#/, '');
  return raw || '/chat';
}

export function renderRoute() {
  const path = currentPath();
  const handler = routes.get(path) || routes.get('/chat');
  if (handler) handler();
}

export function startRouter() {
  window.addEventListener('hashchange', renderRoute);
  renderRoute();
}
