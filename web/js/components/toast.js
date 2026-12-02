import { escapeHtml } from '../utils.js';

let stack = null;

export function initToast() {
  if (stack && document.body.contains(stack)) return;
  stack = document.createElement('div');
  stack.id = 'toast-stack';
  stack.className = 'toast-stack';
  stack.setAttribute('role', 'status');
  stack.setAttribute('aria-live', 'polite');
  document.body.appendChild(stack);
}

export function toast(message, type = 'info', timeout = 3600) {
  initToast();
  const item = document.createElement('div');
  item.className = `toast${type === 'error' ? ' is-error' : ''}${type === 'success' ? ' is-success' : ''}`;
  item.innerHTML = `<span>${escapeHtml(message)}</span>`;
  stack.appendChild(item);
  const remove = () => {
    if (item.parentNode) item.parentNode.removeChild(item);
  };
  setTimeout(remove, timeout);
  item.addEventListener('click', remove);
}
