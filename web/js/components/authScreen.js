import { api } from '../api.js';
import { setAuthSession } from '../store.js';
import { toast } from './toast.js';

const USERNAME_RE = /^[A-Za-z0-9_\u4e00-\u9fa5]{2,20}$/;
const ADMIN_USERNAME = 'admin';

const MODE_TEXT = {
  login: {
    title: '欢迎回来',
    desc: '登录后即可开始智能客服对话',
    submit: '登录',
    tabs: true,
  },
  register: {
    title: '创建账号',
    desc: '注册一个普通用户账号，会话记录按账号隔离保存',
    submit: '注册并登录',
    tabs: true,
  },
  admin: {
    title: '管理员登录',
    desc: '管理员可管理知识库、查看数据与人工坐席',
    submit: '进入管理后台',
    tabs: false,
  },
};

function authHtml() {
  return `
    <div class="auth-page">
      <aside class="auth-brand">
        <div class="auth-brand-top">
          <div class="brand-mark">客</div>
          <div class="brand-text">
            <strong>智能客服</strong>
            <span>知识库问答工作台</span>
          </div>
        </div>
        <div class="auth-brand-body">
          <h1>让每一次咨询<br>都有据可依</h1>
          <p>基于知识库的智能应答，支持订单查询、退换货、人工转接与数据看板。</p>
          <ul class="auth-points">
            <li><span>01</span>中文检索与知识命中</li>
            <li><span>02</span>多用户账号，会话独立保存</li>
            <li><span>03</span>人工坐席实时接管</li>
          </ul>
          <img class="auth-illustration" src="assets/brand/service-hero.jpg"
               alt="智能客服工作场景插画" loading="lazy" />
        </div>
        <div class="auth-brand-foot">本地运行 · 账号与会话仅保存在本机</div>
      </aside>

      <main class="auth-main">
        <img class="auth-mobile-hero" src="assets/brand/service-hero.jpg"
             alt="智能客服工作场景插画" loading="lazy" />
        <section class="auth-card">
          <div class="auth-head">
            <h2 id="auth-title">欢迎回来</h2>
            <p id="auth-desc">登录后即可开始智能客服对话</p>
          </div>

          <div class="auth-tabs" id="auth-tabs">
            <button type="button" class="auth-tab is-active" data-mode="login">登录</button>
            <button type="button" class="auth-tab" data-mode="register">注册</button>
          </div>

          <form id="auth-form" novalidate>
            <div class="field" id="username-field">
              <label class="field-label" for="auth-username">账号</label>
              <input class="input" id="auth-username" name="username" type="text"
                     placeholder="2–20 位中文、字母、数字或下划线"
                     autocomplete="username" maxlength="20" />
            </div>

            <div class="field" id="password-field">
              <label class="field-label" for="auth-password">密码</label>
              <input class="input" id="auth-password" name="password" type="password"
                     placeholder="至少 6 位" autocomplete="current-password" maxlength="64" />
            </div>

            <div class="field" id="confirm-field" hidden>
              <label class="field-label" for="auth-confirm">确认密码</label>
              <input class="input" id="auth-confirm" name="confirm" type="password"
                     placeholder="请再次输入密码" autocomplete="new-password" maxlength="64" />
            </div>

            <div class="auth-error" id="auth-error" role="alert" hidden></div>

            <button class="btn btn-primary auth-submit" id="auth-submit" type="submit">登录</button>
          </form>

          <div class="auth-admin-entry" id="auth-admin-entry">
            <span>客服管理员</span>
            <button type="button" class="link-btn" id="auth-admin-toggle">管理员登录</button>
          </div>
          <div class="auth-admin-entry" id="auth-back-entry" hidden>
            <span>普通用户</span>
            <button type="button" class="link-btn" id="auth-back-toggle">返回用户登录</button>
          </div>
        </section>
      </main>
    </div>
  `;
}

