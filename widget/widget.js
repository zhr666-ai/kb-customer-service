/* ============================================================
 * 智能客服嵌入式挂件
 *
 * 用法（在任意站点页面底部引入）：
 *   <script src="http://127.0.0.1:8765/widget.js"
 *           data-position="right"
 *           data-title="在线客服"></script>
 *
 * 可选属性：
 *   data-origin   服务端来源（默认取脚本自身的 origin）
 *   data-position right | left          挂件位置，默认 right
 *   data-offset   距屏幕侧边像素，默认 20
 *   data-bottom   距屏幕底部像素，默认 20
 *   data-open     1 表示加载后自动展开
 *   data-auto-open-delay  未展开时多少秒后主动弹出，默认 9；设 0 关闭主动弹窗
 *   data-title    面板标题，仅用于无障碍标签与页面标题
 *
 * 宿主页面可调用：window.KBCS.open() / close() / toggle() / isOpen() / setBadge(n)
 * ============================================================ */
(function () {
  'use strict';

  if (window.__KBCS_WIDGET__) return;

  var script = document.currentScript;
  if (!script) {
    var found = document.querySelectorAll('script[src*="widget.js"]');
    script = found.length ? found[found.length - 1] : null;
  }
  if (!script) return;
  window.__KBCS_WIDGET__ = true;

  var scriptSrc = script.src || '';
  var serverOrigin = (script.getAttribute('data-origin') || scriptSrc.replace(/\/widget\.js.*$/i, '')).replace(/\/$/, '');
  if (!serverOrigin) return;

  var position = (script.getAttribute('data-position') || 'right').toLowerCase() === 'left' ? 'left' : 'right';
  var sideOffset = Math.max(0, parseInt(script.getAttribute('data-offset') || '20', 10) || 20);
  var bottomOffset = Math.max(0, parseInt(script.getAttribute('data-bottom') || '20', 10) || 20);
  var autoOpen = script.getAttribute('data-open') === '1';
  var autoDelaySeconds = parseInt(script.getAttribute('data-auto-open-delay') || '9', 10);
  if (!isFinite(autoDelaySeconds) || autoDelaySeconds < 0) autoDelaySeconds = 9;
  var POPUP_COOLDOWN_MS = 24 * 60 * 60 * 1000;
  var popupKey = 'kbcs:auto-open:' + serverOrigin;
  var popupState = { shown: false, timer: null, scrollBound: false };
  var panelTitle = script.getAttribute('data-title') || '在线客服';
  var hostOrigin = location.protocol + '//' + location.host;

  var embedUrl = serverOrigin + '/embed'
    + '?host=' + encodeURIComponent(hostOrigin)
    + '&title=' + encodeURIComponent(panelTitle);

  var CSS = ''
    + '.kbcs-root{position:fixed;z-index:2147483000;display:flex;flex-direction:column;align-items:flex-end;'
    + 'gap:12px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;}'
    + '.kbcs-root[data-position="right"]{right:var(--kbcs-side,20px);}'
    + '.kbcs-root[data-position="left"]{left:var(--kbcs-side,20px);align-items:flex-start;}'
    + '.kbcs-root{--kbcs-side:20px;bottom:var(--kbcs-bottom,20px);}'
    + '.kbcs-launcher{width:56px;height:56px;border-radius:50%;border:none;cursor:pointer;padding:0;'
    + 'display:flex;align-items:center;justify-content:center;background:#12a06a;color:#fff;'
    + 'box-shadow:0 6px 18px rgba(0,0,0,.18);transition:transform .18s ease,background .18s ease;position:relative;}'
    + '.kbcs-launcher:hover{background:#0f8b5b;}'
    + '.kbcs-launcher:focus-visible{outline:2px solid #12a06a;outline-offset:3px;}'
    + '.kbcs-launcher svg{width:26px;height:26px;display:block;}'
    + '.kbcs-launcher .kbcs-icon-close{display:none;}'
    + '.kbcs-root[data-state="open"] .kbcs-launcher .kbcs-icon-chat{display:none;}'
    + '.kbcs-root[data-state="open"] .kbcs-launcher .kbcs-icon-close{display:block;}'
    + '.kbcs-badge{position:absolute;top:-2px;right:-2px;min-width:18px;height:18px;border-radius:9px;'
    + 'background:#e5484d;color:#fff;font-size:11px;line-height:18px;text-align:center;padding:0 4px;}'
    + '.kbcs-badge[hidden]{display:none;}'
    + '.kbcs-panel{width:100%;height:100%;position:relative;border-radius:14px;overflow:hidden;'
    + 'background:#fff;box-shadow:0 16px 48px rgba(0,0,0,.22);transform-origin:bottom right;'
    + 'transition:opacity .18s ease,transform .18s ease;opacity:1;transform:translateY(0) scale(1);}'
    + '.kbcs-root[data-position="left"] .kbcs-panel{transform-origin:bottom left;}'
    + '.kbcs-panel[hidden]{display:none;}'
    + '.kbcs-panel[data-animating="out"]{opacity:0;transform:translateY(8px) scale(.98);}'
    + '.kbcs-frame{width:100%;height:100%;border:0;display:block;background:#fff;}'
    + '.kbcs-hint{position:absolute;inset:0;display:none;flex-direction:column;gap:8px;align-items:center;'
    + 'justify-content:center;padding:24px;text-align:center;font-size:13px;line-height:1.6;color:#4a4a4a;'
    + 'background:#fff;}'
    + '.kbcs-panel[data-error="1"] .kbcs-hint{display:flex;}'
    + '.kbcs-hint strong{font-size:14px;font-weight:500;color:#1f1f1f;}'
    + '.kbcs-wrap{position:relative;width:380px;height:min(620px,calc(100vh - 110px));}'
    + '.kbcs-wrap[hidden]{display:none;}'
    + '@media (max-width:520px){'
    + '.kbcs-root{right:0!important;left:0!important;bottom:0!important;'
    + '--kbcs-side:0px!important;--kbcs-bottom:0px!important;align-items:flex-end;}'
    + '.kbcs-wrap{width:100vw;height:calc(100dvh - 92px);}'
    + '.kbcs-panel{border-radius:14px 14px 0 0;}'
    + '.kbcs-launcher{margin:8px 16px 16px;}'
    + '}'
    + '@media (prefers-reduced-motion:reduce){.kbcs-panel,.kbcs-launcher{transition:none;}}';

  var CHAT_ICON = '<svg class="kbcs-icon-chat" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
    + ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    + '<path d="M21 11.5a8.4 8.4 0 0 1-8.5 8.4 8.9 8.9 0 0 1-3.8-.8L3 21l1.9-5.2A8.3 8.3 0 0 1 4 11.6'
    + ' 8.4 8.4 0 0 1 12.5 3.2 8.4 8.4 0 0 1 21 11.5z"/></svg>';
  var CLOSE_ICON = '<svg class="kbcs-icon-close" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
    + ' stroke-width="2" stroke-linecap="round" aria-hidden="true">'
    + '<path d="M6 6l12 12M18 6L6 18"/></svg>';

  function mount() {
    var style = document.createElement('style');
    style.id = 'kbcs-styles';
    style.textContent = CSS;
    document.head.appendChild(style);

    var root = document.createElement('div');
    root.className = 'kbcs-root';
    root.setAttribute('data-position', position);
    root.setAttribute('data-state', 'closed');
    root.style.setProperty('--kbcs-side', sideOffset + 'px');
    root.style.setProperty('--kbcs-bottom', bottomOffset + 'px');

    var wrap = document.createElement('div');
    wrap.className = 'kbcs-wrap';
    wrap.id = 'kbcs-panel';
    wrap.hidden = true;

    var panel = document.createElement('div');
    panel.className = 'kbcs-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', panelTitle);

    var hint = document.createElement('div');
    hint.className = 'kbcs-hint';
    hint.innerHTML = '<strong>组件未能加载</strong>'
      + '<span>该站点可能未加入服务端允许来源白名单</span>'
      + '<span>请确认启动参数 --allow-origin 包含 ' + hostOrigin + '</span>';

    panel.appendChild(hint);
    wrap.appendChild(panel);

    var launcher = document.createElement('button');
    launcher.className = 'kbcs-launcher';
    launcher.type = 'button';
    launcher.setAttribute('aria-label', '打开' + panelTitle);
    launcher.setAttribute('aria-expanded', 'false');
    launcher.setAttribute('aria-controls', 'kbcs-panel');
    launcher.innerHTML = CHAT_ICON + CLOSE_ICON + '<span class="kbcs-badge" hidden>0</span>';

    root.appendChild(wrap);
    root.appendChild(launcher);
    document.body.appendChild(root);

    var frame = null;
    var ready = false;
    var readyTimer = null;

    function loadFrame() {
      if (frame) return;
      frame = document.createElement('iframe');
      frame.className = 'kbcs-frame';
      frame.title = panelTitle;
      frame.setAttribute('allow', 'clipboard-write');
      frame.src = embedUrl;
      panel.insertBefore(frame, panel.firstChild);
      readyTimer = window.setTimeout(function () {
        if (!ready) panel.setAttribute('data-error', '1');
      }, 6000);
    }

    function open() {
      loadFrame();
      wrap.hidden = false;
      root.setAttribute('data-state', 'open');
      launcher.setAttribute('aria-expanded', 'true');
      launcher.setAttribute('aria-label', '关闭' + panelTitle);
      setBadge(0);
      if (frame && frame.contentWindow) {
        frame.contentWindow.postMessage({ type: 'kbcs:host', open: true }, serverOrigin);
      }
      frame && frame.focus();
    }

    function close() {
      root.setAttribute('data-state', 'closed');
      launcher.setAttribute('aria-expanded', 'false');
      launcher.setAttribute('aria-label', '打开' + panelTitle);
      wrap.hidden = true;
      launcher.focus({ preventScroll: true });
    }

    function toggle() {
      if (root.getAttribute('data-state') === 'open') close();
      else open();
    }

    function setBadge(count) {
      var badge = launcher.querySelector('.kbcs-badge');
      var value = parseInt(count, 10) || 0;
      if (value <= 0) {
        badge.hidden = true;
        badge.textContent = '0';
      } else {
        badge.hidden = false;
        badge.textContent = value > 99 ? '99+' : String(value);
      }
    }

    // ---- 主动弹窗：定时、滚动过半、鼠标离开页面时触发 ----
    function recentlyShown() {
      try {
        var stamp = parseInt(window.localStorage.getItem(popupKey) || '0', 10) || 0;
        return Date.now() - stamp < POPUP_COOLDOWN_MS;
      } catch (_) {
        return false;
      }
    }

    function triggerAutoOpen() {
      if (popupState.shown || root.getAttribute('data-state') === 'open') return;
      if (document.visibilityState === 'hidden' || recentlyShown()) return;
      popupState.shown = true;
      try {
        window.localStorage.setItem(popupKey, String(Date.now()));
      } catch (_) {
        // 隐私模式下只本次展示
      }
      open();
    }

    function scheduleAutoOpen() {
      if (autoOpen || autoDelaySeconds <= 0) return;
      popupState.timer = window.setTimeout(triggerAutoOpen, autoDelaySeconds * 1000);
      document.addEventListener('mouseout', function (event) {
        if (!event.relatedTarget && !event.toElement) triggerAutoOpen();
      });
      var onScroll = function () {
        var doc = document.documentElement;
        var scrollable = doc.scrollHeight - window.innerHeight;
        if (scrollable <= 0) return;
        if ((window.scrollY || doc.scrollTop || 0) / scrollable >= 0.5) triggerAutoOpen();
      };
      window.addEventListener('scroll', onScroll, { passive: true });
      document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') triggerAutoOpen();
      });
    }

    launcher.addEventListener('click', toggle);

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && root.getAttribute('data-state') === 'open') close();
    });

    window.addEventListener('message', function (event) {
      if (event.origin !== serverOrigin) return;
      var data = event.data;
      if (!data || typeof data !== 'object') return;
      if (data.type === 'kbcs:ready') {
        ready = true;
        panel.removeAttribute('data-error');
        if (readyTimer) window.clearTimeout(readyTimer);
      } else if (data.type === 'kbcs:close') {
        close();
      } else if (data.type === 'kbcs:badge') {
        setBadge(data.count);
      }
    });

    window.KBCS = {
      open: open,
      close: close,
      toggle: toggle,
      isOpen: function () { return root.getAttribute('data-state') === 'open'; },
      setBadge: setBadge
    };

    if (autoOpen) open();
    scheduleAutoOpen();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
})();
