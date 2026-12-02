import { getState } from './store.js';

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function authHeaders() {
  const token = getState().authToken;
  return token ? { 'X-Auth-Token': token } : {};
}

async function request(path, options = {}) {
  const { method = 'GET', body, timeout = 15000, headers = {}, auth = false } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json', ...(auth ? authHeaders() : {}), ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    let payload = null;
    try {
      payload = await response.json();
    } catch (_) {
      payload = null;
    }
    if (!response.ok) {
      const message = payload?.error || `请求失败（HTTP ${response.status}）`;
      if (response.status === 401 && auth) {
        window.dispatchEvent(new CustomEvent('kb:unauthorized'));
      }
      throw new ApiError(response.status, message);
    }
    return payload;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error?.name === 'AbortError') {
      throw new ApiError(0, '请求超时，请稍后重试');
    }
    throw new ApiError(0, '无法连接到服务，请确认后端已启动');
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  health: () => request('/api/health'),
  chat: (query, sessionId) => request('/api/chat', {
    method: 'POST',
    body: { query, session_id: sessionId },
    auth: true,
  }),
  authSession: () => request('/api/auth/session', { auth: true }),
  authLogin: (username, password) => request('/api/auth/login', {
    method: 'POST', body: { username, password },
  }),
  authRegister: (username, password) => request('/api/auth/register', {
    method: 'POST', body: { username, password },
  }),
  authLogout: () => request('/api/auth/logout', { method: 'POST', body: {}, auth: true }),
  adminSession: () => request('/api/admin/session', { auth: true }),
  adminLogin: (password) => request('/api/admin/login', {
    method: 'POST', body: { password },
  }),
  adminLogout: () => request('/api/admin/logout', { method: 'POST', body: {}, auth: true }),
  listKnowledge: () => request('/api/knowledge', { auth: true }),
  addKnowledge: (data) => request('/api/knowledge', { method: 'POST', body: data, auth: true }),
  updateKnowledge: (id, data) => request(`/api/knowledge/${encodeURIComponent(id)}`, {
    method: 'PUT', body: data, auth: true,
  }),
  deleteKnowledge: (id) => request(`/api/knowledge/${encodeURIComponent(id)}`, {
    method: 'DELETE', auth: true,
  }),
  reloadKnowledge: () => request('/api/reload', { method: 'POST', auth: true }),
  listTickets: () => request('/api/tickets', { auth: true }),
  catalog: () => request('/api/catalog'),

  // ---- 购物车与订单 ----
  cart: () => request('/api/cart', { auth: true }),
  addCartItem: (productId, quantity = 1) => request('/api/cart/items', {
    method: 'POST', body: { product_id: productId, quantity }, auth: true,
  }),
  updateCartItem: (productId, quantity) => request(`/api/cart/items/${encodeURIComponent(productId)}`, {
    method: 'PUT', body: { quantity }, auth: true,
  }),
  removeCartItem: (productId) => request(`/api/cart/items/${encodeURIComponent(productId)}`, {
    method: 'DELETE', auth: true,
  }),
  clearCart: () => request('/api/cart', { method: 'DELETE', auth: true }),
  createOrder: (payload) => request('/api/orders', {
    method: 'POST', body: payload, auth: true,
  }),
  listOrders: (status = '') => {
    const query = status ? `?status=${encodeURIComponent(status)}` : '';
    return request(`/api/orders${query}`, { auth: true });
  },
  listAllOrders: (status = '') => {
    const params = new URLSearchParams({ all: '1' });
    if (status) params.set('status', status);
    return request(`/api/orders?${params.toString()}`, { auth: true });
  },
  getOrder: (id) => request(`/api/orders/${encodeURIComponent(id)}`, { auth: true }),
  payOrder: (id) => request(`/api/orders/${encodeURIComponent(id)}/pay`, {
    method: 'POST', body: {}, auth: true,
  }),
  cancelOrder: (id, reason = '用户取消') => request(`/api/orders/${encodeURIComponent(id)}/cancel`, {
    method: 'POST', body: { reason }, auth: true,
  }),
  confirmOrder: (id) => request(`/api/orders/${encodeURIComponent(id)}/confirm`, {
    method: 'POST', body: {}, auth: true,
  }),
  requestRefund: (id, reason) => request(`/api/orders/${encodeURIComponent(id)}/refund`, {
    method: 'POST', body: { reason }, auth: true,
  }),
  requestInvoice: (id, title = '个人', type = '电子普通发票') => request(`/api/orders/${encodeURIComponent(id)}/invoice`, {
    method: 'POST', body: { title, type }, auth: true,
  }),
  deleteOrder: (id) => request(`/api/orders/${encodeURIComponent(id)}`, {
    method: 'DELETE', auth: true,
  }),
  shipOrder: (id, carrier, trackingNo, latest = '') => request(`/api/orders/${encodeURIComponent(id)}/ship`, {
    method: 'POST', body: { carrier, tracking_no: trackingNo, latest }, auth: true,
  }),
  reviewRefund: (id, approve, note = '') => request(`/api/orders/${encodeURIComponent(id)}/refund/review`, {
    method: 'POST', body: { approve, note }, auth: true,
  }),

  listProducts: () => request('/api/products', { auth: true }),
  getProduct: (id) => request(`/api/products/${encodeURIComponent(id)}`, { auth: true }),
  createProduct: (data) => request('/api/products', { method: 'POST', body: data, auth: true }),
  updateProduct: (id, data) => request(`/api/products/${encodeURIComponent(id)}`, {
    method: 'PUT', body: data, auth: true,
  }),
  deleteProduct: (id) => request(`/api/products/${encodeURIComponent(id)}`, {
    method: 'DELETE', auth: true,
  }),
  getConfig: () => request('/api/config', { auth: true }),
  saveConfig: (data) => request('/api/config', { method: 'POST', body: data, auth: true }),
  llmStatus: () => request('/api/llm/status', { auth: true }),

  // ---- 实时人工（访客端）----
  liveStart: (sessionId, visitorId, reason) => request('/api/live/start', {
    method: 'POST',
    body: { session_id: sessionId, visitor_id: visitorId, reason },
    timeout: 20000,
  }),
  liveSend: (sessionId, visitorId, text) => request('/api/live/message', {
    method: 'POST',
    body: { session_id: sessionId, visitor_id: visitorId, text },
    timeout: 20000,
  }),
  livePoll: (sessionId, visitorId, since) => {
    const query = new URLSearchParams({
      session_id: sessionId,
      visitor_id: visitorId || '',
      since: String(since || 0),
      timeout: '12',
    });
    return request(`/api/live/poll?${query.toString()}`, { timeout: 22000 });
  },
  feedback: (payload) => request('/api/feedback', { method: 'POST', body: payload }),

  // ---- 实时人工（坐席端）----
  liveSessions: () => request('/api/live/sessions', { auth: true }),
  liveFeed: (sessionId, since) => {
    const query = new URLSearchParams({
      session_id: sessionId,
      since: String(since || 0),
      timeout: '12',
    });
    return request(`/api/live/feed?${query.toString()}`, { auth: true, timeout: 22000 });
  },
  liveClaim: (sessionId, agent) => request('/api/live/claim', {
    method: 'POST', body: { session_id: sessionId, agent }, auth: true,
  }),
  liveReply: (sessionId, text, agent) => request('/api/live/reply', {
    method: 'POST', body: { session_id: sessionId, text, agent }, auth: true,
  }),
  liveClose: (sessionId, reason) => request('/api/live/close', {
    method: 'POST', body: { session_id: sessionId, reason }, auth: true,
  }),

  analytics: () => request('/api/analytics', { auth: true }),
  listGaps: (limit = 20) => request(`/api/gaps?limit=${limit}`, { auth: true }),
  listFeedback: (limit = 20) => request(`/api/feedback?limit=${limit}`, { auth: true }),
};