/** 渲染整页登录/注册界面。onSuccess 在登录成功、写入令牌后调用。 */
export function renderAuthScreen(onSuccess) {
  const app = document.getElementById('app');
  app.innerHTML = authHtml();

  const form = app.querySelector('#auth-form');
  const title = app.querySelector('#auth-title');
  const desc = app.querySelector('#auth-desc');
  const tabs = app.querySelector('#auth-tabs');
  const usernameField = app.querySelector('#username-field');
  const usernameInput = app.querySelector('#auth-username');
  const passwordInput = app.querySelector('#auth-password');
  const confirmField = app.querySelector('#confirm-field');
  const confirmInput = app.querySelector('#auth-confirm');
  const errorBox = app.querySelector('#auth-error');
  const submit = app.querySelector('#auth-submit');
  const adminEntry = app.querySelector('#auth-admin-entry');
  const backEntry = app.querySelector('#auth-back-entry');

  let mode = 'login';
  let busy = false;

  function setError(message) {
    errorBox.textContent = message || '';
    errorBox.hidden = !message;
    if (message) {
      [usernameField, app.querySelector('#password-field'), confirmField]
        .forEach((field) => field.classList.add('has-error'));
    }
  }

  function clearError() {
    errorBox.hidden = true;
    errorBox.textContent = '';
    [usernameField, app.querySelector('#password-field'), confirmField]
      .forEach((field) => field.classList.remove('has-error'));
  }

  function applyMode(next) {
    mode = next;
    const text = MODE_TEXT[next];
    clearError();
    title.textContent = text.title;
    desc.textContent = text.desc;
    submit.textContent = text.submit;
    tabs.hidden = !text.tabs;
    adminEntry.hidden = next === 'admin';
    backEntry.hidden = next !== 'admin';
    confirmField.hidden = next !== 'register';
    passwordInput.autocomplete = next === 'register' ? 'new-password' : 'current-password';
    usernameInput.value = next === 'admin' ? ADMIN_USERNAME : '';
    usernameInput.readOnly = next === 'admin';
    passwordInput.value = '';
    confirmInput.value = '';
    tabs.querySelectorAll('.auth-tab').forEach((button) => {
      button.classList.toggle('is-active', button.dataset.mode === next);
    });
    if (next === 'admin') passwordInput.focus();
    else usernameInput.focus();
  }

  tabs.addEventListener('click', (event) => {
    const button = event.target.closest('.auth-tab');
    if (!button || busy) return;
    applyMode(button.dataset.mode);
  });

  app.querySelector('#auth-admin-toggle')?.addEventListener('click', () => applyMode('admin'));
  app.querySelector('#auth-back-toggle')?.addEventListener('click', () => applyMode('login'));

  async function submitForm(event) {
    event.preventDefault();
    if (busy) return;
    clearError();

    const username = mode === 'admin' ? ADMIN_USERNAME : usernameInput.value.trim();
    const password = passwordInput.value;

    if (mode !== 'admin' && !USERNAME_RE.test(username)) {
      setError('账号需为 2–20 位中文、字母、数字或下划线');
      usernameInput.focus();
      return;
    }
    if (!password) {
      setError('请输入密码');
      passwordInput.focus();
      return;
    }
    if (mode === 'register') {
      if (password.length < 6) {
        setError('密码至少 6 位');
        passwordInput.focus();
        return;
      }
      if (password !== confirmInput.value) {
        setError('两次输入的密码不一致');
        confirmInput.focus();
        return;
      }
    }

    busy = true;
    submit.disabled = true;
    const label = submit.textContent;
    submit.textContent = mode === 'register' ? '注册中…' : '登录中…';
    try {
      const result = mode === 'register'
        ? await api.authRegister(username, password)
        : await api.authLogin(username, password);
      setAuthSession(
        { username: result.username, role: result.role },
        result.token,
      );
      toast(mode === 'admin' ? '管理员登录成功' : '登录成功', 'success');
      if (typeof onSuccess === 'function') onSuccess();
    } catch (error) {
      setError(error.message || '操作失败，请稍后重试');
    } finally {
      busy = false;
      submit.disabled = false;
      submit.textContent = label;
    }
  }

  form.addEventListener('submit', submitForm);
  applyMode('login');
}
