import { escapeHtml } from '../utils.js';

export function openModal({ title, bodyHtml, footerHtml = '', onMount, onClose }) {
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal" role="dialog" aria-modal="true" aria-label="${escapeHtml(title)}">
      <div class="modal-header">
        <h2>${escapeHtml(title)}</h2>
        <button class="icon-btn" type="button" data-close-modal aria-label="关闭">×</button>
      </div>
      <div class="modal-body">${bodyHtml}</div>
      ${footerHtml ? `<div class="modal-footer">${footerHtml}</div>` : ''}
    </div>
  `;
  document.body.appendChild(backdrop);

  const onKey = (event) => {
    if (event.key === 'Escape') close();
  };
  const close = () => {
    document.removeEventListener('keydown', onKey);
    if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    if (typeof onClose === 'function') onClose();
  };

  backdrop.addEventListener('click', (event) => {
    if (event.target === backdrop) close();
  });
  backdrop.querySelectorAll('[data-close-modal]').forEach((button) => {
    button.addEventListener('click', close);
  });
  document.addEventListener('keydown', onKey);

  if (typeof onMount === 'function') onMount(backdrop, close);
  const firstField = backdrop.querySelector('input, textarea, select');
  if (firstField) setTimeout(() => firstField.focus(), 0);
  return close;
}
