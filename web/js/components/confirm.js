import { escapeHtml } from '../utils.js';
import { openModal } from './modal.js';

export function confirmDialog({ title = '请确认', message, confirmText = '确认', danger = false }) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value, close) => {
      if (settled) return;
      settled = true;
      close();
      resolve(value);
    };
    openModal({
      title,
      bodyHtml: `<p style="color:var(--text-muted)">${escapeHtml(message)}</p>`,
      footerHtml: `
        <button class="btn" type="button" data-close-modal>取消</button>
        <button class="btn ${danger ? 'btn-danger' : 'btn-primary'}" type="button" data-confirm>${escapeHtml(confirmText)}</button>
      `,
      onClose: () => finish(false, () => {}),
      onMount(backdrop, close) {
        backdrop.querySelector('[data-confirm]')?.addEventListener('click', () => finish(true, close));
      },
    });
  });
}
