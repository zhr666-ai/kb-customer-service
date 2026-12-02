export function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function truncate(value, max = 40) {
  const text = String(value ?? '');
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

export function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

export function formatClock(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
}

export function uid(prefix = 'id') {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

export function debounce(fn, delay = 200) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

export function splitList(value) {
  return String(value ?? '')
    .split(/[,，]/)
    .map((part) => part.trim())
    .filter(Boolean);
}

export const validators = {
  required: (message = '此项不能为空') => (value) =>
    String(value ?? '').trim() ? '' : message,
  maxLength: (max, message) => (value) =>
    String(value ?? '').length <= max ? '' : (message || `不能超过 ${max} 个字符`),
  integer: (message = '必须是整数') => (value) => {
    if (String(value ?? '').trim() === '') return '';
    return /^-?\d+$/.test(String(value).trim()) ? '' : message;
  },
  numberRange: (min, max, message) => (value) => {
    if (String(value ?? '').trim() === '') return '';
    const number = Number(value);
    if (!Number.isFinite(number)) return message || '必须是数字';
    return number >= min && number <= max ? '' : (message || `需在 ${min} 到 ${max} 之间`);
  },
};

export function validate(values, rules) {
  const errors = {};
  for (const [field, checks] of Object.entries(rules)) {
    for (const check of checks) {
      const error = check(values[field]);
      if (error) {
        errors[field] = error;
        break;
      }
    }
  }
  return errors;
}

export function setFieldError(root, name, message) {
  const field = root.querySelector(`[data-field="${name}"]`);
  if (!field) return;
  field.classList.toggle('has-error', Boolean(message));
  const target = field.querySelector('.field-error');
  if (target) target.textContent = message || '';
}
