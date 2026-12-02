import { uid } from './utils.js';

const SESSION_KEY_PREFIX = 'kb-customer-service:v1:';
const LEGACY_SESSION_KEY = 'kb-customer-service:v1';
const AUTH_KEY = 'kb-customer-service:auth';
const VISITOR_KEY = 'kb-customer-service:visitor-id';
export const AUTO_IDLE_MS = 30 * 60 * 1000;

// 访客身份：用于把人工会话绑定到同一浏览器，换标签页仍能续聊
function loadVisitorId() {
  try {
    const saved = localStorage.getItem(VISITOR_KEY);
    if (saved) return saved;
    const created = uid('visitor');
    localStorage.setItem(VISITOR_KEY, created);
    return created;
  } catch (_) {
    return uid('visitor');
  }
}

const visitorId = loadVisitorId();

function readAuth() {
  try {
    const raw = localStorage.getItem(AUTH_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw);
    if (!saved || typeof saved.token !== 'string' || !saved.token) return null;
    return {
      token: saved.token,
      username: typeof saved.username === 'string' ? saved.username : '',
      role: saved.role === 'admin' ? 'admin' : 'user',
    };
  } catch (_) {
    return null;
  }
}

function sessionKey(username) {
  return `${SESSION_KEY_PREFIX}${encodeURIComponent(username || 'guest')}`;
}

function loadSessions(username) {
  try {
    let raw = localStorage.getItem(sessionKey(username));
    // 旧版单用户数据在首次登录时迁移到当前账号下
    if (!raw) {
      raw = localStorage.getItem(LEGACY_SESSION_KEY);
      if (raw && username) localStorage.setItem(sessionKey(username), raw);
    }
    if (!raw) return { sessions: [], activeSessionId: null };
    const saved = JSON.parse(raw);
    const sessions = Array.isArray(saved.sessions) ? saved.sessions : [];
    const activeSessionId = sessions.some((item) => item.id === saved.activeSessionId)
      ? saved.activeSessionId
      : (sessions[0]?.id ?? null);
    return { sessions, activeSessionId };
  } catch (_) {
    return { sessions: [], activeSessionId: null };
  }
}

const auth = readAuth();
const scoped = loadSessions(auth?.username);

const initial = {
  role: auth?.role ?? 'guest',
  username: auth?.username ?? '',
  authToken: auth?.token ?? null,
  sessions: scoped.sessions,
  activeSessionId: scoped.activeSessionId,
  health: 'unknown',
};

let state = { ...initial };
const listeners = new Set();

function persist() {
  try {
    if (!state.authToken || !state.username) return;
    localStorage.setItem(sessionKey(state.username), JSON.stringify({
      sessions: state.sessions.slice(-30),
      activeSessionId: state.activeSessionId,
    }));
  } catch (_) {
    // localStorage 不可用时静默降级为内存状态
  }
}

function notify() {
  listeners.forEach((listener) => listener(state));
}

export function getState() {
  return state;
}

export function setState(patch) {
  state = { ...state, ...patch };
  persist();
  notify();
}

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getVisitorId() {
  return visitorId;
}

export function getActiveSession() {
  return state.sessions.find((item) => item.id === state.activeSessionId) ?? null;
}

export function getSession(id) {
  return state.sessions.find((item) => item.id === id) ?? null;
}

export function ensureSession() {
  if (getActiveSession()) return getActiveSession();
  return createSession('新会话', false);
}

export function createSession(title = '新会话', isNew = true) {
  const now = new Date().toISOString();
  const session = {
    id: uid('session'),
    title,
    createdAt: now,
    updatedAt: now,
    isNew,
    messages: [],
  };
  setState({
    sessions: [session, ...state.sessions],
    activeSessionId: session.id,
  });
  return session;
}

export function isSessionIdle(session, now = Date.now()) {
  if (!session) return false;
  const stamp = Date.parse(session.updatedAt || session.createdAt || '');
  return Number.isFinite(stamp) && now - stamp >= AUTO_IDLE_MS;
}

export function markSessionSeen(id) {
  const sessions = state.sessions.map((session) =>
    (session.id === id ? { ...session, isNew: false } : session)
  );
  setState({ sessions });
}

export function deleteSession(id) {
  const sessions = state.sessions.filter((item) => item.id !== id);
  const activeSessionId = state.activeSessionId === id
    ? (sessions[0]?.id ?? null)
    : state.activeSessionId;
  setState({ sessions, activeSessionId });
}

export function setActiveSession(id) {
  if (state.sessions.some((item) => item.id === id)) {
    setState({
      activeSessionId: id,
      sessions: state.sessions.map((session) =>
        (session.id === id ? { ...session, isNew: false } : session)
      ),
    });
  }
}

export function appendMessage(sessionId, message) {
  const next = {
    id: uid('msg'),
    time: new Date().toISOString(),
    ...message,
  };
  const sessions = state.sessions.map((session) => {
    if (session.id !== sessionId) return session;
    const messages = [...session.messages, next].slice(-200);
    return {
      ...session, messages, updatedAt: new Date().toISOString(),
    };
  });
  setState({ sessions });
  return next;
}

export function updateMessage(sessionId, messageId, patch) {
  const sessions = state.sessions.map((session) => {
    if (session.id !== sessionId) return session;
    const messages = session.messages.map((item) =>
      (item.id === messageId ? { ...item, ...patch } : item)
    );
    return { ...session, messages, updatedAt: new Date().toISOString() };
  });
  setState({ sessions });
}

export function setSessionLive(sessionId, live) {
  const sessions = state.sessions.map((session) =>
    (session.id === sessionId ? { ...session, live } : session)
  );
  setState({ sessions });
}

export function setSessionTitle(sessionId, title) {
  const sessions = state.sessions.map((session) =>
    session.id === sessionId ? { ...session, title } : session
  );
  setState({ sessions });
}

export function clearSessions() {
  setState({ sessions: [], activeSessionId: null });
}

/** 登录成功后写入令牌，并切换到该账号自己的会话列表。 */
export function setAuthSession(user, token) {
  const role = user?.role === 'admin' ? 'admin' : 'user';
  const username = String(user?.username || '');
  try {
    localStorage.setItem(AUTH_KEY, JSON.stringify({ token, username, role }));
  } catch (_) {
    // localStorage 不可用时仅保留内存状态
  }
  const scoped = loadSessions(username);
  state = {
    ...state,
    role,
    username,
    authToken: token,
    sessions: scoped.sessions,
    activeSessionId: scoped.activeSessionId,
  };
  notify();
}

/** 清空登录态；各账号的会话仍留在本地，下次登录可恢复。 */
export function clearAuthSession() {
  try {
    localStorage.removeItem(AUTH_KEY);
  } catch (_) {
    // 忽略
  }
  state = {
    ...state,
    role: 'guest',
    username: '',
    authToken: null,
    sessions: [],
    activeSessionId: null,
  };
  notify();
}

/** 刷新校验失败时只更新身份字段，不打断当前会话数据。 */
export function syncAuthUser(user) {
  if (!user) return;
  setState({
    role: user.role === 'admin' ? 'admin' : 'user',
    username: String(user.username || ''),
  });
}

export function isLoggedIn() {
  return Boolean(state.authToken) && state.role !== 'guest';
}

export function isAdmin() {
  return state.role === 'admin' && Boolean(state.authToken);
}
